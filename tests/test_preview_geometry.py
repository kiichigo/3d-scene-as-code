#!/usr/bin/env python3
"""Tests for tools/preview_geometry.py (mesh preview, v0.12).

Renders the geometry example and checks the image is not blank:
front faces of several named geometries must be visible (their
palette colors, shaded, appear), and the background must remain
visible around them. Occlusion correctness is covered by the
z-buffer design shared with preview_iso (tests/test_preview.py).

Run: python3 tests/test_preview_geometry.py
"""
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    scene = os.path.join(ROOT, "examples", "geometry.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "geometry.png")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "preview_geometry.py"),
             scene, "-o", out],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 0, r.stdout + r.stderr
        img = np.asarray(Image.open(out).convert("RGB")).astype(int)
    bg = np.array([24, 26, 30])
    non_bg = (np.abs(img - bg).sum(axis=2) > 30)
    frac = non_bg.mean()
    assert 0.02 < frac < 0.9, f"non-background fraction {frac}"
    # vase brown and column gray should both be present (shaded
    # variants: check hue-ish dominance rather than exact colors)
    r_ch, g_ch, b_ch = img[:, :, 0], img[:, :, 1], img[:, :, 2]
    brown = ((r_ch > g_ch + 20) & (g_ch > b_ch + 10)).sum()
    gray = ((np.abs(r_ch - g_ch) < 12) & (np.abs(g_ch - b_ch) < 12)
            & (r_ch > 90)).sum()
    assert brown > 500, f"vase-colored pixels {brown}"
    assert gray > 200, f"column-colored pixels {gray}"
    print(f"  geometry preview: {img.shape[1]}x{img.shape[0]}, "
          f"non-bg {frac:.2f}, brown {brown}px, gray {gray}px")

    # instanced-only scene (v1.14): bound elements expand to
    # prototype meshes, unbound to boxes; the book example has
    # 72 bound books + 7 unbound shelf parts
    scene = os.path.join(ROOT, "examples", "book_paint.scene")
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "book.png")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "preview_geometry.py"),
             scene, "-o", out],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "79 geometries" in r.stdout, r.stdout
        img = np.asarray(Image.open(out).convert("RGB")).astype(int)
    non_bg = (np.abs(img - bg).sum(axis=2) > 30)
    frac = non_bg.mean()
    assert 0.02 < frac < 0.9, f"book non-background fraction {frac}"
    print(f"  instanced geometry preview: non-bg {frac:.2f}")
    print("\n2 passed, 0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
