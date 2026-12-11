#!/usr/bin/env python3
"""Tests for the Wasm feasibility experiment (v0.63).

Builds scenes to freestanding wasm32 modules (tools/wasm/) and
runs them under Node, comparing numeric output with the native
build. Scenes whose evaluation avoids libm trig (or where the
trig arguments happen to round the same) must match byte for
byte; the pendulum (sin/cos per frame) may differ in the last
printed digit on a few lines, because the shim's libm is
correctly rounded while glibc sinf/cosf are off by 1 ulp on
~1% of inputs (measured; see DESIGN v0.63). That difference is
asserted to stay at last-digit scale, not ignored.

Skips cleanly when node is not available.
Run: python3 tests/test_wasm.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools", "wasm"))
import build_wasm  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"{'ok' if cond else 'FAIL'}: {name}"
          + (f" ({detail})" if detail and not cond else ""))
    if not cond:
        failures.append(name)


def run_both(scene, args, tmp):
    name = os.path.splitext(os.path.basename(scene))[0]
    wasm_path = os.path.join(tmp, name + ".wasm")
    build_wasm.build_wasm(scene, wasm_path, os.path.join(tmp, name))
    native_exe = os.path.join(tmp, name + "-native")
    subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                    "build", scene, "-o", native_exe],
                   check=True, capture_output=True, text=True)
    native = subprocess.run([native_exe] + args, capture_output=True,
                            text=True, timeout=120)
    wasm = subprocess.run(
        ["node", os.path.join(ROOT, "tools", "wasm", "host.mjs"),
         wasm_path] + args, capture_output=True, text=True, timeout=120)
    # strip the host timing line from stderr
    lines = wasm.stderr.splitlines(keepends=True)
    if lines and lines[-1].startswith("host:"):
        lines.pop()
    return native, wasm, "".join(lines), os.path.getsize(wasm_path)


def main():
    if not shutil.which("node"):
        print("skip: node not available")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        # exact-match scenes
        for scene, args in [
                ("examples/chair.scene", []),
                ("examples/materials.scene", ["--summary"]),
                ("examples/procedural_materials.scene", [])]:
            native, wasm, wasm_err, size = run_both(
                os.path.join(ROOT, scene), args, tmp)
            check(f"{scene} stdout byte-identical",
                  wasm.stdout == native.stdout,
                  f"wasm {len(wasm.stdout)}B native {len(native.stdout)}B")
            check(f"{scene} stderr/exit identical",
                  wasm_err == native.stderr
                  and wasm.returncode == native.returncode)
            check(f"{scene} module size sane", 0 < size < 512 * 1024,
                  f"{size} bytes")

        # trig scene: last-digit differences only
        native, wasm, wasm_err, _ = run_both(
            os.path.join(ROOT, "examples/pendulum.scene"),
            ["--frames", "24", "--dt", "0.0416667"], tmp)
        a = native.stdout.splitlines()
        b = wasm.stdout.splitlines()
        check("pendulum line count identical", len(a) == len(b),
              f"{len(a)} vs {len(b)}")
        differing = [(x, y) for x, y in zip(a, b) if x != y]
        check("pendulum differing lines are few",
              len(differing) <= max(1, len(a) // 20),
              f"{len(differing)}/{len(a)}")
        max_rel = 0.0
        for x, y in differing:
            for u, v in zip(x.split(), y.split()):
                try:
                    fu, fv = float(u), float(v)
                except ValueError:
                    if u != v:
                        check("pendulum non-numeric tokens identical",
                              False, f"{u} vs {v}")
                    continue
                if fu != 0:
                    max_rel = max(max_rel, abs(fu - fv) / abs(fu))
        check("pendulum max relative diff at last-digit scale",
              max_rel < 1e-5, f"{max_rel:g}")
    print("FAILURES:" if failures else "all ok", failures or "")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
