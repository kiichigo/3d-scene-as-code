#!/usr/bin/env python3
"""Isometric mesh preview (PNG) for geometry values (v0.12).

Usage: preview_geometry.py <scene-file> [-o out.png] [--width N]
                           [--time T]

The scene is built and run; its numeric geometry output
(`geometry <name> <vcount> <fcount>` header, then vertex/face
lines) is rendered with flat shading and a per-pixel z-buffer,
colored by geometry name -- or by explicit per-face material
(v0.38: `geometry_material` table lines + material slot on face
lines; transparent faces blend far-to-near over the opaque
z-buffer). Instanced blocks (v0.98) expand to one mesh per
element (v1.14): bound elements draw the prototype under the
element matrix with bake-semantics materials, unbound elements
draw as the unit box, empty prototypes suppress the element --
the same expansion as preview_iso, so an instanced-only scene
previews here too. Normals are derived from the faces (they are not
stored in the geometry value). This is a verification view: the
numeric output remains the source of truth.
"""
import colorsys
import hashlib
import math
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import time_report  # noqa: E402
from export_usd import (parse_instanced_block,  # noqa: E402
                        prototype_face_materials)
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


def linear_to_srgb255(color):
    """Linear RGB (0..1) -> sRGB bytes, for material colors."""
    out = []
    for c in color:
        c = min(max(c, 0.0), 1.0)
        sr = c * 12.92 if c <= 0.0031308 else \
            1.055 * c ** (1.0 / 2.4) - 0.055
        out.append(int(round(sr * 255)))
    return tuple(out)


# unit box for unbound instanced elements (bake semantics)
_BOX_CORNERS = [(x, y, z) for x in (-0.5, 0.5) for y in (-0.5, 0.5)
                for z in (-0.5, 0.5)]
_BOX_FACES = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5),
              (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6),
              (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]


def _transform(m, p):
    x, y, z = p
    return (m[0] * x + m[4] * y + m[8] * z + m[12],
            m[1] * x + m[5] * y + m[9] * z + m[13],
            m[2] * x + m[6] * y + m[10] * z + m[14])


def _expand_instanced(group):
    """One internal geometry entry per instanced element
    (v1.14), in the list shape parse_geometry_output builds:
    bound elements expand the prototype (mirror winding flip,
    bake-semantics face materials deduplicated into a table),
    unbound elements become the unit box, empty prototypes
    suppress the element."""
    out = []
    for name, m, mat in group["elements"]:
        kind = name.rsplit("/", 1)[-1] if name else None
        geo = group["prototypes"].get(kind) if kind else None
        mirror = (m[0] * (m[5] * m[10] - m[6] * m[9])
                  - m[4] * (m[1] * m[10] - m[2] * m[9])
                  + m[8] * (m[1] * m[6] - m[2] * m[5])) < 0
        if geo is None:
            verts = [_transform(m, c) for c in _BOX_CORNERS]
            faces = [f[::-1] if mirror else f for f in _BOX_FACES]
            materials = [mat] if mat is not None else []
            face_mats = [0 if mat is not None else -1] * len(faces)
            paths, face_paths = [], [-1] * len(faces)
        else:
            if not geo[2]:
                continue  # empty prototype: suppressed
            verts = [_transform(m, v) for v in geo[1]]
            faces = [f[::-1] if mirror else f for f in geo[2]]
            materials = []
            face_mats = []
            for eff in prototype_face_materials(geo, mat):
                if eff is None:
                    face_mats.append(-1)
                elif eff in materials:
                    face_mats.append(materials.index(eff))
                else:
                    materials.append(eff)
                    face_mats.append(len(materials) - 1)
            paths = geo[6] if len(geo) > 6 else []
            face_paths = geo[7] if len(geo) > 7 else [-1] * len(faces)
        out.append([kind, verts, faces, materials, face_mats,
                    len(verts), len(faces), [], paths, face_paths])
    return out


