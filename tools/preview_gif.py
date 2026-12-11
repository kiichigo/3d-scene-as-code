#!/usr/bin/env python3
"""Animated isometric preview: evaluate a time-parameterized scene
over a frame range and render an animated GIF (plus an optional
frame-strip PNG).

Usage: preview_gif.py <scene-file> [-o out.gif] [--frames N] [--dt D]
                      [--time T0] [--width N] [--strip out.png]

The scene executable is run once with --frames/--dt; each frame's
instance list is rendered with the same isometric box renderer as
preview_iso.py. Layout bounds are computed over all frames so the
framing does not jitter. This is a verification view: the numeric
instance output remains the source of truth.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import preview_iso as iso  # noqa: E402

ROOT = iso.ROOT


def run_frames(scene, frames, dt, t0):
    exe = os.path.join(ROOT, "build", "preview_gif_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(1)
    r = subprocess.run([exe, "--frames", str(frames), "--dt", str(dt),
                        "--time", str(t0)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(1)
    per_frame = []
    current = None
    for line in r.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "frame":
            current = []
            per_frame.append(current)
        elif parts[0] == "material" and current:
            # material line (v0.37) belongs to the previous instance
            name, m, _ = current[-1]
            current[-1] = (name, m,
                           tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)))
        elif parts[0] == "instance" and current is not None:
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            current.append((name, [float(x) for x in rest[:16]],
                            None))
    if len(per_frame) != frames:
        print(f"expected {frames} frames, got {len(per_frame)}",
              file=sys.stderr)
        raise SystemExit(1)
    return per_frame


def render_frame(faces, grid, px, width, height):
    # No supersampling here (unlike preview_iso): 96 frames at 2x made
    # rendering ~150x slower for no visible gain in an animation.
    # Occlusion is per-pixel (z-buffer), shared with preview_iso.
    return iso.render_raster(faces, grid, px, width, height, ss=1)


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print("usage: preview_gif.py <scene-file> [-o out.gif] "
              "[--frames N] [--dt D] [--time T0] [--width N] "
              "[--strip out.png]", file=sys.stderr)
        return 0 if len(argv) >= 2 else 2
    scene = argv[1]
    if not os.path.exists(scene):
        print(f"error: scene file not found: {scene}", file=sys.stderr)
        return 2

    def opt(name, default, cast):
        return cast(argv[argv.index(name) + 1]) if name in argv else default

    frames = opt("--frames", 96, int)
    dt = opt("--dt", 1.0 / 24.0, float)
    t0 = opt("--time", 0.0, float)
    width = opt("--width", 800, int)
    if "-o" in argv:
        out = argv[argv.index("-o") + 1]
    else:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + ".gif")
    strip = argv[argv.index("--strip") + 1] if "--strip" in argv else None

    per_frame = run_frames(scene, frames, dt, t0)
    all_instances = [inst for frame in per_frame for inst in frame]
    grid = iso.ground_grid(all_instances)
    frame_faces = [iso.collect_faces(frame) for frame in per_frame]
    # one layout for all frames: bounds from the union of every frame
    union_faces = [f for faces in frame_faces for f in faces]
    height, px = iso.layout(union_faces, grid, width)
    images = [render_frame(faces, grid, px, width, height)
              for faces in frame_faces]

    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    # Quantize once with a shared palette: per-frame adaptive palettes
    # are slow and make colors flicker between frames.
    from PIL import Image
    first = images[0].quantize(colors=256, method=Image.MEDIANCUT)
    quantized = [first] + [im.quantize(palette=first, dither=Image.NONE)
                           for im in images[1:]]
    quantized[0].save(out, save_all=True, append_images=quantized[1:],
                      duration=max(20, round(dt * 1000)), loop=0)
    print(f"wrote {out} ({frames} frames, dt={dt:.4g}, "
          f"{len(per_frame[0])} instances/frame)")
    if strip:
        from PIL import Image
        picks = [images[round(i * (frames - 1) / 5)] for i in range(6)]
        sw = width // 2
        sh = height * sw // width
        sheet = Image.new("RGB", (sw * 3, sh * 2), (24, 26, 30))
        for i, im in enumerate(picks):
            sheet.paste(im.resize((sw, sh), Image.LANCZOS),
                        ((i % 3) * sw, (i // 3) * sh))
        sheet.save(strip)
        print(f"wrote {strip} (6-frame strip)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
