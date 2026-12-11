#!/usr/bin/env python3
"""Isometric Gaussian-splat preview (PNG).

Usage: preview_splats.py <scene-file> [-o out.png] [--width N]
                         [--time T]

The scene is built and run; its numeric `splat` output lines
(position, covariance, opacity, color) are rendered as projected
2D Gaussians: covariance projected through the isometric camera
(Sigma2 = J Sigma J^T), depth-sorted far-to-near, alpha-blended
over the background with a 3-sigma cutoff. This is a verification
view: the numeric splat output remains the source of truth.

Approximations vs a real 3DGS renderer: orthographic isometric
camera (no perspective), no spherical-harmonics view dependence
(color is the DC term), per-splat depth sort only.
"""
import math
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import time_report  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEW = (1.0, 0.85, 1.0)  # camera direction, same as preview_iso.py


def project(p):
    """Isometric projection: screen x right, screen y down."""
    x, y, z = p
    return ((x - z) * 0.8660254, (x + z) * 0.5 - y)


# Jacobian of project(): rows are the screen axes in world coords.
JACOBIAN = ((0.8660254, 0.0, -0.8660254), (0.5, -1.0, 0.5))


def run_scene(scene, time=None):
    exe = os.path.join(ROOT, "build", "preview_splats_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(1)
    args = [exe] + (["--time", str(time)] if time is not None else [])
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        print("warning: scene exited nonzero (assert failure?); "
              "previewing its output anyway", file=sys.stderr)
    splats = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if parts and parts[0] == "splat":
            vals = [float(x) for x in parts[1:]]
            assert len(vals) == 13, f"bad splat line: {line!r}"
            splats.append(vals)
    return splats


def render(splats, width):
    """splats: list of 13-float rows. Returns a PIL Image."""
    import numpy as np
    from PIL import Image, ImageDraw

    pos = np.array([s[0:3] for s in splats], dtype=np.float64)
    cov = np.zeros((len(splats), 3, 3))
    for i, s in enumerate(splats):
        xx, xy, xz, yy, yz, zz = s[3:9]
        cov[i] = [[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]]
    opacity = np.array([s[9] for s in splats])
    color = np.array([s[10:13] for s in splats], dtype=np.float64)

    J = np.array(JACOBIAN)
    centers = pos @ J.T                      # (n, 2) screen coords
    cov2 = J @ cov @ J.T                     # (n, 2, 2)
    # 3-sigma screen radius per splat, for layout and raster bounds
    eig = np.linalg.eigvalsh(cov2)[:, -1]
    radius = 3.0 * np.sqrt(np.maximum(eig, 0.0))

    pad = 24
    minx = float(np.min(centers[:, 0] - radius))
    maxx = float(np.max(centers[:, 0] + radius))
    miny = float(np.min(centers[:, 1] - radius))
    maxy = float(np.max(centers[:, 1] + radius))
    # keep the ground plane (y=0) in frame when splats float above it
    miny = min(miny, project((0.0, 0.0, 0.0))[1])
    scale = (width - 2 * pad) / max(maxx - minx, 1e-6)
    height = int((maxy - miny) * scale + 2 * pad)

    def px(p):
        return ((p[0] - minx) * scale + pad, (p[1] - miny) * scale + pad)

    img = Image.new("RGB", (width, height), (24, 26, 30))
    d = ImageDraw.Draw(img)
    lo_x = math.floor(float(np.min(pos[:, 0])))
    hi_x = math.ceil(float(np.max(pos[:, 0])))
    lo_z = math.floor(float(np.min(pos[:, 2])))
    hi_z = math.ceil(float(np.max(pos[:, 2])))
    for x in range(lo_x, hi_x + 1):
        d.line([px(project((x, 0, lo_z))), px(project((x, 0, hi_z)))],
               fill=(44, 47, 54), width=1)
    for z in range(lo_z, hi_z + 1):
        d.line([px(project((lo_x, 0, z))), px(project((hi_x, 0, z)))],
               fill=(44, 47, 54), width=1)
    canvas = np.asarray(img).astype(np.float64) / 255.0

    view = np.array(VIEW)
    view = view / np.linalg.norm(view)
    depth = pos @ view
    order = np.argsort(depth)  # far first, alpha-blend over
    # regularize projected covariance by ~1 pixel to avoid singular
    # edge-on discs aliasing into lines
    reg = (1.0 / scale) ** 2
    for idx in order:
        cx, cy = px(centers[idx])
        r_px = radius[idx] * scale
        lo_x = max(0, int(math.floor(cx - r_px)))
        hi_x = min(width - 1, int(math.ceil(cx + r_px)))
        lo_y = max(0, int(math.floor(cy - r_px)))
        hi_y = min(height - 1, int(math.ceil(cy + r_px)))
        if lo_x > hi_x or lo_y > hi_y:
            continue
        c2 = cov2[idx] * scale * scale + reg * np.eye(2)
        det = c2[0, 0] * c2[1, 1] - c2[0, 1] * c2[1, 0]
        if det <= 0:
            continue
        inv = np.array([[c2[1, 1], -c2[0, 1]],
                        [-c2[1, 0], c2[0, 0]]]) / det
        xs = np.arange(lo_x, hi_x + 1, dtype=np.float64)[None, :] - cx
        ys = np.arange(lo_y, hi_y + 1, dtype=np.float64)[:, None] - cy
        q = (inv[0, 0] * xs * xs + 2.0 * inv[0, 1] * xs * ys
             + inv[1, 1] * ys * ys)
        alpha = opacity[idx] * np.exp(-0.5 * q)
        alpha[q > 9.0] = 0.0  # 3-sigma cutoff
        if not alpha.any():
            continue
        region = canvas[lo_y:hi_y + 1, lo_x:hi_x + 1]
        a = alpha[:, :, None]
        canvas[lo_y:hi_y + 1, lo_x:hi_x + 1] = (
            a * color[idx] + (1.0 - a) * region)
    out = np.clip(canvas * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return Image.fromarray(out, "RGB")


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print("usage: preview_splats.py <scene-file> [-o out.png] "
              "[--width N] [--time T] [--time-budget SECONDS]",
              file=sys.stderr)
        return 0 if len(argv) >= 2 else 2
    try:
        budget, argv = time_report.extract_budget(argv)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    timer = time_report.Timer()
    scene = argv[1]
    if not os.path.exists(scene):
        print(f"error: scene file not found: {scene}", file=sys.stderr)
        return 2
    width = int(argv[argv.index("--width") + 1]) if "--width" in argv else 1200
    time = argv[argv.index("--time") + 1] if "--time" in argv else None
    if "-o" in argv:
        out = argv[argv.index("-o") + 1]
    else:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + "_splats.png")
    splats = run_scene(scene, time)
    timer.mark("scene_eval")
    if not splats:
        print("no splats in scene output", file=sys.stderr)
        return 1
    img = render(splats, width)
    img.save(out)
    print(f"wrote {out} ({len(splats)} splats)")
    timer.mark("draw")
    time_report.emit("preview_splats", timer.phases, budget,
                     extra={"splats": len(splats)})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
