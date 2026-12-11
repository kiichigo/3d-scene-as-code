#!/usr/bin/env python3
"""Tests for tools/export_obj.py (OBJ mesh export, v0.12).

The generated OBJ is parsed back and compared against the numeric
geometry output of the same scene (the source of truth): group
names/order, vertex positions, face indices, and unit normals.
This verifies our conversion and file structure; it does not
verify that a real OBJ viewer accepts the file (none is available
here, same caveat as the USD/PLY exporters). Geometry materials
(v0.38) additionally check the sibling .mtl and usemtl assignment
against the numeric material table / face slots.

Run: python3 tests/test_export_obj.py
"""
import math
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from preview_geometry import parse_geometry_output  # noqa: E402


def run_tool(args):
    return subprocess.run([sys.executable] + args,
                          capture_output=True, text=True, cwd=ROOT)


def numeric_geometry(scene):
    exe = os.path.join(ROOT, "build", "test_obj_scene")
    r = run_tool([os.path.join(ROOT, "dcc.py"), "build", scene,
                  "-o", exe])
    assert r.returncode == 0, r.stderr
    r = subprocess.run([exe], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return parse_geometry_output(r.stdout)


def parse_obj(path):
    """Returns [(group_name, verts, normals, faces)] with faces as
    0-based indices local to the group. mtllib/usemtl lines are
    collected into the module-level LAST_MTL / LAST_USEMTL for the
    material test."""
    global LAST_MTL, LAST_USEMTL
    LAST_MTL, LAST_USEMTL = None, []
    groups = []
    verts, normals = [], []
    current = None
    with open(path) as f:
        for line in f:
            parts = line.split()
            if not parts or parts[0] == "#":
                continue
            if parts[0] == "mtllib":
                LAST_MTL = parts[1]
            elif parts[0] == "usemtl":
                LAST_USEMTL.append(parts[1])
            elif parts[0] == "o":
                current = (parts[1], [], [], [])
                groups.append(current)
            elif parts[0] == "v":
                v = tuple(float(x) for x in parts[1:4])
                verts.append(v)
                current[1].append(v)
            elif parts[0] == "vn":
                n = tuple(float(x) for x in parts[1:4])
                normals.append(n)
                current[2].append(n)
            elif parts[0] == "f":
                face = []
                for tok in parts[1:]:
                    v_idx, _, n_idx = tok.partition("//")
                    assert v_idx == n_idx, tok
                    face.append(int(v_idx) - 1)
                current[3].append(tuple(face))
            else:
                raise AssertionError(f"unparsed OBJ line: {line!r}")
    # faces carry global indices; localize per group
    result = []
    offset = 0
    for name, gverts, gnormals, gfaces in groups:
        local = [tuple(i - offset for i in face) for face in gfaces]
        for face in local:
            assert all(0 <= i < len(gverts) for i in face), face
        result.append((name, gverts, gnormals, local))
        offset += len(gverts)
    assert offset == len(verts) == len(normals)
    return result


def close(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=1e-5)


def test_geometry_example():
    scene = os.path.join(ROOT, "examples", "geometry.scene")
    numeric = numeric_geometry(scene)
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "geometry.obj")
        r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                      scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        groups = parse_obj(out)
    assert len(groups) == len(numeric), (len(groups), len(numeric))
    for (gname, gverts, gnormals, gfaces), geo \
            in zip(groups, numeric):
        name, verts, faces = geo[0], geo[1], geo[2]
        assert gname == (name or "unnamed"), (gname, name)
        assert len(gverts) == len(verts)
        assert gfaces == [tuple(f) for f in faces]
        for got, exp in zip(gverts, verts):
            assert all(close(g, e) for g, e in zip(got, exp)), \
                (gname, got, exp)
        for n in gnormals:
            length = math.sqrt(sum(c * c for c in n))
            assert close(length, 1.0), (gname, n)
    total_v = sum(len(geo[1]) for geo in numeric)
    total_f = sum(len(geo[2]) for geo in numeric)
    print(f"  geometry example: {len(groups)} groups, "
          f"{total_v} vertices, {total_f} faces match numeric")


