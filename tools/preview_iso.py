#!/usr/bin/env python3
"""Isometric box preview of instance placement (SVG or PNG).

Usage: preview_iso.py <scene-file> [-o out.png|out.svg] [--width N]
                      [--hide name,name] [--no-view-notes]

Each instance is drawn as a unit box transformed by its matrix, so part
sets built from scaled boxes (chair, desk, ...) read as solid shapes.
Instanced blocks (v0.98) are expanded to their prototype geometry
(v1.14, like the renderer and the playground): bound elements draw
the prototype triangles under the element matrix with bake-semantics
material resolution (element material overrides every face, or only
the paint-path faces for a partial-paint binding, v1.02; no element
material keeps the prototype face materials; a face with neither
falls back to the shape-name color), mirror elements flip winding,
empty prototypes suppress the element, and unbound elements stay
boxes. Faces are shaded by orientation and colored by shape name,
unless the element carries an explicit material (v0.37: a
"material" line after the instance line), in which case its
linear-RGB color is used and opacity < 1 blends over what is behind
it; emissive (v0.57) is added unshaded on top. PNG output
rasterizes with a per-pixel z-buffer (depth interpolated across each
face), so a large panel cannot paint over small parts in front of it
just because its face center is nearer; SVG output keeps the simpler
painter's-algorithm ordering and can still misorder such overlaps.
This is a verification view: the numeric instance output remains the
source of truth.

Scene view notes (v1.23): view.sun sets the face-shading light
direction and view.sky the background color (flat: the horizon
``bottom`` color, else ``top``). view.camera does not apply --
the isometric projection is the fixed verification view, and
moving it per scene would make previews incomparable. Scenes
without view notes render byte-identically to before;
--no-view-notes ignores the declaration.
"""
import colorsys
import hashlib
import math
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from export_usd import (parse_instanced_block,  # noqa: E402
                        prototype_face_materials)
from view_notes import parse_view_notes, sun_direction  # noqa: E402
import time_report  # noqa: E402

# base colors (RGB 0-255) for known shape names; others get a hashed hue
PALETTE = {
    "seat": (196, 132, 74),
    "leg": (146, 96, 52),
    "back_post": (146, 96, 52),
    "back_slat": (176, 116, 64),
    "stretcher": (126, 84, 46),
    "desk_top": (180, 140, 96),
    "desk_top_walnut": (105, 72, 48),
    "rug": (140, 95, 95),
    "rug_red": (170, 60, 55),
    "wall": (205, 200, 190),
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
    "shoulder": (200, 120, 80),
    "elbow": (120, 180, 120),
    "hand": (120, 140, 220),
}

# unit box corners and faces (outward winding, indices into corners)
CORNERS = [(x, y, z) for x in (-0.5, 0.5) for y in (-0.5, 0.5)
           for z in (-0.5, 0.5)]
# corner index bits: x*4 + y*2 + z  (0=-0.5, 1=+0.5)
FACES = [
    (0, 1, 3, 2),  # -x
    (4, 6, 7, 5),  # +x
    (0, 4, 5, 1),  # -y
    (2, 3, 7, 6),  # +y
    (0, 2, 6, 4),  # -z
    (1, 5, 7, 3),  # +z
]
VIEW = (1.0, 0.85, 1.0)     # camera direction (from scene toward camera)
LIGHT = (-0.4, 1.0, 0.35)


def normalize(v):
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def shape_kind(name):
    """Shape kind of an emitted name: last '/'-separated segment.
    Provenance paths (v0.20, e.g. "room/chair1/leg") color and group
    by kind ("leg"), exactly like unprefixed names."""
    return name.rsplit("/", 1)[-1] if name else name


def shape_color(name):
    name = shape_kind(name)
    if name in PALETTE:
        return PALETTE[name]
    if name is None:
        return (160, 160, 170)
    h = int(hashlib.md5(name.encode()).hexdigest()[:6], 16) / 0xFFFFFF
    r, g, b = colorsys.hls_to_rgb(h, 0.58, 0.45)
    return (int(r * 255), int(g * 255), int(b * 255))


