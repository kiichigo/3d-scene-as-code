#!/usr/bin/env python3
"""Export evaluated instances and geometry to glTF 2.0 (v0.47).

Usage: export_gltf.py <scene-file> [-o out.glb|out.gltf]
                      [--time T] [--frames N --dt D]
                      [--collision [--collision-exclude PATTERN]...
                       [--collision-approx TOKEN]]

The scene is built and run exactly like the other exporters; the
numeric output (the source of truth) is then written as glTF.
Default output is a single-file GLB (build/<scene>.glb); an -o
path ending in .gltf writes JSON plus a sibling .bin instead.
This is the Unity / Unreal Engine exit (USD stays the common
denominator for Maya / UE; see DESIGN.md "glTFエクスポート
(v0.47)"). The procedural program is baked: what crosses over is
the evaluated scene at the requested time(s), not the program.

Coordinates need no conversion: both sides are right-handed,
Y-up, meters, and node matrices are column-major, so an instance
mat4 is copied verbatim (unlike USD, which transposes for its
row-vector convention). Shape-name colors reuse the USD/preview
palette values as-is; explicit materials are linear RGB as
authored, which is what glTF baseColorFactor expects.

Instanced blocks (v0.98): bound elements share one mesh per
(prototype, material override) -- accessors shared across
override variants -- under a per-element node with the full
matrix; unbound elements stay boxes. EXT_mesh_gpu_instancing
is not used (TRS arrays cannot carry general mat4 or element
identity; see DESIGN.md v0.98).

Mapping:
  instance name "room/chair1/leg" -> nested nodes room > chair1 >
    leg; the leaf node carries the matrix and a unit-box mesh
    (-0.5..0.5, flat normals). Box position/normal/index data is
    shared; there is one mesh per distinct material, so parts
    sharing a material share a mesh. Unnamed instances get a leaf
    node named "unnamed" at the root.
  geometry value -> one node + mesh; primitives are split by
    per-face material slot (material-free faces use the
    geometry-name color) and, when the mesh carries provenance
    paths (v0.75), by path group as well, each such primitive
    carrying extras {"llvm_dcc_path": "room/armchair/seat"} so
    part identity survives the bake. Pathless meshes group by
    material exactly as before. UVs (v0.72), when present, become
    TEXCOORD_0 verbatim (the geometry value already follows
    the glTF top-left convention). Vertex-averaged smooth
    normals are
    derived here, as in the OBJ exporter. Geometry materials are
    double-sided (a geometry value may be an open surface, e.g.
    cloth); box materials are not.
  material (r, g, b, opacity, roughness, er, eg, eb) ->
    pbrMetallicRoughness baseColorFactor [r, g, b, opacity],
    metallicFactor 0, roughnessFactor; alphaMode BLEND when
    opacity < 1. Emissive (v0.57) -> emissiveFactor; components
    above 1 (intensity) are factored out into the
    KHR_materials_emissive_strength extension (emissiveFactor
    normalized by the largest component, emissiveStrength =
    that component), and extensionsUsed lists it only then.
    Parts without an explicit material use their shape-name
    color with roughness 0.6 (the instances_color default).

Animation (--frames N --dt D): glTF channels target
translation/rotation/scale, never matrix, so each instance
matrix is decomposed per frame (same algorithm and same shear
caveat as runtime keyframe decomposition: shear is dropped,
mirror folds into the x scale). Static export keeps the exact
matrix, shear included. Paths constant across frames are not
animated; the node TRS holds frame 0. Quaternion signs are made
continuous across keys. Geometry whose vertices move becomes
morph targets (one delta target per frame after frame 0, weights
keyed as unit vectors, so LINEAR interpolation reproduces the
per-frame positions exactly at keys and linearly between).
Instance identity/materials and geometry topology/materials must
be stable across frames, as with USD; otherwise export fails
rather than guessing. Animation time 0 is scene time --time.

No glTF library is used (standard library only, no downloads):
JSON via json, binary via struct. tests/test_export_gltf.py
parses the GLB back with an independent decoder and compares
hierarchy, matrices, geometry, materials, and animation against
the numeric output. Import into a real Unity/Unreal editor is
not verified here (no such runtime in this VM), the same caveat
USD carried before the pxr check in v0.26.

Collision (v0.53, opt-in --collision; default output
unchanged): glTF 2.0 has no standard collision extension, so
this is a documented extras convention for an importer plugin
on the receiving side (Unity: add BoxCollider / MeshCollider;
UE: simple collision from the box / mesh). With --collision,
the scene carries extras {"llvm_dcc_collision": {"version": 1}}
marking that the convention is in use, and every instance leaf
/ geometry node carries extras {"llvm_dcc_collision":
{"enabled": bool, "shape": "box"|"mesh"}} (geometry nodes also
"approximation": the --collision-approx token, same vocabulary
as USD, default "none"). Explicit enabled=false on excluded
nodes keeps "convention unused" (no extras anywhere)
distinguishable from "excluded". Selection semantics
(--collision-exclude) are shared with the USD exporter.
Node names are left alone (provenance hierarchy), rather than
a UCX_-style name convention, because names here already carry
identity. Stock Unity/UE glTF importers ignore extras, so
without the plugin this changes nothing on import -- that is
the honest limit of the glTF exit for collision; USD carries
the standard UsdPhysics form.
"""
import json
import math
import os
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from export_obj import vertex_normals  # noqa: E402
from export_usd import (COLLISION_APPROXIMATIONS,  # noqa: E402
                        collision_excluded, parse_instanced_block,
                        prototype_face_materials, shape_color)

