#!/usr/bin/env python3
"""Unit check for the preview z-buffer (tools/preview_iso.render_raster).

A large face whose depth varies across its surface must not paint over
a small face that is in front of it locally, even when the large face
is nearer elsewhere (the bookshelf back-panel artifact). Face-center
painter ordering gets both pixels below wrong depending on list order;
per-pixel depth gets both right.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "tools"))
import preview_iso as iso  # noqa: E402

BLUE = (30, 60, 200)
RED = (200, 40, 40)
# Large quad, depth -10 at left edge rising to +10 at right edge.
big = (0.0, [(0, 0), (100, 0), (100, 100), (0, 100)], BLUE,
       [-10.0, 10.0, 10.0, -10.0])
# Small quad at depth 0 on the left, where big is behind it (depth<0).
small_left = (0.0, [(20, 20), (40, 20), (40, 40), (20, 40)], RED,
              [0.0, 0.0, 0.0, 0.0])
# Small quad at depth 0 on the right, where big is in front (depth>0).
small_right = (0.0, [(70, 20), (90, 20), (90, 40), (70, 40)], RED,
               [0.0, 0.0, 0.0, 0.0])

img = iso.render_raster([small_left, small_right, big], [],
                        lambda p: p, 101, 101, ss=1)
assert img.getpixel((30, 30)) == RED, img.getpixel((30, 30))
assert img.getpixel((80, 30)) == BLUE, img.getpixel((80, 30))
assert img.getpixel((50, 80)) == BLUE, img.getpixel((50, 80))
print("preview z-buffer ok")