def linear_to_srgb255(color):
    """Linear RGB (0..1, the material color convention) to sRGB
    bytes, matching how the palette colors are authored."""
    out = []
    for c in color:
        c = min(max(c, 0.0), 1.0)
        s = c * 12.92 if c <= 0.0031308 else \
            1.055 * c ** (1.0 / 2.4) - 0.055
        out.append(int(round(s * 255)))
    return tuple(out)


def inst_parts(inst):
    """Instance tuples are (name, m[, material[, prototype]])
    where material is (r, g, b, opacity, roughness, er, eg, eb)
    or None (v0.37; emissive zero-padded when absent, v0.57)
    and prototype is the bound prototype geometry tuple from
    export_usd.parse_instanced_block, or None for a plain /
    unbound element (v1.14)."""
    name = inst[0]
    m = inst[1]
    material = inst[2] if len(inst) > 2 else None
    proto = inst[3] if len(inst) > 3 else None
    return name, m, material, proto


def transform(m, p):
    x, y, z = p
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def project(p):
    """Isometric projection: screen x right, screen y down."""
    x, y, z = p
    return ((x - z) * 0.8660254, (x + z) * 0.5 - y)


def _det3(m):
    return (m[0] * (m[5] * m[10] - m[6] * m[9])
            - m[4] * (m[1] * m[10] - m[2] * m[9])
            + m[8] * (m[1] * m[6] - m[2] * m[5]))


def _material_rgb(material, name):
    """(base rgb, glow rgb, alpha) for an explicit material, or
    the shape-name color when material is None."""
    if material is not None:
        base = linear_to_srgb255(material[:3])
        # emissive (v0.57) is not shaded; added per face below
        glow = linear_to_srgb255(material[5:8]) \
            if len(material) > 5 else (0, 0, 0)
        return base, glow, material[3]
    return shape_color(name), (0, 0, 0), 1.0


def _emit_face(faces, pts, base, glow, alpha, view, light):
    e1 = tuple(pts[1][k] - pts[0][k] for k in range(3))
    e2 = tuple(pts[-1][k] - pts[0][k] for k in range(3))
    n = (e1[1] * e2[2] - e1[2] * e2[1],
         e1[2] * e2[0] - e1[0] * e2[2],
         e1[0] * e2[1] - e1[1] * e2[0])
    if sum(n[k] * view[k] for k in range(3)) <= 0:
        return  # back face
    nn = normalize(n)
    shade = 0.45 + 0.55 * max(0.0, sum(nn[k] * light[k]
                                       for k in range(3)))
    rgb = tuple(min(255, int(c * shade) + g)
                for c, g in zip(base, glow))
    center = tuple(sum(p[k] for p in pts) / len(pts)
                   for k in range(3))
    depth = sum(center[k] * view[k] for k in range(3))
    vdepths = [sum(p[k] * view[k] for k in range(3)) for p in pts]
    faces.append((depth, [project(p) for p in pts], rgb,
                  vdepths, alpha))


def collect_faces(instances, light=None):
    view = normalize(VIEW)
    light = normalize(LIGHT if light is None else light)
    faces = []  # (center depth, [screen pts], rgb, [vertex depths],
    #             alpha); pts are a quad (box) or triangle
    #             (expanded prototype, v1.14)
    for inst in instances:
        name, m, material, proto = inst_parts(inst)
        if proto is not None:
            # bound element: prototype triangles under the
            # element matrix, bake-semantics materials (shared
            # with the USD/glTF/render exits); an empty
            # prototype suppresses the element entirely
            verts = [transform(m, v) for v in proto[1]]
            mirror = _det3(m) < 0
            for face, eff in zip(
                    proto[2],
                    prototype_face_materials(proto, material)):
                idx = face[::-1] if mirror else face
                base, glow, alpha = _material_rgb(eff, name)
                _emit_face(faces, [verts[i] for i in idx],
                           base, glow, alpha, view, light)
            continue
        corners = [transform(m, c) for c in CORNERS]
        base, glow, alpha = _material_rgb(material, name)
        for face in FACES:
            _emit_face(faces, [corners[i] for i in face],
                       base, glow, alpha, view, light)
    faces.sort(key=lambda f: f[0])  # far first
    return faces


