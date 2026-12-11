#!/usr/bin/env python3
"""Tests for tools/render.py (ray-traced renderer, v0.15).

Synthetic scene: one floating box over a ground plane. Checks the
center pixel is the box color, shadows darken the ground, --no-ground
removes the ground, --no-shadow removes the shadow, and rendering is
deterministic (identical bytes across runs). Material checks
(v0.37): an explicit material color overrides shape-name coloring,
a transparent pane blends over the box behind it, and transparent
geometry casts no shadow. Geometry materials (v0.38): a merged
mesh keeps both face materials (green half / red half), and a
transparent geometry sphere blends and casts no shadow.
Emissive (v0.57): a black-base emissive box renders bright warm
next to an identical non-emissive black box. Indirect light
(v0.71): --gi makes the emissive box warm the ground below it,
--gi renders are deterministic, and --gi 0 is byte-identical
to the default. Bloom (v0.82): --bloom brightens the surround
of an emissive box, is deterministic, --bloom 0 and a
threshold above every pixel are byte-identical to the default,
and invalid bloom parameters are a clean error.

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

        # material color overrides shape-name coloring: a "seat"
        # box (brown by name) colored pure green renders green
        mat_scene = os.path.join(td, "mat.scene")
        with open(mat_scene, "w") as f:
            f.write("""
scene {
  instance instances_one_material("seat",
    mat4_translation(vec3(0.0, 1.0, 0.0)),
    vec3(0.0, 0.6, 0.0), 1.0, 0.6);
}
""")
        img_m = render(mat_scene, os.path.join(td, "m.png"))
        c = img_m[75, 100]
        assert c[1] > c[0] + 40 and c[1] > c[2] + 40, f"green {c}"
        checks += 1

        # transparency: a blue glass pane in front of a red box
        # blends (center is neither pure red nor pure blue), and
        # the glass alone casts no shadow
        glass_scene = os.path.join(td, "glass.scene")
        with open(glass_scene, "w") as f:
            f.write("""
scene {
  instance instances_one_material("back",
      mat4_translation(vec3(0.0, 1.0, -0.6))
        * mat4_scale(vec3(1.4, 1.4, 0.2)),
      vec3(0.7, 0.05, 0.05), 1.0, 0.9)
    + instances_one_material("glass",
      mat4_translation(vec3(0.0, 1.0, 0.6))
        * mat4_scale(vec3(1.4, 1.4, 0.05)),
      vec3(0.1, 0.2, 0.9), 0.4, 0.05);
}
""")
        img_g = render(glass_scene, os.path.join(td, "g.png"))
        c = img_g[75, 100]
        assert c[0] > 60 and c[2] > 60, f"blend {c}"
        checks += 1
        only_glass = os.path.join(td, "only_glass.scene")
        with open(only_glass, "w") as f:
            f.write("""
scene {
  instance instances_one_material("glass",
    mat4_translation(vec3(0.0, 1.0, 0.0))
      * mat4_scale(vec3(1.4, 1.4, 0.05)),
    vec3(0.1, 0.2, 0.9), 0.4, 0.05);
}
""")
        img_og = render(only_glass, os.path.join(td, "og.png"))
        img_og_ns = render(only_glass, os.path.join(td, "ogns.png"),
                           ["--no-shadow"])
        diff = np.abs(img_og.astype(int) - img_og_ns.astype(int))
        assert diff.max() <= 2, f"glass shadow diff {diff.max()}"
        checks += 1

        # geometry materials (v0.38): merged mesh, green box left
        # of a red box -- both face materials survive the merge
        geo_scene = os.path.join(td, "geo_mat.scene")
        with open(geo_scene, "w") as f:
            f.write("""
