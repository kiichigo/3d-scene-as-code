#!/usr/bin/env python3
"""Tests for tools/export_gltf.py (glTF 2.0 / GLB export, v0.47).

The generated GLB is parsed back with an independent decoder
(header/chunks, JSON, accessor decoding via struct -- no code
shared with the exporter beyond the numeric-output parser) and
compared against the numeric output of the same scene (the
source of truth): provenance-path node hierarchy, leaf matrices,
shared box meshes, PBR material factors / alphaMode, geometry
vertices/faces split into per-material primitives, animation
channels (TRS recomposed at keys vs numeric matrices), and morph
targets for moving geometry. This verifies our conversion and
file structure; it does not verify that a real Unity/Unreal
editor imports the file (none is available here, same caveat
USD carried before the pxr check in v0.26).

Run: python3 tests/test_export_gltf.py
"""
import json
import math
import os
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from export_usd import run_scene  # noqa: E402  numeric truth


def run_tool(args):
    return subprocess.run([sys.executable] + args,
                          capture_output=True, text=True, cwd=ROOT)


def export(scene, out, extra=()):
    r = run_tool([os.path.join(ROOT, "tools", "export_gltf.py"),
                  scene, "-o", out] + list(extra))
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


class Gltf:
    """Minimal independent glTF/GLB reader."""

    def __init__(self, path):
        with open(path, "rb") as f:
            data = f.read()
        if path.endswith(".glb"):
            magic, version, length = struct.unpack_from("<III", data)
            assert magic == 0x46546C67 and version == 2, \
                (hex(magic), version)
            assert length == len(data), (length, len(data))
            off = 12
            chunks = {}
            while off < len(data):
                clen, ctype = struct.unpack_from("<II", data, off)
                chunks[ctype] = data[off + 8:off + 8 + clen]
                off += 8 + clen
            assert off == len(data)
            self.json = json.loads(chunks[0x4E4F534A])
            self.bin = chunks.get(0x004E4942, b"")
            assert "uri" not in self.json["buffers"][0]
        else:
            self.json = json.loads(data)
            uri = self.json["buffers"][0]["uri"]
            with open(os.path.join(os.path.dirname(path), uri),
                      "rb") as f:
                self.bin = f.read()
        assert self.json["asset"]["version"] == "2.0"
        assert self.json["buffers"][0]["byteLength"] <= len(self.bin)
        # every accessor must lie inside the buffer
        for acc in self.json["accessors"]:
            view = self.json["bufferViews"][acc["bufferView"]]
            assert view["byteOffset"] + view["byteLength"] \
                <= len(self.bin)

    def accessor(self, idx):
        acc = self.json["accessors"][idx]
        view = self.json["bufferViews"][acc["bufferView"]]
        ncomp = {"SCALAR": 1, "VEC2": 2, "VEC3": 3,
                 "VEC4": 4}[acc["type"]]
        fmt_char = {5126: "f", 5125: "I"}[acc["componentType"]]
        count = acc["count"] * ncomp
        values = struct.unpack_from(
            "<%d%s" % (count, fmt_char), self.bin,
            view["byteOffset"] + acc.get("byteOffset", 0))
        return [values[i:i + ncomp]
                for i in range(0, count, ncomp)]

    def leaves(self):
        """[(path, node)] for mesh-bearing nodes, DFS from scene
        roots; path joins ancestor names with '/'."""
        out = []

        def walk(idx, prefix):
            node = self.json["nodes"][idx]
            path = f"{prefix}/{node['name']}" if prefix \
                else node["name"]
            if "mesh" in node:
                out.append((path, node))
            for child in node.get("children", []):
                walk(child, path)

        for root in self.json["scenes"][0]["nodes"]:
            walk(root, "")
        return out


def close(a, b, tol=1e-5):
    return math.isclose(a, b, rel_tol=0, abs_tol=tol)


def seq_close(got, exp, tol=1e-5):
    return len(got) == len(exp) and all(
        close(g, e, tol) for g, e in zip(got, exp))