def instance_points(instances):
    """World points bounding what collect_faces draws: prototype
    vertices for bound elements (v1.14; geometry may leave the
    unit box), box corners for plain/unbound elements, nothing
    for a suppressed (empty-prototype) element."""
    pts = []
    for inst in instances:
        _name, m, _material, proto = inst_parts(inst)
        if proto is not None:
            pts += [transform(m, v) for v in proto[1]]
        else:
            pts += [transform(m, c) for c in CORNERS]
    return pts


def ground_grid(instances):
    corners = instance_points(instances)
    if not corners:
        return []
    xs = [c[0] for c in corners]
    zs = [c[2] for c in corners]
    lo_x, hi_x = math.floor(min(xs)), math.ceil(max(xs))
    lo_z, hi_z = math.floor(min(zs)), math.ceil(max(zs))
    lines = []
    for x in range(lo_x, hi_x + 1):
        lines.append([project((x, 0, lo_z)), project((x, 0, hi_z))])
    for z in range(lo_z, hi_z + 1):
        lines.append([project((lo_x, 0, z)), project((hi_x, 0, z))])
    return lines


def layout(faces, grid, width):
    pts = [p for f in faces for p in f[1]]
    pts += [p for line in grid for p in line]
    minx = min(p[0] for p in pts)
    maxx = max(p[0] for p in pts)
    miny = min(p[1] for p in pts)
    maxy = max(p[1] for p in pts)
    pad = 24
    scale = (width - 2 * pad) / max(maxx - minx, 1e-6)
    height = int((maxy - miny) * scale + 2 * pad)

    def px(p):
        return ((p[0] - minx) * scale + pad, (p[1] - miny) * scale + pad)

    return height, px


BG = (24, 26, 30)  # #181a1e, the fixed preview background


def view_light_bg(view):
    """(light direction or None, background rgb255 or None)
    from parsed view notes (v1.23)."""
    light = sun_direction(view.get("sun", {}))
    sky = view.get("sky", {})
    bg = None
    if "bottom" in sky or "top" in sky:
        bg = linear_to_srgb255(sky.get("bottom", sky.get("top")))
    return light, bg


def write_svg(path, faces, grid, width, bg=None):
    height, px = layout(faces, grid, width)
    bg = BG if bg is None else bg
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
           f'height="{height}" viewBox="0 0 {width} {height}">',
           f'<rect width="{width}" height="{height}" '
           f'fill="#{bg[0]:02x}{bg[1]:02x}{bg[2]:02x}"/>']
    for line in grid:
        (x1, y1), (x2, y2) = px(line[0]), px(line[1])
        out.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" '
                   f'y2="{y2:.1f}" stroke="#2c2f36" stroke-width="1"/>')
    for f in faces:
        poly, rgb = f[1], f[2]
        alpha = f[4] if len(f) > 4 else 1.0
        pts = " ".join(f"{px(p)[0]:.1f},{px(p)[1]:.1f}" for p in poly)
        opacity = (f' fill-opacity="{alpha:.3f}"'
                   if alpha < 1.0 else "")
        # stroke box quads only, as in the rasterizer (v1.14)
        stroke = (' stroke="#101114" stroke-width="0.7"'
                  if len(poly) == 4 else "")
        out.append(f'<polygon points="{pts}" '
                   f'fill="rgb{rgb}"{opacity}{stroke}/>')
    out.append("</svg>")
    with open(path, "w") as f:
        f.write("\n".join(out))