# Unit box, 24 vertices (flat normals), outward CCW winding.
_BOX_FACES = [
    ((0.5, -0.5, 0.5), (0.5, -0.5, -0.5), (0.5, 0.5, -0.5),
     (0.5, 0.5, 0.5), (1.0, 0.0, 0.0)),
    ((-0.5, -0.5, -0.5), (-0.5, -0.5, 0.5), (-0.5, 0.5, 0.5),
     (-0.5, 0.5, -0.5), (-1.0, 0.0, 0.0)),
    ((-0.5, 0.5, 0.5), (0.5, 0.5, 0.5), (0.5, 0.5, -0.5),
     (-0.5, 0.5, -0.5), (0.0, 1.0, 0.0)),
    ((-0.5, -0.5, -0.5), (0.5, -0.5, -0.5), (0.5, -0.5, 0.5),
     (-0.5, -0.5, 0.5), (0.0, -1.0, 0.0)),
    ((-0.5, -0.5, 0.5), (0.5, -0.5, 0.5), (0.5, 0.5, 0.5),
     (-0.5, 0.5, 0.5), (0.0, 0.0, 1.0)),
    ((0.5, -0.5, -0.5), (-0.5, -0.5, -0.5), (-0.5, 0.5, -0.5),
     (0.5, 0.5, -0.5), (0.0, 0.0, -1.0)),
]
BOX_POSITIONS = [v for face in _BOX_FACES for v in face[:4]]
BOX_NORMALS = [face[4] for face in _BOX_FACES for _ in range(4)]
BOX_INDICES = [i for f in range(6)
               for i in (4 * f, 4 * f + 1, 4 * f + 2,
                         4 * f, 4 * f + 2, 4 * f + 3)]

FLOAT = 5126
UNSIGNED_INT = 5125
ARRAY_BUFFER = 34962
ELEMENT_ARRAY_BUFFER = 34963
_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}


class BufferBuilder:
    """Accumulates one binary buffer plus bufferViews/accessors."""

    def __init__(self):
        self.data = bytearray()
        self.views = []
        self.accessors = []

    def add(self, values, type_name, component_type=FLOAT,
            target=None, min_max=False):
        """values: flat list of numbers. Returns accessor index."""
        while len(self.data) % 4:
            self.data.append(0)
        offset = len(self.data)
        fmt = "<%d%s" % (len(values),
                         "f" if component_type == FLOAT else "I")
        self.data += struct.pack(fmt, *values)
        view = {"buffer": 0, "byteOffset": offset,
                "byteLength": len(self.data) - offset}
        if target is not None:
            view["target"] = target
        self.views.append(view)
        ncomp = _COMPONENTS[type_name]
        accessor = {"bufferView": len(self.views) - 1,
                    "componentType": component_type,
                    "count": len(values) // ncomp,
                    "type": type_name}
        if min_max:
            accessor["min"] = [min(values[i::ncomp])
                               for i in range(ncomp)]
            accessor["max"] = [max(values[i::ncomp])
                               for i in range(ncomp)]
        self.accessors.append(accessor)
        return len(self.accessors) - 1

    def add_vecs(self, vecs, type_name, target=None, min_max=False):
        return self.add([c for v in vecs for c in v], type_name,
                        target=target, min_max=min_max)


