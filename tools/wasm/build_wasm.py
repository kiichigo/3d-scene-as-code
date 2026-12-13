#!/usr/bin/env python3
"""Wasm feasibility experiment (v0.63): compile a scene to a
freestanding wasm32 module and run it under Node, comparing the
numeric output byte for byte with the native build.

Pipeline: scene -> LLVM IR (same frontend) -> opt -O2 ->
llc -march=wasm32 -> clang --target=wasm32 runtime.c + shim.c
(freestanding, tools/wasm/include) -> wasm-ld (imports:
env.host_write / env.host_exit only).

Usage: python3 tools/wasm/build_wasm.py <scene> [-- args...]
Writes build/<scene>.wasm and prints size / timing / diff result.
Exit code 0 iff wasm stdout == native stdout and exit codes match.
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
LLVM_BIN = os.environ.get(
    "LLVM_BIN", os.path.expanduser("~/workspace/tools/llvm/bin"))
WASM_DIR = os.path.join(ROOT, "tools", "wasm")


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise RuntimeError(f"command failed: {' '.join(cmd)}\n"
                           f"{r.stdout}{r.stderr}")
    return r


def build_wasm(scene_path, out_wasm, workdir, *, direct=False):
    # dcc.py (driver) shadows the dcc/ package name; load by path.
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "dcc_driver", os.path.join(ROOT, "dcc.py"))
    dcc_driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dcc_driver)
    with open(scene_path, encoding="utf-8") as f:
        src = f.read()
    ir = dcc_driver.compile_to_ir(
        src, base_dir=os.path.dirname(os.path.abspath(scene_path)),
        filename=scene_path)
    os.makedirs(workdir, exist_ok=True)
    ir_path = os.path.join(workdir, "scene.ll")
    bc_path = os.path.join(workdir, "scene.opt.bc")
    scene_obj = os.path.join(workdir, "scene.o")
    runtime_obj = os.path.join(workdir, "runtime.o")
    shim_obj = os.path.join(workdir, "shim.o")
    with open(ir_path, "w") as f:
        f.write(ir)
    t0 = time.perf_counter()
    run([os.path.join(LLVM_BIN, "opt"), "-O2", ir_path, "-o", bc_path])
    run([os.path.join(LLVM_BIN, "llc"), "-march=wasm32",
         "-filetype=obj", bc_path, "-o", scene_obj])
    clang = os.path.join(LLVM_BIN, "clang")
    # No -nostdinc: clang's builtin headers (stdint/limits/stddef/
    # stdarg) are target-independent and wanted; our include dir
    # shadows stdio/stdlib/string/math, which have no sysroot here.
    cflags = ["--target=wasm32", "-O2",
              "-I", os.path.join(WASM_DIR, "include"),
              "-fno-builtin", "-Wall", "-Wextra", "-Wno-unused-parameter",
              "-c"]
    if direct:
        cflags.append("-DDCC_DIRECT_V1")
    run([clang] + cflags + [os.path.join(ROOT, "runtime", "runtime.c"),
                            "-o", runtime_obj])
    run([clang] + cflags + [os.path.join(WASM_DIR, "shim.c"),
                            "-o", shim_obj])
    run([os.path.join(LLVM_BIN, "wasm-ld"),
         "--no-entry",
         "--export=__main_argc_argv", "--export=malloc", "--export=free",
         # scene-parameter host surface (v0.64): metadata reads,
         # validated set, re-evaluate -- the playground entrance
         "--export=dcc_param_count", "--export=dcc_param_name",
         "--export=dcc_param_type", "--export=dcc_param_default",
         "--export=dcc_param_has_range", "--export=dcc_param_range_lo",
         "--export=dcc_param_range_hi", "--export=dcc_set_param",
         "--export=dcc_eval",
         "--export-memory",
         "--initial-memory=1048576",
         "-z", "stack-size=262144",
         scene_obj, runtime_obj, shim_obj, "-o", out_wasm])
    return time.perf_counter() - t0


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    scene = argv[1]
    scene_args = argv[2:]
    if scene_args and scene_args[0] == "--":
        scene_args = scene_args[1:]
    name = os.path.splitext(os.path.basename(scene))[0]
    build_dir = os.path.join(ROOT, "build")
    os.makedirs(build_dir, exist_ok=True)
    out_wasm = os.path.join(build_dir, name + ".wasm")
    workdir = os.path.join(build_dir, "wasm-" + name)
    elapsed = build_wasm(scene, out_wasm, workdir)
    size = os.path.getsize(out_wasm)
    print(f"wasm: {out_wasm} {size} bytes, build {elapsed:.2f}s")

    # native reference
    native_exe = os.path.join(build_dir, "wasm-ref-" + name)
    run([sys.executable, os.path.join(ROOT, "dcc.py"), "build", scene,
         "-o", native_exe])
    t0 = time.perf_counter()
    native = subprocess.run([native_exe] + scene_args,
                            capture_output=True, text=True, timeout=120)
    native_t = time.perf_counter() - t0

    t0 = time.perf_counter()
    wasm = subprocess.run(
        ["node", os.path.join(WASM_DIR, "host.mjs"), out_wasm]
        + scene_args, capture_output=True, text=True, timeout=120)
    wasm_t = time.perf_counter() - t0
    # host.mjs appends its timing line to stderr; split it off
    wasm_stderr_lines = wasm.stderr.splitlines(keepends=True)
    host_line = ""
    if wasm_stderr_lines and wasm_stderr_lines[-1].startswith("host:"):
        host_line = wasm_stderr_lines.pop().strip()
    wasm_stderr = "".join(wasm_stderr_lines)

    same_out = wasm.stdout == native.stdout
    same_err = wasm_stderr == native.stderr
    same_code = wasm.returncode == native.returncode
    print(f"native: exit={native.returncode} "
          f"stdout={len(native.stdout)}B {native_t*1000:.1f}ms")
    print(f"wasm:   exit={wasm.returncode} "
          f"stdout={len(wasm.stdout)}B {wasm_t*1000:.1f}ms (node total)")
    if host_line:
        print(host_line)
    print(f"stdout identical: {same_out}, stderr identical: {same_err}, "
          f"exit identical: {same_code}")
    if not same_out:
        a = native.stdout.splitlines()
        b = wasm.stdout.splitlines()
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                print(f"first diff line {i}:\n  native: {x}\n  wasm:   {y}")
                break
        if len(a) != len(b):
            print(f"line counts: native {len(a)}, wasm {len(b)}")
    return 0 if (same_out and same_err and same_code) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