scene {
  let left = mat4_translation(vec3(-0.55, 1.0, 0.0))
    * geometry_material(geometry_box(vec3(1.0, 1.0, 1.0)),
                        vec3(0.0, 0.6, 0.0), 1.0, 0.6);
  let right = mat4_translation(vec3(0.55, 1.0, 0.0))
    * geometry_material(geometry_box(vec3(1.0, 1.0, 1.0)),
                        vec3(0.7, 0.05, 0.05), 1.0, 0.6);
  geometry "pair" left + right;
}
""")
        img_geo = render(geo_scene, os.path.join(td, "geo.png"))
        green_px = ((img_geo[:, :, 1] > img_geo[:, :, 0] + 40)
                    & (img_geo[:, :, 1] > img_geo[:, :, 2] + 40)).sum()
        red_px = ((img_geo[:, :, 0] > img_geo[:, :, 1] + 40)
                  & (img_geo[:, :, 0] > img_geo[:, :, 2] + 40)).sum()
        assert green_px > 500 and red_px > 500, \
            f"geometry material pixels green {green_px} red {red_px}"
        checks += 1

        # transparent geometry casts no shadow
        geo_glass = os.path.join(td, "geo_glass.scene")
        with open(geo_glass, "w") as f:
            f.write("""
scene {
  geometry "ball" geometry_material(
    mat4_translation(vec3(0.0, 1.0, 0.0))
      * geometry_sphere(0.7, 24.0, 16.0),
    vec3(0.1, 0.2, 0.9), 0.4, 0.05);
}
""")
        img_gg = render(geo_glass, os.path.join(td, "gg.png"))
        img_gg_ns = render(geo_glass, os.path.join(td, "ggns.png"),
                           ["--no-shadow"])
        diff = np.abs(img_gg.astype(int) - img_gg_ns.astype(int))
        assert diff.max() <= 2, f"geometry glass shadow {diff.max()}"
        checks += 1

        # emissive (v0.57): black base + warm emissive renders
        # bright; the identical non-emissive box stays dark
        glow = os.path.join(td, "glow.scene")
        with open(glow, "w") as f:
            f.write("""
scene {
  instance instances_one_material("dark",
      mat4_translation(vec3(-0.8, 1.0, 0.0)),
      vec3(0.0, 0.0, 0.0), 1.0, 0.6)
    + instances_one_material("lamp",
      mat4_translation(vec3(0.8, 1.0, 0.0)),
      vec3(0.0, 0.0, 0.0), 1.0, 0.6, vec3(2.4, 1.35, 0.45));
}
""")
        img_glow = render(glow, os.path.join(td, "glow.png"))
        # brightest pixel in each half of the middle band: the
        # emissive box saturates warm; the dark box half peaks at
        # background/ground brightness, well below it. Count
        # near-saturated warm pixels per half instead of a raw
        # max, which the background would dominate.
        band = img_glow[45:105].astype(int)
        warm = (band[:, :, 0] > 230) & \
            (band[:, :, 0] > band[:, :, 2] + 40)
        left_warm = warm[:, :100].sum()
        right_warm = warm[:, 100:].sum()
        assert right_warm > 200, \
            f"emissive box not bright warm: {right_warm}px"
        assert left_warm < right_warm // 10, \
            f"dark half too warm: {left_warm} vs {right_warm}"
        checks += 1

        # indirect light (v0.71): a warm emissive box floating
        # over the ground warms the ground below it only with
        # --gi; without it the emissive casts no light
        lamp_scene = os.path.join(td, "lamp.scene")
        with open(lamp_scene, "w") as f:
            f.write("""