def trs_decompose(m):
    """Column-major mat4 -> (translation, quaternion xyzw, scale).
    Port of runtime.c trs_decompose (v0.28): mirror folds into
    the x scale, shear is dropped (columns are normalized, not
    orthogonalized)."""
    t = [m[12], m[13], m[14]]
    s = [math.sqrt(m[c * 4] ** 2 + m[c * 4 + 1] ** 2
                   + m[c * 4 + 2] ** 2) for c in range(3)]
    det = (m[0] * (m[5] * m[10] - m[6] * m[9])
           - m[4] * (m[1] * m[10] - m[2] * m[9])
           + m[8] * (m[1] * m[6] - m[2] * m[5]))
    if det < 0.0:
        s[0] = -s[0]
    r = []
    for c in range(3):
        if s[c] != 0.0:
            r.append([m[c * 4 + k] / s[c] for k in range(3)])
        else:
            r.append([1.0 if k == c else 0.0 for k in range(3)])
    m00, m10, m20 = r[0]
    m01, m11, m21 = r[1]
    m02, m12, m22 = r[2]
    trace = m00 + m11 + m22
    if trace > 0.0:
        k = math.sqrt(trace + 1.0) * 2.0
        w, x, y, z = 0.25 * k, (m21 - m12) / k, \
            (m02 - m20) / k, (m10 - m01) / k
    elif m00 > m11 and m00 > m22:
        k = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w, x, y, z = (m21 - m12) / k, 0.25 * k, \
            (m01 + m10) / k, (m02 + m20) / k
    elif m11 > m22:
        k = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w, x, y, z = (m02 - m20) / k, (m01 + m10) / k, \
            0.25 * k, (m12 + m21) / k
    else:
        k = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w, x, y, z = (m10 - m01) / k, (m02 + m20) / k, \
            (m12 + m21) / k, 0.25 * k
    length = math.sqrt(x * x + y * y + z * z + w * w)
    if length == 0.0:
        x = y = z = 0.0
        w = length = 1.0
    return t, [x / length, y / length, z / length, w / length], s


def _check_frames(frames):
    """Same stability contract as the USD exporter."""
    first = frames[0]
    for i, frame in enumerate(frames[1:], 1):
        names = [inst[0] for inst in frame["instances"]]
        if names != [inst[0] for inst in first["instances"]]:
            raise ValueError(
                f"frame {i} has a different instance count/name "
                f"sequence than frame 0 ({len(names)} vs "
                f"{len(first['instances'])} instances); animation "
                f"needs a stable instance identity across frames")
        mats = [inst[2] if len(inst) > 2 else None
                for inst in frame["instances"]]
        if mats != [inst[2] if len(inst) > 2 else None
                    for inst in first["instances"]]:
            raise ValueError(
                f"frame {i} has different instance materials than "
                f"frame 0; materials are not animated")

        def geo_key(geo):
            return (geo[0], len(geo[1]), geo[2],
                    geo[3] if len(geo) > 3 else [],
                    geo[4] if len(geo) > 4 else [],
                    geo[5] if len(geo) > 5 else None,
                    geo[6] if len(geo) > 6 else [],
                    geo[7] if len(geo) > 7 else [])
        if [geo_key(g) for g in frame["geometries"]] != \
                [geo_key(g) for g in first["geometries"]]:
            raise ValueError(
                f"frame {i} has different geometry topology or "
                f"materials than frame 0; morph targets need stable "
                f"vertex/face counts and indices across frames, "
                f"and materials are not animated")
        # instanced groups (v0.98): element identity/materials
        # stable and prototype geometries identical across frames
        # (the shared mesh is written once; only element
        # transforms animate)
        def inst_key(groups):
            return [(sorted(g["prototypes"].items()),
                     [(e[0], e[2]) for e in g["elements"]])
                    for g in groups]
        if inst_key(frame.get("instanced", [])) != \
                inst_key(first.get("instanced", [])):
            raise ValueError(
                f"frame {i} has different instanced prototypes, "
                f"element names or materials than frame 0; "
                f"prototype geometry and materials are not "
                f"animated")