def trs_matrix(t, q, s):
    """Recompose column-major mat4 from translation/quaternion/
    scale (independent of the exporter's decomposition)."""
    x, y, z, w = q
    r = [
        [1 - 2 * (y * y + z * z), 2 * (x * y + z * w),
         2 * (x * z - y * w)],
        [2 * (x * y - z * w), 1 - 2 * (x * x + z * z),
         2 * (y * z + x * w)],
        [2 * (x * z + y * w), 2 * (y * z - x * w),
         1 - 2 * (x * x + y * y)],
    ]  # r[col][row]
    m = [0.0] * 16
    for c in range(3):
        for row in range(3):
            m[c * 4 + row] = r[c][row] * s[c]
    m[12], m[13], m[14], m[15] = t[0], t[1], t[2], 1.0
    return m


def test_instances_and_materials():
    scene = os.path.join(ROOT, "examples", "materials.scene")
    numeric = run_scene(scene, 1, None, 0.0)[0]["instances"]
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "materials.glb")
        export(scene, out)
        g = Gltf(out)
    leaves = g.leaves()
    assert len(leaves) == len(numeric), (len(leaves), len(numeric))
    # every numeric instance appears as a leaf at its provenance
    # path with the exact matrix (float32 rounding only)
    remaining = {}
    for path, node in leaves:
        remaining.setdefault(path, []).append(node)
    for name, matrix, mat in numeric:
        path = name if name else "unnamed"
        candidates = remaining[path]
        match = [n for n in candidates
                 if seq_close(n["matrix"], matrix, 1e-6)]
        assert match, (path, matrix)
        candidates.remove(match[0])
        # material factors match the explicit material, or the
        # shape-name color with roughness 0.6 when none
        mesh = g.json["meshes"][match[0]["mesh"]]
        assert len(mesh["primitives"]) == 1
        material = g.json["materials"][
            mesh["primitives"][0]["material"]]
        pbr = material["pbrMetallicRoughness"]
        assert pbr["metallicFactor"] == 0.0
        if mat is not None:
            assert seq_close(pbr["baseColorFactor"],
                             [mat[0], mat[1], mat[2], mat[3]], 1e-6)
            assert close(pbr["roughnessFactor"], mat[4], 1e-6)
            assert ("alphaMode" in material) == (mat[3] < 1.0)
            if mat[3] < 1.0:
                assert material["alphaMode"] == "BLEND"
        assert "doubleSided" not in material
    # box data shared: one mesh per distinct material, all box
    # meshes reference the same POSITION accessor (24 verts,
    # min/max = unit box)
    pos_accessors = set()
    for mesh in g.json["meshes"]:
        prim = mesh["primitives"][0]
        pos_accessors.add(prim["attributes"]["POSITION"])
        positions = g.accessor(prim["attributes"]["POSITION"])
        assert len(positions) == 24
        indices = [i[0] for i in g.accessor(prim["indices"])]
        assert len(indices) == 36
        assert all(0 <= i < 24 for i in indices)
        # outward winding: signed volume of the box is +1
        volume = 0.0
        for k in range(0, 36, 3):
            a, b, c = (positions[indices[k + j]] for j in range(3))
            volume += (a[0] * (b[1] * c[2] - b[2] * c[1])
                       - a[1] * (b[0] * c[2] - b[2] * c[0])
                       + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
        assert close(volume, 1.0, 1e-6), volume
    assert len(pos_accessors) == 1, pos_accessors
    acc = g.json["accessors"][pos_accessors.pop()]
    assert acc["min"] == [-0.5, -0.5, -0.5]
    assert acc["max"] == [0.5, 0.5, 0.5]
    distinct_mats = {inst[2] for inst in numeric if inst[2]}
    print(f"  materials: {len(leaves)} leaves at provenance paths, "
          f"{len(g.json['meshes'])} shared box meshes, "
          f"{len(distinct_mats)} explicit materials, glass BLEND")


def test_geometry_materials():
    scene = os.path.join(ROOT, "examples",
                         "geometry_materials.scene")
    numeric = run_scene(scene, 1, None, 0.0)[0]["geometries"]
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "gm.glb")
        export(scene, out)
        g = Gltf(out)
        # .gltf + .bin form parses the same
        out2 = os.path.join(td, "gm.gltf")
        export(scene, out2)
        g2 = Gltf(out2)
        assert os.path.exists(os.path.join(td, "gm.bin"))
        assert g2.json["buffers"][0]["uri"] == "gm.bin"
        assert len(g2.json["meshes"]) == len(g.json["meshes"])
    leaves = {path: node for path, node in g.leaves()}
    assert len(leaves) == len(numeric)
    total_prims = 0
    for name, verts, faces, table, face_mats, _uvs, _paths, _fp in numeric:
        node = leaves[name]
        mesh = g.json["meshes"][node["mesh"]]
        positions = g.accessor(
            mesh["primitives"][0]["attributes"]["POSITION"])
        assert len(positions) == len(verts)
        for got, exp in zip(positions, verts):
            assert seq_close(got, exp, 1e-6), (name, got, exp)
        normals = g.accessor(
            mesh["primitives"][0]["attributes"]["NORMAL"])
        for n in normals:
            assert close(math.sqrt(sum(c * c for c in n)), 1.0,
                         1e-5), (name, n)
        # primitives partition the faces by material slot
        seen_faces = []
        for prim in mesh["primitives"]:
            total_prims += 1
            indices = [i[0] for i in g.accessor(prim["indices"])]
            prim_faces = [tuple(indices[k:k + 3])
                          for k in range(0, len(indices), 3)]
            seen_faces.extend(prim_faces)
            material = g.json["materials"][prim["material"]]
            assert material.get("doubleSided") is True
            # all faces in this primitive share one slot, and the
            # material matches that slot's table entry (or is the
            # name color for slot -1)
            slots = {face_mats[faces.index(f)] for f in prim_faces}
            assert len(slots) == 1, (name, slots)
            slot = slots.pop()
            if slot >= 0:
                mat = table[slot]
                pbr = material["pbrMetallicRoughness"]
                assert seq_close(pbr["baseColorFactor"],
                                 [mat[0], mat[1], mat[2], mat[3]],
                                 1e-6)
                assert close(pbr["roughnessFactor"], mat[4], 1e-6)
        assert sorted(seen_faces) == sorted(
            tuple(f) for f in faces), name
    print(f"  geometry materials: {len(numeric)} meshes, "
          f"{total_prims} per-material primitives, .gltf+.bin ok")


