#!/usr/bin/env python3
"""Export evaluated instances and geometry to USD (USDA text).

Usage: export_usd.py <scene-file> [-o out.usda] [--time T]
                     [--frames N --dt D]
                     [--collision [--collision-exclude PATTERN]...
                      [--collision-approx TOKEN]]

The scene is built and run exactly like the preview tools; the
numeric instance output (the source of truth) is then written as
USDA text. Mapping (see DESIGN.md "USDエクスポート (v0.9)"):

  /World                     Xform, defaultPrim
  /World/<shape>             Scope grouping instances by shape name
  /World/<shape>/inst_<n>    Xform with xformOp:transform (matrix4d)

Provenance paths (v0.20) map to nested Scopes: an instance named
"room/chair1/leg" lands at /World/room/chair1/leg/inst_<n>, so the
authored identity hierarchy is the prim hierarchy. Unprefixed names
keep the flat /World/<shape> layout exactly as before. Color is by
shape kind (last segment).
  .../inst_<n>/cube          Cube, size = 1 (unit box -0.5..0.5),
                             primvars:displayColor from the shape name

Instanced blocks (v0.98): prototypes are authored once under
/World/Prototypes (one Xform+Mesh per prototype x material
override x collision state); bound elements are instanceable
Xforms referencing them with the full xformOp:transform
matrix; unbound elements stay Xform+Cube. PointInstancer is
not used (TRS arrays cannot carry general mat4 or element
identity; see DESIGN.md v0.98).

Materials (v0.37): an element with an explicit material (a
"material" line after its instance line) gets displayColor from
its linear-RGB color, primvars:displayOpacity when opacity < 1,
and a material:binding to a UsdPreviewSurface under
/World/Materials (diffuseColor / opacity / roughness, plus
emissiveColor when the material emits, v0.57 -- values above 1
are written as-is, UsdPreviewSurface allows HDR emissive), one
Material prim per distinct material value. Elements without a
material keep shape-name displayColor and no binding, exactly as
before. With --frames the material must be identical across
frames (it is not time-sampled).

Geometry values (v0.12) become Mesh prims under /World:
  /World/<name>              Mesh with points, faceVertexCounts (all
                             3), faceVertexIndices, displayColor,
                             subdivisionScheme = "none"
With --frames, points become timeSamples (topology -- vertex/face
counts and indices -- must be identical across frames).

Geometry materials (v0.38): per-face material slots map to
primvars:displayColor / displayOpacity with "uniform" (per-face)
interpolation when faces differ, plus one GeomSubset per distinct
material carrying the material:binding to the same
/World/Materials UsdPreviewSurface prims instances use. A mesh
whose faces all share one material gets a constant displayColor
and a direct binding on the Mesh, no subsets. Faces without a
material keep the geometry-name displayColor. Materials must be
identical across frames, like instance materials.

Geometry provenance paths (v0.75): each distinct face-group path
becomes a GeomSubset with familyName "llvm_dcc_path", a sanitized
prim name (path_<segments joined by _>, suffixed on collision),
and the exact path in a custom string attribute llvm_dcc:path --
so the authored part identity survives the bake in a form USD
tools can select by, alongside (not instead of) the material
subsets. Pathless meshes emit no path subsets, as before.

Per-instance full matrices are used instead of UsdGeomPointInstancer
because our mat4 may contain shear or rotation * non-uniform scale,
which does not decompose losslessly into position/orientation/scale.

With --frames N --dt D the scene is evaluated N times and each
instance's transform becomes timeSamples at timeCodes 0..N-1 with
timeCodesPerSecond = 1/D (timeCode 0 is scene time --time, default
0). Instance count and shape sequence must be identical across
frames; otherwise export fails rather than guessing identities.

No USD library is used: this is text generation only. That the
output opens in the real USD implementation (pxr) and matches the
numeric output is verified separately in tests/test_usd_pxr.py
(v0.26); rendering through Hydra/Storm is not verified.

Collision (v0.53, opt-in --collision; default output unchanged):
preparation for UE walkthrough import. Unreal's USD importer
(5.4+) creates collision for prims carrying the UsdPhysics
schemas plus physics:collisionEnabled (and, for meshes,
physics:approximation). Mapping: an instance Cube gets
PhysicsCollisionAPI only -- the Cube prim is already an exact
box collider, and PhysicsMeshCollisionAPI is only valid on Mesh
prims. A geometry Mesh gets both APIs with
physics:approximation = --collision-approx (default "none": the
triangle mesh itself, exact for static walkthrough geometry;
"convexHull" etc. are available for dynamic-style use).
--collision-exclude PATTERN (repeatable; implies --collision)
drops parts whose shape kind equals PATTERN or whose provenance
path is PATTERN or under PATTERN/ (segment-boundary prefix,
root-anchored, like instances_filter_path); geometry matches by
name the same way. Transparent material does NOT auto-exclude
(glass blocks a walker; exclude it explicitly if it should not).
No guide-purpose proxy meshes are emitted: the render prims
themselves carry the collision, since our parts are already
boxes / exact meshes. Whether UE's importer picks collision up
from a Cube prim with CollisionAPI alone is not verified here
(no UE in this VM); the Mesh form follows the documented UE
pattern exactly.
"""
import colorsys
import hashlib
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Base colors (RGB 0-255) for known shape names; others get a hashed
# hue. Mirrors tools/preview_iso.py so USD and preview agree; kept as
# a local copy so the exporter does not depend on preview internals.
PALETTE = {
    "seat": (196, 132, 74),
    "leg": (146, 96, 52),
    "back_post": (146, 96, 52),
    "back_slat": (176, 116, 64),
    "stretcher": (126, 84, 46),
    "desk_top": (180, 140, 96),
    "desk_leg": (110, 110, 118),
    "desk_drawer": (160, 120, 84),
    "floor": (150, 150, 158),
    "whiteboard": (235, 238, 240),
    "roof": (120, 90, 80),
    "pillar": (170, 170, 180),
    "tread": (196, 150, 96),
    "riser": (160, 116, 72),
    "stringer": (110, 78, 50),
    "handrail": (70, 74, 84),
    "baluster": (130, 134, 144),
    "center_pole": (90, 92, 102),
    "landing": (176, 132, 88),
    "frame": (110, 114, 124),
    "rod": (70, 74, 84),
    "bob": (206, 164, 76),
    # geometry example names, mirroring tools/preview_geometry.py
    "vase": (176, 116, 64),
    "vase_tall": (150, 100, 130),
    "vase_squat": (110, 140, 110),
    "ring": (206, 164, 76),
    "column": (170, 170, 180),
    "tower": (150, 120, 90),
    "pedestal": (130, 130, 140),
    "sphere": (196, 132, 74),
}