def build_gltf(frames, dt=None, source_name=None, collision=False,
               collision_exclude=(), collision_approx="none"):
    """frames: as in export_usd.build_usda. dt required iff
    len(frames) > 1. Returns (gltf_dict, bin_bytes); the caller
    sets buffers[0] uri for .gltf or embeds for GLB.
    collision=True adds the llvm_dcc_collision extras
    convention (v0.53, see module docstring)."""
    if collision_approx not in COLLISION_APPROXIMATIONS:
        raise ValueError(
            f"unknown collision approximation "
            f"{collision_approx!r}; expected one of "
            f"{', '.join(COLLISION_APPROXIMATIONS)}")
    animated = len(frames) > 1
    if animated:
        _check_frames(frames)
    buf = BufferBuilder()
    materials = []
    material_index = {}
    extensions_used = set()

    def material_for(mat, name, double_sided):
        """mat: explicit (r,g,b,opacity,roughness[,er,eg,eb]) or
        None for shape/geometry-name color. Returns material
        index."""
        if mat is None:
            r, g, b = shape_color(name)
            mat = (r / 255, g / 255, b / 255, 1.0, 0.6)
        if len(mat) == 5:  # pad pre-v0.57 tuples (no emissive)
            mat = mat + (0.0, 0.0, 0.0)
        key = (mat, double_sided)
        if key not in material_index:
            material_index[key] = len(materials)
            entry = {
                "name": f"mat_{len(materials)}",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [mat[0], mat[1], mat[2],
                                        mat[3]],
                    "metallicFactor": 0.0,
                    "roughnessFactor": mat[4],
                },
            }
            emissive = mat[5:8]
            if any(emissive):
                strength = max(emissive)
                if strength > 1.0:
                    # glTF emissiveFactor components are [0, 1];
                    # intensity rides in the extension (v0.57)
                    entry["emissiveFactor"] = [
                        c / strength for c in emissive]
                    entry["extensions"] = {
                        "KHR_materials_emissive_strength": {
                            "emissiveStrength": strength}}
                    extensions_used.add(
                        "KHR_materials_emissive_strength")
                else:
                    entry["emissiveFactor"] = list(emissive)
            if mat[3] < 1.0:
                entry["alphaMode"] = "BLEND"
            if double_sided:
                entry["doubleSided"] = True
            materials.append(entry)
        return material_index[key]

    meshes = []
    nodes = []
    root_children = []
    channels = []
    samplers = []
    times_accessor = None
    if animated:
        times_accessor = buf.add(
            [i * dt for i in range(len(frames))], "SCALAR",
            min_max=True)

    def add_channel(node_idx, path, values, type_name):
        out = buf.add_vecs(values, type_name) \
            if type_name != "SCALAR" else buf.add(values, "SCALAR")
        samplers.append({"input": times_accessor, "output": out,
                         "interpolation": "LINEAR"})
        channels.append({"sampler": len(samplers) - 1,
                         "target": {"node": node_idx, "path": path}})

    # --- instances: provenance-path node tree, box mesh leaves ---
    box_accessors = None
    box_mesh_by_material = {}

    def box_mesh(material_idx):
        nonlocal box_accessors
        if material_idx not in box_mesh_by_material:
            if box_accessors is None:
                box_accessors = (
                    buf.add_vecs(BOX_POSITIONS, "VEC3",
                                 target=ARRAY_BUFFER, min_max=True),
                    buf.add_vecs(BOX_NORMALS, "VEC3",
                                 target=ARRAY_BUFFER),
                    buf.add(BOX_INDICES, "SCALAR",
                            component_type=UNSIGNED_INT,
                            target=ELEMENT_ARRAY_BUFFER))
            pos, nor, idx = box_accessors
            meshes.append({"name": f"box_mat_{material_idx}",
                           "primitives": [{
                               "attributes": {"POSITION": pos,
                                              "NORMAL": nor},
                               "indices": idx,
                               "material": material_idx}]})
            box_mesh_by_material[material_idx] = len(meshes) - 1
        return box_mesh_by_material[material_idx]

    # --- instanced groups (v0.98): shared prototype meshes ---
    # One mesh per (group, shape, material override); accessors
    # are shared across override variants, so an element whose
    # explicit material overrides the whole prototype (bake
    # semantics) costs a mesh entry, not a geometry copy. The
    # element node keeps the general mat4 (shear included) and
    # its provenance-path place in the tree -- the two things
    # EXT_mesh_gpu_instancing (TRS attribute arrays on one node)
    # would drop; see DESIGN v0.98.
    proto_accessors = {}
    proto_mesh_by_key = {}

    def prototype_mesh(group_idx, shape, override):
        key = (group_idx, shape, override)
        if key in proto_mesh_by_key:
            return proto_mesh_by_key[key]
        geo = frames[0]["instanced"][group_idx]["prototypes"][shape]
        name, verts, faces = geo[0], geo[1], geo[2]
        uvs = geo[5] if len(geo) > 5 else None
        paths = geo[6] if len(geo) > 6 else []
        face_paths = geo[7] if len(geo) > 7 else [-1] * len(faces)
        acc_key = (group_idx, shape)
        if acc_key not in proto_accessors:
            normals = vertex_normals(verts, faces)
            proto_accessors[acc_key] = (
                buf.add_vecs(verts, "VEC3", target=ARRAY_BUFFER,
                             min_max=True),
                buf.add_vecs(normals, "VEC3", target=ARRAY_BUFFER),
                buf.add_vecs(uvs, "VEC2", target=ARRAY_BUFFER)
                if uvs else None)
        pos_acc, nor_acc, uv_acc = proto_accessors[acc_key]
        # Effective face materials: the element override
        # replaces every face, or only the paint-path faces
        # for a partial-paint binding (v1.02). The variant key
        # stays (shape, override) -- the paint path is fixed
        # per binding, so partial paint adds no variants.
        eff_mats = prototype_face_materials(geo, override)
        groups = []
        group_pos = {}
        for face, eff, pslot in zip(faces, eff_mats, face_paths):
            gkey = (eff, pslot if paths else -1)
            if gkey not in group_pos:
                group_pos[gkey] = len(groups)
                groups.append((gkey, []))
            groups[group_pos[gkey]][1].extend(face)
        primitives = []
        for (eff, pslot), indices in groups:
            attrs = {"POSITION": pos_acc, "NORMAL": nor_acc}
            if uv_acc is not None:
                attrs["TEXCOORD_0"] = uv_acc
            prim = {"attributes": attrs,
                    "indices": buf.add(
                        indices, "SCALAR",
                        component_type=UNSIGNED_INT,
                        target=ELEMENT_ARRAY_BUFFER),
                    "material": material_for(eff, shape, True)}
            if 0 <= pslot < len(paths):
                # prototype-internal path; the full identity is
                # the element node's provenance path plus this
                prim["extras"] = {"llvm_dcc_path": paths[pslot]}
            primitives.append(prim)
        meshes.append({"name": f"prototype_{shape}",
                       "primitives": primitives})
        proto_mesh_by_key[key] = len(meshes) - 1
        return proto_mesh_by_key[key]

    # Unified element list: plain instances (box leaves) plus
    # instanced-group elements (shared prototype mesh when the
    # shape kind is bound in its group, box when unbound).
    # Element: (name, [matrix per frame], material, mesh key,
    # collision shape token). Meshes resolve lazily in emit_tree
    # so material/mesh creation order (and thus the bytes for
    # scenes without instanced groups) is unchanged.
    elements = []
    for idx, inst in enumerate(frames[0]["instances"]):
        mat = inst[2] if len(inst) > 2 else None
        elements.append((
            inst[0],
            [frames[f]["instances"][idx][1]
             for f in range(len(frames))],
            mat, ("box", mat, inst[0]), "box"))
    for gi, group in enumerate(frames[0].get("instanced", [])):
        for ei, elem in enumerate(group["elements"]):
            name, _m, mat = elem
            kind = name.rsplit("/", 1)[-1] if name else None
            if kind is not None and kind in group["prototypes"]:
                mesh_key = ("proto", gi, kind, mat)
                shape_token = "mesh"
            else:
                mesh_key = ("box", mat, name)
                shape_token = "box"
            elements.append((
                name,
                [frames[f]["instanced"][gi]["elements"][ei][1]
                 for f in range(len(frames))],
                mat, mesh_key, shape_token))

    def resolve_mesh(mesh_key):
        if mesh_key[0] == "box":
            return box_mesh(material_for(mesh_key[1], mesh_key[2],
                                         False))
        return prototype_mesh(mesh_key[1], mesh_key[2], mesh_key[3])

    # tree node: {"children": {segment: node}, "leaves": [elem idx]}
    def new_tree_node():
        return {"children": {}, "leaves": []}

    tree = new_tree_node()
    for idx, elem in enumerate(elements):
        segments = ["unnamed"] if elem[0] is None \
            else elem[0].split("/")
        node = tree
        for seg in segments[:-1]:
            node = node["children"].setdefault(seg, new_tree_node())
        node["leaves"].append((segments[-1], idx))

    def emit_tree(node):
        """Returns glTF node indices for this tree level."""
        result = []
        # leaves first or scopes first? Numeric output order is
        # not preserved across the grouping either way (USD groups
        # the same way); keep scopes in first-appearance order and
        # leaves in element order, scopes before leaves at each
        # level for a readable hierarchy.
        for seg, child in node["children"].items():
            child_idx = len(nodes)
            nodes.append({"name": seg})
            kids = emit_tree(child)
            if kids:
                nodes[child_idx]["children"] = kids
            result.append(child_idx)
        for seg, idx in node["leaves"]:
            name, matrices, mat, mesh_key, shape_token = \
                elements[idx]
            leaf = {"name": seg, "mesh": resolve_mesh(mesh_key)}
            if collision:
                leaf["extras"] = {"llvm_dcc_collision": {
                    "enabled": not collision_excluded(
                        name, collision_exclude),
                    "shape": shape_token}}
                if shape_token == "mesh":
                    leaf["extras"]["llvm_dcc_collision"][
                        "approximation"] = collision_approx
            leaf_idx = len(nodes)
            nodes.append(leaf)
            if not animated:
                leaf["matrix"] = list(matrices[0])
            else:
                trs = [trs_decompose(m) for m in matrices]
                # quaternion sign continuity across keys
                for f in range(1, len(trs)):
                    dot = sum(a * b for a, b in
                              zip(trs[f][1], trs[f - 1][1]))
                    if dot < 0.0:
                        trs[f] = (trs[f][0],
                                  [-c for c in trs[f][1]], trs[f][2])
                leaf["translation"] = trs[0][0]
                leaf["rotation"] = trs[0][1]
                leaf["scale"] = trs[0][2]
                for path, comp, type_name in (
                        ("translation", 0, "VEC3"),
                        ("rotation", 1, "VEC4"),
                        ("scale", 2, "VEC3")):
                    values = [t[comp] for t in trs]
                    if any(v != values[0] for v in values[1:]):
                        add_channel(leaf_idx, path, values,
                                    type_name)
            result.append(leaf_idx)
        return result

    root_children.extend(emit_tree(tree))

    # --- geometries: node + mesh, primitives split by material ---
    for gi, geo in enumerate(frames[0]["geometries"]):
        name, verts, faces = geo[0], geo[1], geo[2]
        table = geo[3] if len(geo) > 3 else []
        face_mats = geo[4] if len(geo) > 4 else [-1] * len(faces)
        uvs = geo[5] if len(geo) > 5 else None
        paths = geo[6] if len(geo) > 6 else []
        face_paths = geo[7] if len(geo) > 7 else [-1] * len(faces)
        normals = vertex_normals(verts, faces)
        pos_acc = buf.add_vecs(verts, "VEC3", target=ARRAY_BUFFER,
                               min_max=True)
        nor_acc = buf.add_vecs(normals, "VEC3",
                               target=ARRAY_BUFFER)
        uv_acc = buf.add_vecs(uvs, "VEC2", target=ARRAY_BUFFER) \
            if uvs else None
        # group face indices by (material slot, path slot),
        # first-appearance; pathless meshes keep the old
        # material-only grouping (path slot uniformly -1)
        groups = []
        group_pos = {}
        for face, slot, pslot in zip(faces, face_mats, face_paths):
            key = (slot, pslot if paths else -1)
            if key not in group_pos:
                group_pos[key] = len(groups)
                groups.append((key, []))
            groups[group_pos[key]][1].extend(face)
        # morph targets when vertices move across frames
        targets = None
        if animated and any(
                frames[f]["geometries"][gi][1] != verts
                for f in range(1, len(frames))):
            targets = []
            for f in range(1, len(frames)):
                fverts = frames[f]["geometries"][gi][1]
                fnormals = vertex_normals(fverts, faces)
                targets.append({
                    "POSITION": buf.add_vecs(
                        [tuple(b - a for a, b in zip(v0, v1))
                         for v0, v1 in zip(verts, fverts)], "VEC3"),
                    "NORMAL": buf.add_vecs(
                        [tuple(b - a for a, b in zip(n0, n1))
                         for n0, n1 in zip(normals, fnormals)],
                        "VEC3"),
                })
        primitives = []
        for (slot, pslot), indices in groups:
            mat = table[slot] if 0 <= slot < len(table) else None
            attrs = {"POSITION": pos_acc, "NORMAL": nor_acc}
            if uv_acc is not None:
                attrs["TEXCOORD_0"] = uv_acc
            prim = {"attributes": attrs,
                    "indices": buf.add(
                        indices, "SCALAR",
                        component_type=UNSIGNED_INT,
                        target=ELEMENT_ARRAY_BUFFER),
                    "material": material_for(mat, name, True)}
            if 0 <= pslot < len(paths):
                prim["extras"] = {"llvm_dcc_path": paths[pslot]}
            if targets is not None:
                prim["targets"] = targets
            primitives.append(prim)
        mesh = {"name": name if name else "unnamed",
                "primitives": primitives}
        if targets is not None:
            mesh["extras"] = {"targetNames": [
                f"frame_{f}" for f in range(1, len(frames))]}
        meshes.append(mesh)
        node = {"name": name if name else "unnamed",
                "mesh": len(meshes) - 1}
        if collision:
            node["extras"] = {"llvm_dcc_collision": {
                "enabled": not collision_excluded(
                    name, collision_exclude),
                "shape": "mesh",
                "approximation": collision_approx}}
        node_idx = len(nodes)
        nodes.append(node)
        if targets is not None:
            node["weights"] = [0.0] * len(targets)
            weights = []
            for f in range(len(frames)):
                row = [0.0] * len(targets)
                if f > 0:
                    row[f - 1] = 1.0
                weights.extend(row)
            add_channel(node_idx, "weights", weights, "SCALAR")
        root_children.append(node_idx)

    gltf = {
        "asset": {"version": "2.0",
                  "generator": "llvm-dcc tools/export_gltf.py"
                  + (f" from {source_name}" if source_name else "")},
        "scene": 0,
        "scenes": [{"name": "scene", "nodes": root_children}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": buf.accessors,
        "bufferViews": buf.views,
        "buffers": [{"byteLength": len(buf.data)}],
    }
    if extensions_used:
        gltf["extensionsUsed"] = sorted(extensions_used)
    if collision:
        gltf["scenes"][0]["extras"] = {
            "llvm_dcc_collision": {"version": 1}}
    if channels:
        gltf["animations"] = [{"name": "scene",
                               "channels": channels,
                               "samplers": samplers}]
    return gltf, bytes(buf.data)


def pack_glb(gltf, bin_data):
    json_bytes = json.dumps(gltf, ensure_ascii=False,
                            separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * (-len(json_bytes) % 4)
    bin_chunk = bin_data + b"\x00" * (-len(bin_data) % 4)
    total = 12 + 8 + len(json_bytes) + 8 + len(bin_chunk)
    out = bytearray()
    out += struct.pack("<III", 0x46546C67, 2, total)
    out += struct.pack("<II", len(json_bytes), 0x4E4F534A)
    out += json_bytes
    out += struct.pack("<II", len(bin_chunk), 0x004E4942)
    out += bin_chunk
    return bytes(out)


def run_scene(scene, frames, dt, t0):
    """Build and evaluate; returns frames as in export_usd.
    Assert failure aborts the export."""
    exe = os.path.join(ROOT, "build", "export_gltf_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(1)
    args = [exe, "--time", str(t0)]
    if frames > 1:
        args += ["--frames", str(frames), "--dt", str(dt)]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        print("error: scene evaluation failed (assert failure?); "
              "not exporting", file=sys.stderr)
        raise SystemExit(1)
    per_frame = []
    current = None
    if frames == 1:
        current = {"instances": [], "geometries": [],
                   "instanced": []}
        per_frame.append(current)
    geo = None
    lines = r.stdout.splitlines()
    li = 0
    while li < len(lines):
        line = lines[li]
        li += 1
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "instanced" and current is not None:
            group, li = parse_instanced_block(lines, li - 1)
            current["instanced"].append(group)
            geo = None
            continue
        if parts[0] == "frame":
            current = {"instances": [], "geometries": [],
                   "instanced": []}
            per_frame.append(current)
            geo = None
        elif parts[0] == "geometry" and current is not None:
            name = None if parts[1] == "(none)" else parts[1]
            geo = (name, [], [], [], [], [], [], [])
            current["geometries"].append(geo)
        elif parts[0] == "geometry_material" and geo is not None:
            geo[3].append(tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)))
        elif parts[0] == "geometry_path" and geo is not None:
            geo[6].append(parts[1])
        elif parts[0] == "vertex" and geo is not None:
            geo[1].append(tuple(float(x) for x in parts[1:4]))
            if len(parts) >= 6:
                geo[5].append((float(parts[4]),
                               float(parts[5])))
        elif parts[0] == "face" and geo is not None:
            geo[2].append(tuple(int(x) for x in parts[1:4]))
            geo[4].append(int(parts[4]) if len(parts) > 4 else -1)
            geo[7].append(int(parts[5]) if len(parts) > 5 else -1)
        elif parts[0] == "material" and current is not None \
                and current["instances"]:
            name, m, _ = current["instances"][-1]
            current["instances"][-1] = (
                name, m, tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)))
        elif parts[0] == "instance" and current is not None:
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            current["instances"].append(
                (name, [float(x) for x in rest[:16]], None))
    if len(per_frame) != frames:
        print(f"expected {frames} frames, got {len(per_frame)}",
              file=sys.stderr)
        raise SystemExit(1)
    return per_frame