def test_errors():
    r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                  os.path.join(ROOT, "examples", "nope.scene")])
    assert r.returncode == 2 and "not found" in r.stderr, r.stderr
    chair = os.path.join(ROOT, "examples", "chair.scene")
    r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                  chair, "--bogus"])
    assert r.returncode == 2 and "unknown option" in r.stderr, r.stderr
    with tempfile.TemporaryDirectory() as td:
        scene = os.path.join(td, "fail.scene")
        out = os.path.join(td, "fail.obj")
        with open(scene, "w") as f:
            f.write('scene {\n'
                    '  geometry "box" '
                    'geometry_box(vec3(1.0, 1.0, 1.0));\n'
                    '  assert "nope" 1.0 == 2.0;\n}\n')
        r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                      scene, "-o", out])
        assert r.returncode != 0, r.stdout + r.stderr
        assert not os.path.exists(out), \
            "output written despite assert failure"
    print("  error cases ok (missing file, unknown opt, assert fail)")


def test_geometry_materials():
    """v0.38: .mtl written beside the OBJ, usemtl per material run,
    Kd/d/Pr match the numeric material table."""
    scene = os.path.join(ROOT, "examples",
                         "geometry_materials.scene")
    numeric = numeric_geometry(scene)
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "gm.obj")
        r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                      scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        parse_obj(out)
        assert LAST_MTL == "gm.mtl", LAST_MTL
        with open(os.path.join(td, "gm.mtl")) as f:
            mtl = f.read()
    # distinct materials across the numeric output
    distinct = []
    for geo in numeric:
        for mat in geo[3]:
            if mat not in distinct:
                distinct.append(mat)
    assert mtl.count("newmtl mat_") == len(distinct) + 1, mtl
    for mat in distinct:
        kd = "Kd " + " ".join("%.9g" % c for c in mat[:3])
        assert kd in mtl, (kd, mtl)
        assert "d %.9g" % mat[3] in mtl, mtl
        assert "Pr %.9g" % mat[4] in mtl, mtl
    # every distinct material is used; unmaterialed faces (the
    # pedestal) switch to mat_none
    for i in range(len(distinct)):
        assert f"mat_{i}" in LAST_USEMTL, LAST_USEMTL
    assert "mat_none" in LAST_USEMTL, LAST_USEMTL
    # material-free scene: no .mtl, no mtllib
    scene = os.path.join(ROOT, "examples", "geometry.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "g.obj")
        r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                      scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        parse_obj(out)
        assert LAST_MTL is None and not LAST_USEMTL
        assert not os.path.exists(os.path.join(td, "g.mtl"))
    # emissive (v0.57): Ke in the .mtl for the paper lamp;
    # the non-emissive scene above has no Ke
    assert "\nKe " not in mtl, mtl
    scene = os.path.join(ROOT, "examples", "emissive.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "em.obj")
        r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                      scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        with open(os.path.join(td, "em.mtl")) as f:
            mtl = f.read()
    assert "Ke 1.6" in mtl and "0.449999988" in mtl, mtl
    print(f"  geometry materials: {len(distinct)} materials in "
          ".mtl, usemtl runs match, plain scene has no .mtl, "
          "emissive Ke ok")


def test_geometry_paths():
    # v0.75: provenance path groups become OBJ g groups.
    scene = os.path.join(ROOT, "examples", "geometry_paths.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "gp.obj")
        r = run_tool([os.path.join(ROOT, "tools", "export_obj.py"),
                      scene, "-o", out])
        assert r.returncode == 0, r.stdout + r.stderr
        with open(out) as f:
            text = f.read()
    for path in ("room/armchair", "room/table", "room/lamp"):
        assert f"\ng {path}\n" in text, path
    print("  geometry paths: OBJ g groups ok")


def main():
    tests = [test_geometry_example, test_geometry_materials,
             test_errors, test_geometry_paths]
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
