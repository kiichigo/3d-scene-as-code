#!/usr/bin/env python3
"""Simulation checkpoint cache verification (v0.11).

Checks, against examples/double_pendulum.scene (two distinct double
pendulums plus a deterministic re-evaluation of the first):
  - cold cache at t=10 recomputes every step (2 x 2400)
  - warm cache (fresh process, disk checkpoints) recomputes none and
    produces byte-identical stdout
  - warm cache at t=10.5 resumes from the t=10 checkpoint
    (2 x 120 steps) and matches a --no-sim-cache run exactly,
    which recomputes 3 x 2520 steps
    (the deterministic re-evaluation also misses with cache off)
  - sequential frame evaluation reuses the exact previous state:
    25 frames to t=1 recompute 2 x 240 steps total, vs 3 x 3000
    with the cache off, with identical stdout
  - a captured parameter change (dt) misses the cache instead of
    resuming from a state computed with different parameters
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build(scene, exe):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


def run(exe, args, cache_dir):
    env = dict(os.environ)
    env["DCC_SIM_CACHE_DIR"] = cache_dir
    r = subprocess.run([exe] + args + ["--sim-stats"],
                       capture_output=True, text=True, cwd=ROOT, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    m = re.search(r"recomputed_steps=(\d+)", r.stderr)
    assert m, f"no sim_stats in stderr:\n{r.stderr}"
    return r.stdout, int(m.group(1))


def main():
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "double_pendulum")
        build(os.path.join(ROOT, "examples", "double_pendulum.scene"), exe)
        cache = os.path.join(tmp, "cache")

        cold_out, cold_steps = run(exe, ["--time", "10"], cache)
        assert cold_steps == 4800, f"cold recomputed {cold_steps} != 4800"

        warm_out, warm_steps = run(exe, ["--time", "10"], cache)
        assert warm_steps == 0, f"warm recomputed {warm_steps} != 0"
        assert warm_out == cold_out, "warm-cache stdout differs from cold"

        later_out, later_steps = run(exe, ["--time", "10.5"], cache)
        assert later_steps == 240, \
            f"t=10.5 warm recomputed {later_steps} != 240"
        off_out, off_steps = run(
            exe, ["--time", "10.5", "--no-sim-cache"], cache)
        assert off_steps == 7560, f"cache-off recomputed {off_steps} != 7560"
        assert later_out == off_out, \
            "checkpoint-resumed stdout differs from from-scratch"

        frame_cache = os.path.join(tmp, "frame-cache")
        frames_out, frames_steps = run(
            exe, ["--frames", "25", "--dt", "0.0416667"], frame_cache)
        assert frames_steps == 480, \
            f"sequential frames recomputed {frames_steps} != 480"
        frames_off_out, frames_off_steps = run(
            exe, ["--frames", "25", "--dt", "0.0416667",
                  "--no-sim-cache"], frame_cache)
        assert frames_off_steps == 9000, \
            f"frames cache-off recomputed {frames_off_steps} != 9000"
        assert frames_out == frames_off_out, \
            "sequential-frame stdout differs with cache off"

        # Captured-parameter invalidation: dt enters the cache key, so
        # the second run must miss and recompute, matching cache-off.
        scene = os.path.join(tmp, "param.scene")
        with open(scene, "w") as f:
            f.write("""
compound state2(x: f32, v: f32) -> (x: f32, v: f32) {
  return (x, v);
}
compound step2(x: f32, v: f32, dt: f32) -> (x: f32, v: f32) {
  return (x + v * dt, v - 9.81 * dt);
}
scene(t: f32) {
  let dt = t;
  let s = fold i in range(240.0)
      from state2(0.0, 0.0) as state checkpoint 60 {
    step2(state.x, state.v, dt)
  };
  output s.x;
  output s.v;
}
""")
        param_exe = os.path.join(tmp, "param")
        build(scene, param_exe)
        param_cache = os.path.join(tmp, "param-cache")
        _, steps1 = run(param_exe, ["--time", "0.004166667"], param_cache)
        out2, steps2 = run(param_exe, ["--time", "0.008333334"],
                           param_cache)
        out2_off, _ = run(param_exe,
                          ["--time", "0.008333334", "--no-sim-cache"],
                          param_cache)
        assert steps1 == 240 and steps2 == 240, \
            f"parameter change did not miss cache: {steps1}, {steps2}"
        assert out2 == out2_off, "parameter-change result differs"

    print("PASS sim cache (cold 4800, warm 0, resume 240 vs 7560, "
          "frames 480 vs 9000, parameter invalidation)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
