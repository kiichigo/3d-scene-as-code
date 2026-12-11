#!/usr/bin/env python3
"""Tests for tools/export_usd.py (USDA text export, v0.9).

The generated USDA is parsed back and compared against the numeric
instance output of the same scene (the source of truth): prim
structure, per-shape counts, transform matrices, and timeSamples
must agree. This verifies our text generation and mapping; opening
the file with the real USD implementation (pxr) is covered by
tests/test_usd_pxr.py (v0.26).

Run: python3 tests/test_export_usd.py
"""
import importlib.util
import math
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOL = 1e-6

spec = importlib.util.spec_from_file_location(
    "export_usd", os.path.join(ROOT, "tools", "export_usd.py"))
export_usd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export_usd)


def close(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=TOL)


# ---- USDA mini-parser (structure of our generated subset) ----

NUM = r"[-+0-9.eE]+"
MATRIX_RE = re.compile(
    r"\(\((" + NUM + r"(?:, " + NUM + r"){3})\), "
    r"\(([^)]*)\), \(([^)]*)\), \(([^)]*)\)\)")


def parse_matrix(text):
    """USDA matrix4d literal -> our column-major 16 floats
    (transpose back: USDA row i is our column i)."""
    m = MATRIX_RE.fullmatch(text.strip())
    assert m, f"unparsable matrix literal: {text!r}"
    rows = [[float(x) for x in g.split(", ")] for g in m.groups()]
    return [rows[col][row] for col in range(4) for row in range(4)]


def parse_usda(text):
    """Returns (metadata, groups). groups is an ordered list of
    (prim_name, [instance, ...]); instance is a dict with name,
    matrix (static) or samples {timeCode: matrix}, cube_size,
    has_display_color, has_xform_order."""
    lines = text.splitlines()
    assert lines[0] == "#usda 1.0", f"bad header: {lines[0]!r}"
    metadata = {}
    i = 1
    assert lines[i] == "("
    i += 1
    while lines[i] != ")":
        key, _, value = lines[i].strip().partition(" = ")
        metadata[key] = value.strip().strip('"')
        i += 1

    # stack of (type, name, node); node collects children/attrs
    root = {"type": None, "name": None, "children": [], "attrs": {}}
    stack = [root]
    def_re = re.compile(r'def (\w+) "([^"]+)"( \()?')
    for line in lines[i + 1:]:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = def_re.fullmatch(s)
        if m:
            node = {"type": m.group(1), "name": m.group(2),
                    "children": [], "attrs": {}}
            stack[-1]["children"].append(node)
            stack.append(node)
        elif s == "{":
            continue
        elif s == ")" or s.startswith("interpolation = "):
            continue  # primvar interpolation metadata (v0.38)
        elif s == "}":
            assert len(stack) > 1, "unbalanced closing brace"
            stack.pop()
        else:
            key, sep, value = s.partition(" = ")
            assert sep, f"unparsable line: {line!r}"
            if value.endswith(" ("):  # primvar metadata follows
                value = value[:-2]
            stack[-1]["attrs"][key] = value
    assert len(stack) == 1, "unbalanced braces at end of file"

    assert len(root["children"]) == 1, "expected exactly one root prim"
    world = root["children"][0]
    assert (world["type"], world["name"]) == ("Xform", "World"), world
    groups = []
    for scope in world["children"]:
        assert scope["type"] == "Scope", scope
        instances = []
        for inst in scope["children"]:
            assert inst["type"] == "Xform", inst
            entry = {"name": inst["name"]}
            attrs = inst["attrs"]
            assert attrs.get("uniform token[] xformOpOrder") == \
                '["xformOp:transform"]', attrs
            if "matrix4d xformOp:transform" in attrs:
                entry["matrix"] = parse_matrix(
                    attrs["matrix4d xformOp:transform"])
            elif "matrix4d xformOp:transform.timeSamples" in attrs:
                raw = attrs["matrix4d xformOp:transform.timeSamples"]
                assert raw.startswith("{ ") and raw.endswith(" }"), raw
                entry["samples"] = {}
                pos = 2
                while pos < len(raw) - 2:
                    m = re.match(r"(\d+): ", raw[pos:])
                    assert m, f"bad timeSample at {raw[pos:]!r}"
                    code = int(m.group(1))
                    pos += m.end()
                    m = MATRIX_RE.match(raw, pos)
                    assert m, f"bad timeSample matrix at {raw[pos:]!r}"
                    entry["samples"][code] = parse_matrix(m.group(0))
                    pos = m.end()
                    if raw.startswith(", ", pos):
                        pos += 2
            else:
                raise AssertionError(f"instance without transform: {inst}")
            assert len(inst["children"]) == 1, inst
            cube = inst["children"][0]
            assert (cube["type"], cube["name"]) == ("Cube", "cube"), cube
            entry["cube_size"] = float(cube["attrs"]["double size"])
            entry["has_display_color"] = \
                "color3f[] primvars:displayColor" in cube["attrs"]
            instances.append(entry)
        groups.append((scope["name"], instances))
    return metadata, groups


