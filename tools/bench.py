#!/usr/bin/env python3
"""Performance measurement (v0.33): compile / run / output / memory.

Measures, per scene:
  - frontend time (parse+check+IR generation, in-process)
  - opt / llc / clang-link times (the build() pipeline steps)
  - cached build time (build cache hit path)
  - run time (median of repeats) and peak RSS of the scene process
    (os.wait4 rusage), output size in bytes

Plus a collect-scaling probe: flat collect of N single-box parts
for several N, which exposes the quadratic merge-copy cost, and
the same total part count built by nested collect for contrast.

Usage: python3 tools/bench.py [--repeats N] [--quick]
       [--time-budget SECONDS]
A time-report line (v1.31) goes to stderr; the table ends
with highlights (fastest run, slowest compile, cached-build
speedup) -- the occasional speed boast, with numbers.
Output is a Markdown table on stdout; timings are wall clock on
this machine and will vary -- the point is the relative shape
(which stage dominates, how costs scale), not absolute numbers.
"""
import os
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import time_report  # noqa: E402
# the driver dcc.py is shadowed by the dcc/ package; load by path
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "dcc_driver", os.path.join(ROOT, "dcc.py"))
driver = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(driver)

LLVM_BIN = driver.LLVM_BIN

SCENES = [
    ("chair", "examples/chair.scene", []),
    ("stairs", "examples/stairs.scene", []),
    ("desk_room", "examples/desk_room.scene", []),
    ("room", "examples/room.scene", []),
    ("field", "examples/field.scene", []),
    ("tentacle x24f", "examples/tentacle.scene",
     ["--frames", "24", "--dt", "0.0416667"]),
    ("grid 40x40 chairs", "examples/grid.scene", []),
]


