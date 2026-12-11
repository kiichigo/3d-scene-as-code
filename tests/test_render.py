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
to the default. Emissive direct sampling (v0.93): unit checks
that the light list weights triangles by area x peak emissive,
that the MIS estimator recovers a small lamp's analytic
contribution at N=8 (where hemisphere sampling alone misses
it), and that an occluder blocks the light samples; end to
end, even --gi 4 warms the floor under the lamp. Bloom (v0.82): --bloom brightens the surround
of an emissive box, is deterministic, --bloom 0 and a
threshold above every pixel are byte-identical to the default,
and invalid bloom parameters are a clean error.
Texture sampling (v0.88): sample_texture bilinear / NEAREST /
wrap modes (REPEAT seam blend, CLAMP, MIRRORED) as unit
checks, and end to end a baked GLB (base + roughness +
emissive channels) renders close to the face-material render
of the same scene, deterministically; --time on glTF input,
--texture-wrap-u on scene input, and a truncated GLB are
clean errors. View notes (v1.23): reserved note keys declare
the recommended camera / sun / sky; a camera note renders
byte-identically to the equivalent flags, explicit flags win,
--no-view-notes restores the fixed defaults, and a malformed
view note is a clean error.

Run: python3 tests/test_render.py
"""
import hashlib
import importlib.util
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "dcc_render", os.path.join(ROOT, "tools", "render.py"))
dcc_render = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dcc_render)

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

        # emissive direct sampling units (v0.93): light list
        # weights triangles by area x peak emissive component
        def quad(cx, cy, cz, hx, hz):
            v = np.array([[cx - hx, cy, cz - hz],
                          [cx + hx, cy, cz - hz],
                          [cx + hx, cy, cz + hz],
                          [cx - hx, cy, cz + hz]], float)
            return np.stack([[v[0], v[2], v[1]],
                             [v[0], v[3], v[2]]])
        # two unit-area triangles, peak emissive 1 and 3:
        # choice probabilities 1/4 and 3/4
        tris_u = np.concatenate([quad(0, 1, 0, 0.5, 0.5),
                                 quad(2, 1, 0, 0.5, 0.5)])
        # quad() makes 2 triangles of area 0.5 each; use one
        # triangle from each quad (indices 0 and 2)
        lights_u = dcc_render.build_emissive_lights(
            tris_u, np.array([0, 2]),
            np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 0.0],
                      [3.0, 0.0, 0.0], [0.0, 0.0, 0.0]]))
        assert lights_u is not None
        assert np.allclose(lights_u["cdf"], [0.25, 1.0]), \
            lights_u["cdf"]
        # pdf_area = choice prob / area = 0.25/0.5, 0.75/0.5
        assert np.allclose(lights_u["pdf_area"], [0.5, 1.5]), \
            lights_u["pdf_area"]
        checks += 1
        # no opaque emissive triangle -> None (old path)
        assert dcc_render.build_emissive_lights(
            tris_u, np.array([0, 2]), np.zeros((4, 3))) is None
        checks += 1

        # MIS estimator vs analytic form factor: a 0.5x0.5
        # emissive quad (L = (3, 1.2, 0.3), black base) 1m
        # above a point facing up. The emissive contribution
        # is L * F with F = integral of cos_x cos_y/(pi d^2)
        # over the quad = 0.07346 (grid-integrated), i.e.
        # (0.220, 0.088, 0.022). Hemisphere sampling at N=8
        # misses the quad entirely in this configuration;
        # the MIS estimate (new minus old at the same N, same
        # hemisphere sequence) must land near the analytic
        # value, not near zero and not double it.
        tris_q = quad(0, 1, 0, 0.25, 0.25)
        op_q = np.array([0, 1])
        emis_q = np.array([[3.0, 1.2, 0.3]] * 2)
        cols_q = np.zeros((2, 3))
        norm_q = np.tile(np.array([0.0, -1.0, 0.0]), (2, 3, 1))
        bvh_q = dcc_render.BVH(tris_q)
        lights_q = dcc_render.build_emissive_lights(
            tris_q, op_q, emis_q)
        pt = np.array([[0.0, 0.0, 0.0]])
        pn = np.array([[0.0, 1.0, 0.0]])
        def indirect(bvh, op, norm, cols, emis, samples, lights):
            return dcc_render.indirect_light(
                pt, pn, bvh, op, norm, cols, emis, 0.0, False,
                1.0, False, samples, lights=lights)[0]
        old8 = indirect(bvh_q, op_q, norm_q, cols_q, emis_q,
                        8, None)
        new8 = indirect(bvh_q, op_q, norm_q, cols_q, emis_q,
                        8, lights_q)
        analytic = np.array([0.2204, 0.0882, 0.0220])
        assert np.all(np.abs((new8 - old8) - analytic)
                      < 0.15 * analytic), \
            f"MIS emissive {new8 - old8} vs analytic {analytic}"
        checks += 1
        # an opaque occluder between point and lamp blocks the
        # light samples: the estimate must stay near the
        # high-sample hemisphere reference (environment mostly
        # occluded, no emissive leaking through)
        tris_o = np.concatenate([tris_q, quad(0, 0.5, 0, 1, 1)])
        op_o = np.arange(4)
        emis_o = np.vstack([emis_q, np.zeros((2, 3))])
        cols_o = np.zeros((4, 3))
        norm_o = np.tile(np.array([0.0, -1.0, 0.0]), (4, 3, 1))
        bvh_o = dcc_render.BVH(tris_o)
        lights_o = dcc_render.build_emissive_lights(
            tris_o, op_o, emis_o)
        occ_new = indirect(bvh_o, op_o, norm_o, cols_o, emis_o,
                           16, lights_o)
        occ_ref = indirect(bvh_o, op_o, norm_o, cols_o, emis_o,
                           8192, None)
        assert np.all(np.abs(occ_new - occ_ref) < 0.02), \
            f"occluded MIS {occ_new} vs ref {occ_ref}"
        checks += 1

        # end to end: even --gi 4 warms the floor under the
        # lamp now (explicit light samples find it every time;
        # hemisphere-only at 4 samples mostly misses)
        img_l4 = render(lamp_scene, os.path.join(td, "lamp4.png"),
                        ["--elevation", "25", "--gi", "4"])
        assert warmth(img_l4) > warmth(img_l0) + 8, \
            f"gi4 ground warmth {warmth(img_l4):.1f} " \
            f"vs no-gi {warmth(img_l0):.1f}"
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

        # texture sampling units (v0.88): 2x1 texture, red|green
        tex_img = np.array([[[1, 0, 0, 1], [0, 1, 0, 1]]],
                           dtype=np.float32)
        def tex(wrap_s, nearest=False):
            return {"image": tex_img, "wrap_s": wrap_s,
                    "wrap_t": dcc_render.WRAP_REPEAT,
                    "nearest": nearest}
        # bilinear at texel centers and between them
        s = dcc_render.sample_texture(
            tex(dcc_render.WRAP_REPEAT),
            np.array([[0.25, 0.5], [0.75, 0.5], [0.5, 0.5]]))
        assert np.allclose(s[0], [1, 0, 0, 1]), s
        assert np.allclose(s[1], [0, 1, 0, 1]), s
        assert np.allclose(s[2], [0.5, 0.5, 0, 1]), s
        checks += 1
        # REPEAT seam: u=0 blends green (last texel) with red
        s = dcc_render.sample_texture(
            tex(dcc_render.WRAP_REPEAT), np.array([[0.0, 0.5],
                                                   [1.0, 0.5]]))
        assert np.allclose(s, [[0.5, 0.5, 0, 1]] * 2), s
        checks += 1
        # CLAMP sticks to the edge texel outside [0,1]
        s = dcc_render.sample_texture(
            tex(dcc_render.WRAP_CLAMP), np.array([[-0.5, 0.5],
                                                  [1.5, 0.5]]))
        assert np.allclose(s[0], [1, 0, 0, 1]), s
        assert np.allclose(s[1], [0, 1, 0, 1]), s
        checks += 1
        # MIRRORED reflects: u=1.25 mirrors to 0.75 (green)
        s = dcc_render.sample_texture(
            tex(dcc_render.WRAP_MIRRORED), np.array([[1.25, 0.5]]))
        assert np.allclose(s[0], [0, 1, 0, 1]), s
        checks += 1
        # NEAREST picks whole texels, no blend at the border
        s = dcc_render.sample_texture(
            tex(dcc_render.WRAP_REPEAT, nearest=True),
            np.array([[0.49, 0.5], [0.51, 0.5]]))
        assert np.allclose(s[0], [1, 0, 0, 1]), s
        assert np.allclose(s[1], [0, 1, 0, 1]), s
        checks += 1

        # end to end (v0.88): bake a tile panel (varying color,
        # roughness, emissive -> 3 textures) and render the GLB;
        # it must land close to the face-material scene render
        # at the same camera (same bbox: one geometry at origin)
        panel_scene = os.path.join(td, "panel.scene")
        with open(panel_scene, "w") as f:
            f.write("""