# ---- numeric output reference ----

def numeric_frames(scene, frames=1, dt=None, t0=0.0):
    exe = os.path.join(ROOT, "build", "usd_test_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    args = [exe, "--time", str(t0)]
    if frames > 1:
        args += ["--frames", str(frames), "--dt", str(dt)]
    r = subprocess.run(args, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    per_frame, current = [], None
    if frames == 1:
        current = []
        per_frame.append(current)
    for line in r.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "frame":
            current = []
            per_frame.append(current)
        elif parts[0] == "instance":
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            current.append((name, [float(x) for x in rest]))
    assert len(per_frame) == frames
    return per_frame


def run_exporter(args):
    return subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools", "export_usd.py")]
        + args, capture_output=True, text=True)


def check_against_numeric(scene, frames=1, dt=None, t0=0.0):
    """Export scene, parse USDA, compare with numeric output."""
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "out.usda")
        args = [scene, "-o", out, "--time", str(t0)]
        if frames > 1:
            args += ["--frames", str(frames), "--dt", str(dt)]
        r = run_exporter(args)
        assert r.returncode == 0, r.stdout + r.stderr
        with open(out) as f:
            metadata, groups = parse_usda(f.read())
    numeric = numeric_frames(scene, frames, dt, t0)

    assert metadata["defaultPrim"] == "World", metadata
    assert metadata["metersPerUnit"] == "1", metadata
    assert metadata["upAxis"] == "Y", metadata
    if frames > 1:
        assert metadata["startTimeCode"] == "0", metadata
        assert metadata["endTimeCode"] == str(frames - 1), metadata
        assert close(float(metadata["timeCodesPerSecond"]), 1.0 / dt), \
            metadata
    else:
        assert "startTimeCode" not in metadata, metadata

    # expected groups: shape -> prim name, sequence per group
    shape_order = []
    for name, _ in numeric[0]:
        if name not in shape_order:
            shape_order.append(name)
    prim_names = export_usd.group_prim_names(shape_order)
    assert [g for g, _ in groups] == [prim_names[n] for n in shape_order], \
        ([g for g, _ in groups], shape_order)

    total = 0
    for (prim, instances), shape in zip(groups, shape_order):
        expected_idx = [i for i, (n, _m) in enumerate(numeric[0])
                        if n == shape]
        assert len(instances) == len(expected_idx), \
            f"{prim}: {len(instances)} != {len(expected_idx)}"
        for entry, idx in zip(instances, expected_idx):
            assert entry["cube_size"] == 1.0, entry
            assert entry["has_display_color"], entry
            if frames > 1:
                assert sorted(entry["samples"]) == list(range(frames)), \
                    entry["samples"].keys()
                for f in range(frames):
                    got = entry["samples"][f]
                    exp = numeric[f][idx][1]
                    assert all(close(g, e) for g, e in zip(got, exp)), \
                        f"{prim} frame {f} matrix mismatch"
            else:
                got, exp = entry["matrix"], numeric[0][idx][1]
                assert all(close(g, e) for g, e in zip(got, exp)), \
                    f"{prim} matrix mismatch: {got} != {exp}"
            total += 1
    assert total == len(numeric[0])
    return metadata, groups, numeric