def render_raster(faces, grid, px, width, height, ss=1, bg=None):
    """Rasterize faces with a per-pixel z-buffer; returns a PIL Image.

    Depth is interpolated barycentrically across each face (larger =
    nearer the camera), so occlusion is decided per pixel rather than
    by face-center order. Edges are drawn only where the edge's own
    depth is not hidden behind the winning face.
    """
    import numpy as np
    from PIL import Image, ImageDraw
    w, h = width * ss, height * ss
    img = Image.new("RGB", (w, h), BG if bg is None else bg)
    d = ImageDraw.Draw(img)
    for line in grid:
        d.line([tuple(c * ss for c in px(line[0])),
                tuple(c * ss for c in px(line[1]))],
               fill=(44, 47, 54), width=ss)
    color = np.asarray(img).astype(np.uint8).copy()
    zbuf = np.full((h, w), -np.inf, dtype=np.float64)

    def raster_tri(pts, depths, rgb, alpha=1.0):
        (x0, y0), (x1, y1), (x2, y2) = pts
        den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(den) < 1e-12:
            return
        lo_x = max(0, int(math.floor(min(x0, x1, x2))))
        hi_x = min(w - 1, int(math.ceil(max(x0, x1, x2))))
        lo_y = max(0, int(math.floor(min(y0, y1, y2))))
        hi_y = min(h - 1, int(math.ceil(max(y0, y1, y2))))
        if lo_x > hi_x or lo_y > hi_y:
            return
        xs = np.arange(lo_x, hi_x + 1, dtype=np.float64)[None, :]
        ys = np.arange(lo_y, hi_y + 1, dtype=np.float64)[:, None]
        a = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / den
        b = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / den
        c = 1.0 - a - b
        inside = (a >= -1e-9) & (b >= -1e-9) & (c >= -1e-9)
        if not inside.any():
            return
        depth = a * depths[0] + b * depths[1] + c * depths[2]
        region = zbuf[lo_y:hi_y + 1, lo_x:hi_x + 1]
        if alpha >= 1.0:
            win = inside & (depth > region)
            if not win.any():
                return
            region[win] = depth[win]
            color[lo_y:hi_y + 1, lo_x:hi_x + 1][win] = rgb
        else:
            # transparent: blend over whatever is behind, in
            # far-to-near face order (faces arrive depth-sorted),
            # without writing depth; hidden behind opaque geometry
            # where the z-buffer is nearer
            win = inside & (depth > region)
            if not win.any():
                return
            sub = color[lo_y:hi_y + 1, lo_x:hi_x + 1].astype(
                np.float64)
            blended = alpha * np.asarray(rgb, dtype=np.float64) \
                + (1.0 - alpha) * sub
            sub[win] = blended[win]
            color[lo_y:hi_y + 1, lo_x:hi_x + 1] = \
                np.clip(sub + 0.5, 0, 255).astype(np.uint8)

    screen = []
    # opaque first (z-buffer decides), then transparent far-to-near
    ordered = sorted(
        faces,
        key=lambda f: (0, 0.0) if (len(f) <= 4 or f[4] >= 1.0)
        else (1, f[0]))
    for f in ordered:
        poly, rgb, vdepths = f[1], f[2], f[3]
        alpha = f[4] if len(f) > 4 else 1.0
        pts = [tuple(c * ss for c in px(p)) for p in poly]
        # edges only for box quads: stroking every prototype
        # triangle (v1.14) would bury the shading under wireframe
        screen.append((pts, vdepths, len(pts) == 4))
        # fan triangulation: quads (boxes) and triangles
        # (expanded prototypes, v1.14) share the rasterizer
        for k in range(1, len(pts) - 1):
            raster_tri([pts[0], pts[k], pts[k + 1]],
                       [vdepths[0], vdepths[k], vdepths[k + 1]],
                       rgb, alpha)

    edge_rgb = (16, 17, 20)
    for pts, vdepths, draw_edges in screen:
        if not draw_edges:
            continue
        for i in range(len(pts)):
            (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % len(pts)]
            steps = max(1, int(max(abs(x1 - x0), abs(y1 - y0))) + 1)
            for s_i in range(steps + 1):
                t = s_i / steps
                x = int(round(x0 + (x1 - x0) * t))
                y = int(round(y0 + (y1 - y0) * t))
                if not (0 <= x < w and 0 <= y < h):
                    continue
                depth = vdepths[i] + (vdepths[(i + 1) % len(pts)]
                                       - vdepths[i]) * t
                if depth >= zbuf[y, x] - 1e-6:
                    color[y:y + ss, x:x + ss] = edge_rgb
    return Image.fromarray(color, "RGB")


def write_png(path, faces, grid, width, bg=None):
    from PIL import Image
    ss = 2  # supersampling for antialiasing
    height, px = layout(faces, grid, width)
    img = render_raster(faces, grid, px, width, height, ss=ss, bg=bg)
    img = img.resize((width, height), Image.LANCZOS)
    img.save(path)