def test_animation():
    scene = os.path.join(ROOT, "examples", "pendulum.scene")
    frames, dt = 24, 0.0416667
    numeric = run_scene(scene, frames, dt, 0.0)
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "pendulum.glb")
        export(scene, out,
               ["--frames", str(frames), "--dt", str(dt)])
        g = Gltf(out)
    leaves = g.leaves()
    assert len(leaves) == len(numeric[0]["instances"])
    anim = g.json["animations"][0]
    # index channels by (node, path)
    node_index = {id(node): i
                  for i, node in enumerate(g.json["nodes"])}
    channels = {}
    for channel in anim["channels"]:
        sampler = anim["samplers"][channel["sampler"]]
        times = [t[0] for t in g.accessor(sampler["input"])]
        assert len(times) == frames
        assert seq_close(times, [i * dt for i in range(frames)],
                         1e-6)
        channels[(channel["target"]["node"],
                  channel["target"]["path"])] = \
            g.accessor(sampler["output"])
    # recompose TRS at every key (channel value or node base) and
    # compare with the numeric matrix; pendulum parts are
    # shear-free, so this is exact up to float32
    by_name = {}
    for path, node in leaves:
        by_name.setdefault(path, []).append(node)
    checked = 0
    for idx, (name, _m, _mat) in enumerate(
            numeric[0]["instances"]):
        node = by_name[name].pop(0)
        ni = node_index[id(node)]
        for f in range(frames):
            trs = []
            for path in ("translation", "rotation", "scale"):
                values = channels.get((ni, path))
                trs.append(values[f] if values else node[path])
            # quaternion sign continuity: no flips between keys
            if f > 0 and (ni, "rotation") in channels:
                prev = channels[(ni, "rotation")][f - 1]
                dot = sum(a * b for a, b in zip(trs[1], prev))
                assert dot >= 0.0, (name, f, dot)
            got = trs_matrix(*trs)
            exp = numeric[f]["instances"][idx][1]
            assert seq_close(got, exp, 1e-5), (name, f, got, exp)
            checked += 1
    # constant paths are not animated (frame posts do not move)
    assert any(path == "rotation" for _n, path in channels)
    print(f"  animation: {len(channels)} channels, {checked} "
          f"key matrices recompose to numeric, times 0.."
          f"{(frames - 1) * dt:.3f}s")


