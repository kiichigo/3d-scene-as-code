#!/usr/bin/env python3
"""Tests for material shaders (v1.21 spike, v1.35 scene-side
designation + stone).

tools/wasm/material_shader.py generates WGSL position -> color
functions (wood grain, stone) from the same expressions the
scene evaluates at generation time (lib/procedural.scene
wood_factor / stone_factor over fbm_f32 and runtime hash01 /
noise_f32). Designations normally come from the scene's
material.shader notes; playground.py reads them from a
--values-only evaluation, --material-shader overrides them
from the command line, --no-material-shader ignores them.

What is pinned here:
- spec parsing (defaults, overrides, readable errors);
- note parsing (targeted path / shape forms, several
  designations, strict errors, identical-repeat folding);
- generated WGSL carries the runtime hash constants verbatim
  and the baked parameters, and is deterministic;
- the Python mirrors equal the scene's generation-time
  material colors at piece centers, wood and stone (the seam
  is exact: integer hash identical, arithmetic to f32 rounding);
- the shader-designated halves of the example scene are flat
  in the numeric output (designation is view-side only);
- playground generation with no flags embeds both note
  designations; the flag overrides, --no-material-shader
  empties, a bad spec / bad note is a clean CLI error;
- the comparison PNG (coarse generation / fine generation /
  per-pixel mirror) renders.

The WGSL itself is not executed (no browser / WGSL validator
in the VM, same limitation as v0.79); the JS mirror is pinned
against this Python mirror in test_playground.py.

Run: python3 tests/test_material_shader.py
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools", "wasm"))
import material_shader as ms  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"{'ok' if cond else 'FAIL'}: {name}"
          + (f" ({detail})" if detail and not cond else ""))
    if not cond:
        failures.append(name)


SPEC = ("wood:prefix=shader/planks,freq=6,seed=3,"
        "dark=0.16/0.09/0.045,light=0.42/0.27/0.14")


def main():
    # ---- spec parsing ----
    cfg = ms.parse_spec(SPEC)
    check("spec parse",
          cfg["kind"] == "wood"
          and cfg["prefix"] == "shader/planks"
          and cfg["freq"] == 6.0 and cfg["seed"] == 3.0
          and cfg["dark"] == (0.16, 0.09, 0.045)
          and cfg["light"] == (0.42, 0.27, 0.14), str(cfg))
    cfg2 = ms.parse_spec("wood:prefix=a/b")
    check("spec defaults",
          cfg2["freq"] == 6.0 and cfg2["seed"] == 3.0
          and cfg2["dark"] == ms.DEFAULTS["wood"]["dark"],
          str(cfg2))
    stone = ms.parse_spec("stone:shape=slab,scale=2.5,seed=5,"
                          "dark=0.08/0.08/0.09,"
                          "light=0.55/0.54/0.52")
    check("stone spec parse",
          stone["kind"] == "stone" and stone["shape"] == "slab"
          and stone["prefix"] is None
          and stone["scale"] == 2.5, str(stone))
    for bad in ["", "wood", "checker:prefix=a", "wood:freq=6",
                "wood:prefix=", "wood:prefix=a,freq=0",
                "wood:prefix=a,freq=x", "wood:prefix=a,dark=1/2",
                "wood:prefix=a,rough=1", "wood:prefix=a,freq",
                "stone:prefix=a,freq=6", "wood:shape=x,scale=2",
                "wood:prefix=a,shape=x",
                "wood:prefix=a,dark=-1/0/0"]:
        try:
            ms.parse_spec(bad)
            check(f"spec rejects {bad!r}", False)
        except ValueError:
            check(f"spec rejects {bad!r}", True)

    # ---- note parsing (v1.35) ----
    notes = ms.parse_material_notes(
        'note shader/planks material.shader "kind=wood freq=6 '
        'seed=3 dark=0.16,0.09,0.045 light=0.42,0.27,0.14"\n'
        'note stone/slabs material.shader "kind=stone scale=2.5 '
        'seed=5 dark=0.08,0.08,0.09 light=0.55,0.54,0.52"\n'
        'note left "an ordinary note"\n'
        'note view.camera "azimuth=30"\n')
    stone_note = dict(stone, prefix="stone/slabs", shape=None)
    check("notes parse (two designations)",
          len(notes) == 2 and notes[0] == cfg
          and notes[1] == stone_note, str(notes))
    shape_note = ms.parse_material_notes(
        'note material.shader "kind=stone shape=slab"\n'
        'note material.shader "kind=stone shape=slab"\n')
    check("shape note + identical repeat folds",
          len(shape_note) == 1
          and shape_note[0]["shape"] == "slab", str(shape_note))
    check("no notes -> empty",
          ms.parse_material_notes('note left "x"\n') == [])
    for bad in [
            'note a/b material.shader "freq=6"',
            'note a/b material.shader "kind=checker"',
            'note a/b material.shader "kind=wood rough=1"',
            'note a/b material.shader "kind=wood scale=2"',
            'note a/b material.shader "kind=wood shape=x"',
            'note a/b material.shader "kind=wood prefix=a/b"',
            'note material.shader "kind=wood"',
            'note a/b material.shader "kind=wood freq"',
            'note a/b material.shader "kind=wood freq=6 freq=7"',
            'note a/b material.shader "kind=wood dark=1,2"',
            'note a/b material.gloss "kind=wood"',
            'note a/b material.shader "kind=wood"\n'
            'note a/b material.shader "kind=stone"']:
        try:
            ms.parse_material_notes(bad + "\n")
            check(f"note rejects {bad!r}", False)
        except ValueError:
            check(f"note rejects {bad!r}", True)

    # ---- WGSL generation ----
    wgsl = ms.material_wgsl([cfg, stone])
    check("wgsl entries + hash constants verbatim",
          "fn ms_color_1(p: vec3<f32>) -> vec3<f32>" in wgsl
          and "fn ms_color_2(p: vec3<f32>) -> vec3<f32>" in wgsl
          and "fn ms_material_color(id: i32" in wgsl
          and all(f"0x{c:08x}u" in wgsl
                  for c in ms.HASH_CONSTANTS))
    check("wgsl baked parameters",
          "p.x * 6.0" in wgsl and "0.16" in wgsl
          and "0.42" in wgsl and "    3.0);" in wgsl
          and "p * 2.5" in wgsl and "0.55" in wgsl)
    check("wgsl deterministic",
          ms.material_wgsl([cfg, stone]) == wgsl
          and ms.wood_wgsl(cfg) == ms.material_wgsl([cfg]))
    check("stub defines the same entry",
          "fn ms_material_color" in ms.STUB_WGSL
          and ms.material_wgsl([]) == ms.STUB_WGSL)
    # runtime C carries the same constants (the exactness seam)
    with open(os.path.join(ROOT, "runtime", "runtime.c"),
              encoding="utf-8") as f:
        runtime = f.read()
    check("hash constants match runtime.c",
          all(f"0x{c:08x}u" in runtime
              for c in ms.HASH_CONSTANTS))

    # ---- mirror basics ----
    check("hash at lattice == noise at lattice",
          ms.hash01((2, -1, 3), 5.0)
          == ms.noise_f32((2, -1, 3), 5.0))
    check("hash cell constant + seed varies",
          ms.hash01((0.2, 0.7, 0.0), 1.0)
          == ms.hash01((0.9, 0.1, 0.5), 1.0)
          and ms.hash01((0.2, 0.7, 0.0), 1.0)
          != ms.hash01((0.2, 0.7, 0.0), 2.0))
    check("non-finite -> 0",
          ms.hash01((float("inf"), 0, 0), 1.0) == 0.0
          and ms.noise_f32((0, float("nan"), 0), 1.0) == 0.0)

    # ---- mirror == generation-time scene colors ----
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "dcc.py"), "run",
         os.path.join(ROOT, "examples", "material_shader.scene")],
        capture_output=True, text=True, cwd=ROOT)
    check("example scene runs", r.returncode == 0,
          r.stderr[-500:])
    gen = []      # (center_x, center_z, material rgb)
    shader = []
    stone_gen = []    # (center_x, center_y, center_z, rgb)
    stone_shader = []
    lines = r.stdout.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"instance (\S+)((?: \S+){16})$", line)
        if not m:
            continue
        name = m.group(1)
        mat = [float(v) for v in m.group(2).split()]
        mm = re.match(r"material (\S+) (\S+) (\S+) ", lines[i + 1])
        rgb = tuple(float(mm.group(k)) for k in (1, 2, 3))
        entry = (mat[12], mat[14], rgb)
        if name.startswith("gen/planks/"):
            gen.append(entry)
        elif name.startswith("shader/planks/"):
            shader.append(entry)
        elif name.startswith("stone/gen/"):
            stone_gen.append((mat[12], 0.18, mat[14], rgb))
        elif name.startswith("stone/slabs/"):
            stone_shader.append(entry)
    check("example halves present",
          len(gen) == 24 and len(shader) == 4
          and len(stone_gen) == 16 and len(stone_shader) == 2,
          f"gen {len(gen)} shader {len(shader)} "
          f"stone_gen {len(stone_gen)} "
          f"stone_shader {len(stone_shader)}")
    # the example's own notes are the designations under test
    check("example notes designate wood + stone",
          ms.parse_material_notes(r.stdout) == [cfg, stone_note])
    worst = 0.0
    for cx, cz, rgb in gen:
        exp = ms.wood_color((cx, 0.0, cz), cfg)
        worst = max(worst,
                    *(abs(a - b) for a, b in zip(rgb, exp)))
    check("mirror == generation colors at piece centers",
          worst < 1e-5, f"worst diff {worst:g}")
    flat = tuple((d + l) / 2
                 for d, l in zip(cfg["dark"], cfg["light"]))
    check("shader half flat midpoint in numeric output",
          all(abs(a - b) < 1e-6
              for _, _, rgb in shader
              for a, b in zip(rgb, flat)),
          str(shader))
    worst = 0.0
    for cx, cy, cz, rgb in stone_gen:
        exp = ms.stone_color((cx, cy, cz), stone)
        worst = max(worst,
                    *(abs(a - b) for a, b in zip(rgb, exp)))
    check("stone mirror == generation colors at piece centers",
          worst < 1e-5, f"worst diff {worst:g}")
    stone_flat = tuple((d + l) / 2 for d, l
                       in zip(stone["dark"], stone["light"]))
    check("stone designated slabs flat in numeric output",
          all(abs(a - b) < 1e-6
              for _, _, rgb in stone_shader
              for a, b in zip(rgb, stone_flat)),
          str(stone_shader))

    # ---- playground generation: notes, flag, opt-out ----
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "ms_playground.html")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "wasm", "playground.py"),
             os.path.join(ROOT, "examples",
                          "material_shader.scene"),
             "-o", out, "--material-shader", SPEC],
            capture_output=True, text=True, cwd=ROOT)
        check("playground --material-shader generates",
              r.returncode == 0, r.stderr[-500:])
        if r.returncode == 0:
            with open(out, encoding="utf-8") as f:
                page = f.read()
            check("playground embeds config + generated WGSL",
                  '"prefix": "shader/planks"' in page
                  and "fn ms_color_1" in page
                  and "0x7feb352du" in page
                  and "__MATERIAL_SHADER" not in page)
        # no flags: the scene's notes designate both patterns
        out2 = os.path.join(tmp, "ms_notes_playground.html")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "wasm", "playground.py"),
             os.path.join(ROOT, "examples",
                          "material_shader.scene"),
             "-o", out2],
            capture_output=True, text=True, cwd=ROOT)
        check("playground without flags generates",
              r.returncode == 0, r.stderr[-500:])
        if r.returncode == 0:
            with open(out2, encoding="utf-8") as f:
                page = f.read()
            check("note designations embedded (wood + stone)",
                  '"kind": "wood"' in page
                  and '"kind": "stone"' in page
                  and '"prefix": "stone/slabs"' in page
                  and "fn ms_color_2" in page
                  and "__MATERIAL_SHADER" not in page)
        # --no-material-shader empties the designations
        out3 = os.path.join(tmp, "ms_none_playground.html")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "wasm", "playground.py"),
             os.path.join(ROOT, "examples",
                          "material_shader.scene"),
             "-o", out3, "--no-material-shader"],
            capture_output=True, text=True, cwd=ROOT)
        check("playground --no-material-shader generates",
              r.returncode == 0, r.stderr[-500:])
        if r.returncode == 0:
            with open(out3, encoding="utf-8") as f:
                page = f.read()
            check("opt-out embeds stub, no designations",
                  "MATERIAL_SHADERS = []" in page
                  and "fn ms_color_1" not in page)
        # a malformed material.shader note is a clean CLI error
        bad_scene = os.path.join(tmp, "bad_note.scene")
        with open(bad_scene, "w", encoding="utf-8") as f:
            f.write('scene(t: f32) {\n'
                    '  note "a/b" "material.shader" '
                    '"kind=checker";\n'
                    '  instance instances_one("box",'
                    ' mat4_identity());\n}\n')
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "wasm", "playground.py"),
             bad_scene, "-o", os.path.join(tmp, "bad.html")],
            capture_output=True, text=True, cwd=ROOT)
        check("bad material note is a clean CLI error",
              r.returncode == 2 and "kind" in r.stderr,
              f"rc {r.returncode} {r.stderr[-200:]}")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "wasm", "playground.py"),
             os.path.join(ROOT, "examples",
                          "material_shader.scene"),
             "--material-shader", "wood:freq=6"],
            capture_output=True, text=True, cwd=ROOT)
        check("bad spec is a clean CLI error",
              r.returncode == 2 and "prefix" in r.stderr,
              f"rc {r.returncode} {r.stderr[-200:]}")

        # ---- comparison PNG ----
        try:
            png = os.path.join(tmp, "compare.png")
            ms.render_comparison_png(png, cfg)
            check("comparison png renders",
                  os.path.getsize(png) > 10_000,
                  str(os.path.getsize(png)))
        except ImportError:
            print("skip: PIL not available for comparison png")

    print(f"{'FAIL' if failures else 'ok'}: "
          f"{len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
