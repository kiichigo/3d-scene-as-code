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

        # scene parameters (v0.64): the dcc_param_* / dcc_set_param /
        # dcc_eval export surface a playground host uses. Metadata
        # must match the declaration, an out-of-range set must be
        # rejected, and evaluation after setting must reflect the
        # new values (and re-evaluation must reset assert state).
        scene = os.path.join(ROOT, "examples/scene_params.scene")
        wasm_path = os.path.join(tmp, "scene_params.wasm")
        build_wasm.build_wasm(scene, wasm_path,
                              os.path.join(tmp, "scene_params"))
        host = os.path.join(tmp, "param_host.mjs")
        with open(host, "w") as f:
            f.write(r"""
import { readFileSync, writeSync } from 'node:fs';
const bytes = readFileSync(process.argv[2]);
let memory = null;
const decoder = new TextDecoder();
let stdout = '';
class Exit extends Error { constructor(c) { super('exit'); this.code = c; } }
const imports = { env: {
  host_write(fd, ptr, len) {
    const s = decoder.decode(new Uint8Array(memory.buffer, ptr, len));
    if (fd !== 2) stdout += s;
  },
  host_exit(code) { throw new Exit(code); },
} };
const { instance } = await WebAssembly.instantiate(bytes, imports);
memory = instance.exports.memory;
const e = instance.exports;
const cstr = (ptr) => {
  const buf = new Uint8Array(memory.buffer);
  let end = ptr; while (buf[end] !== 0) end++;
  return decoder.decode(buf.subarray(ptr, end));
};
const meta = [];
for (let i = 0; i < e.dcc_param_count(); i++) {
  meta.push({
    name: cstr(e.dcc_param_name(i)), type: e.dcc_param_type(i),
    def: [0, 1, 2].map((k) => e.dcc_param_default(i, k)),
    hasRange: e.dcc_param_has_range(i),
    lo: e.dcc_param_range_lo(i), hi: e.dcc_param_range_hi(i),
  });
}
const rejected = e.dcc_set_param(0, 2.0, 0, 0);
const sets = [e.dcc_set_param(0, 0.7, 0, 0), e.dcc_set_param(1, 16, 0, 0),
              e.dcc_set_param(2, 0.2, 0.4, 0.9),
              e.dcc_set_param(3, 0, 0, 0)];
const code1 = e.dcc_eval(0.0);
const first = stdout; stdout = '';
const code2 = e.dcc_eval(0.0);
writeSync(1, JSON.stringify({ meta, rejected, sets, code1, code2,
                              same: first === stdout }) + '\n');
writeSync(1, first);
""")
        r = subprocess.run(["node", host, wasm_path],
                           capture_output=True, text=True, timeout=120)
        check("scene_params export host runs", r.returncode == 0,
              r.stderr[:200])
        if r.returncode == 0:
            import json
            head, _, body = r.stdout.partition("\n")
            info = json.loads(head)
            meta = info["meta"]
            check("scene_params metadata names/types",
                  [(m["name"], m["type"]) for m in meta] == [
                      ("seat_w", 0), ("steps", 1), ("tint", 3),
                      ("with_back", 2)], str(meta))
            check("scene_params metadata defaults/ranges",
                  meta[0]["def"][0] == 0.45 and meta[0]["hasRange"] == 1
                  and meta[0]["lo"] == 0.25 and meta[0]["hi"] == 0.8
                  and meta[1]["def"][0] == 12
                  and meta[2]["def"] == [0.8, 0.25, 0.2]
                  and meta[3]["def"][0] == 1, str(meta))
            check("scene_params out-of-range set rejected",
                  info["rejected"] == -1 and info["sets"] == [0, 0, 0, 0],
                  str(info))
            check("scene_params eval reflects set values",
                  info["code1"] == 0 and info["code2"] == 0
                  and info["same"]
                  and "output i32 16" in body
                  and "output bool 0" in body
                  and body.count("instance ") == 13 + 4 * 16 + 6,
                  body[-300:])
    print("FAILURES:" if failures else "all ok", failures or "")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
