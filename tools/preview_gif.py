#!/usr/bin/env python3
"""Animated isometric preview: evaluate a time-parameterized scene
over a frame range and render an animated GIF (plus an optional
frame-strip PNG).

Usage: preview_gif.py <scene-file> [-o out.gif] [--frames N] [--dt D]
                      [--time T0] [--width N] [--strip out.png]

The scene executable is run once with --frames/--dt; each frame's
instance list is rendered with the same isometric renderer as
preview_iso.py (instanced blocks expand to prototype geometry,
v1.14). Layout bounds are computed over all frames so the
framing does not jitter. This is a verification view: the numeric
instance output remains the source of truth. Scene view notes
(v1.23) apply as in preview_iso: view.sun sets the shading light,
view.sky the background; view.camera does not move the fixed
isometric projection. --no-view-notes ignores the declaration.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import preview_iso as iso  # noqa: E402
from view_notes import parse_view_notes  # noqa: E402
import time_report  # noqa: E402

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
    # split into frame chunks, then share preview_iso's parser
    # (instanced blocks expand per frame, v1.14)
    chunks = []
    current = None
    for line in r.stdout.splitlines():
        if line.split()[:1] == ["frame"]:
            current = []
            chunks.append(current)
        elif current is not None:
            current.append(line)
    per_frame = [iso.parse_instances_text("\n".join(chunk))
                 for chunk in chunks]
    if len(per_frame) != frames:
        print(f"expected {frames} frames, got {len(per_frame)}",
              file=sys.stderr)
        raise SystemExit(1)
    return per_frame, r.stdout


def render_frame(faces, grid, px, width, height, bg=None):
    # No supersampling here (unlike preview_iso): 96 frames at 2x made
    # rendering ~150x slower for no visible gain in an animation.
    # Occlusion is per-pixel (z-buffer), shared with preview_iso.
    return iso.render_raster(faces, grid, px, width, height, ss=1,
                             bg=bg)


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print("usage: preview_gif.py <scene-file> [-o out.gif] "
              "[--frames N] [--dt D] [--time T0] [--width N] "
              "[--strip out.png] [--no-view-notes] "
              "[--time-budget SECONDS]", file=sys.stderr)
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

    per_frame, text = run_frames(scene, frames, dt, t0)
    timer.mark("scene_eval")
    view = {}
    if "--no-view-notes" not in argv:
        try:
            view = parse_view_notes(text)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    light, bg = iso.view_light_bg(view)
    all_instances = [inst for frame in per_frame for inst in frame]
    grid = iso.ground_grid(all_instances)
    frame_faces = [iso.collect_faces(frame, light=light)
                   for frame in per_frame]
    # one layout for all frames: bounds from the union of every frame
    union_faces = [f for faces in frame_faces for f in faces]
    height, px = iso.layout(union_faces, grid, width)
    images = [render_frame(faces, grid, px, width, height, bg=bg)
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
        sheet = Image.new("RGB", (sw * 3, sh * 2),
                          iso.BG if bg is None else bg)
        for i, im in enumerate(picks):
            sheet.paste(im.resize((sw, sh), Image.LANCZOS),
                        ((i % 3) * sw, (i // 3) * sh))
        sheet.save(strip)
        print(f"wrote {strip} (6-frame strip)")
    timer.mark("draw")
    time_report.emit("preview_gif", timer.phases, budget,
                     extra={"frames": frames})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
