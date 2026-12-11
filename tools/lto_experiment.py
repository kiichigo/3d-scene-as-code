#!/usr/bin/env python3
"""LTO experiment (v0.66): does the runtime boundary melt too?

Current pipeline: scene IR -> opt -O2 -> llc -> asm, then
clang asm + runtime.c (no -O flag, i.e. -O0) -> executable.
The compound boundary dissolves inside the scene IR, but every
rt_* call crosses into separately compiled C.

This script measures four backend variants per scene, sharing the
same frontend-generated scene IR:

  current         opt+llc on scene IR, clang asm+runtime.c (-O0)
  runtime-o2      same, but clang -O2 (isolates "runtime was -O0"
                  from actual cross-boundary optimization)
  lto             runtime.c -> LLVM bitcode (clang -O2 -emit-llvm),
                  llvm-link with scene IR, opt -O2 on the whole
                  program, llc, link
  lto-internalize lto + internalize pass (only main stays public),
                  so unused runtime code can be dead-stripped and
                  every rt_* call is an internal call

For each: backend compile time (median), executable size, run time
(median of repeated runs), stdout identity vs current, and how many
rt_* functions survive as symbols / call sites in the optimized IR.

Runtime bitcode compilation is reported separately: like the build
cache, it is a once-per-runtime.c cost, not per scene.

Usage: python3 tools/lto_experiment.py [--quick]
"""
import hashlib
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LLVM_BIN = os.environ.get(
    "LLVM_BIN", os.path.expanduser("~/workspace/tools/llvm/bin"))
RUNTIME_C = os.path.join(ROOT, "runtime", "runtime.c")
sys.path.insert(0, ROOT)

SCENES = [
    # (label, path, run args, run repeats)
    ("chair", "examples/chair.scene", [], 30),
    ("cafe", "experiments/exp_d_cafe.scene", [], 30),
    ("fractal_tree", "examples/fractal_tree.scene", [], 10),
    ("procedural", "examples/procedural_materials.scene", [], 30),
    ("cloth t=1", "examples/cloth.scene",
     ["--time", "1.0", "--no-sim-cache"], 5),
]


def tool(name):
    return os.path.join(LLVM_BIN, name)


def run_timed(cmd, **kw):
    t0 = time.perf_counter()
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    dt = time.perf_counter() - t0
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{r.stdout}{r.stderr}")
    return dt, r


def median_time(fn, reps):
    return statistics.median(fn() for _ in range(reps))


def rt_call_sites(ir_text):
    """(call sites, distinct callees) to rt_* in an IR text."""
    calls = re.findall(r"call [^@]*@(rt_[a-z0-9_]+)\(", ir_text)
    return len(calls), set(calls)


def rt_defined(ir_text):
    """rt_* functions still defined (not fully inlined away)."""
    return set(re.findall(r"define [^@]*@(rt_[a-z0-9_]+)\(", ir_text))


def rt_symbols(exe):
    r = subprocess.run([tool("llvm-nm"), exe],
                       capture_output=True, text=True)
    syms = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] in "Tt" and \
                parts[2].startswith("rt_"):
            syms.append(parts[2])
    return syms


def build_variant(variant, ir_path, runtime_bc, work, tag):
    """Returns (backend_seconds, exe_path, opt_ir_text_or_None)."""
    exe = os.path.join(work, f"{tag}_{variant}")
    steps = []

    def step(cmd):
        dt, _ = run_timed(cmd)
        steps.append(dt)

    opt_ir = None
    if variant in ("current", "runtime-o2"):
        bc = os.path.join(work, f"{tag}.opt.bc")
        asm = os.path.join(work, f"{tag}.s")
        step([tool("opt"), "-O2", ir_path, "-o", bc])
        step([tool("llc"), "-relocation-model=pic", bc, "-o", asm])
        cmd = [tool("clang")]
        if variant == "runtime-o2":
            cmd.append("-O2")
        cmd += [asm, RUNTIME_C, "-o", exe, "-lm"]
        step(cmd)
        # scene-only optimized IR for call-site counting
        _, r = run_timed([tool("opt"), "-O2", "-S", ir_path, "-o", "-"])
        opt_ir = r.stdout
    else:
        linked = os.path.join(work, f"{tag}_linked.bc")
        opt_bc = os.path.join(work, f"{tag}_linked.opt.bc")
        asm = os.path.join(work, f"{tag}_{variant}.s")
        step([tool("llvm-link"), ir_path, runtime_bc, "-o", linked])
        if variant == "lto-internalize":
            step([tool("opt"), "-passes=internalize,default<O2>",
                  "-internalize-public-api-list=main",
                  linked, "-o", opt_bc])
        else:
            step([tool("opt"), "-O2", linked, "-o", opt_bc])
        step([tool("llc"), "-relocation-model=pic", opt_bc, "-o", asm])
        step([tool("clang"), asm, "-o", exe, "-lm"])
        _, r = run_timed([tool("llvm-dis"), opt_bc, "-o", "-"]) \
            if os.path.exists(tool("llvm-dis")) else (0, None)
        if r is not None:
            opt_ir = r.stdout
    return sum(steps), exe, opt_ir


