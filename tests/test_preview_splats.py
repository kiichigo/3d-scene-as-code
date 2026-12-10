#!/usr/bin/env python3
"""Tests for tools/preview_splats.py (Gaussian preview, v0.10).

Renders the example scene and checks the image actually contains
the expected objects by color (blue gradient sphere, green tree,
pale cloud, orange sphere) rather than just existing; plus the
clean-error cases. The numeric splat output remains the source of
truth -- this only checks the verification view is not blank/wrong.

Run: python3 tests/test_preview_splats.py
"""
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run_tool(args):
    return subprocess.run([sys.executable] + args,
                          capture_output=True, text=True, cwd=ROOT)


def main():
    passed = 0
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "splats.png")
        r = run_tool([os.path.join(ROOT, "tools", "preview_splats.py"),
                      "examples/splats.scene", "-o", out,
                      "--width", "800"])
        assert r.returncode == 0, r.stdout + r.stderr
        img = np.asarray(Image.open(out)).astype(np.int32)
        assert img.shape[1] == 800 and img.shape[0] > 200, img.shape
        bg = np.array([24, 26, 30])
        non_bg = np.abs(img - bg).sum(axis=2) > 30
        frac = non_bg.mean()
        assert 0.05 < frac < 0.6, f"non-background fraction {frac}"
        print(f"PASS example renders ({img.shape[1]}x{img.shape[0]}, "
              f"non-bg {frac:.1%})")
        passed += 1

        r_, g_, b_ = img[:, :, 0], img[:, :, 1], img[:, :, 2]
        checks = {
            "blue sphere": (b_ > 140) & (b_ > r_ + 60),
            "green tree": (g_ > 90) & (g_ > r_ + 30) & (g_ > b_ + 20),
            "pale cloud": (r_ > 170) & (g_ > 180) & (b_ > 190),
            "orange sphere": (r_ > 180) & (g_ > 90) & (g_ < 190)
                             & (b_ < 110),
        }
        for name, mask in checks.items():
            n = int(mask.sum())
            assert n > 500, f"{name}: only {n} matching pixels"
            print(f"PASS {name} visible ({n} px)")
            passed += 1

        # depth order: a near opaque splat must cover a far one at
        # the same screen position (camera looks along +(1,.85,1),
        # so +x is nearer in this projection setup)
        scene = os.path.join(td, "depth.scene")
        with open(scene, "w") as f:
            f.write("""scene {
  // same screen position (offset along the view axis), red nearer
  splats splats_one(vec3(-0.5, 0.5, -0.5), vec3(0.4),
                    mat4_identity(), 1.0, vec3(0.1, 0.2, 0.95))
       + splats_one(vec3(0.5, 1.5, 0.5), vec3(0.4),
                    mat4_identity(), 1.0, vec3(0.95, 0.15, 0.1));
}
""")
        out = os.path.join(td, "depth.png")
        r = run_tool([os.path.join(ROOT, "tools", "preview_splats.py"),
                      scene, "-o", out, "--width", "400"])
        assert r.returncode == 0, r.stdout + r.stderr
        img = np.asarray(Image.open(out)).astype(np.int32)
        red = int(((img[:, :, 0] > 150) & (img[:, :, 2] < 120)).sum())
        blue = int(((img[:, :, 2] > 150) & (img[:, :, 0] < 120)).sum())
        assert red > 1000 and blue < red // 10, (red, blue)
        print(f"PASS depth order (red {red} px covers blue {blue} px)")
        passed += 1

        r = run_tool([os.path.join(ROOT, "tools", "preview_splats.py"),
                      "examples/no_such.scene"])
        assert r.returncode == 2 and "not found" in r.stderr, r.stderr
        empty = os.path.join(td, "empty.scene")
        with open(empty, "w") as f:
            f.write("scene { instance mat4_identity(); }\n")
        r = run_tool([os.path.join(ROOT, "tools", "preview_splats.py"),
                      empty])
        assert r.returncode == 1 and "no splats" in r.stderr, r.stderr
        print("PASS missing file / no splats")
        passed += 1

    print(f"\n{passed} passed, 0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