def shape_color(name):
    if name is not None:
        name = name.rsplit("/", 1)[-1]  # kind = last path segment
    if name in PALETTE:
        return PALETTE[name]
    if name is None:
        return (160, 160, 170)
    h = int(hashlib.md5(name.encode()).hexdigest()[:6], 16) / 0xFFFFFF
    r, g, b = colorsys.hls_to_rgb(h, 0.58, 0.45)
    return (int(r * 255), int(g * 255), int(b * 255))


def sanitize_prim_name(name):
    """Shape name -> USD prim name.

    Shape names may contain letters, digits, '_', '.', '-' (checker
    rule); USD prim names are identifiers ([A-Za-z_][A-Za-z0-9_]*).
    Replace anything else with '_', prefix '_' if it would start
    with a digit. Unnamed instances group under "unnamed".
    Collisions between distinct shape names are resolved by the
    caller with numeric suffixes.
    """
    if name is None:
        return "unnamed"
    s = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not s or s[0].isdigit():
        s = "_" + s
    return s


def group_prim_names(shape_names):
    """Map each distinct shape name (first-appearance order) to a
    unique prim name, suffixing _2, _3, ... on sanitize collisions."""
    result = {}
    used = set()
    for name in shape_names:
        if name in result:
            continue
        base = sanitize_prim_name(name)
        prim = base
        n = 2
        while prim in used:
            prim = f"{base}_{n}"
            n += 1
        used.add(prim)
        result[name] = prim
    return result


# UsdPhysics MeshCollisionAPI approximation tokens (v0.53).
COLLISION_APPROXIMATIONS = ("none", "convexHull",
                            "convexDecomposition",
                            "boundingSphere", "boundingCube",
                            "meshSimplification")


def collision_excluded(name, patterns):
    """True if a part/geometry name is excluded from collision
    by any --collision-exclude pattern: the pattern equals the
    shape kind (last provenance segment), or the full provenance
    path is the pattern or under it (segment-boundary prefix,
    root-anchored). Unnamed parts match as "unnamed". Shared by
    the USD and glTF exporters so the selection means the same
    thing at both exits."""
    full = name if name is not None else "unnamed"
    kind = full.rsplit("/", 1)[-1]
    for pat in patterns:
        if pat == kind or full == pat \
                or full.startswith(pat + "/"):
            return True
    return False


def fmt(x):
    if x == 0:
        x = 0.0  # normalize -0
    return "%.9g" % x


