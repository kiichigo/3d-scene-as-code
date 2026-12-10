#!/usr/bin/env python3
"""Export evaluated Gaussian splats to a 3DGS-style PLY file.

Usage: export_ply.py <scene-file> [-o out.ply] [--time T] [--ascii]

The scene is built and run; its numeric `splat` output lines
(position, covariance, opacity, color -- the source of truth) are
converted to the storage conventions of the original 3D Gaussian
Splatting implementation:

  x y z                     position
  nx ny nz                  0 (unused by 3DGS, kept for format parity)
  f_dc_0 f_dc_1 f_dc_2      SH degree-0 color: (color - 0.5) / SH_C0
  opacity                   logit(opacity), clamped to [1e-6, 1-1e-6]
  scale_0 scale_1 scale_2   log(sigma), sigma from the covariance
                            eigendecomposition, descending
  rot_0 rot_1 rot_2 rot_3   rotation quaternion (w, x, y, z) of the
                            eigenvector frame, sign canonicalized w >= 0

Default output is binary_little_endian float32 (the 3DGS standard);
--ascii writes the same properties as text for inspection. Only
degree-0 spherical harmonics are written (no f_rest_* properties):
our color has no view dependence to store.

No 3DGS viewer/renderer is available here, so "opens in a real
viewer" is not verified; the property names/order and the
logit/log/DC conversions follow the format knowledge recorded in
DESIGN.md. What is verified (tests/test_export_ply.py) is that the
PLY parses back to the numeric splat output.
"""
import math
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SH_C0 = 0.28209479177387814
PROPERTIES = ["x", "y", "z", "nx", "ny", "nz",
              "f_dc_0", "f_dc_1", "f_dc_2", "opacity",
              "scale_0", "scale_1", "scale_2",
              "rot_0", "rot_1", "rot_2", "rot_3"]


def run_scene(scene, time=None):
    exe = os.path.join(ROOT, "build", "export_ply_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(1)
    args = [exe] + (["--time", str(time)] if time is not None else [])
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        # Do not silently export a scene whose own asserts failed
        # (same rule as tools/export_usd.py).
        print(r.stdout, r.stderr, file=sys.stderr)
        print("error: scene exited nonzero (assert failure?); "
              "not exporting", file=sys.stderr)
        raise SystemExit(1)
    splats = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if parts and parts[0] == "splat":
            vals = [float(x) for x in parts[1:]]
            assert len(vals) == 13, f"bad splat line: {line!r}"
            splats.append(vals)
    return splats


def quat_from_matrix(R):
    """Rotation matrix (3x3, columns are axes) -> quaternion (w,x,y,z)."""
    import numpy as np
    tr = R[0, 0] + R[1, 1] + R[2, 2]
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        q = [0.25 * s, (R[2, 1] - R[1, 2]) / s,
             (R[0, 2] - R[2, 0]) / s, (R[1, 0] - R[0, 1]) / s]
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = math.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2
        q = [(R[2, 1] - R[1, 2]) / s, 0.25 * s,
             (R[0, 1] + R[1, 0]) / s, (R[0, 2] + R[2, 0]) / s]
    elif R[1, 1] > R[2, 2]:
        s = math.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2
        q = [(R[0, 2] - R[2, 0]) / s, (R[0, 1] + R[1, 0]) / s,
             0.25 * s, (R[1, 2] + R[2, 1]) / s]
    else:
        s = math.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2
        q = [(R[1, 0] - R[0, 1]) / s, (R[0, 2] + R[2, 0]) / s,
             (R[1, 2] + R[2, 1]) / s, 0.25 * s]
    q = np.array(q, dtype=np.float64)
    q /= np.linalg.norm(q)
    if q[0] < 0:
        q = -q
    return q


def splat_to_ply_row(s):
    """13-float numeric splat -> 17-float PLY property row."""
    import numpy as np
    pos = s[0:3]
    xx, xy, xz, yy, yz, zz = s[3:9]
    cov = np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]])
    eigval, eigvec = np.linalg.eigh(cov)  # ascending
    order = np.argsort(eigval)[::-1]      # descending sigma
    eigval = eigval[order]
    R = eigvec[:, order]
    if np.linalg.det(R) < 0:
        R[:, 2] = -R[:, 2]  # proper rotation; covariance unchanged
    sigma = np.sqrt(np.maximum(eigval, 0.0))
    scale = np.log(np.maximum(sigma, 1e-7))
    quat = quat_from_matrix(R)
    opacity = min(max(s[9], 1e-6), 1.0 - 1e-6)
    logit = math.log(opacity / (1.0 - opacity))
    f_dc = [(c - 0.5) / SH_C0 for c in s[10:13]]
    return (list(pos) + [0.0, 0.0, 0.0] + f_dc + [logit]
            + list(scale) + list(quat))


def build_ply(splats, ascii_mode=False):
    rows = [splat_to_ply_row(s) for s in splats]
    fmt = "ascii" if ascii_mode else "binary_little_endian"
    header = ["ply", f"format {fmt} 1.0",
              f"element vertex {len(rows)}"]
    header += [f"property float {name}" for name in PROPERTIES]
    header.append("end_header")
    head = ("\n".join(header) + "\n").encode("ascii")
    if ascii_mode:
        body = "".join(
            " ".join("%.9g" % v for v in row) + "\n" for row in rows)
        return head + body.encode("ascii")
    import numpy as np
    data = np.array(rows, dtype="<f4") if rows else np.zeros((0, 17), "<f4")
    return head + data.tobytes()


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print("usage: export_ply.py <scene-file> [-o out.ply] "
              "[--time T] [--ascii]", file=sys.stderr)
        return 0 if len(argv) >= 2 else 2
    scene = argv[1]
    if not os.path.exists(scene):
        print(f"error: scene file not found: {scene}", file=sys.stderr)
        return 2
    known = {"-o", "--time", "--ascii"}
    i = 2
    while i < len(argv):
        if argv[i] not in known:
            print(f"error: unknown option {argv[i]}", file=sys.stderr)
            return 2
        i += 1 if argv[i] == "--ascii" else 2
    time = argv[argv.index("--time") + 1] if "--time" in argv else None
    if "-o" in argv:
        out = argv[argv.index("-o") + 1]
    else:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + ".ply")
    splats = run_scene(scene, time)
    if not splats:
        print("warning: no splats in scene output; writing empty PLY",
              file=sys.stderr)
    with open(out, "wb") as f:
        f.write(build_ply(splats, ascii_mode="--ascii" in argv))
    print(f"wrote {out} ({len(splats)} splats)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
