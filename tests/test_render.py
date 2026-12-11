#!/usr/bin/env python3
"""Tests for tools/render.py (ray-traced renderer, v0.15).

Synthetic scene: one floating box over a ground plane. Checks the
center pixel is the box color, shadows darken the ground, --no-ground
removes the ground, --no-shadow removes the shadow, and rendering is
deterministic (identical bytes across runs).

Run: python3 tests/test_render.py
"""
import hashlib
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCENE = """
scene {
  instance "seat" mat4_translation(vec3(0.0, 1.0, 0.0))
    * mat4_scale(vec3(1.0, 1.0, 1.0));
}
"""


def render(scene, out, extra=()):
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools", "render.py"), scene,
         "-o", out, "--width", "200", "--height", "150",
         "--azimuth", "0", "--elevation", "10"] + list(extra),
        capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr
    return np.asarray(Image.open(out).convert("RGB")).astype(int)


def main():
    checks = 0
    with tempfile.TemporaryDirectory() as td:
        scene = os.path.join(td, "box.scene")
        with open(scene, "w") as f:
            f.write(SCENE)

        img = render(scene, os.path.join(td, "a.png"))
        # center pixel: seat-colored box (brown: r > g > b, not gray)
        c = img[75, 100]
        assert c[0] > c[1] + 15 and c[1] > c[2] + 10, f"center {c}"
        checks += 1
        # top area is background gradient (bluish), bottom is ground
        top, bottom = img[3, 100], img[146, 100]
        assert top[2] >= top[0], f"background {top}"
        assert abs(int(bottom[0]) - int(bottom[2])) < 25, \
            f"ground {bottom}"
        checks += 1

        # shadow: ground under/behind the box is darker with shadows
        img_ns = render(scene, os.path.join(td, "ns.png"),
                        ["--no-shadow"])
        diff = img_ns.astype(int).sum(axis=2) - img.astype(int).sum(axis=2)
        shadow_px = (diff > 40).sum()
        assert shadow_px > 100, f"shadow pixels {shadow_px}"
        checks += 1

        # no ground: bottom rows become background (bluer / different)
        img_ng = render(scene, os.path.join(td, "ng.png"),
                        ["--no-ground"])
        assert np.abs(img_ng[146, 100] - img[146, 100]).sum() > 30
        checks += 1

        # determinism: identical bytes
        render(scene, os.path.join(td, "b.png"))
        ha = hashlib.md5(open(os.path.join(td, "a.png"), "rb").read())
        hb = hashlib.md5(open(os.path.join(td, "b.png"), "rb").read())
        assert ha.hexdigest() == hb.hexdigest()
        checks += 1

        # missing file: clean error, no traceback
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "render.py"),
             os.path.join(td, "nope.scene")],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode != 0 and "Traceback" not in r.stderr
        checks += 1

    print(f"  render: center {c}, shadow {shadow_px}px, deterministic")
    print(f"\n{checks} passed, 0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