def fmt_matrix(m):
    """Column-major mat4 (ours) -> USDA matrix4d literal.

    USD transforms are row-vector convention (p' = p * M, translation
    in the last row); ours are column-vector (p' = M * p, translation
    in m[12..14]). The USD matrix is therefore the transpose: USDA
    row i is our column i.
    """
    rows = []
    for i in range(4):
        rows.append("(" + ", ".join(fmt(m[i * 4 + j]) for j in range(4))
                    + ")")
    return "(" + ", ".join(rows) + ")"


def primvar_lines(indent, type_name, name, value, interpolation):
    """Primvar attribute with interpolation as attribute metadata
    (the form pxr reads; a separate
    primvars:<name>:interpolation attribute is ignored by USD --
    verified with pxr in v0.38, where per-face "uniform" display
    colors silently read back as "constant")."""
    return [f"{indent}{type_name} primvars:{name} = {value} (",
            f'{indent}    interpolation = "{interpolation}"',
            f"{indent})"]


def parse_instanced_block(lines, i):
    """Parse one instanced block (v0.98) starting at lines[i]
    (the "instanced <nproto> <nelem>" header). Returns
    (group, next_i) where group is {"prototypes": {shape: geo},
    "elements": [(name, m16, material|None)]} and geo is the
    same tuple shape as a geometries entry plus a ninth entry:
    (shape, verts, faces, materials, face_materials, uvs, paths,
    face_paths, paint_path) where paint_path is the partial-
    paint internal path (v1.02) or None for a full override.
    Shared by the USD and glTF exporters so the block means the
    same thing at both exits."""
    parts = lines[i].split()
    nproto, nelem = int(parts[1]), int(parts[2])
    i += 1
    prototypes = {}
    for _ in range(nproto):
        parts = lines[i].split(); i += 1
        shape, nv, nf = parts[1], int(parts[2]), int(parts[3])
        paint = None
        if i < len(lines) and \
                lines[i].split()[:1] == ["prototype_paint"]:
            paint = lines[i].split()[1]; i += 1
        geo = (shape, [], [], [], [], [], [], [], paint)
        while i < len(lines) and \
                lines[i].split()[:1] == ["prototype_material"]:
            p = lines[i].split(); i += 1
            geo[3].append(tuple(float(x) for x in p[1:9])
                          + (0.0,) * (9 - len(p)))
        while i < len(lines) and \
                lines[i].split()[:1] == ["prototype_path"]:
            geo[6].append(lines[i].split()[1]); i += 1
        for _ in range(nv):
            p = lines[i].split(); i += 1
            geo[1].append(tuple(float(x) for x in p[1:4]))
            if len(p) >= 6:
                geo[5].append((float(p[4]), float(p[5])))
        for _ in range(nf):
            p = lines[i].split(); i += 1
            geo[2].append(tuple(int(x) for x in p[1:4]))
            geo[4].append(int(p[4]) if len(p) > 4 else -1)
            geo[7].append(int(p[5]) if len(p) > 5 else -1)
        prototypes[shape] = geo
    elements = []
    for _ in range(nelem):
        parts = lines[i].split(); i += 1
        rest = parts[1:]
        name = None
        try:
            float(rest[0])
        except ValueError:
            name, rest = rest[0], rest[1:]
        mat = None
        if i < len(lines) and lines[i].split()[:1] == ["material"]:
            p = lines[i].split(); i += 1
            mat = tuple(float(x) for x in p[1:9]) \
                + (0.0,) * (9 - len(p))
        elements.append((name, [float(x) for x in rest[:16]], mat))
    return {"prototypes": prototypes, "elements": elements}, i


def path_under(path, query):
    """Segment-boundary prefix match, mirroring the runtime's
    geometry_path_matches: "cover" matches "cover" and
    "cover/band" but not "cover2"; a pathless face (None)
    never matches."""
    return path is not None and (
        path == query or path.startswith(query + "/"))


def prototype_face_materials(geo, override):
    """Effective per-face materials of an instanced prototype
    under an element material (bake semantics): the override
    replaces every face, or only the faces under the binding's
    paint path when the prototype carries one (v1.02 partial
    paint -- the book cover takes the element colour, the
    pages keep the prototype's). No override keeps the
    prototype's own face materials. Shared by the USD, glTF
    and render exits so partial paint means one thing."""
    faces = geo[2]
    table = geo[3] if len(geo) > 3 else []
    face_mats = geo[4] if len(geo) > 4 else [-1] * len(faces)
    paths = geo[6] if len(geo) > 6 else []
    face_paths = geo[7] if len(geo) > 7 else [-1] * len(faces)
    paint = geo[8] if len(geo) > 8 else None
    out = []
    for slot, pslot in zip(face_mats, face_paths):
        own = table[slot] if 0 <= slot < len(table) else None
        if override is not None and (
                paint is None or path_under(
                    paths[pslot]
                    if 0 <= pslot < len(paths) else None, paint)):
            out.append(override)
        else:
            out.append(own)
    return out


