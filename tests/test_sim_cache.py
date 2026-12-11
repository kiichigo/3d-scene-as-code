#!/usr/bin/env python3
"""Simulation checkpoint cache verification (v0.11, arrays v0.45).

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
  - array state (a vec3[] bundle, cloth-shaped) checkpoints the
    same way: cold recomputes all, warm none, resume only the new
    steps, all byte-identical to --no-sim-cache
  - a growing scan (state length changes between checkpoints)
    resumes correctly from a longer cached state
  - a captured array parameter change misses the cache
  - arena peak (--arena-stats) does not grow with frame count or
    fold step count: fold-step and frame generations bound it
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

        # Array state (v0.45): cloth-shaped bundle of vec3[] ports.
        # steps = floor(t * 100); checkpoint every 10 steps.
        scene = os.path.join(tmp, "array_state.scene")
        with open(scene, "w") as f:
            f.write("""
compound astate(pos: vec3[], prev: vec3[])
    -> (pos: vec3[], prev: vec3[]) {
  return (pos, prev);
}
scene(t: f32) {
  let steps = max(0, i32(floor(t * 100.0 + 0.001)));
  let init = collect j in range(20) { vec3(f32(j), 0.0, 0.0) };
  let s = fold i in range(steps)
      from astate(init, init) as state checkpoint 10 {
    astate(collect j in range(20) {
             state.pos[j] + vec3(0.01, 0.001 * f32(j), 0.0)
           },
           state.pos)
  };
  output s.pos[19].x;
  output s.pos[19].y;
  output s.prev[0].x;
}
""")
        array_exe = os.path.join(tmp, "array_state")
        build(scene, array_exe)
        array_cache = os.path.join(tmp, "array-cache")

        cold_out, cold_steps = run(array_exe, ["--time", "1.0"],
                                   array_cache)
        assert cold_steps == 100, f"array cold {cold_steps} != 100"
        warm_out, warm_steps = run(array_exe, ["--time", "1.0"],
                                   array_cache)
        assert warm_steps == 0, f"array warm {warm_steps} != 0"
        assert warm_out == cold_out, "array warm stdout differs"
        later_out, later_steps = run(array_exe, ["--time", "1.25"],
                                     array_cache)
        assert later_steps == 25, \
            f"array resume {later_steps} != 25"
        off_out, off_steps = run(
            array_exe, ["--time", "1.25", "--no-sim-cache"],
            array_cache)
        assert off_steps == 125, f"array off {off_steps} != 125"
        assert later_out == off_out, \
            "array resumed stdout differs from from-scratch"
        # sequential frames resume from the exact previous state
        frame_cache = os.path.join(tmp, "array-frame-cache")
        frames_out, frames_steps = run(
            array_exe, ["--frames", "11", "--dt", "0.1"], frame_cache)
        assert frames_steps == 100, \
            f"array frames {frames_steps} != 100"
        frames_off_out, _ = run(
            array_exe, ["--frames", "11", "--dt", "0.1",
                        "--no-sim-cache"], frame_cache)
        assert frames_out == frames_off_out, \
            "array frames stdout differs with cache off"

        # Growing scan: the state array grows every step, so cached
        # states are longer than the initial state.
        scene = os.path.join(tmp, "scan.scene")
        with open(scene, "w") as f:
            f.write("""
scene(t: f32) {
  let steps = max(0, i32(floor(t * 10.0 + 0.001)));
  let hist = fold i in range(steps) from array_empty_f32() as acc
      checkpoint 4 {
    acc + [f32(i) * 1.5]
  };
  output array_len(hist);
  output hist[array_len(hist) - 1.0];
}
""")
        scan_exe = os.path.join(tmp, "scan")
        build(scene, scan_exe)
        scan_cache = os.path.join(tmp, "scan-cache")
        cold_out, cold_steps = run(scan_exe, ["--time", "2.0"],
                                   scan_cache)
        assert cold_steps == 20, f"scan cold {cold_steps} != 20"
        later_out, later_steps = run(scan_exe, ["--time", "2.3"],
                                     scan_cache)
        assert later_steps == 3, f"scan resume {later_steps} != 3"
        off_out, _ = run(scan_exe, ["--time", "2.3", "--no-sim-cache"],
                         scan_cache)
        assert later_out == off_out, \
            "scan resumed stdout differs from from-scratch"

        # Captured array invalidation: the weights array contents
        # are part of the key, so changing them misses.
        scene = os.path.join(tmp, "captured_array.scene")
        with open(scene, "w") as f:
            f.write("""
scene(t: f32) {
  let weights = [t, 1.0];
  let s = fold i in range(30) from 0.0 as acc checkpoint 10 {
    acc + weights[0] + weights[1]
  };
  output s;
}
""")
        cap_exe = os.path.join(tmp, "captured_array")
        build(scene, cap_exe)
        cap_cache = os.path.join(tmp, "captured-cache")
        _, steps1 = run(cap_exe, ["--time", "1.0"], cap_cache)
        out2, steps2 = run(cap_exe, ["--time", "2.0"], cap_cache)
        out2_off, _ = run(cap_exe, ["--time", "2.0", "--no-sim-cache"],
                          cap_cache)
        assert steps1 == 30 and steps2 == 30, \
            f"captured array change did not miss: {steps1}, {steps2}"
        assert out2 == out2_off, "captured array result differs"

        # Arena boundedness (v0.45): peak live bytes must not grow
        # with frame count or with fold steps. The array-state
        # scene allocates a fresh 20-vec3 array per step; without
        # generation resets the peak grew linearly in both.
        def arena_peak(exe, args, cache_dir):
            env = dict(os.environ)
            env["DCC_SIM_CACHE_DIR"] = cache_dir
            r = subprocess.run([exe] + args + ["--arena-stats"],
                               capture_output=True, text=True,
                               cwd=ROOT, env=env)
            assert r.returncode == 0, r.stdout + r.stderr
            m = re.search(r"peak_live_bytes=(\d+)", r.stderr)
            assert m, f"no arena_stats in stderr:\n{r.stderr}"
            return int(m.group(1))

        peak5 = arena_peak(array_exe, ["--frames", "5", "--dt", "0.1",
                                       "--no-sim-cache"],
                           os.path.join(tmp, "arena-cache"))
        peak50 = arena_peak(array_exe, ["--frames", "50", "--dt", "0.1",
                                        "--no-sim-cache"],
                            os.path.join(tmp, "arena-cache"))
        assert peak50 <= peak5 + 4096, \
            f"arena peak grew with frames: {peak5} -> {peak50}"
        peak_short = arena_peak(array_exe, ["--time", "1.0",
                                            "--no-sim-cache"],
                                os.path.join(tmp, "arena-cache"))
        peak_long = arena_peak(array_exe, ["--time", "20.0",
                                           "--no-sim-cache"],
                               os.path.join(tmp, "arena-cache"))
        assert peak_long <= peak_short + 4096, \
            f"arena peak grew with steps: {peak_short} -> {peak_long}"

    print("PASS sim cache (cold 4800, warm 0, resume 240 vs 7560, "
          "frames 480 vs 9000, parameter invalidation, "
          "array state, growing scan, captured array, arena bounded)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
