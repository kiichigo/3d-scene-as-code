#!/usr/bin/env python3
"""Tests for tools/export_ply.py (3DGS PLY export, v0.10).

The generated PLY is parsed back and compared against the numeric
splat output of the same scene (the source of truth): header and
property order, vertex count, positions, opacity (logit), color
(SH DC), and covariance reconstructed from scale + rotation
quaternion must agree. This verifies our conversion and file
structure; it does not verify that a real 3DGS viewer accepts the
file (none is available here).

Run: python3 tests/test_export_ply.py
"""
import math
import os
import subprocess
import sys
import tempfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SH_C0 = 0.28209479177387814
PROPERTIES = ["x", "y", "z", "nx", "ny", "nz",
              "f_dc_0", "f_dc_1", "f_dc_2", "opacity",
              "scale_0", "scale_1", "scale_2",
              "rot_0", "rot_1", "rot_2", "rot_3"]


def run_tool(args):
    return subprocess.run([sys.executable] + args,
                          capture_output=True, text=True, cwd=ROOT)


def numeric_splats(scene):
    exe = os.path.join(ROOT, "build", "test_ply_scene")
    r = run_tool([os.path.join(ROOT, "dcc.py"), "build", scene,
                  "-o", exe])
    assert r.returncode == 0, r.stderr
    r = subprocess.run([exe], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return [[float(x) for x in line.split()[1:]]
            for line in r.stdout.splitlines()
            if line.startswith("splat ")]


def parse_ply(path):
    with open(path, "rb") as f:
        data = f.read()
    head, _, body = data.partition(b"end_header\n")
    lines = head.decode("ascii").splitlines()
    assert lines[0] == "ply", lines
    fmt = lines[1]
    assert fmt in ("format binary_little_endian 1.0",
                   "format ascii 1.0"), fmt
    count = None
    props = []
    for line in lines[2:]:
        parts = line.split()
        if parts[:2] == ["element", "vertex"]:
            count = int(parts[2])
        elif parts[:2] == ["property", "float"]:
            props.append(parts[2])
    assert props == PROPERTIES, props
    if fmt.startswith("format binary"):
        assert len(body) == count * 17 * 4, (len(body), count)
        rows = np.frombuffer(body, dtype="<f4").reshape(count, 17)
    else:
        rows = np.array([[float(x) for x in line.split()]
                         for line in body.decode("ascii").splitlines()
                         if line.strip()], dtype=np.float64)
        assert rows.shape == (count, 17), rows.shape
    return rows.astype(np.float64)


def quat_to_matrix(q):
    w, x, y, z = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w),
         2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z),
         2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w),
         1 - 2 * (x * x + y * y)]])


def check_roundtrip(scene, out, ascii_mode=False):
    args = [os.path.join(ROOT, "tools", "export_ply.py"), scene,
            "-o", out] + (["--ascii"] if ascii_mode else [])
    r = run_tool(args)
    assert r.returncode == 0, r.stdout + r.stderr
    splats = numeric_splats(scene)
    rows = parse_ply(out)
    assert len(rows) == len(splats), (len(rows), len(splats))
    for s, row in zip(splats, rows):
        assert np.allclose(row[0:3], s[0:3], atol=1e-6), (row, s)
        assert np.allclose(row[3:6], 0.0), row  # normals
        color = row[6:9] * SH_C0 + 0.5
        assert np.allclose(color, s[10:13], atol=1e-6), (color, s)
        opacity = 1.0 / (1.0 + math.exp(-row[9]))
        assert math.isclose(opacity, s[9], abs_tol=1e-6), (opacity, s)
        scale = np.exp(row[10:13])
        assert scale[0] >= scale[1] >= scale[2], scale  # descending
        quat = row[13:17]
        assert math.isclose(np.linalg.norm(quat), 1.0, abs_tol=1e-6)
        assert quat[0] >= 0, quat  # canonical sign
        R = quat_to_matrix(quat)
        cov = R @ np.diag(scale ** 2) @ R.T
        xx, xy, xz, yy, yz, zz = s[3:9]
        want = np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]])
        assert np.allclose(cov, want, atol=1e-6), (cov, want)
    return len(splats)


def main():
    passed = 0
    with tempfile.TemporaryDirectory() as td:
        # example scene, binary + ascii
        n = check_roundtrip("examples/splats.scene",
                            os.path.join(td, "splats.ply"))
        print(f"PASS example binary roundtrip ({n} splats)")
        passed += 1
        n = check_roundtrip("examples/splats.scene",
                            os.path.join(td, "splats_ascii.ply"),
                            ascii_mode=True)
        print(f"PASS example ascii roundtrip ({n} splats)")
        passed += 1

        # anisotropic rotated splat: covariance reconstruction is the
        # interesting part (scale order + quaternion frame)
        scene = os.path.join(td, "one.scene")
        with open(scene, "w") as f:
            f.write("""scene {
  splats splats_one(vec3(1.0, 2.0, 3.0), vec3(0.3, 0.05, 0.12),
                    mat4_rotation_y(0.7) * mat4_rotation_z(-0.4),
                    0.35, vec3(0.9, 0.4, 0.1));
}
""")
        check_roundtrip(scene, os.path.join(td, "one.ply"))
        print("PASS rotated anisotropic roundtrip")
        passed += 1

        # error cases
        r = run_tool([os.path.join(ROOT, "tools", "export_ply.py"),
                      "examples/no_such.scene"])
        assert r.returncode == 2 and "not found" in r.stderr, r.stderr
        r = run_tool([os.path.join(ROOT, "tools", "export_ply.py"),
                      "examples/splats.scene", "--bogus"])
        assert r.returncode == 2 and "unknown option" in r.stderr, r.stderr
        print("PASS missing file / unknown option")
        passed += 1

        # assert failure: refuse to export, write nothing
        bad = os.path.join(td, "bad.scene")
        with open(bad, "w") as f:
            f.write("""scene {
  splats splats_one(vec3(0.0), vec3(0.1), mat4_identity(),
                    0.5, vec3(1.0));
  assert "boom" 1.0 == 2.0;
}
""")
        out = os.path.join(td, "bad.ply")
        r = run_tool([os.path.join(ROOT, "tools", "export_ply.py"),
                      bad, "-o", out])
        assert r.returncode == 1 and not os.path.exists(out), \
            (r.returncode, r.stdout, r.stderr)
        print("PASS assert failure refuses export")
        passed += 1

        # empty splat set: warning + valid empty PLY
        empty = os.path.join(td, "empty.scene")
        with open(empty, "w") as f:
            f.write("scene { splats splats_empty(); }\n")
        out = os.path.join(td, "empty.ply")
        r = run_tool([os.path.join(ROOT, "tools", "export_ply.py"),
                      empty, "-o", out])
        assert r.returncode == 0 and "warning" in r.stderr, r.stderr
        rows = parse_ply(out)
        assert len(rows) == 0
        print("PASS empty splat set")
        passed += 1

    print(f"\n{passed} passed, 0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