def emit_mesh_prim(lines, indent, prim, geo, color_name, collide,
                   collision_approx, material_index, override=None,
                   animated_points=None):
    """Append one Mesh prim (geometry value or instanced
    prototype, v0.98) at the given indent. override is an
    element material replacing every face material (bake
    semantics; scoped to the paint path for a partial-paint
    prototype, v1.02); animated_points, when given, is the
    per-frame vertex list for points.timeSamples. color_name
    picks the shape-name fallback color for material-free
    faces."""
    name, verts, faces = geo[0], geo[1], geo[2]
    table = geo[3] if len(geo) > 3 else []
    face_mats = geo[4] if len(geo) > 4 else [-1] * len(faces)
    body = indent + "    "
    r, g, b = shape_color(color_name)
    color = f"({fmt(r / 255)}, {fmt(g / 255)}, {fmt(b / 255)})"
    if collide:
        lines.append(f'{indent}def Mesh "{prim}" (')
        lines.append(f"{body}prepend apiSchemas = "
                     '["PhysicsCollisionAPI", '
                     '"PhysicsMeshCollisionAPI"]')
        lines.append(f"{indent})")
    else:
        lines.append(f'{indent}def Mesh "{prim}"')
    lines.append(f"{indent}{{")
    if collide:
        lines.append(f"{body}bool physics:collisionEnabled = true")
        lines.append(f"{body}uniform token "
                     "physics:approximation = "
                     f'"{collision_approx}"')
    lines.append(f'{body}uniform token subdivisionScheme = "none"')
    counts = ", ".join("3" for _ in faces)
    lines.append(f"{body}int[] faceVertexCounts = [{counts}]")
    indices = ", ".join(str(i) for face in faces for i in face)
    lines.append(f"{body}int[] faceVertexIndices = [{indices}]")
    if animated_points is not None:
        samples = ", ".join(
            f"{f}: [" + ", ".join(
                "(" + ", ".join(fmt(c) for c in v) + ")"
                for v in animated_points[f]) + "]"
            for f in range(len(animated_points)))
        lines.append(
            f"{body}point3f[] points.timeSamples = "
            f"{{ {samples} }}")
    else:
        points = ", ".join(
            "(" + ", ".join(fmt(c) for c in v) + ")" for v in verts)
        lines.append(f"{body}point3f[] points = [{points}]")
    # UVs (v0.72) as primvars:st, vertex interpolation. The
    # geometry value follows the glTF top-left convention;
    # USD st origin is bottom-left, so v flips (as in OBJ).
    uvs = geo[5] if len(geo) > 5 else None
    if uvs:
        st = ", ".join(f"({fmt(u)}, {fmt(1.0 - vv)})"
                       for u, vv in uvs)
        lines.extend(primvar_lines(body, "texCoord2f[]",
                                   "st", f"[{st}]", "vertex"))
    # per-face materials (v0.38): uniform displayColor when
    # faces differ, GeomSubset bindings per distinct material;
    # a single material over all faces binds directly. An
    # element override (v0.98) makes every face that material,
    # or only the paint-path faces for a partial-paint
    # prototype (v1.02).
    if override is not None or (len(geo) > 8 and geo[8]):
        face_mat = prototype_face_materials(geo, override)
    else:
        face_mat = [table[slot] if 0 <= slot < len(table) else None
                    for slot in face_mats]
    distinct = []
    for mat in face_mat:
        if mat is not None and mat not in distinct:
            distinct.append(mat)
    if not distinct:
        lines.extend(primvar_lines(body, "color3f[]",
                                   "displayColor", f"[{color}]",
                                   "constant"))
    elif len(distinct) == 1 and all(m is not None
                                    for m in face_mat):
        mat = distinct[0]
        lines.extend(primvar_lines(
            body, "color3f[]", "displayColor",
            f"[({fmt(mat[0])}, {fmt(mat[1])}, {fmt(mat[2])})]",
            "constant"))
        if mat[3] < 1.0:
            lines.extend(primvar_lines(
                body, "float[]", "displayOpacity",
                f"[{fmt(mat[3])}]", "constant"))
        lines.append(
            f"{body}rel material:binding = "
            f"</World/Materials/mat_{material_index[mat]}>")
    else:
        name_col = (r / 255, g / 255, b / 255)
        cols = ", ".join(
            f"({fmt(m[0])}, {fmt(m[1])}, {fmt(m[2])})"
            if m is not None else
            f"({fmt(name_col[0])}, {fmt(name_col[1])}, "
            f"{fmt(name_col[2])})"
            for m in face_mat)
        lines.extend(primvar_lines(body, "color3f[]",
                                   "displayColor", f"[{cols}]",
                                   "uniform"))
        if any(m is not None and m[3] < 1.0 for m in face_mat):
            ops = ", ".join(
                fmt(m[3]) if m is not None else "1"
                for m in face_mat)
            lines.extend(primvar_lines(body, "float[]",
                                       "displayOpacity", f"[{ops}]",
                                       "uniform"))
        for si, mat in enumerate(distinct):
            idx = ", ".join(str(i) for i, m in
                            enumerate(face_mat) if m == mat)
            lines.append(f'{body}def GeomSubset "subset_{si}"')
            lines.append(f"{body}{{")
            lines.append(
                f'{body}    uniform token elementType = "face"')
            lines.append(f"{body}    int[] indices = [{idx}]")
            lines.append(
                f"{body}    rel material:binding = "
                f"</World/Materials/mat_{material_index[mat]}>")
            lines.append(f"{body}}}")
    # provenance-path subsets (v0.75), after material subsets.
    # In a prototype these are the prototype-internal paths;
    # the full identity is the element prim path plus this.
    paths = geo[6] if len(geo) > 6 else []
    face_paths = geo[7] if len(geo) > 7 else []
    if paths:
        used_subset_names = set()
        for pslot, path in enumerate(paths):
            idx = ", ".join(str(i) for i, s in
                            enumerate(face_paths) if s == pslot)
            if not idx:
                continue
            base = "path_" + "_".join(
                sanitize_prim_name(seg) for seg in path.split("/"))
            sname, n = base, 2
            while sname in used_subset_names:
                sname = f"{base}_{n}"
                n += 1
            used_subset_names.add(sname)
            lines.append(f'{body}def GeomSubset "{sname}"')
            lines.append(f"{body}{{")
            lines.append(
                f'{body}    uniform token elementType = "face"')
            lines.append(
                f'{body}    uniform token familyName = '
                '"llvm_dcc_path"')
            lines.append(f"{body}    int[] indices = [{idx}]")
            lines.append(
                f'{body}    custom string llvm_dcc:path = '
                f'"{path}"')
            lines.append(f"{body}}}")
    lines.append(f"{indent}}}")