# ---- test cases ----

def test_static_examples():
    for scene in ("chair", "stairs", "desk_room"):
        _md, groups, numeric = check_against_numeric(
            os.path.join(ROOT, "examples", scene + ".scene"))
        print(f"  {scene}: {len(numeric[0])} instances, "
              f"{len(groups)} shape groups")


def test_pendulum_frames():
    _md, groups, numeric = check_against_numeric(
        os.path.join(ROOT, "examples", "pendulum.scene"),
        frames=8, dt=0.04)
    # animation is real: bob transforms change across frames
    bob = dict(groups)["bob"][0]["samples"]
    assert not all(close(a, b)
                   for a, b in zip(bob[0], bob[4])), \
        "bob transform identical at frame 0 and 4"
    print(f"  pendulum: {len(numeric[0])} instances x 8 frames, "
          f"bob moves")


def test_pendulum_single_time():
    check_against_numeric(
        os.path.join(ROOT, "examples", "pendulum.scene"), t0=1.0)
    print("  pendulum --time 1.0: static export matches numeric")


def test_sanitize():
    s = export_usd.sanitize_prim_name
    assert s("leg") == "leg"
    assert s("a-b") == "a_b"
    assert s("a.b") == "a_b"
    assert s("9leg") == "_9leg"
    assert s(None) == "unnamed"
    names = export_usd.group_prim_names(["a-b", "a_b", "a.b", None,
                                         "unnamed"])
    assert names == {"a-b": "a_b", "a_b": "a_b_2", "a.b": "a_b_3",
                     None: "unnamed", "unnamed": "unnamed_2"}, names
    print("  sanitize + collision suffixes ok")


def test_weird_shape_names():
    src = """
scene {
  instance instances_one("a-b", mat4_translation(vec3(0.0, 0.0, 0.0)));
  instance instances_one("a.b", mat4_translation(vec3(1.0, 0.0, 0.0)));
  instance instances_one("9leg", mat4_translation(vec3(2.0, 0.0, 0.0)));
  instance mat4_translation(vec3(3.0, 0.0, 0.0));
}
"""
    with tempfile.TemporaryDirectory() as td:
        scene = os.path.join(td, "weird.scene")
        with open(scene, "w") as f:
            f.write(src)
        _md, groups, _num = check_against_numeric(scene)
    assert [g for g, _ in groups] == ["a_b", "a_b_2", "_9leg",
                                       "unnamed"], groups
    print("  weird shape names export to distinct prim groups")


