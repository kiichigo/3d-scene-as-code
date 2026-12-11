#!/usr/bin/env python3
"""Field acceleration checks (v0.73).

Field evaluation propagates a clamp window through the expression
tree and prunes subtrees whose solid-box lower bound reaches the
window top; large unions get a BVH over their flattened leaves.
The invariant is exactness: accelerated output must be
byte-identical to the unpruned walk (DCC_FIELD_NO_ACCEL=1) --
including smooth blends, where a capped losing subtree must not
perturb the result by an ulp, and the Menger sponge extraction
that motivated the work (depth 3, 1263 tunnel boxes).

Timing is reported and bounded loosely (accelerated at least 3x
faster on the sponge; measured ~13x) so the test pins the
acceleration without flaking on a loaded machine.
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import importlib.util
spec = importlib.util.spec_from_file_location(
    "dcc_cli", os.path.join(ROOT, "dcc.py"))
dcc_cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dcc_cli)

MENGER = """
import "../lib/fractal.scene";
scene {
  let sponge = menger_sponge(3, 1.8);
  let mesh = field_to_geometry(sponge.shape,
    vec3(-1.0, -1.0, -1.0), vec3(1.0, 1.0, 1.0), 60.0);
  assert "sponge closed" geometry_closed(mesh);
  geometry "menger" mesh;
  output geometry_volume(mesh);
}
"""

# Every operator in one tree, plus a 200-leaf union (BVH path)
# subtracted from a smooth blend, extracted and sampled. The
# smooth-intersect clip (v1.05, dual window propagation) and the
# analytic gradient (lower-bound pruning of losing subtrees) are
# exercised on the same large tree: both must stay byte-identical
# to the unpruned walk. Domain warps (v1.06: twist / bend /
# mirror) get their own large unions below, so their solid-box
# lower bounds (child factor for twist/mirror, Lipschitz kappa
# for bend) prune BVH leaves and gradient subtrees on the same
# byte-identical terms.
COMPLEX = """
scene {
  let balls = collect i in range(200) {
    let x = -0.9 + 1.8 * mod(f32(i), 10.0) / 9.0;
    let y = -0.9 + 1.8 * mod(f32(i / 10), 10.0) / 9.0;
    let z = -0.45 + 0.9 * f32(i / 100);
    mat4_translation(vec3(x, y, z)) * field_sphere(0.16)
  };
  let core = field_smooth_union(
    mat4_scale(vec3(0.8, 0.6, 1.0)) * field_sphere(1.0),
    mat4_translation(vec3(0.7, 0.3, 0.0)) * field_torus(0.5, 0.2),
    0.35);
  let drilled = field_smooth_subtract(
    field_offset(field_box(vec3(2.2, 2.2, 2.2)), 0.08),
    field_cylinder(0.3, 3.0), 0.05);
  let lattice = field_intersect(
    field_repeat(field_capsule(vec3(-0.2, 0.0, 0.0),
                               vec3(0.2, 0.0, 0.0), 0.05),
                 vec3(0.4)),
    field_box(vec3(1.6, 1.6, 1.6)));
  let shape = field_subtract(
    field_union(core, field_union(drilled, lattice)), balls);
  let clipped = field_smooth_intersect(
    shape, field_offset(field_box(vec3(2.4, 2.4, 2.4)), 0.05),
    0.2);
  let mesh = field_to_geometry(shape,
    vec3(-1.4, -1.4, -1.4), vec3(1.4, 1.4, 1.4), 48.0);
  geometry "complex" mesh;
  output geometry_volume(mesh);
  let cmesh = field_to_geometry(clipped,
    vec3(-1.4, -1.4, -1.4), vec3(1.4, 1.4, 1.4), 32.0);
  output geometry_volume(cmesh);
  let twisted = collect i in range(40) {
    let x = -1.05 + 2.1 * mod(f32(i), 8.0) / 7.0;
    let y = -0.75 + 1.5 * f32(i / 8) / 4.0;
    mat4_translation(vec3(x, y, 0.55))
      * field_twist(field_box(vec3(0.16, 0.34, 0.16)), 2.0)
  };
  let bent = collect i in range(30) {
    let y = -0.9 + 1.8 * f32(i) / 29.0;
    mat4_translation(vec3(0.0, y, -0.55))
      * field_bend(field_box(vec3(1.8, 0.09, 0.12)), 0.55)
  };
  let mirrored = field_mirror(
    mat4_translation(vec3(0.45, -0.4, 0.0)) * field_sphere(0.3),
    vec3(1.0, 0.35, 0.0));
  let warp_shape = field_union(twisted,
                               field_union(bent, mirrored));
  let wmesh = field_to_geometry(warp_shape,
    vec3(-1.5, -1.3, -1.0), vec3(1.5, 1.3, 1.0), 40.0);
  output geometry_volume(wmesh);
  // Adaptive extraction (v1.08) samples the same tree through
  // field_eval / field_eval_grad (tolerance flatness test), so
  // its mesh must also be byte-identical accelerated or not.
  let amesh = field_to_geometry_adaptive(shape,
    vec3(-1.4, -1.4, -1.4), vec3(1.4, 1.4, 1.4), 64.0, 0.005);
  assert "adaptive complex closed" geometry_closed(amesh);
  geometry "complex_adaptive" amesh;
  output geometry_face_count(amesh);
  output geometry_volume(amesh);
  // Face estimation (v1.10) probes through the same evaluation,
  // so estimates must agree accelerated or not too.
  output field_to_geometry_face_estimate(shape,
    vec3(-1.4, -1.4, -1.4), vec3(1.4, 1.4, 1.4), 96.0);
  output field_to_geometry_adaptive_face_estimate(shape,
    vec3(-1.4, -1.4, -1.4), vec3(1.4, 1.4, 1.4), 96.0, 0.005);
  for i in range(500) {
    let x = -1.2 + 2.4 * mod(f32(i), 10.0) / 9.0;
    let y = -1.2 + 2.4 * mod(f32(i / 10), 10.0) / 9.0;
    let z = -1.2 + 2.4 * f32(i / 100) / 4.0;
    output field_eval(shape, vec3(x, y, z));
    output field_eval(clipped, vec3(x, y, z));
    output field_gradient(shape, vec3(x, y, z));
    output field_gradient(clipped, vec3(x, y, z));
    output field_eval(warp_shape, vec3(x, y, z));
    output field_gradient(warp_shape, vec3(x, y, z));
  }
}
"""


# Mandelbulb leaves (v1.07) in a large union: the escape-time
# primitive's solid box [-2, 2]^3 with lower-bound factor 1/4
# must prune BVH leaves and gradient subtrees on the same
# byte-identical terms as every other node. Extraction of the
# union plus eval/gradient samples across it.
MANDELBULB = """
scene {
  let bulbs = collect i in range(40) {
    let x = -1.05 + 2.1 * mod(f32(i), 8.0) / 7.0;
    let y = -0.75 + 1.5 * f32(i / 8) / 4.0;
    mat4_translation(vec3(x, y, 0.0))
      * mat4_scale(vec3(0.16))
      * field_mandelbulb(8.0, 10.0)
  };
  let mesh = field_to_geometry(bulbs,
    vec3(-1.5, -1.2, -0.5), vec3(1.5, 1.2, 0.5), 40.0);
  geometry "bulbs" mesh;
  output geometry_volume(mesh);
  let amesh = field_to_geometry_adaptive(bulbs,
    vec3(-1.5, -1.2, -0.5), vec3(1.5, 1.2, 0.5), 48.0, 0.01);
  assert "adaptive bulbs closed" geometry_closed(amesh);
  geometry "bulbs_adaptive" amesh;
  output geometry_face_count(amesh);
  output geometry_volume(amesh);
  for i in range(200) {
    let x = -1.4 + 2.8 * mod(f32(i), 10.0) / 9.0;
    let y = -1.1 + 2.2 * mod(f32(i / 10), 10.0) / 9.0;
    let z = -0.4 + 0.8 * f32(i / 100);
    output field_eval(bulbs, vec3(x, y, z));
    output field_gradient(bulbs, vec3(x, y, z));
  }
}
"""


def run_both(name, src):
    exe = os.path.join(ROOT, "build", f"test_field_accel_{name}")
    dcc_cli.build(src, exe, os.path.join(ROOT, "build"),
                  use_cache=False,
                  base_dir=os.path.join(ROOT, "examples"),
                  filename=f"<{name}>")
    results = {}
    for accel in (True, False):
        env = dict(os.environ)
        if accel:
            env.pop("DCC_FIELD_NO_ACCEL", None)
        else:
            env["DCC_FIELD_NO_ACCEL"] = "1"
        t0 = time.perf_counter()
        r = subprocess.run([exe], capture_output=True, env=env)
        results[accel] = (r, time.perf_counter() - t0)
    (r_accel, t_accel), (r_exact, t_exact) = \
        results[True], results[False]
    assert r_accel.returncode == r_exact.returncode == 0, \
        (r_accel.returncode, r_exact.returncode,
         r_accel.stderr[:200], r_exact.stderr[:200])
    assert r_accel.stdout == r_exact.stdout, \
        f"{name}: accelerated stdout differs from exact walk"
    assert r_accel.stderr == r_exact.stderr, \
        f"{name}: accelerated stderr differs from exact walk"
    print(f"field_accel {name}: stdout identical "
          f"({len(r_accel.stdout)} bytes), "
          f"exact {t_exact:.2f}s -> accel {t_accel:.2f}s")
    return t_accel, t_exact


def main():
    t_accel, t_exact = run_both("menger3", MENGER)
    assert t_accel * 3 < t_exact, \
        f"menger3 acceleration too small: {t_exact:.2f}s -> " \
        f"{t_accel:.2f}s"
    run_both("complex", COMPLEX)
    run_both("mandelbulb", MANDELBULB)
    print("field_accel ok")


if __name__ == "__main__":
    main()