def build_usda(frames, dt=None, source_name=None, collision=False,
               collision_exclude=(), collision_approx="none"):
    """frames: list of {"instances": [(shape_name|None, m16,
    material|None)], "geometries": [(name|None, verts, faces,
    materials, face_materials, uvs, paths, face_paths)],
    "instanced": [{"prototypes": {shape: geo}, "elements":
    [(name, m16, material|None)]}]} (v0.98; may be absent).
    Instance tuples may also be 2-tuples and geometry tuples
    3-tuples (no material); trailing geometry elements default
    to no UVs / no paths.
    dt is required iff len(frames) > 1. Returns USDA text.
    collision=True authors UsdPhysics collision on instance
    Cubes / geometry Meshes (v0.53, see module docstring);
    collision_exclude patterns drop parts from collision."""
    if collision_approx not in COLLISION_APPROXIMATIONS:
        raise ValueError(
            f"unknown collision approximation "
            f"{collision_approx!r}; expected one of "
            f"{', '.join(COLLISION_APPROXIMATIONS)}")
    animated = len(frames) > 1
    if animated:
        first = [inst[0] for inst in frames[0]["instances"]]
        for i, frame in enumerate(frames[1:], 1):
            names = [inst[0] for inst in frame["instances"]]
            if names != first:
                raise ValueError(
                    f"frame {i} has a different instance count/shape "
                    f"sequence than frame 0 ({len(names)} vs "
                    f"{len(first)} instances); timeSamples need a "
                    f"stable instance identity across frames")
            mats = [inst[2] if len(inst) > 2 else None
                    for inst in frame["instances"]]
            first_mats = [inst[2] if len(inst) > 2 else None
                          for inst in frames[0]["instances"]]
            if mats != first_mats:
                raise ValueError(
                    f"frame {i} has different instance materials "
                    f"than frame 0; materials are not time-sampled")
        def geo_key(geo):
            return (geo[0], len(geo[1]), geo[2],
                    geo[3] if len(geo) > 3 else [],
                    geo[4] if len(geo) > 4 else [],
                    geo[5] if len(geo) > 5 else None,
                    geo[6] if len(geo) > 6 else [],
                    geo[7] if len(geo) > 7 else [])
        first_g = [geo_key(g) for g in frames[0]["geometries"]]
        for i, frame in enumerate(frames[1:], 1):
            got = [geo_key(g) for g in frame["geometries"]]
            if got != first_g:
                raise ValueError(
                    f"frame {i} has different geometry topology "
                    f"or materials than frame 0; points timeSamples "
                    f"need stable vertex/face counts and indices "
                    f"across frames, and materials are not "
                    f"time-sampled")
        def inst_key(groups):
            return [(sorted(g["prototypes"].items()),
                     [(e[0], e[2]) for e in g["elements"]])
                    for g in groups]
        first_i = inst_key(frames[0].get("instanced", []))
        for i, frame in enumerate(frames[1:], 1):
            if inst_key(frame.get("instanced", [])) != first_i:
                raise ValueError(
                    f"frame {i} has different instanced "
                    f"prototypes, element names or materials "
                    f"than frame 0; prototype geometry and "
                    f"materials are not time-sampled")

    # Group instance indices by full name (provenance path + shape
    # kind, v0.20), first-appearance order; order within a group
    # follows the numeric output order. The name's segments become
    # nested Scopes, so identity hierarchy is prim hierarchy. A
    # single-segment name keeps the original flat layout.
    # Unified element list (v0.98): plain instances plus
    # instanced-group elements. Element: (name, [matrix per
    # frame], material, variant key or None). A bound element
    # references a shared prototype prim under
    # /World/Prototypes (scene-graph instancing: instanceable +
    # reference, full mat4 on the element prim) instead of
    # carrying a Cube; variants split by material override and
    # collision state so each shared prim is exact for its
    # elements. UsdGeomPointInstancer is not used: its
    # positions/orientations/scales arrays cannot carry shear
    # or per-element provenance identity (DESIGN v0.98).
    elements = []
    variants = {}       # key -> prim name under Prototypes
    variant_order = []  # keys, first-use order

    def variant_prim(key):
        if key not in variants:
            base = sanitize_prim_name(key[1])
            prim, n = base, 2
            while prim in variants.values():
                prim = f"{base}_{n}"
                n += 1
            variants[key] = prim
            variant_order.append(key)
        return variants[key]

    for idx, inst in enumerate(frames[0]["instances"]):
        elements.append((
            inst[0],
            [frames[f]["instances"][idx][1]
             for f in range(len(frames))],
            inst[2] if len(inst) > 2 else None, None))
    for gi, group in enumerate(frames[0].get("instanced", [])):
        for ei, elem in enumerate(group["elements"]):
            name, _m, mat = elem
            kind = name.rsplit("/", 1)[-1] if name else None
            vkey = None
            if kind is not None and kind in group["prototypes"]:
                collide = collision and not collision_excluded(
                    name, collision_exclude)
                vkey = (gi, kind, mat, collide)
                variant_prim(vkey)
            elements.append((
                name,
                [frames[f]["instanced"][gi]["elements"][ei][1]
                 for f in range(len(frames))],
                mat, vkey))

    name_order = []
    groups = {}
    for idx, elem in enumerate(elements):
        name = elem[0]
        if name not in groups:
            groups[name] = []
            name_order.append(name)
        groups[name].append(idx)

    # Scope tree: node = {"children": {segment: node} (insertion
    # ordered), "instances": [indices] or None}. A node can hold
    # both instances (a name ending here) and child scopes (longer
    # names passing through), e.g. "rug" and "rug/leg".
    def new_node():
        return {"children": {}, "instances": None}

    tree = new_node()
    for name in name_order:
        segments = ["unnamed"] if name is None else name.split("/")
        node = tree
        for seg in segments:
            node = node["children"].setdefault(seg, new_node())
        node["instances"] = groups[name]

    lines = ["#usda 1.0", "("]
    lines.append('    defaultPrim = "World"')
    lines.append("    metersPerUnit = 1")
    lines.append('    upAxis = "Y"')
    if animated:
        lines.append("    startTimeCode = 0")
        lines.append(f"    endTimeCode = {len(frames) - 1}")
        lines.append(f"    timeCodesPerSecond = {fmt(1.0 / dt)}")
    lines.append(")")
    lines.append("")
    if source_name:
        lines.append(f"# Generated by llvm-dcc tools/export_usd.py "
                     f"from {source_name}")
        lines.append("# Numeric instance output is the source of "
                     "truth; this is a view of it.")
        lines.append("")
    lines.append('def Xform "World"')
    lines.append("{")

    def emit_scope(node, segment, depth, full_name):
        indent = "    " * depth
        lines.append(f'{indent}def Scope "{segment}"')
        lines.append(f"{indent}{{")
        if node["instances"] is not None:
            r, g, b = shape_color(full_name)
            shape_col = f"({fmt(r / 255)}, {fmt(g / 255)}, " \
                        f"{fmt(b / 255)})"
            for n, idx in enumerate(node["instances"]):
                _name, matrices, mat, vkey = elements[idx]
                if mat is not None:
                    color = (f"({fmt(mat[0])}, {fmt(mat[1])}, "
                             f"{fmt(mat[2])})")
                else:
                    color = shape_col
                if vkey is not None:
                    lines.append(f'{indent}    def Xform "inst_{n}" (')
                    lines.append(f"{indent}        instanceable = true")
                    lines.append(
                        f"{indent}        prepend references = "
                        f"</World/Prototypes/{variants[vkey]}>")
                    lines.append(f"{indent}    )")
                else:
                    lines.append(f'{indent}    def Xform "inst_{n}"')
                lines.append(f"{indent}    {{")
                if animated:
                    samples = ", ".join(
                        f"{f}: {fmt_matrix(matrices[f])}"
                        for f in range(len(frames)))
                    lines.append(
                        f"{indent}        matrix4d "
                        f"xformOp:transform.timeSamples "
                        f"= {{ {samples} }}")
                else:
                    lines.append(
                        f"{indent}        matrix4d xformOp:transform = "
                        f"{fmt_matrix(matrices[0])}")
                lines.append(f"{indent}        uniform token[] "
                             'xformOpOrder = ["xformOp:transform"]')
                if vkey is not None:
                    lines.append(f"{indent}    }}")
                    continue
                lines.append("")
                collide = collision and not collision_excluded(
                    full_name, collision_exclude)
                if collide:
                    lines.append(
                        f'{indent}        def Cube "cube" (')
                    lines.append(
                        f"{indent}            prepend apiSchemas "
                        '= ["PhysicsCollisionAPI"]')
                    lines.append(f"{indent}        )")
                else:
                    lines.append(f'{indent}        def Cube "cube"')
                lines.append(f"{indent}        {{")
                if collide:
                    lines.append(
                        f"{indent}            bool "
                        "physics:collisionEnabled = true")
                lines.extend(primvar_lines(
                    f"{indent}            ", "color3f[]",
                    "displayColor", f"[{color}]", "constant"))
                if mat is not None:
                    if mat[3] < 1.0:
                        lines.extend(primvar_lines(
                            f"{indent}            ", "float[]",
                            "displayOpacity", f"[{fmt(mat[3])}]",
                            "constant"))
                    lines.append(
                        f"{indent}            rel material:binding = "
                        f"</World/Materials/"
                        f"mat_{material_index[mat]}>")
                lines.append(f"{indent}            double size = 1")
                lines.append(f"{indent}        }}")
                lines.append(f"{indent}    }}")
        # child scopes; sanitize segment names, suffixing collisions
        # among siblings (e.g. "a-b" vs "a.b" both -> "a_b")
        prims = group_prim_names(list(node["children"]))
        for seg, child in node["children"].items():
            child_full = seg if full_name is None \
                else f"{full_name}/{seg}"
            emit_scope(child, prims[seg], depth + 1, child_full)
        lines.append(f"{indent}}}")

    # distinct explicit materials, first-appearance order
    # (instances first, then geometry material tables, v0.38)
    materials = []
    material_index = {}
    for inst in frames[0]["instances"]:
        mat = inst[2] if len(inst) > 2 else None
        if mat is not None and mat not in material_index:
            material_index[mat] = len(materials)
            materials.append(mat)
    for group in frames[0].get("instanced", []):
        for elem in group["elements"]:
            mat = elem[2]
            if mat is not None and mat not in material_index:
                material_index[mat] = len(materials)
                materials.append(mat)
        for geo in group["prototypes"].values():
            for mat in (geo[3] if len(geo) > 3 else []):
                if mat not in material_index:
                    material_index[mat] = len(materials)
                    materials.append(mat)
    for geo in frames[0]["geometries"]:
        for mat in (geo[3] if len(geo) > 3 else []):
            if mat not in material_index:
                material_index[mat] = len(materials)
                materials.append(mat)
    if materials:
        lines.append('    def Scope "Materials"')
        lines.append("    {")
        for mi, mat in enumerate(materials):
            # pad pre-v0.57 5-tuples (no emissive)
            r, g, b, opacity, roughness = mat[:5]
            er, eg, eb = mat[5:8] if len(mat) > 5 else (0, 0, 0)
            lines.append(f'        def Material "mat_{mi}"')
            lines.append("        {")
            lines.append("            token outputs:surface.connect "
                         f"= </World/Materials/mat_{mi}/surface"
                         ".outputs:surface>")
            lines.append('            def Shader "surface"')
            lines.append("            {")
            lines.append('                uniform token info:id = '
                         '"UsdPreviewSurface"')
            lines.append(f"                color3f "
                         f"inputs:diffuseColor = "
                         f"({fmt(r)}, {fmt(g)}, {fmt(b)})")
            lines.append(f"                float inputs:opacity = "
                         f"{fmt(opacity)}")
            lines.append(f"                float inputs:roughness = "
                         f"{fmt(roughness)}")
            if er or eg or eb:
                lines.append(
                    f"                color3f inputs:emissiveColor"
                    f" = ({fmt(er)}, {fmt(eg)}, {fmt(eb)})")
            lines.append("                token outputs:surface")
            lines.append("            }")
            lines.append("        }")
        lines.append("    }")
    if variants:
        # shared prototype prims (v0.98): one Xform > Mesh per
        # variant; bound element prims reference these with
        # instanceable = true
        lines.append('    def Scope "Prototypes"')
        lines.append("    {")
        for vkey in variant_order:
            gi, shape, override, collide = vkey
            geo = frames[0]["instanced"][gi]["prototypes"][shape]
            lines.append(f'        def Xform "{variants[vkey]}"')
            lines.append("        {")
            emit_mesh_prim(lines, "            ", "mesh", geo,
                           shape, collide, collision_approx,
                           material_index, override=override)
            lines.append("        }")
        lines.append("    }")
    top_prims = group_prim_names(list(tree["children"]))
    for reserved, present in (("Materials", bool(materials)),
                              ("Prototypes", bool(variants))):
        if present and reserved in top_prims.values():
            # a shape scope named like a reserved scope would
            # collide with it; suffix it like other collisions
            for seg, prim in top_prims.items():
                if prim == reserved:
                    n = 2
                    while f"{reserved}_{n}" in top_prims.values():
                        n += 1
                    top_prims[seg] = f"{reserved}_{n}"
    for seg, child in tree["children"].items():
        emit_scope(child, top_prims[seg], 1, seg)
    # top-level prim names taken by instance scopes (geometry Mesh
    # prims below share the /World namespace)
    used_prims = set(top_prims.values())
    if materials:
        used_prims.add("Materials")
    if variants:
        used_prims.add("Prototypes")
    # Geometry values as Mesh prims (v0.12). Prim names share the
    # /World namespace with the shape Scopes above, so collisions
    # (a geometry named like a shape) get numeric suffixes too.
    geo_names = group_prim_names(
        [geo[0] for geo in frames[0]["geometries"]])
    for gi, geo in enumerate(frames[0]["geometries"]):
        name, verts, faces = geo[0], geo[1], geo[2]
        table = geo[3] if len(geo) > 3 else []
        face_mats = geo[4] if len(geo) > 4 else [-1] * len(faces)
        prim = geo_names[name]
        if prim in used_prims:
            n = 2
            while f"{prim}_{n}" in used_prims:
                n += 1
            prim = f"{prim}_{n}"
        used_prims.add(prim)
        collide = collision and not collision_excluded(
            name, collision_exclude)
        emit_mesh_prim(
            lines, "    ", prim, geo, name, collide,
            collision_approx, material_index,
            animated_points=[frames[f]["geometries"][gi][1]
                             for f in range(len(frames))]
            if animated else None)
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def run_scene(scene, frames, dt, t0):
    """Build the scene and evaluate it; returns list of frames, each
    {"instances": [...], "geometries": [...]}. Raises SystemExit
    on failure
    (including scene assert failures: exporting a scene that failed
    its own verification would silently bless bad geometry)."""
    exe = os.path.join(ROOT, "build", "export_usd_scene")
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
            if len(parts) >= 6:
                geo[5].append((float(parts[4]),
                               float(parts[5])))
            geo[1].append(tuple(float(x) for x in parts[1:4]))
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


USAGE = ("usage: export_usd.py <scene-file> [-o out.usda] "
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
        print("error: --frames > 1 needs --dt > 0 (it defines "
              "timeCodesPerSecond)", file=sys.stderr)
        return 2
    out = opt_value("-o")
    if out is None:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + ".usda")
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
              "writing an empty stage", file=sys.stderr)
    try:
        text = build_usda(per_frame, dt=dt,
                          source_name=os.path.basename(scene),
                          collision=collision,
                          collision_exclude=collision_exclude,
                          collision_approx=collision_approx)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        with open(out, "w") as f:
            f.write(text)
    except OSError as e:
        print(f"error: cannot write {out}: {e}", file=sys.stderr)
        return 1
    shapes = sorted({n.rsplit("/", 1)[-1]
                     for inst in per_frame[0]["instances"]
                     + instanced_elems
                     for n in [inst[0]] if n})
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
    print(f"wrote {out} ({len(per_frame[0]['instances'])} instances, "
          f"{len(instanced_elems)} instanced elements, "
          f"{len(geos)} geometries"
          + (f", {frames} frames" if frames > 1 else "")
          + (f", {colliders} colliders" if collision else "")
          + f", shapes: {', '.join(shapes)})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