scene {
  instance instances_one_material("floor",
      mat4_translation(vec3(0.0, -0.05, 0.0))
        * mat4_scale(vec3(4.0, 0.1, 4.0)),
      vec3(0.8, 0.8, 0.8), 1.0, 0.9)
    + instances_one_material("lamp",
      mat4_translation(vec3(0.0, 1.0, 0.0))
        * mat4_scale(vec3(0.8, 0.8, 0.8)),
      vec3(0.0, 0.0, 0.0), 1.0, 0.6, vec3(3.0, 1.2, 0.3));
}
""")
        img_l0 = render(lamp_scene, os.path.join(td, "lamp0.png"),
                        ["--elevation", "25"])
        img_l16 = render(lamp_scene, os.path.join(td, "lamp16.png"),
                         ["--elevation", "25", "--gi", "16"])
        # floor band below the box: mean warmth R-B
        def warmth(img):
            band = img[95:125, 50:150].astype(float)
            return band[:, :, 0].mean() - band[:, :, 2].mean()
        assert warmth(img_l16) > warmth(img_l0) + 8, \
            f"gi ground warmth {warmth(img_l16):.1f} " \
            f"vs no-gi {warmth(img_l0):.1f}"
        checks += 1

        # --gi is deterministic: identical bytes across runs
        render(lamp_scene, os.path.join(td, "lamp16b.png"),
               ["--elevation", "25", "--gi", "16"])
        ha = hashlib.md5(open(os.path.join(td, "lamp16.png"),
                              "rb").read())
        hb = hashlib.md5(open(os.path.join(td, "lamp16b.png"),
                              "rb").read())
        assert ha.hexdigest() == hb.hexdigest()
        checks += 1

        # --gi 0 is byte-identical to the default (opt-in)
        render(lamp_scene, os.path.join(td, "lamp0b.png"),
               ["--elevation", "25", "--gi", "0"])
        ha = hashlib.md5(open(os.path.join(td, "lamp0.png"),
                              "rb").read())
        hb = hashlib.md5(open(os.path.join(td, "lamp0b.png"),
                              "rb").read())
        assert ha.hexdigest() == hb.hexdigest()
        checks += 1

        # bloom (v0.82): the emissive lamp's glow spills onto
        # the floor band around it (mean brightness up), without
        # touching the far corners much
        img_b = render(lamp_scene, os.path.join(td, "bloom.png"),
                       ["--elevation", "25", "--bloom", "0.8"])
        band0 = img_l0[95:125, 50:150].astype(float).mean()
        bandb = img_b[95:125, 50:150].astype(float).mean()
        assert bandb > band0 + 2, \
            f"bloom floor band {bandb:.1f} vs {band0:.1f}"
        checks += 1

        # bloom is deterministic: identical bytes across runs
        render(lamp_scene, os.path.join(td, "bloom2.png"),
               ["--elevation", "25", "--bloom", "0.8"])
        ha = hashlib.md5(open(os.path.join(td, "bloom.png"),
                              "rb").read())
        hb = hashlib.md5(open(os.path.join(td, "bloom2.png"),
                              "rb").read())
        assert ha.hexdigest() == hb.hexdigest()
        checks += 1

        # --bloom 0 and a threshold above every pixel are both
        # byte-identical to the default (opt-in, no-op)
        for name, extra in (("bloom0", ["--bloom", "0"]),
                            ("bloomhi", ["--bloom", "0.8",
                                         "--bloom-threshold",
                                         "100"])):
            render(lamp_scene, os.path.join(td, name + ".png"),
                   ["--elevation", "25"] + extra)
            hb = hashlib.md5(open(os.path.join(td, name + ".png"),
                                  "rb").read())
            ha = hashlib.md5(open(os.path.join(td, "lamp0.png"),
                                  "rb").read())
            assert ha.hexdigest() == hb.hexdigest(), name
            checks += 1

        # invalid bloom parameters: clean error, no traceback
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "render.py"),
             lamp_scene, "--bloom", "0.5", "--bloom-radius", "0"],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode != 0 and "Traceback" not in r.stderr
        checks += 1

        # missing file: clean error, no traceback
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "render.py"),
             os.path.join(td, "nope.scene")],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode != 0 and "Traceback" not in r.stderr
        checks += 1

    print(f"  render: shadow {shadow_px}px, deterministic, "
          "material color/transparent blend/no glass shadow, "
          "geometry materials merged/transparent, emissive, "
          "gi emissive bounce/deterministic/opt-in, "
          "bloom spill/deterministic/opt-in/no-op")
    print(f"\n{checks} passed, 0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