IDENTITY = [1.0, 0, 0, 0, 0, 1.0, 0, 0,
            0, 0, 1.0, 0, 0, 0, 0, 1.0]


def parse_instances_text(text):
    """Instance tuples from scene stdout, expanding instanced
    blocks (v1.14): a bound element carries its prototype
    geometry as the fourth tuple entry, scoped to its block
    (a same-kind element outside the block stays a box, as in
    the playground v1.13). Plain geometry output blocks become
    identity-matrix tuples carrying the mesh as the fourth
    entry, so geometry-subject scenes draw in the preview and
    the GIF instead of silently vanishing (experiment 12:
    preview_gif drew only the tatami instances of a
    geometry-subject doll and still exited normally). Shared
    with preview_gif."""
    instances = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        parts = lines[i].split()
        i += 1
        if not parts:
            continue
        if parts[0] == "geometry" and len(parts) >= 4:
            name = None if parts[1] == "(none)" else parts[1]
            nv, nf = int(parts[2]), int(parts[3])
            geo = (name, [], [], [], [], [], [], [], None)
            while i < len(lines) and \
                    lines[i].split()[:1] == ["geometry_material"]:
                p = lines[i].split(); i += 1
                geo[3].append(tuple(float(x) for x in p[1:9])
                              + (0.0,) * (9 - len(p)))
            while i < len(lines) and \
                    lines[i].split()[:1] == ["geometry_path"]:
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
            instances.append((name, IDENTITY, None, geo))
            continue
        if parts[0] == "instanced":
            group, i = parse_instanced_block(lines, i - 1)
            for name, m, mat in group["elements"]:
                proto = group["prototypes"].get(shape_kind(name)) \
                    if name else None
                instances.append((name, m, mat, proto))
            continue
        if parts[0] == "material" and instances:
            # material line (v0.37) belongs to the previous instance
            name, m, _mat, proto = inst_parts(instances[-1])
            instances[-1] = (name, m,
                             tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)), proto)
            continue
        if parts[0] != "instance":
            continue
        rest = parts[1:]
        name = None
        try:
            float(rest[0])
        except ValueError:
            name, rest = rest[0], rest[1:]
        instances.append((name, [float(x) for x in rest[:16]],
                          None, None))
    return instances


def run_scene(scene):
    exe = os.path.join(ROOT, "build", "preview_iso_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(1)
    r = subprocess.run([exe], capture_output=True, text=True)
    return parse_instances_text(r.stdout), r.stdout


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print("usage: preview_iso.py <scene-file> [-o out.png|out.svg] "
              "[--width N] [--hide name,name] [--no-view-notes] "
              "[--time-budget SECONDS]",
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
    if "-o" in argv:
        out = argv[argv.index("-o") + 1]
    else:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + "_iso.png")
    instances, text = run_scene(scene)
    timer.mark("scene_eval")
    view = {}
    if "--no-view-notes" not in argv:
        try:
            view = parse_view_notes(text)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    light, bg = view_light_bg(view)
    if "--hide" in argv:
        hide = set(argv[argv.index("--hide") + 1].split(","))
        instances = [inst for inst in instances
                     if inst[0] not in hide
                     and shape_kind(inst[0]) not in hide]
    if not instances:
        print("no instances in scene output", file=sys.stderr)
        return 1
    faces = collect_faces(instances, light=light)
    if not faces:
        print("no visible faces in scene output (all elements "
              "suppressed by empty prototypes?)", file=sys.stderr)
        return 1
    grid = ground_grid(instances)
    if out.endswith(".svg"):
        write_svg(out, faces, grid, width, bg=bg)
    else:
        write_png(out, faces, grid, width, bg=bg)
    shapes = sorted({shape_kind(inst[0]) for inst in instances
                     if inst[0]})
    bound = sum(1 for inst in instances
                if inst_parts(inst)[3] is not None)
    extra = f", {bound} prototype-expanded" if bound else ""
    print(f"wrote {out} ({len(instances)} instances{extra}, "
          f"shapes: {', '.join(shapes)})")
    timer.mark("draw")
    time_report.emit("preview_iso", timer.phases, budget,
                     extra={"instances": len(instances)})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