def test_morph_targets():
    # geometry regenerated per frame with a changing radius:
    # vertices move, topology stable -> morph targets
    with tempfile.TemporaryDirectory() as td:
        scene = os.path.join(td, "pulse.scene")
        with open(scene, "w") as f:
            f.write(
                "scene(t: f32) {\n"
                "  geometry \"ball\" geometry_material(\n"
                "    geometry_sphere(0.5 + 0.25 * sin(t * 6.2831853),"
                " 12.0, 8.0),\n"
                "    vec3(0.8, 0.2, 0.2), 1.0, 0.4);\n"
                "}\n")
        frames, dt = 5, 0.25
        numeric = run_scene(scene, frames, dt, 0.0)
        out = os.path.join(td, "pulse.glb")
        export(scene, out,
               ["--frames", str(frames), "--dt", str(dt)])
        g = Gltf(out)
    leaves = g.leaves()
    assert len(leaves) == 1
    _path, node = leaves[0]
    mesh = g.json["meshes"][node["mesh"]]
    prim = mesh["primitives"][0]
    assert len(prim["targets"]) == frames - 1
    assert node["weights"] == [0.0] * (frames - 1)
    base = g.accessor(prim["attributes"]["POSITION"])
    # weights channel: unit vectors per key
    anim = g.json["animations"][0]
    assert len(anim["channels"]) == 1
    channel = anim["channels"][0]
    assert channel["target"]["path"] == "weights"
    sampler = anim["samplers"][channel["sampler"]]
    weights = [w[0] for w in g.accessor(sampler["output"])]
    assert len(weights) == frames * (frames - 1)
    for f in range(frames):
        row = weights[f * (frames - 1):(f + 1) * (frames - 1)]
        expected = [0.0] * (frames - 1)
        if f > 0:
            expected[f - 1] = 1.0
        assert row == expected, (f, row)
        # base + weighted deltas == numeric vertices at frame f
        deltas = [g.accessor(t["POSITION"])
                  for t in prim["targets"]]
        verts = numeric[f]["geometries"][0][1]
        for vi, exp in enumerate(verts):
            got = [base[vi][k] + sum(
                row[t] * deltas[t][vi][k]
                for t in range(frames - 1)) for k in range(3)]
            assert seq_close(got, exp, 1e-6), (f, vi, got, exp)
    print(f"  morph targets: {frames - 1} delta targets, weights "
          f"reconstruct all {frames} frames exactly")


def test_errors():
    r = run_tool([os.path.join(ROOT, "tools", "export_gltf.py"),
                  os.path.join(ROOT, "examples", "nope.scene")])
    assert r.returncode == 2 and "not found" in r.stderr, r.stderr
    chair = os.path.join(ROOT, "examples", "chair.scene")
    r = run_tool([os.path.join(ROOT, "tools", "export_gltf.py"),
                  chair, "--bogus"])
    assert r.returncode == 2 and "unknown option" in r.stderr, \
        r.stderr
    with tempfile.TemporaryDirectory() as td:
        r = run_tool([os.path.join(ROOT, "tools", "export_gltf.py"),
                      chair, "-o", os.path.join(td, "x.obj")])
        assert r.returncode == 2 and ".glb or .gltf" in r.stderr, \
            r.stderr
        # assert failure: nothing written
        scene = os.path.join(td, "fail.scene")
        out = os.path.join(td, "fail.glb")
        with open(scene, "w") as f:
            f.write('scene {\n'
                    '  instance "box" mat4_identity();\n'
                    '  assert "nope" 1.0 == 2.0;\n}\n')
        r = run_tool([os.path.join(ROOT, "tools", "export_gltf.py"),
                      scene, "-o", out])
        assert r.returncode != 0, r.stdout + r.stderr
        assert not os.path.exists(out)
        # instance count changes across frames: refuse to guess
        scene = os.path.join(td, "grow.scene")
        with open(scene, "w") as f:
            f.write(
                "scene(t: f32) {\n"
                "  instance collect i in range(1.0 + floor(t)) {\n"
                "    instances_one(\"box\","
                " mat4_translation(vec3(i, 0.0, 0.0)))\n"
                "  };\n}\n")
        out = os.path.join(td, "grow.glb")
        r = run_tool([os.path.join(ROOT, "tools", "export_gltf.py"),
                      scene, "-o", out,
                      "--frames", "3", "--dt", "1.0"])
        assert r.returncode == 1, r.stdout + r.stderr
        assert "stable instance identity" in r.stderr, r.stderr
        assert not os.path.exists(out)
    print("  error cases ok (missing file, unknown opt, bad "
          "extension, assert fail, unstable identity)")


