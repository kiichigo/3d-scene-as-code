#!/usr/bin/env python3
"""LTO pipeline checks (v0.66).

The default native pipeline links the runtime as LLVM bitcode and
optimizes the whole program (internalize + opt), dissolving the
runtime boundary like compound boundaries. This pins:
- stdout/stderr/exit code identical to the separate-runtime
  pipeline (--no-lto) on a scene that crosses the boundary a lot
- the LTO executable is smaller and keeps far fewer rt_* symbols
  (unused runtime dead-stripped, small rt_* inlined)
- the whole-program optimized IR has no compound__ calls
  (boundary erasure still holds)

Performance numbers live in tools/lto_experiment.py / DESIGN v0.66;
this test only fixes the invariants.
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import importlib.util
spec = importlib.util.spec_from_file_location(
    "dcc_cli", os.path.join(ROOT, "dcc.py"))
dcc_cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dcc_cli)

LLVM_BIN = dcc_cli.LLVM_BIN


def rt_symbols(exe):
    r = subprocess.run([os.path.join(LLVM_BIN, "llvm-nm"), exe],
                       capture_output=True, text=True)
    return [p[2] for line in r.stdout.splitlines()
            for p in [line.split()]
            if len(p) == 3 and p[1] in "Tt"
            and p[2].startswith("rt_")]


def main():
    scene = os.path.join(ROOT, "examples", "chair.scene")
    with open(scene) as f:
        src = f.read()
    workdir = os.path.join(ROOT, "build")
    results = {}
    for lto in (True, False):
        exe = os.path.join(workdir, "test_lto_chair")
        info = dcc_cli.build(src, exe, workdir, use_cache=False,
                             base_dir=os.path.dirname(scene),
                             filename=scene, lto=lto)
        r = subprocess.run([exe], capture_output=True)
        with open(info["opt_ir"]) as f:
            opt_ir = f.read()
        results[lto] = (r, os.path.getsize(exe), rt_symbols(exe),
                        opt_ir)
    (r_lto, size_lto, syms_lto, ir_lto) = results[True]
    (r_old, size_old, syms_old, _) = results[False]
    assert r_lto.returncode == r_old.returncode == 0
    assert r_lto.stdout == r_old.stdout, "stdout differs under LTO"
    assert r_lto.stderr == r_old.stderr, "stderr differs under LTO"
    assert size_lto < size_old, (size_lto, size_old)
    assert len(syms_lto) < len(syms_old) // 4, \
        (len(syms_lto), len(syms_old))
    assert not re.search(r"call [^@]*@compound__", ir_lto), \
        "compound call survived whole-program optimization"
    print(f"lto ok: exe {size_old} -> {size_lto} bytes, "
          f"rt symbols {len(syms_old)} -> {len(syms_lto)}, "
          f"stdout identical ({len(r_lto.stdout)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
