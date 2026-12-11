#!/usr/bin/env python3
"""Isometric mesh preview (PNG) for geometry values (v0.12).

Usage: preview_geometry.py <scene-file> [-o out.png] [--width N]
                           [--time T]

The scene is built and run; its numeric geometry output
(`geometry <name> <vcount> <fcount>` header, then vertex/face
lines) is rendered with flat shading and a per-pixel z-buffer,
colored by geometry name. Normals are derived from the faces
(they are not stored in the geometry value). This is a
verification view: the numeric output remains the source of truth.
"""
import colorsys
import hashlib
import math
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEW = (1.0, 0.85, 1.0)     # camera direction, same as preview_iso.py
LIGHT = (-0.4, 1.0, 0.35)

PALETTE = {
    "vase": (176, 116, 64),
    "vase_tall": (150, 100, 130),
    "vase_squat": (110, 140, 110),
    "ring": (206, 164, 76),
    "column": (170, 170, 180),
    "handrail": (70, 74, 84),
    "tower": (150, 120, 90),
    "pedestal": (130, 130, 140),
    "sphere": (196, 132, 74),
}


def shape_color(name):
    if name in PALETTE:
        return PALETTE[name]
    if name is None:
        return (160, 160, 170)
    h = int(hashlib.md5(name.encode()).hexdigest()[:6], 16) / 0xFFFFFF
    r, g, b = colorsys.hls_to_rgb(h, 0.58, 0.45)
    return (int(r * 255), int(g * 255), int(b * 255))


def project(p):
    """Isometric projection: screen x right, screen y down."""
    x, y, z = p
    return ((x - z) * 0.8660254, (x + z) * 0.5 - y)


def parse_geometry_output(text):
    """Parse geometry blocks from scene stdout.

    Returns a list of (name|None, [(x,y,z)...], [(a,b,c)...]).
    """
    geometries = []
    current = None
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "geometry":
            name = None if parts[1] == "(none)" else parts[1]
            current = (name, [], [])
            geometries.append(current)
            # counts are checked against the lines that follow
            current = (name, current[1], current[2],
                       int(parts[2]), int(parts[3]))
            geometries[-1] = current
        elif parts[0] == "vertex" and current is not None:
            current[1].append(tuple(float(x) for x in parts[1:4]))
        elif parts[0] == "face" and current is not None:
            current[2].append(tuple(int(x) for x in parts[1:4]))
    result = []
    for name, verts, faces, vcount, fcount in geometries:
        if len(verts) != vcount or len(faces) != fcount:
            raise ValueError(
                f"geometry {name!r}: header says {vcount} vertices / "
                f"{fcount} faces, got {len(verts)} / {len(faces)}")
        result.append((name, verts, faces))
    return result


def run_scene(scene, time=None):
    exe = os.path.join(ROOT, "build", "preview_geometry_scene")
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
    return parse_geometry_output(r.stdout)