USAGE = ("usage: export_gltf.py <scene-file> [-o out.glb|out.gltf] "
         "[--time T] [--frames N --dt D] [--collision "
         "[--collision-exclude PATTERN]... "
         "[--collision-approx TOKEN]]")


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(USAGE, file=sys.stderr)
        return 0 if len(argv) >= 2 else 2
    scene = argv[1]
    if not os.path.exists(scene):
        print(f"error: scene file not found: {scene}", file=sys.stderr)
        return 2
    rest = argv[2:]

    def opt_value(flag):
        if flag not in rest:
            return None
        i = rest.index(flag)
        if i + 1 >= len(rest):
            print(f"error: {flag} needs a value\n{USAGE}",
                  file=sys.stderr)
            raise SystemExit(2)
        return rest[i + 1]

    def opt_values(flag):
        values = []
        for i, tok in enumerate(rest):
            if tok == flag:
                if i + 1 >= len(rest):
                    print(f"error: {flag} needs a value\n{USAGE}",
                          file=sys.stderr)
                    raise SystemExit(2)
                values.append(rest[i + 1])
        return values

    known = {"-o", "--time", "--frames", "--dt", "--collision",
             "--collision-exclude", "--collision-approx"}
    for tok in rest:
        if tok.startswith("-") and tok not in known:
            print(f"error: unknown option {tok}\n{USAGE}",
                  file=sys.stderr)
            return 2
    try:
        frames = int(opt_value("--frames") or 1)
        dt = float(opt_value("--dt")) if opt_value("--dt") else None
        t0 = float(opt_value("--time") or 0.0)
    except ValueError:
        print(f"error: --frames/--dt/--time need numeric values\n"
              f"{USAGE}", file=sys.stderr)
        return 2
    if frames < 1:
        print("error: --frames must be >= 1", file=sys.stderr)
        return 2
    if frames > 1 and (dt is None or dt <= 0):
        print("error: --frames > 1 needs --dt > 0 (it defines the "
              "animation key times)", file=sys.stderr)
        return 2
    out = opt_value("-o")
    if out is None:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + ".glb")
    if not (out.endswith(".glb") or out.endswith(".gltf")):
        print(f"error: output must end in .glb or .gltf: {out}\n"
              f"{USAGE}", file=sys.stderr)
        return 2
    collision_exclude = opt_values("--collision-exclude")
    collision_approx = opt_value("--collision-approx") or "none"
    # --collision-exclude / --collision-approx imply --collision
    collision = "--collision" in rest or bool(collision_exclude) \
        or "--collision-approx" in rest
    if collision_approx not in COLLISION_APPROXIMATIONS:
        print(f"error: --collision-approx must be one of "
              f"{', '.join(COLLISION_APPROXIMATIONS)}: "
              f"{collision_approx}\n{USAGE}", file=sys.stderr)
        return 2

    per_frame = run_scene(scene, frames, dt, t0)
    instanced_elems = [e for g in per_frame[0].get("instanced", [])
                       for e in g["elements"]]
    if not per_frame[0]["instances"] and not per_frame[0]["geometries"] \
            and not instanced_elems:
        print("warning: scene emitted no instances or geometry; "
              "writing an empty scene", file=sys.stderr)
    try:
        gltf, bin_data = build_gltf(
            per_frame, dt=dt, source_name=os.path.basename(scene),
            collision=collision,
            collision_exclude=collision_exclude,
            collision_approx=collision_approx)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        if out.endswith(".glb"):
            with open(out, "wb") as f:
                f.write(pack_glb(gltf, bin_data))
            size = os.path.getsize(out)
            extra = ""
        else:
            bin_out = os.path.splitext(out)[0] + ".bin"
            gltf["buffers"][0]["uri"] = os.path.basename(bin_out)
            with open(out, "w") as f:
                json.dump(gltf, f, ensure_ascii=False, indent=1)
                f.write("\n")
            with open(bin_out, "wb") as f:
                f.write(bin_data)
            size = os.path.getsize(out) + os.path.getsize(bin_out)
            extra = f" + {bin_out}"
    except OSError as e:
        print(f"error: cannot write {out}: {e}", file=sys.stderr)
        return 1
    geos = per_frame[0]["geometries"]
    colliders = 0
    if collision:
        colliders = sum(
            1 for inst in per_frame[0]["instances"]
            if not collision_excluded(inst[0], collision_exclude))
        colliders += sum(
            1 for e in instanced_elems
            if not collision_excluded(e[0], collision_exclude))
        colliders += sum(
            1 for geo in geos
            if not collision_excluded(geo[0], collision_exclude))
    print(f"wrote {out}{extra} ({len(per_frame[0]['instances'])} "
          f"instances, {len(instanced_elems)} instanced elements, "
          f"{len(geos)} geometries"
          + (f", {frames} frames" if frames > 1 else "")
          + (f", {colliders} colliders" if collision else "")
          + f", {len(gltf['nodes'])} nodes, "
          f"{len(gltf['meshes'])} meshes, "
          f"{len(gltf['materials'])} materials, {size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
