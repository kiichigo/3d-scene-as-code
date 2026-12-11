#!/usr/bin/env python3
"""Render a top-down (XZ) SVG preview of instance placement.

Usage: preview.py <scene-file> [-o out.svg]
Builds and runs the scene, parses instance transforms, and draws each
instance origin as a dot with a tick showing its local +X direction.
This is the "viewport as verification device" for the prototype:
numeric output is the source of truth, the picture is for eyeballing.
"""
import colorsys
import hashlib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print("usage: preview.py <scene-file> [-o out.svg]", file=sys.stderr)
        return 0 if len(argv) >= 2 else 2
    scene = argv[1]
    if not os.path.exists(scene):
        print(f"error: scene file not found: {scene}", file=sys.stderr)
        return 2
    out = argv[argv.index("-o") + 1] if "-o" in argv else \
        os.path.join(ROOT, "build",
                     os.path.splitext(os.path.basename(scene))[0] + ".svg")
    exe = os.path.join(ROOT, "build", "preview_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        return 1
    r = subprocess.run([exe], capture_output=True, text=True)
    instances = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "material" and instances:
            # material line (v0.37) belongs to the previous instance
            name, m, _ = instances[-1]
            instances[-1] = (name, m,
                             tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)))
            continue
        if parts[0] != "instance":
            continue
        rest = parts[1:]
        name = None
        try:
            float(rest[0])
        except ValueError:
            name, rest = rest[0], rest[1:]
        m = [float(x) for x in rest[:16]]
        instances.append((name, m, None))
    if not instances:
        print("no instances in scene output", file=sys.stderr)
        return 1

    xs = [m[12] for _, m, _ in instances]
    zs = [m[14] for _, m, _ in instances]
    pad = 1.0
    minx, maxx = min(xs) - pad, max(xs) + pad
    minz, maxz = min(zs) - pad, max(zs) + pad
    W = H = 640
    scale = min(W / (maxx - minx), H / (maxz - minz))

    def px(x):
        return (x - minx) * scale

    def py(z):  # flip so +Z is up
        return H - (z - minz) * scale

    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
           f'viewBox="0 0 {W} {H}">',
           f'<rect width="{W}" height="{H}" fill="#111"/>',
           f'<line x1="{px(0)}" y1="0" x2="{px(0)}" y2="{H}" stroke="#333"/>',
           f'<line x1="0" y1="{py(0)}" x2="{W}" y2="{py(0)}" stroke="#333"/>']
    for name, m, material in instances:
        x, z = m[12], m[14]
        # local +X axis in world (column 0), normalized-ish tick
        ax, az = m[0], m[2]
        ln = (ax * ax + az * az) ** 0.5 or 1.0
        tx, tz = x + ax / ln * 0.5, z + az / ln * 0.5
        if material is not None:
            # linear RGB -> sRGB bytes for the dot color;
            # emissive (v0.57) adds to the base color
            rgb = []
            for i, c in enumerate(material[:3]):
                if len(material) > 5:
                    c = c + material[5 + i]
                c = min(max(c, 0.0), 1.0)
                sr = c * 12.92 if c <= 0.0031308 else \
                    1.055 * c ** (1.0 / 2.4) - 0.055
                rgb.append(int(round(sr * 255)))
            color = f"rgb({rgb[0]},{rgb[1]},{rgb[2]})"
        elif name:
            h = int(hashlib.md5(name.encode()).hexdigest()[:6], 16) / 0xFFFFFF
            r, g, b = colorsys.hls_to_rgb(h, 0.62, 0.55)
            color = f"rgb({int(r*255)},{int(g*255)},{int(b*255)})"
        else:
            color = "#4da3ff"
        svg.append(f'<line x1="{px(x):.1f}" y1="{py(z):.1f}" '
                   f'x2="{px(tx):.1f}" y2="{py(tz):.1f}" stroke="#e8a33d"/>')
        svg.append(f'<circle cx="{px(x):.1f}" cy="{py(z):.1f}" r="4" '
                   f'fill="{color}"/>')
        if name and len(instances) <= 60:
            svg.append(f'<text x="{px(x) + 6:.1f}" y="{py(z) - 6:.1f}" '
                       f'fill="#ddd" font-size="12">{name}</text>')
    svg.append("</svg>")
    with open(out, "w") as f:
        f.write("\n".join(svg))
    print(f"wrote {out} ({len(instances)} instances)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