def test_empty_scene():
    src = "scene { output 1.0; }\n"
    with tempfile.TemporaryDirectory() as td:
        scene = os.path.join(td, "empty.scene")
        out = os.path.join(td, "empty.usda")
        with open(scene, "w") as f:
            f.write(src)
        r = run_exporter([scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        assert "no instances" in r.stderr, r.stderr
        with open(out) as f:
            _md, groups = parse_usda(f.read())
        assert groups == [], groups
    print("  empty scene: warning + empty stage")


def test_errors():
    # missing scene file
    r = run_exporter([os.path.join(ROOT, "examples", "nope.scene")])
    assert r.returncode == 2 and "not found" in r.stderr, r.stderr
    # --frames without --dt, and --dt 0
    chair = os.path.join(ROOT, "examples", "chair.scene")
    r = run_exporter([chair, "--frames", "4"])
    assert r.returncode == 2 and "--dt" in r.stderr, r.stderr
    r = run_exporter([chair, "--frames", "4", "--dt", "0"])
    assert r.returncode == 2 and "--dt" in r.stderr, r.stderr
    # unknown option
    r = run_exporter([chair, "--bogus"])
    assert r.returncode == 2 and "unknown option" in r.stderr, r.stderr
    with tempfile.TemporaryDirectory() as td:
        # assert failure: no output file, nonzero exit
        scene = os.path.join(td, "fail.scene")
        out = os.path.join(td, "fail.usda")
        with open(scene, "w") as f:
            f.write('scene {\n'
                    '  instance instances_one("box", mat4_identity());\n'
                    '  assert "nope" 1.0 == 2.0;\n}\n')
        r = run_exporter([scene, "-o", out])
        assert r.returncode != 0, r.stdout + r.stderr
        assert not os.path.exists(out), "output written despite failure"
        # instance count changes across frames
        scene = os.path.join(td, "grow.scene")
        with open(scene, "w") as f:
            f.write("scene(t: f32) {\n"
                    "  instance collect i in range(floor(t) + 1.0) {\n"
                    '    instances_one("box",\n'
                    "      mat4_translation(vec3(i, 0.0, 0.0)))\n"
                    "  };\n}\n")
        r = run_exporter([scene, "-o", out,
                          "--frames", "3", "--dt", "0.6"])
        assert r.returncode != 0, r.stdout + r.stderr
        assert "different instance count" in r.stderr, r.stderr
        assert not os.path.exists(out)
    print("  error cases ok (missing file, dt, unknown opt, "
          "assert fail, changing count)")


def test_geometry_mesh():
    # v0.12: geometry values become Mesh prims. Parse the USDA back
    # structurally (prim names, counts, indices) and compare with
    # the numeric geometry output of the same scene.
    scene = os.path.join(ROOT, "examples", "geometry.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "geometry.usda")
        r = run_exporter([scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        with open(out) as f:
            text = f.read()
    meshes = re.findall(r'def Mesh "(\w+)"', text)
    assert meshes == ["vase", "vase_tall", "vase_squat", "ring",
                      "column", "handrail", "tower", "pedestal",
                      "sphere"], meshes
    assert text.count('subdivisionScheme = "none"') == 9
    # first mesh (vase): 1202 points, 2400 faces x 3 indices
    points = re.search(r"point3f\[\] points = \[(.*)\]", text)
    assert points, "no points attribute"
    assert points.group(1).count("(") == 1202
    indices = re.search(r"faceVertexIndices = \[([0-9, ]+)\]", text)
    assert indices and len(indices.group(1).split(",")) == 2400 * 3
    counts = re.search(r"faceVertexCounts = \[([0-9, ]+)\]", text)
    assert counts and len(counts.group(1).split(",")) == 2400
    print("  geometry example: 9 Mesh prims, vase points/indices ok")

    # animated geometry: points become timeSamples; topology must
    # be stable across frames
    with tempfile.TemporaryDirectory() as td:
        scene = os.path.join(td, "anim.scene")
        out = os.path.join(td, "anim.usda")
        with open(scene, "w") as f:
            f.write("scene(t: f32) {\n"
                    '  geometry "box" mat4_translation('
                    "vec3(t, 0.0, 0.0))\n"
                    "    * geometry_box(vec3(1.0, 1.0, 1.0));\n}\n")
        r = run_exporter([scene, "-o", out,
                          "--frames", "3", "--dt", "0.5"])
        assert r.returncode == 0, r.stdout + r.stderr
        with open(out) as f:
            text = f.read()
        assert "points.timeSamples" in text, text
        assert "0: [" in text and "2: [" in text, text
        # topology change across frames is an error, no output
        with open(scene, "w") as f:
            f.write("scene(t: f32) {\n"
                    '  geometry "ball" geometry_sphere('
                    "1.0, 8.0 + floor(t) * 4.0, 4.0);\n}\n")
        os.remove(out)
        r = run_exporter([scene, "-o", out,
                          "--frames", "3", "--dt", "0.6"])
        assert r.returncode != 0, r.stdout + r.stderr
        assert "different geometry topology" in r.stderr, r.stderr
        assert not os.path.exists(out)
    print("  animated geometry: points timeSamples + topology check")


def test_provenance_paths():
    # v0.20: provenance paths become nested Scopes; the prim
    # hierarchy is the identity hierarchy. Digit segments (collect
    # indices) sanitize with a leading underscore; sibling segment
    # collisions get numeric suffixes.
    ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    frames = [{"instances": [("room/chair1/leg", ident),
                             ("room/chair1/leg", ident),
                             ("room/chair2/leg", ident),
                             ("chair/2/seat", ident),
                             ("a-b/x", ident),
                             ("a.b/x", ident),
                             ("rug", ident)],
               "geometries": []}]
    text = export_usd.build_usda(frames)
    for frag in ('def Scope "room"', 'def Scope "chair1"',
                 'def Scope "chair2"', 'def Scope "leg"',
                 'def Scope "chair"', 'def Scope "_2"',
                 'def Scope "seat"', 'def Scope "a_b"',
                 'def Scope "a_b_2"', 'def Scope "rug"'):
        assert frag in text, (frag, text)
    # chair1/leg group holds both instances
    assert text.count('def Xform "inst_') == 7, text
    # real example: override scene exports the room hierarchy
    scene = os.path.join(ROOT, "examples", "override.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "override.usda")
        r = run_exporter([scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        with open(out) as f:
            text = f.read()
    for frag in ('def Scope "room"', 'def Scope "chairs"',
                 'def Scope "chair1"', 'def Scope "shelf"',
                 'def Scope "row"', 'def Scope "_2"',
                 'def Scope "book"'):
        assert frag in text, frag
    print("  provenance paths: nested Scopes, digit segments, "
          "sibling collisions ok")


def test_materials():
    """Explicit materials (v0.37): displayColor/displayOpacity from
    the material, UsdPreviewSurface binding, dedupe of identical
    materials, and no Materials scope when nothing is materialed."""
    ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    glass = (0.55, 0.75, 0.85, 0.32, 0.05)
    red = (0.45, 0.05, 0.04, 1.0, 0.12)
    frames = [{"instances": [("glass", ident, glass),
                             ("glass", ident, glass),
                             ("panel", ident, red),
                             ("plain", ident, None)],
               "geometries": []}]
    text = export_usd.build_usda(frames, source_name="synthetic")
    assert text.count('def Material "mat_') == 2, text
    assert '"UsdPreviewSurface"' in text
    assert "inputs:diffuseColor = (0.55, 0.75, 0.85)" in text
    assert "inputs:opacity = 0.32" in text
    assert "inputs:roughness = 0.05" in text
    assert "primvars:displayColor = [(0.55, 0.75, 0.85)]" in text
    assert "primvars:displayOpacity = [0.32]" in text
    assert text.count("rel material:binding") == 3, text
    # opaque material: no displayOpacity
    assert text.count("primvars:displayOpacity =") == 2, text
    # emissive (v0.57): emissiveColor written as-is, HDR included;
    # non-emissive materials get no emissiveColor input
    assert "emissiveColor" not in text, text
    lamp = (0.1, 0.1, 0.1, 1.0, 0.6, 2.4, 1.35, 0.45)
    frames = [{"instances": [("lamp", ident, lamp)],
               "geometries": []}]
    text = export_usd.build_usda(frames, source_name="synthetic")
    assert "inputs:emissiveColor = (2.4, 1.35, 0.45)" in text, text
    # no materials at all: no Materials scope, as before
    plain = [{"instances": [("plain", ident, None)],
              "geometries": []}]
    text = export_usd.build_usda(plain, source_name="synthetic")
    assert "Materials" not in text and "material:binding" not in text
    # material change across frames is an error, not a guess
    f2 = [{"instances": [("glass", ident, glass)], "geometries": []},
          {"instances": [("glass", ident, red)], "geometries": []}]
    try:
        export_usd.build_usda(f2, dt=0.04, source_name="synthetic")
        raise AssertionError("material change across frames accepted")
    except ValueError as e:
        assert "materials are not time-sampled" in str(e), e
    print("  materials: displayColor/opacity, PreviewSurface "
          "binding, dedupe, emissiveColor, frame stability ok")


def test_geometry_materials():
    """Geometry materials (v0.38): single-material mesh binds
    directly with constant displayColor; mixed mesh gets uniform
    per-face displayColor/displayOpacity and GeomSubset bindings;
    geometry materials share the /World/Materials table with
    instance materials (dedupe across both)."""
    red = (0.8, 0.2, 0.1, 1.0, 0.3)
    glass = (0.55, 0.75, 0.85, 0.32, 0.05)
    verts = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
    faces = [(0, 1, 2), (0, 2, 3)]
    frames = [{"instances": [],
               "geometries": [
                   ("single", verts, faces, [red], [0, 0]),
                   ("mixed", verts, faces, [red, glass], [0, 1]),
                   ("partly", verts, faces, [glass], [-1, 0]),
                   ("plain", verts, faces, [], [-1, -1])]}]
    text = export_usd.build_usda(frames, source_name="synthetic")
    # red and glass only, shared across meshes
    assert text.count('def Material "mat_') == 2, text
    # single: direct binding, constant color, no subset for it
    assert text.count('def GeomSubset') == 3, text
    assert 'interpolation = "uniform"' in text
    assert 'interpolation = "constant"' in text
    # mixed + partly: subsets bind red and glass
    assert text.count("rel material:binding") == 4, text
    print("  geometry materials: direct binding, uniform "
          "displayColor, GeomSubsets, shared table ok")


def test_collision():
    """Collision (v0.53): opt-in UsdPhysics authoring. Instance
    Cubes get PhysicsCollisionAPI only (exact box; MeshCollision
    API is Mesh-only), geometry Meshes get both APIs plus
    physics:approximation, excludes match by kind or provenance
    prefix, and the default output carries no physics at all."""
    ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
    frames = [{"instances": [("room/chair1/leg", ident, None),
                             ("room/glass", ident, None),
                             (None, ident, None)],
               "geometries": [("vase", verts, [(0, 1, 2)], [],
                               [-1])]}]
    # default: no physics anywhere (byte-level opt-in)
    text = export_usd.build_usda(frames, source_name="synthetic")
    assert "physics" not in text and "Physics" not in text, text
    # all collide: 3 cubes + 1 mesh; mesh-only API appears once
    text = export_usd.build_usda(frames, source_name="synthetic",
                                 collision=True)
    assert text.count('"PhysicsCollisionAPI"') == 4, text
    assert text.count('"PhysicsMeshCollisionAPI"') == 1, text
    assert text.count("physics:collisionEnabled = true") == 4, text
    assert 'physics:approximation = "none"' in text, text
    # excludes: kind match (glass) + provenance prefix
    # (room/chair1) drop two cubes; unnamed + vase remain
    text = export_usd.build_usda(
        frames, source_name="synthetic", collision=True,
        collision_exclude=["glass", "room/chair1"],
        collision_approx="convexHull")
    assert text.count('"PhysicsCollisionAPI"') == 2, text
    assert 'physics:approximation = "convexHull"' in text, text
    # selection semantics: segment boundary, kind, unnamed
    ex = export_usd.collision_excluded
    assert ex("room/chair1/leg", ["room/chair1"])
    assert not ex("room/chair1/leg", ["room/chair"])
    assert ex("room/chair1/leg", ["leg"])
    assert not ex("room/chair1/leg", ["chair1"])
    assert ex(None, ["unnamed"]) and not ex(None, ["leg"])
    # bad approximation token is an error, not a guess
    try:
        export_usd.build_usda(frames, collision=True,
                              collision_approx="sdf")
        raise AssertionError("bad approximation accepted")
    except ValueError as e:
        assert "unknown collision approximation" in str(e), e
    # CLI: materials scene, glass excluded -> 54 of 55 colliders;
    # bad approx is a usage error
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "mat.usda")
        r = run_exporter([os.path.join(ROOT, "examples",
                                       "materials.scene"),
                          "-o", out, "--collision",
                          "--collision-exclude", "glass"])
        assert r.returncode == 0, r.stdout + r.stderr
        assert "54 colliders" in r.stdout, r.stdout
        with open(out) as f:
            text = f.read()
        assert text.count('"PhysicsCollisionAPI"') == 54, text
        assert "PhysicsMeshCollisionAPI" not in text, text
        r = run_exporter([os.path.join(ROOT, "examples",
                                       "chair.scene"),
                          "--collision-approx", "sdf"])
        assert r.returncode == 2 and \
            "--collision-approx" in r.stderr, r.stderr
    print("  collision: Cube/Mesh API split, approximation, "
          "kind/prefix excludes, opt-in default ok")


def test_geometry_paths():
    # v0.75: face-group provenance paths become GeomSubsets with
    # familyName llvm_dcc_path + exact path in llvm_dcc:path,
    # alongside material subsets; pathless mesh emits none.
    frames = [{"instances": [], "geometries": [
        ("room", [(0,0,0),(1,0,0),(0,1,0),(2,0,0),(3,0,0),(2,1,0)],
         [(0,1,2),(3,4,5)],
         [(0.8,0.2,0.1,1.0,0.3,0,0,0)], [0,-1], None,
         ["room/armchair/seat","room/table"], [0,1]),
        ("plain", [(0,0,0),(1,0,0),(0,1,0)], [(0,1,2)],
         [], [-1], None, [], [-1]),
    ]}]
    text = export_usd.build_usda(frames)
    assert text.count('familyName = "llvm_dcc_path"') == 2, text
    assert 'custom string llvm_dcc:path = "room/armchair/seat"' in text
    assert 'custom string llvm_dcc:path = "room/table"' in text
    assert 'def GeomSubset "path_room_armchair_seat"' in text
    assert 'def GeomSubset "path_room_table"' in text
    print("  geometry paths: GeomSubset family + llvm_dcc:path ok")


def test_instanced():
    """Instanced (v0.98): prototypes authored once under
    /World/Prototypes; bound elements are instanceable Xforms
    referencing them with the full matrix (shear included);
    unbound elements stay Xform+Cube. Collision APIs ride the
    shared prototype Mesh variant, split by collide state."""
    frames = export_usd.run_scene(
        os.path.join(ROOT, "examples", "instanced_chairs.scene"),
        1, None, 0.0)
    text = export_usd.build_usda(frames)
    assert 'def Scope "Prototypes"' in text
    assert text.count("instanceable = true") == 312, \
        text.count("instanceable = true")
    assert text.count("prepend references = "
                      "</World/Prototypes/") == 312
    # 5 prototype meshes + no per-element mesh copies; the
    # unbound floor is the only Cube
    assert text.count('def Mesh "mesh"') == 5, \
        text.count('def Mesh "mesh"')
    assert text.count('def Cube "cube"') == 1
    # collision: APIs on the 5 prototype meshes + floor cube
    text = export_usd.build_usda(frames, collision=True)
    assert text.count('"PhysicsMeshCollisionAPI"') == 5
    assert text.count('"PhysicsCollisionAPI"') == 6
    # excluding one chair splits its leg variant: a second,
    # collision-free leg prototype appears
    text = export_usd.build_usda(
        frames, collision=True,
        collision_exclude=["hall/chair1"])
    assert 'def Xform "leg_2"' in text, "no split variant"
    print("  instanced: 312 instanceable references to 5 "
          "prototypes, floor Cube, collision on prototype "
          "variants ok")


def test_book_paint():
    """Partial paint (v1.02): the book prototype variants split
    by cover colour only (6 palette + default = 7 prims, as a
    full override would); each variant mesh carries cover /
    pages / band material subsets, the pages subset binding
    the one shared cream material in every variant."""
    frames = export_usd.run_scene(
        os.path.join(ROOT, "examples", "book_paint.scene"),
        1, None, 0.0)
    text = export_usd.build_usda(frames)
    assert text.count('def Mesh "mesh"') == 7, \
        text.count('def Mesh "mesh"')
    assert text.count("instanceable = true") == 72
    assert text.count('def Material "mat_') == 10, \
        text.count('def Material "mat_')
    # path subsets for the three internal regions, per variant
    for region in ("cover", "pages", "band"):
        assert text.count(
            f'custom string llvm_dcc:path = "{region}"') == 7, \
            region
    print("  book paint: 7 cover variants, 10 materials, "
          "cover/pages/band subsets per variant ok")


def main():
    tests = [test_static_examples, test_pendulum_frames,
             test_materials, test_geometry_materials,
             test_provenance_paths,
             test_geometry_mesh,
             test_pendulum_single_time, test_sanitize,
             test_weird_shape_names, test_empty_scene, test_errors,
             test_collision, test_geometry_paths,
             test_instanced, test_book_paint]
    passed = failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
            passed += 1
        except Exception as e:
            print(f"FAIL {test.__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