def normalize(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def collect_triangles(geometries):
    """(screen pts, vertex depths, rgb) per front-facing triangle."""
    view = normalize(VIEW)
    light = normalize(LIGHT)
    tris = []
    for name, verts, faces in geometries:
        base = shape_color(name)
        for face in faces:
            pts = [verts[i] for i in face]
            e1 = tuple(pts[1][k] - pts[0][k] for k in range(3))
            e2 = tuple(pts[2][k] - pts[0][k] for k in range(3))
            n = (e1[1] * e2[2] - e1[2] * e2[1],
                 e1[2] * e2[0] - e1[0] * e2[2],
                 e1[0] * e2[1] - e1[1] * e2[0])
            if sum(n[k] * view[k] for k in range(3)) <= 0:
                continue  # back face
            nn = normalize(n)
            shade = 0.45 + 0.55 * max(
                0.0, sum(nn[k] * light[k] for k in range(3)))
            rgb = tuple(min(255, int(c * shade)) for c in base)
            depths = [sum(p[k] * view[k] for k in range(3))
                      for p in pts]
            tris.append(([project(p) for p in pts], depths, rgb))
    return tris


def ground_grid(geometries):
    verts = [v for _, vs, _ in geometries for v in vs]
    xs = [v[0] for v in verts]
    zs = [v[2] for v in verts]
    lo_x, hi_x = math.floor(min(xs)), math.ceil(max(xs))
    lo_z, hi_z = math.floor(min(zs)), math.ceil(max(zs))
    lines = []
    for x in range(lo_x, hi_x + 1):
        lines.append([project((x, 0, lo_z)), project((x, 0, hi_z))])
    for z in range(lo_z, hi_z + 1):
        lines.append([project((lo_x, 0, z)), project((hi_x, 0, z))])
    return lines


def render(geometries, width):
    """Returns a PIL Image: flat-shaded triangles, z-buffered."""
    import numpy as np
    from PIL import Image, ImageDraw

    tris = collect_triangles(geometries)
    grid = ground_grid(geometries)
    pts = [p for tri, _, _ in tris for p in tri]
    pts += [p for line in grid for p in line]
    minx = min(p[0] for p in pts)
    maxx = max(p[0] for p in pts)
    miny = min(p[1] for p in pts)
    maxy = max(p[1] for p in pts)
    pad = 24
    scale = (width - 2 * pad) / max(maxx - minx, 1e-6)
    height = int((maxy - miny) * scale + 2 * pad)

    def px(p):
        return ((p[0] - minx) * scale + pad,
                (p[1] - miny) * scale + pad)

    ss = 2  # supersampling, downscaled at the end
    w, h = width * ss, height * ss
    img = Image.new("RGB", (w, h), (24, 26, 30))
    d = ImageDraw.Draw(img)
    for line in grid:
        d.line([tuple(c * ss for c in px(line[0])),
                tuple(c * ss for c in px(line[1]))],
               fill=(44, 47, 54), width=ss)
    color = np.asarray(img).astype(np.uint8).copy()
    zbuf = np.full((h, w), -np.inf, dtype=np.float64)

    for tri, depths, rgb in tris:
        spts = [tuple(c * ss for c in px(p)) for p in tri]
        (x0, y0), (x1, y1), (x2, y2) = spts
        den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(den) < 1e-12:
            continue
        lo_x = max(0, int(math.floor(min(x0, x1, x2))))
        hi_x = min(w - 1, int(math.ceil(max(x0, x1, x2))))
        lo_y = max(0, int(math.floor(min(y0, y1, y2))))
        hi_y = min(h - 1, int(math.ceil(max(y0, y1, y2))))
        if lo_x > hi_x or lo_y > hi_y:
            continue
        xs = np.arange(lo_x, hi_x + 1, dtype=np.float64)[None, :]
        ys = np.arange(lo_y, hi_y + 1, dtype=np.float64)[:, None]
        a = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / den
        b = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / den
        c = 1.0 - a - b
        inside = (a >= -1e-9) & (b >= -1e-9) & (c >= -1e-9)
        if not inside.any():
            continue
        depth = a * depths[0] + b * depths[1] + c * depths[2]
        region = zbuf[lo_y:hi_y + 1, lo_x:hi_x + 1]
        win = inside & (depth > region)
        if not win.any():
            continue
        region[win] = depth[win]
        patch = color[lo_y:hi_y + 1, lo_x:hi_x + 1]
        patch[win] = rgb

    img = Image.fromarray(color)
    return img.resize((width, height), Image.LANCZOS)


USAGE = ("usage: preview_geometry.py <scene-file> [-o out.png] "
         "[--width N] [--time T]")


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

    known = {"-o", "--width", "--time"}
    for tok in rest:
        if tok.startswith("-") and tok not in known:
            print(f"error: unknown option {tok}\n{USAGE}",
                  file=sys.stderr)
            return 2
    out = opt_value("-o")
    if out is None:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + "_geometry.png")
    width = int(opt_value("--width") or 1200)
    time = opt_value("--time")
    geometries = run_scene(scene, float(time) if time else None)
    if not geometries:
        print("error: scene emitted no geometry", file=sys.stderr)
        return 1
    img = render(geometries, width)
    img.save(out)
    total_v = sum(len(v) for _, v, _ in geometries)
    total_f = sum(len(f) for _, _, f in geometries)
    print(f"wrote {out} ({len(geometries)} geometries, "
          f"{total_v} vertices, {total_f} faces)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