def main():
    quick = "--quick" in sys.argv
    scenes = SCENES[:2] if quick else SCENES
    with tempfile.TemporaryDirectory(prefix="lto-exp-") as work:
        # runtime bitcode: once-per-runtime.c cost
        runtime_bc = os.path.join(work, "runtime.bc")
        rt_bc_time, _ = run_timed(
            [tool("clang"), "-O2", "-emit-llvm", "-c", RUNTIME_C,
             "-o", runtime_bc])
        print(f"runtime.c -> bitcode (clang -O2): {rt_bc_time:.2f}s "
              f"({os.path.getsize(runtime_bc)} bytes, cacheable)")
        print()
        header = (f"{'scene':<14} {'variant':<16} {'compile':>8} "
                  f"{'exe KB':>8} {'run ms':>9} {'stdout':>8} "
                  f"{'rt syms':>8} {'rt gone':>8}")
        print(header)
        print("-" * len(header))
        print("(rt gone = rt_* functions the scene calls that no "
              "longer exist\n as functions after optimization: fully "
              "inlined or dead-stripped)")
        for label, rel, run_args, repeats in scenes:
            path = os.path.join(ROOT, rel)
            # frontend IR via the driver CLI (the dcc package would
            # shadow dcc.py on import); shared by all variants and
            # excluded from the backend compile times
            _, r = run_timed([sys.executable,
                              os.path.join(ROOT, "dcc.py"),
                              "emit-ir", path])
            ir = r.stdout
            tag = re.sub(r"[^a-z0-9]+", "_", label.lower())
            ir_path = os.path.join(work, f"{tag}.ll")
            with open(ir_path, "w") as f:
                f.write(ir)
            ref_hash = None
            scene_callees = None
            for variant in ("current", "runtime-o2", "lto",
                            "lto-internalize"):
                compile_s = median_time(
                    lambda: build_variant(variant, ir_path, runtime_bc,
                                          work, tag)[0], 3)
                _, exe, opt_ir = build_variant(
                    variant, ir_path, runtime_bc, work, tag)
                # run time: total of `repeats` runs / repeats, x3 med
                def one_batch():
                    t0 = time.perf_counter()
                    for _ in range(repeats):
                        r = subprocess.run([exe] + run_args,
                                           capture_output=True)
                    return (time.perf_counter() - t0) / repeats
                run_s = median_time(one_batch, 3)
                r = subprocess.run([exe] + run_args, capture_output=True)
                h = hashlib.sha256(r.stdout + r.stderr).hexdigest()[:8]
                if ref_hash is None:
                    ref_hash = h
                    ident = "ref"
                else:
                    ident = "same" if h == ref_hash else f"DIFF {h}"
                if scene_callees is None and opt_ir:
                    # scene-only optimized IR: every rt call here is
                    # a scene -> runtime boundary crossing
                    scene_callees = rt_call_sites(opt_ir)[1]
                gone = (f"{len(scene_callees - rt_defined(opt_ir))}"
                        f"/{len(scene_callees or [])}"
                        if variant.startswith("lto") and opt_ir
                        and scene_callees else "-")
                print(f"{label:<14} {variant:<16} {compile_s:>7.2f}s "
                      f"{os.path.getsize(exe)/1024:>8.1f} "
                      f"{run_s*1000:>9.1f} {ident:>8} "
                      f"{len(rt_symbols(exe)):>8} {gone:>8}")
            print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