def run_timed(argv, stdout_path):
    """Fork/exec argv with stdout to a file; return (seconds,
    peak RSS MiB, output bytes). wait4 gives per-child rusage."""
    pid = os.fork()
    if pid == 0:
        fd = os.open(stdout_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
        os.dup2(fd, 1)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        os.execv(argv[0], argv)
    t0 = time.perf_counter()
    _, status, ru = os.wait4(pid, 0)
    dt = time.perf_counter() - t0
    if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        raise RuntimeError(f"command failed: {argv} status={status}")
    return dt, ru.ru_maxrss / 1024.0, os.path.getsize(stdout_path)


def build_breakdown(src, base_dir, filename, workdir):
    """Time frontend / opt / llc / clang separately, mirroring
    driver.build's pipeline. Returns (times dict, exe path)."""
    times = {}
    t0 = time.perf_counter()
    ir, _ = driver._compile(src, base_dir, filename)
    times["frontend"] = time.perf_counter() - t0
    ir_path = os.path.join(workdir, "scene.ll")
    bc_path = os.path.join(workdir, "scene.opt.bc")
    asm_path = os.path.join(workdir, "scene.s")
    exe_path = os.path.join(workdir, "scene")
    with open(ir_path, "w") as f:
        f.write(ir)
    steps = [
        ("opt", [os.path.join(LLVM_BIN, "opt"), "-O2", ir_path,
                 "-o", bc_path]),
        ("llc", [os.path.join(LLVM_BIN, "llc"),
                 "-relocation-model=pic", bc_path, "-o", asm_path]),
        ("clang", [os.path.join(LLVM_BIN, "clang"), asm_path,
                   driver.RUNTIME_C, "-o", exe_path, "-lm"]),
    ]
    for name, cmd in steps:
        t0 = time.perf_counter()
        subprocess.run(cmd, check=True, capture_output=True)
        times[name] = time.perf_counter() - t0
    times["ir_bytes"] = len(ir.encode())
    return times, exe_path


def bench_scene(label, rel_path, run_args, repeats, tmp):
    path = os.path.join(ROOT, rel_path)
    with open(path) as f:
        src = f.read()
    base_dir = os.path.dirname(path)
    workdir = tempfile.mkdtemp(dir=tmp)
    times, exe = build_breakdown(src, base_dir, path, workdir)

    # cached build: first build() populates, second is the hit path
    out_exe = os.path.join(workdir, "cached_scene")
    driver.build(src, out_exe, os.path.join(ROOT, "build"),
                 base_dir=base_dir, filename=path)
    t0 = time.perf_counter()
    info = driver.build(src, out_exe, os.path.join(ROOT, "build"),
                        base_dir=base_dir, filename=path)
    cached = time.perf_counter() - t0
    assert info["cached"], "second build should hit the cache"

    out_path = os.path.join(workdir, "out.txt")
    runs = [run_timed([exe] + run_args, out_path)
            for _ in range(repeats)]
    run_s = statistics.median(r[0] for r in runs)
    rss = max(r[1] for r in runs)
    out_bytes = runs[0][2]
    compile_s = sum(times[k] for k in ("frontend", "opt", "llc", "clang"))
    return {
        "label": label, "frontend": times["frontend"],
        "opt": times["opt"], "llc": times["llc"],
        "clang": times["clang"], "compile": compile_s,
        "cached": cached, "run": run_s, "rss": rss,
        "out": out_bytes, "ir": times["ir_bytes"],
    }


FLAT_COLLECT = """scene {
  let parts = collect i in range(%d.0) {
    instances_one("box",
      mat4_translation(vec3(i, 0.0, 0.0))
        * mat4_scale(vec3(0.5, 0.5, 0.5)))
  };
  instance parts;
  assert instances_count(parts) == %d.0;
}
"""

NESTED_COLLECT = """scene {
  let parts = collect row in range(%d.0) {
    collect col in range(%d.0) {
      instances_one("box",
        mat4_translation(vec3(col, 0.0, row))
          * mat4_scale(vec3(0.5, 0.5, 0.5)))
    }
  };
  instance parts;
  assert instances_count(parts) == %d.0;
}
"""


def bench_source(label, src, repeats, tmp):
    workdir = tempfile.mkdtemp(dir=tmp)
    _, exe = build_breakdown(src, ROOT, label, workdir)
    out_path = os.path.join(workdir, "out.txt")
    runs = [run_timed([exe], out_path) for _ in range(repeats)]
    return (label, statistics.median(r[0] for r in runs),
            max(r[1] for r in runs), runs[0][2])


def fmt_s(x):
    return f"{x * 1000:.0f}ms" if x < 1 else f"{x:.2f}s"


def main(argv):
    try:
        budget, argv = time_report.extract_budget(argv)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    timer = time_report.Timer()
    repeats = 3
    quick = "--quick" in argv
    if "--repeats" in argv:
        repeats = int(argv[argv.index("--repeats") + 1])
    if quick:
        repeats = 1
    tmp = tempfile.mkdtemp(prefix="dcc-bench-")
    print(f"# bench (repeats={repeats}, median run time)\n")
    print("| scene | frontend | opt | llc | clang | compile total "
          "| cached build | run | peak RSS | output |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    rows = []
    for label, rel, args in SCENES:
        r = bench_scene(label, rel, args, repeats, tmp)
        rows.append(r)
        print(f"| {r['label']} | {fmt_s(r['frontend'])} "
              f"| {fmt_s(r['opt'])} | {fmt_s(r['llc'])} "
              f"| {fmt_s(r['clang'])} | {fmt_s(r['compile'])} "
              f"| {fmt_s(r['cached'])} | {fmt_s(r['run'])} "
              f"| {r['rss']:.0f}MiB | {r['out'] / 1024:.0f}KiB |")
    print("\n## collect scaling (flat collect of N single-box parts)\n")
    print("| shape | run | peak RSS | output |")
    print("|---|---|---|---|")
    for n in (1000, 4000, 16000, 64000):
        if quick and n > 4000:
            continue
        label, run_s, rss, out = bench_source(
            f"flat collect {n}", FLAT_COLLECT % (n, n), repeats, tmp)
        print(f"| {label} | {fmt_s(run_s)} | {rss:.0f}MiB "
              f"| {out / 1024:.0f}KiB |")
    for side in (128, 256):
        n = side * side
        label, run_s, rss, out = bench_source(
            f"nested collect {side}x{side}={n}",
            NESTED_COLLECT % (side, side, n), repeats, tmp)
        print(f"| {label} | {fmt_s(run_s)} | {rss:.0f}MiB "
              f"| {out / 1024:.0f}KiB |")
    fastest = min(rows, key=lambda r: r["run"])
    slowest_compile = max(rows, key=lambda r: r["compile"])
    speedup = max(r["compile"] / r["cached"] for r in rows
                  if r["cached"] > 0)
    print(f"\nhighlights: fastest run {fastest['label']} "
          f"{fmt_s(fastest['run'])}; slowest compile "
          f"{slowest_compile['label']} "
          f"{fmt_s(slowest_compile['compile'])}; cached build "
          f"up to {speedup:.0f}x faster than compiling")
    timer.mark("bench")
    time_report.emit("bench", timer.phases, budget,
                     extra={"scenes": len(rows),
                            "repeats": repeats})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