def test_collision_extras():
    """Collision extras convention (v0.53): opt-in only; scene
    marker plus explicit enabled/shape on every leaf/geometry
    node, excludes shared with the USD exporter."""
    with tempfile.TemporaryDirectory() as td:
        # default: no extras convention anywhere
        out = os.path.join(td, "plain.glb")
        export(os.path.join(ROOT, "examples", "materials.scene"),
               out)
        g = Gltf(out)
        assert "extras" not in g.json["scenes"][0]
        assert all("llvm_dcc_collision" not in
                   n.get("extras", {}) for n in g.json["nodes"])
        # collision with glass excluded: 54 enabled, 1 disabled
        out = os.path.join(td, "col.glb")
        stdout = export(
            os.path.join(ROOT, "examples", "materials.scene"),
            out, extra=("--collision",
                        "--collision-exclude", "glass"))
        assert "54 colliders" in stdout, stdout
        g = Gltf(out)
        assert g.json["scenes"][0]["extras"] == \
            {"llvm_dcc_collision": {"version": 1}}
        leaves = g.leaves()
        assert len(leaves) == 55, len(leaves)
        for path, node in leaves:
            col = node["extras"]["llvm_dcc_collision"]
            assert col["shape"] == "box", (path, col)
            assert col["enabled"] == \
                (not path.endswith("/glass")), (path, col)
        # geometry nodes: shape mesh + approximation token;
        # exclude by geometry name, approx implies --collision
        out = os.path.join(td, "geo.glb")
        export(os.path.join(ROOT, "examples", "geometry.scene"),
               out, extra=("--collision-exclude", "vase",
                           "--collision-approx", "convexHull"))
        g = Gltf(out)
        geo_nodes = [n for n in g.json["nodes"] if "mesh" in n]
        assert geo_nodes
        for node in geo_nodes:
            col = node["extras"]["llvm_dcc_collision"]
            assert col["shape"] == "mesh", col
            assert col["approximation"] == "convexHull", col
            assert col["enabled"] == (node["name"] != "vase"), \
                (node["name"], col)
        # bad approximation is a usage error
        r = run_tool([os.path.join(ROOT, "tools",
                                   "export_gltf.py"),
                      os.path.join(ROOT, "examples",
                                   "chair.scene"),
                      "--collision-approx", "sdf"])
        assert r.returncode == 2 and \
            "--collision-approx" in r.stderr, r.stderr
    print("  collision extras: scene marker, box/mesh shapes, "
          "excludes, opt-in default ok")