def parse_geometry_output(text):
    """Parse geometry blocks from scene stdout.

    Returns a list of (name|None, [(x,y,z)...], [(a,b,c)...],
    materials, face_materials, uvs, paths, face_paths):
    materials is the material table
    [(r,g,b,opacity,roughness)...] (linear RGB, v0.38; empty
    when the mesh carries none), face_materials the per-face
    slot index (-1 = no material, name coloring), uvs the
    per-vertex (u, v) list or None when the geometry carries
    no UV attribute (v0.72), and paths / face_paths the
    provenance-path table and per-face group slot (v0.75;
    empty / -1 when the mesh carries no paths).
    """
    geometries = []
    current = None
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "instanced":
            group, i = parse_instanced_block(lines, i - 1)
            geometries.extend(_expand_instanced(group))
            current = None
        elif parts[0] == "geometry":
            name = None if parts[1] == "(none)" else parts[1]
            # counts are checked against the lines that follow
            current = [name, [], [], [], [], int(parts[2]),
                       int(parts[3]), [], [], []]
            geometries.append(current)
        elif parts[0] == "geometry_material" and current is not None:
            current[3].append(tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)))
        elif parts[0] == "geometry_path" and current is not None:
            current[8].append(parts[1])
        elif parts[0] == "vertex" and current is not None:
            current[1].append(tuple(float(x) for x in parts[1:4]))
            if len(parts) >= 6:
                current[7].append((float(parts[4]),
                                   float(parts[5])))
        elif parts[0] == "face" and current is not None:
            current[2].append(tuple(int(x) for x in parts[1:4]))
            current[4].append(int(parts[4]) if len(parts) > 4 else -1)
            current[9].append(int(parts[5]) if len(parts) > 5 else -1)
    result = []
    for name, verts, faces, materials, face_mats, vcount, fcount, \
            uvs, paths, face_paths in geometries:
        if len(verts) != vcount or len(faces) != fcount:
            raise ValueError(
                f"geometry {name!r}: header says {vcount} vertices / "
                f"{fcount} faces, got {len(verts)} / {len(faces)}")
        if uvs and len(uvs) != vcount:
            raise ValueError(
                f"geometry {name!r}: {len(uvs)} UV pairs for "
                f"{vcount} vertices")
        result.append((name, verts, faces, materials, face_mats,
                       uvs or None, paths, face_paths))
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
    """(screen pts, vertex depths, rgb, alpha) per front-facing
    triangle. Material faces (v0.38) use their material color and
    opacity; other faces the geometry-name color, opaque."""
    view = normalize(VIEW)
    light = normalize(LIGHT)
    tris = []
    for geo in geometries:
        name, verts, faces = geo[0], geo[1], geo[2]
        materials = geo[3] if len(geo) > 3 else []
        face_mats = geo[4] if len(geo) > 4 else [-1] * len(faces)
        name_base = shape_color(name)
        for face, slot in zip(faces, face_mats):
            if 0 <= slot < len(materials):
                mat = materials[slot]
                base = linear_to_srgb255(mat[:3])
                # emissive (v0.57) is not shaded; added below
                glow = linear_to_srgb255(mat[5:8]) \
                    if len(mat) > 5 else (0, 0, 0)
                alpha = mat[3]
            else:
                base = name_base
                glow = (0, 0, 0)
                alpha = 1.0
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
            rgb = tuple(min(255, int(c * shade) + g)
                        for c, g in zip(base, glow))
            depths = [sum(p[k] * view[k] for k in range(3))
                      for p in pts]
            tris.append(([project(p) for p in pts], depths, rgb,
                         alpha))
    return tris


def ground_grid(geometries):
    verts = [v for geo in geometries for v in geo[1]]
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
    pts = [p for tri, _, _, _ in tris for p in tri]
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

    # opaque first (z-buffer), then transparent far-to-near
    # blending where not occluded, without writing depth
    ordered = [t for t in tris if t[3] >= 1.0] + sorted(
        (t for t in tris if t[3] < 1.0),
        key=lambda t: sum(t[1]) / 3.0)
    for tri, depths, rgb, alpha in ordered:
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
        patch = color[lo_y:hi_y + 1, lo_x:hi_x + 1]
        if alpha >= 1.0:
            region[win] = depth[win]
            patch[win] = rgb
        else:
            patch[win] = (patch[win] * (1.0 - alpha)
                          + np.asarray(rgb) * alpha)

    img = Image.fromarray(color)
    return img.resize((width, height), Image.LANCZOS)


USAGE = ("usage: preview_geometry.py <scene-file> [-o out.png] "
         "[--width N] [--time T] [--time-budget SECONDS]")


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(USAGE, file=sys.stderr)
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

    known = {"-o", "--width", "--time", "--time-budget"}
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
    timer.mark("scene_eval")
    if not geometries:
        print("error: scene emitted no geometry", file=sys.stderr)
        return 1
    img = render(geometries, width)
    img.save(out)
    total_v = sum(len(geo[1]) for geo in geometries)
    total_f = sum(len(geo[2]) for geo in geometries)
    print(f"wrote {out} ({len(geometries)} geometries, "
          f"{total_v} vertices, {total_f} faces)")
    timer.mark("draw")
    time_report.emit("preview_geometry", timer.phases, budget,
                     extra={"faces": total_f})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