scene {
  let cols = 6.0;
  let rows = 4.0;
  let tile = 0.4;
  let pieces = collect k in range(cols * rows) {
    let i = mod(k, cols);
    let j = floor(k / cols);
    let cx = (i + 0.5 - cols * 0.5) * tile;
    let cz = (j + 0.5 - rows * 0.5) * tile;
    let glossy = mod(i + j, 2.0) < 1.0;
    let rough = if glossy { 0.15 } else { 0.85 };
    let lit = mod(i - j + rows, 4.0) < 1.0;
    let glow = if lit { vec3(2.4, 1.2, 0.3) }
               else { vec3(0.0, 0.0, 0.0) };
    let color = if glossy { vec3(0.10, 0.12, 0.35) }
                else { vec3(0.35, 0.18, 0.08) };
    geometry_material(
      mat4_translation(vec3(cx, -0.025, cz))
        * geometry_box(vec3(tile - 0.01, 0.05, tile - 0.01)),
      color, 1.0, rough, glow)
  };
  let panel = geometry_uv_transform(
    geometry_uv_planar(pieces, 1.0),
    1.0 / (cols * tile), 1.0 / (rows * tile), 0.5, 0.5);
  geometry "panel" panel;
}
""")
        glb = os.path.join(td, "panel_baked.glb")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             panel_scene, "--geometry", "panel", "--size", "256",
             "-o", glb],
            capture_output=True, text=True, cwd=ROOT)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "roughness+emissive" in r.stdout, r.stdout
        checks += 1
        img_face = render(panel_scene, os.path.join(td, "pf.png"),
                          ["--elevation", "25"])
        img_baked = render(glb, os.path.join(td, "pb.png"),
                           ["--elevation", "25"])
        diff = np.abs(img_face.astype(float)
                      - img_baked.astype(float))
        assert diff.mean() < 4.0, \
            f"face vs baked mean abs diff {diff.mean():.2f}"
        checks += 1
        # the emissive stripes survive the bake: warm bright
        # pixels exist in the GLB render
        warm = ((img_baked[:, :, 0] > 200)
                & (img_baked[:, :, 0]
                   > img_baked[:, :, 2] + 40)).sum()
        assert warm > 100, f"baked emissive warm px {warm}"
        checks += 1
        # GLB render is deterministic
        render(glb, os.path.join(td, "pb2.png"),
               ["--elevation", "25"])
        ha = hashlib.md5(open(os.path.join(td, "pb.png"),
                              "rb").read())
        hb = hashlib.md5(open(os.path.join(td, "pb2.png"),
                              "rb").read())
        assert ha.hexdigest() == hb.hexdigest()
        checks += 1
        # --time on glTF input and --texture-wrap-u on scene
        # input: clean errors, no traceback
        for argv in ([glb, "--time", "1"],
                     [panel_scene, "--texture-wrap-u"]):
            r = subprocess.run(
                [sys.executable,
                 os.path.join(ROOT, "tools", "render.py")] + argv,
                capture_output=True, text=True, cwd=ROOT)
            assert r.returncode != 0 \
                and "Traceback" not in r.stderr, argv
            checks += 1
        # truncated GLB: clean error, no traceback
        bad = os.path.join(td, "bad.glb")
        with open(bad, "wb") as f:
            f.write(open(glb, "rb").read()[:40])
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "render.py"),
             bad], capture_output=True, text=True, cwd=ROOT)
        assert r.returncode != 0 and "Traceback" not in r.stderr
        checks += 1

        # instanced expansion (v0.98): bound elements become
        # transformed prototype geometry (override material
        # wins), unbound stay instance boxes
        text = (
            "instanced 1 2\n"
            "prototype ball 3 1\n"
            "prototype_material 0 1 0 1 0.5\n"
            "prototype_vertex -0.5 0 0\n"
            "prototype_vertex 0.5 0 0\n"
            "prototype_vertex 0 1 0\n"
            "prototype_face 0 1 2 0\n"
            "instance room/ball 1 0 0 0 0 1 0 0 0 0 1 0 "
            "2 0 0 1\n"
            "material 1 0 0 1 0.3\n"
            "instance room/crate 1 0 0 0 0 1 0 0 0 0 1 0 "
            "5 0 0 1\n")
        insts, geos = dcc_render.parse_output(text)
        assert len(insts) == 1 and insts[0][0] == "room/crate"
        assert len(geos) == 1
        _name, verts, faces, mats, face_mats = geos[0][:5]
        assert faces.tolist() == [[0, 1, 2]], faces
        assert verts[0].tolist() == [1.5, 0.0, 0.0], verts
        assert mats[0][:3] == (1.0, 0.0, 0.0), mats
        assert face_mats.tolist() == [0]
        checks += 1

        # partial paint (v1.02): the element material paints
        # only the faces under prototype_paint's path; the
        # other face keeps the prototype's material
        text = (
            "instanced 1 1\n"
            "prototype book 6 2\n"
            "prototype_paint cover\n"
            "prototype_material 0 0 1 1 0.5\n"
            "prototype_material 0.72 0.64 0.47 1 0.9\n"
            "prototype_path cover\n"
            "prototype_path pages\n"
            "prototype_vertex -0.5 0 0\n"
            "prototype_vertex 0.5 0 0\n"
            "prototype_vertex 0 1 0\n"
            "prototype_vertex 1.5 0 0\n"
            "prototype_vertex 2.5 0 0\n"
            "prototype_vertex 2 1 0\n"
            "prototype_face 0 1 2 0 0\n"
            "prototype_face 3 4 5 1 1\n"
            "instance shelf/book 1 0 0 0 0 1 0 0 0 0 1 0 "
            "0 0 0 1\n"
            "material 1 0 0 1 0.3\n")
        insts, geos = dcc_render.parse_output(text)
        assert len(geos) == 1 and not insts
        _name, _verts, _faces, mats, face_mats = geos[0][:5]
        eff = [mats[s][:3] for s in face_mats]
        assert eff == [(1.0, 0.0, 0.0),
                       (0.72, 0.64, 0.47)], eff
        checks += 1

        # view notes (v1.23): reserved note keys declare the
        # recommended camera / sun / sky; flags override, and
        # --no-view-notes restores the fixed defaults
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        from view_notes import parse_view_notes
        view = parse_view_notes(
            'note view.camera "azimuth=90 elevation=10 '
            'distance=6 target=0,1,0"\n'
            'note view.camera "azimuth=90 elevation=10 '
            'distance=6 target=0,1,0"\n'  # identical repeat folds
            'note room view.camera "azimuth=1"\n'  # targeted: ignored
            'note view.sky "top=0.1,0.2,0.3"\n')
        assert view["camera"]["azimuth"] == 90.0
        assert view["camera"]["target"] == (0.0, 1.0, 0.0)
        assert view["sky"]["top"] == (0.1, 0.2, 0.3)
        checks += 1
        for bad in ('note view.camer "azimuth=1"',
                    'note view.camera "azimth=1"',
                    'note view.camera "distance=-3"',
                    'note view.sun "elevation=120"',
                    'note view.sky "top=1,2"',
                    'note view.camera "azimuth=1"\n'
                    'note view.camera "azimuth=2"'):
            try:
                parse_view_notes(bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"no error for {bad!r}")
        checks += 1
        assert dcc_render.lighting_from_view({}) \
            is dcc_render.DEFAULT_LIGHTING
        checks += 1

        def render_raw(scene_path, out, extra=()):
            r = subprocess.run(
                [sys.executable,
                 os.path.join(ROOT, "tools", "render.py"),
                 scene_path, "-o", out, "--width", "120",
                 "--height", "90", "--ss", "1"] + list(extra),
                capture_output=True, text=True, cwd=ROOT)
            assert r.returncode == 0, r.stdout + r.stderr
            return open(out, "rb").read()

        cam_scene = os.path.join(td, "viewcam.scene")
        with open(cam_scene, "w") as f:
            f.write(SCENE.replace("}", '  note "view.camera" '
                    '"azimuth=90 elevation=10 distance=6 '
                    'target=0,1,0";\n}'))
        by_note = render_raw(cam_scene, os.path.join(td, "vn.png"))
        by_flag = render_raw(
            cam_scene, os.path.join(td, "vf.png"),
            ["--no-view-notes", "--azimuth", "90",
             "--elevation", "10", "--distance", "6",
             "--target", "0,1,0"])
        assert by_note == by_flag  # note == explicit flags
        checks += 1
        # explicit flag wins over the note
        override = render_raw(cam_scene, os.path.join(td, "vo.png"),
                              ["--azimuth", "0"])
        plain = render_raw(
            cam_scene, os.path.join(td, "vp.png"),
            ["--no-view-notes", "--azimuth", "0",
             "--elevation", "10", "--distance", "6",
             "--target", "0,1,0"])
        assert override == plain and override != by_note
        checks += 1

        sun_scene = os.path.join(td, "viewsun.scene")
        with open(sun_scene, "w") as f:
            f.write(SCENE.replace("}", '  note "view.sun" '
                    '"azimuth=90 elevation=80 color=1.4,0.7,0.4 '
                    'ambient=0.1,0.1,0.2";\n'
                    '  note "view.sky" '
                    '"top=0.5,0.1,0.1 bottom=0.6,0.2,0.1";\n}'))
        lit = render_raw(sun_scene, os.path.join(td, "vs.png"),
                         ["--azimuth", "0", "--elevation", "10"])
        unlit = render_raw(sun_scene, os.path.join(td, "vu.png"),
                           ["--azimuth", "0", "--elevation", "10",
                            "--no-view-notes"])
        assert lit != unlit
        corner = np.asarray(Image.open(
            os.path.join(td, "vs.png")).convert("RGB")).astype(int)
        assert corner[2, 2][0] > corner[2, 2][2] + 30, corner[2, 2]
        checks += 1
        # malformed view note: clean error, no traceback
        bad_scene = os.path.join(td, "viewbad.scene")
        with open(bad_scene, "w") as f:
            f.write(SCENE.replace(
                "}", '  note "view.camera" "distance=-3";\n}'))
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "tools", "render.py"),
             bad_scene], capture_output=True, text=True, cwd=ROOT)
        assert r.returncode != 0 and "Traceback" not in r.stderr \
            and "view.camera" in r.stderr, r.stderr
        checks += 1

    print(f"  render: shadow {shadow_px}px, deterministic, "
          "material color/transparent blend/no glass shadow, "
          "geometry materials merged/transparent, emissive, "
          "gi emissive bounce/deterministic/opt-in, "
          "emissive direct sampling MIS units + gi4 warmth, "
          "bloom spill/deterministic/opt-in/no-op, "
          "texture sampling units + baked GLB vs face render, "
          "instanced expansion + partial paint, "
          "view notes parse/camera/sun-sky/override/error")
    print(f"\n{checks} passed, 0 failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