def test_emissive():
    """Emissive (v0.57): emissiveFactor, with intensity above 1
    factored into KHR_materials_emissive_strength; no extension
    declared when nothing emits."""
    scene = os.path.join(ROOT, "examples", "emissive.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "emissive.glb")
        export(scene, out)
        g = Gltf(out)
    assert g.json.get("extensionsUsed") == [
        "KHR_materials_emissive_strength"], g.json.get(
            "extensionsUsed")
    glowing = [m for m in g.json["materials"]
               if "emissiveFactor" in m]
    assert glowing, g.json["materials"]
    for m in glowing:
        assert all(0.0 <= c <= 1.0 for c in m["emissiveFactor"]), m
        ext = m["extensions"]["KHR_materials_emissive_strength"]
        assert ext["emissiveStrength"] > 1.0, m
    # fire core: emissive (2.4, 1.35, 0.45) -> factor normalized
    # by 2.4, strength 2.4; product reproduces the authored value
    core = [m for m in glowing
            if close(m["extensions"]
                     ["KHR_materials_emissive_strength"]
                     ["emissiveStrength"], 2.4, 1e-6)]
    assert core, glowing
    product = [c * 2.4 for c in core[0]["emissiveFactor"]]
    assert seq_close(product, [2.4, 1.35, 0.45], 1e-6), product
    # non-emissive scene: no emissiveFactor, no extensionsUsed
    scene = os.path.join(ROOT, "examples", "materials.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "materials.glb")
        export(scene, out)
        g = Gltf(out)
    assert "extensionsUsed" not in g.json
    assert all("emissiveFactor" not in m
               for m in g.json["materials"])
    print("  emissive: emissiveFactor + emissive_strength "
          "extension, absent when nothing emits")


def test_geometry_paths():
    # v0.75: primitives split by (material, path group) and
    # carry extras llvm_dcc_path; pathless scene has none.
    scene = os.path.join(ROOT, "examples", "geometry_paths.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "gp.glb")
        export(scene, out)
        g = Gltf(out)
    paths = [p["extras"]["llvm_dcc_path"]
             for m in g.json["meshes"] for p in m["primitives"]
             if "extras" in p]
    assert sorted(set(paths)) == ["room/armchair", "room/lamp",
                                  "room/table"], paths
    scene = os.path.join(ROOT, "examples", "geometry.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "g.glb")
        export(scene, out)
        g = Gltf(out)
    assert all("extras" not in p
               for m in g.json["meshes"] for p in m["primitives"])
    print("  geometry paths: primitive extras llvm_dcc_path ok")


def test_instanced():
    # v0.98: instanced statement -> one shared mesh per
    # (prototype, material override), one node per element with
    # the full matrix (shear preserved, unlike TRS instancing
    # extensions). Expansion through the independent decoder
    # must reproduce the baked face count.
    scene = os.path.join(ROOT, "examples",
                         "instanced_chairs.scene")
    numeric = run_scene(scene, 1, None, 0.0)[0]["instanced"][0]
    protos, elements = numeric["prototypes"], numeric["elements"]
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "chairs.glb")
        export(scene, out)
        g = Gltf(out)
    leaves = g.leaves()
    assert len(leaves) == len(elements) == 313, len(leaves)
    # 5 prototypes + floor box, not 313 baked meshes
    assert len(g.json["meshes"]) <= 8, len(g.json["meshes"])
    chair_meshes = len(g.json["meshes"])
    expanded = 0
    for path, node in leaves:
        mesh = g.json["meshes"][node["mesh"]]
        for prim in mesh["primitives"]:
            expanded += len(g.accessor(prim["indices"])) // 3
    expect = sum(len(protos[name.rsplit("/", 1)[-1]][2])
                 if name.rsplit("/", 1)[-1] in protos else 12
                 for name, _m, _mat in elements)
    assert expanded == expect == 90444, (expanded, expect)
    # element matrices exact (float32 rounding only)
    remaining = {}
    for path, node in leaves:
        remaining.setdefault(path, []).append(node)
    for name, matrix, _mat in elements:
        cands = remaining[name]
        match = [n for n in cands
                 if seq_close(n["matrix"], matrix, 1e-6)]
        assert match, name
        cands.remove(match[0])
    # shear element: matrix survives verbatim (TRS forms of
    # EXT_mesh_gpu_instancing / PointInstancer cannot)
    shear_scene = """
scene {
  let table = prototypes_bind(prototypes_empty(), "ball",
    geometry_sphere(0.5, 6.0, 4.0));
  let m = mat4_scale(vec3(2.0, 1.0, 1.0))
        * mat4_rotation_y(0.7853982);
  instanced instances_one("ball", m) with table;
}
"""
    with tempfile.TemporaryDirectory() as td:
        sp = os.path.join(td, "shear.scene")
        with open(sp, "w") as f:
            f.write(shear_scene)
        out = os.path.join(td, "shear.glb")
        export(sp, out)
        g = Gltf(out)
        numeric_m = run_scene(sp, 1, None, 0.0)[0]["instanced"][0]
    leaf = g.leaves()[0][1]
    assert seq_close(leaf["matrix"],
                     numeric_m["elements"][0][1], 1e-6)
    # animated elements: TRS channels; a prototype that changes
    # across frames is an error, not a silent bake
    anim_scene = """
scene(t: f32) {
  let table = prototypes_bind(prototypes_empty(), "ball",
    geometry_sphere(0.5, 6.0, 4.0));
  instanced instances_one("ball",
    mat4_translation(vec3(t, 0.5, 0.0))) with table;
}
"""
    changing_scene = """
scene(t: f32) {
  let table = prototypes_bind(prototypes_empty(), "ball",
    geometry_sphere(0.5, 6.0 + t, 4.0));
  instanced instances_one("ball", mat4_identity()) with table;
}
"""
    with tempfile.TemporaryDirectory() as td:
        sp = os.path.join(td, "anim.scene")
        with open(sp, "w") as f:
            f.write(anim_scene)
        out = os.path.join(td, "anim.glb")
        export(sp, out, ["--frames", "3", "--dt", "0.5"])
        g = Gltf(out)
        assert g.json.get("animations"), "no animation channels"
        sp2 = os.path.join(td, "changing.scene")
        with open(sp2, "w") as f:
            f.write(changing_scene)
        r = run_tool([os.path.join(ROOT, "tools",
                                   "export_gltf.py"),
                      sp2, "-o", os.path.join(td, "c.glb"),
                      "--frames", "3", "--dt", "0.5"])
        assert r.returncode != 0
        assert "prototype" in (r.stdout + r.stderr)
    print("  instanced: 313 elements -> "
          f"{chair_meshes} meshes, "
          "expansion 90444 faces, shear matrix exact, "
          "animated TRS + changing-prototype error ok")


def test_palette_quantization():
    # v1.01: plank_floor palette 8 in the library scene
    # (experiment 10) bounds the floor's distinct materials
    # by palette^2 = 64 (measured 58 of 216 pieces; the
    # continuous floor had 216 unique colors and the scene
    # total was 269 materials / 443088 bytes).
    scene = os.path.join(ROOT, "experiments",
                         "exp_k_library.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "library.glb")
        export(scene, out)
        g = Gltf(out)
        size = os.path.getsize(out)
    floor_mats = set()
    floor_leaves = 0
    for path, node in g.leaves():
        if path.startswith("library/floor/"):
            floor_leaves += 1
            mesh = g.json["meshes"][node["mesh"]]
            for prim in mesh["primitives"]:
                floor_mats.add(prim["material"])
    assert floor_leaves == 216, floor_leaves
    assert len(floor_mats) <= 64, len(floor_mats)
    assert len(g.json["materials"]) < 269, \
        len(g.json["materials"])
    print(f"  palette: library floor 216 pieces -> "
          f"{len(floor_mats)} materials (bound 64), scene "
          f"{len(g.json['materials'])} materials, "
          f"GLB {size} bytes")


def test_book_paint():
    # v1.02 partial paint: the book prototype's cover faces
    # take each element's colour, pages/band keep the
    # prototype's materials. The paint path is fixed per
    # binding, so variants stay one mesh per distinct cover
    # colour (6 palette + default) plus the frame box mesh --
    # the same count a full override would produce.
    scene = os.path.join(ROOT, "examples", "book_paint.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "books.glb")
        export(scene, out)
        g = Gltf(out)
    assert len(g.json["meshes"]) == 8, len(g.json["meshes"])
    assert len(g.json["materials"]) == 10, \
        len(g.json["materials"])
    by_path = {}
    for mesh in g.json["meshes"]:
        for prim in mesh["primitives"]:
            path = prim.get("extras", {}).get("llvm_dcc_path")
            if path:
                by_path.setdefault(path, set()).add(
                    prim["material"])
    # cover: 7 distinct materials; pages and band: one each,
    # shared by every variant
    assert len(by_path["cover"]) == 7, by_path
    assert len(by_path["pages"]) == 1, by_path
    assert len(by_path["band"]) == 1, by_path
    assert not (by_path["pages"] & by_path["cover"])
    print("  book paint: 8 meshes, 10 materials, cover 7 "
          "materials vs pages/band 1 each ok")


def main():
    tests = [test_instances_and_materials,
             test_geometry_materials, test_animation,
             test_morph_targets, test_errors,
             test_collision_extras, test_emissive,
             test_geometry_paths,
             test_instanced,
             test_palette_quantization,
             test_book_paint]
    passed = failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
            passed += 1
        except Exception as e:
            print(f"FAIL {test.__name__}: {e!r}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
