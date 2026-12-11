#!/usr/bin/env python3
"""Tests for the Wasm build (v0.63 experiment, v0.83 libm).

Builds scenes to freestanding wasm32 modules (tools/wasm/) and
runs them under Node, comparing numeric output with the native
build. Every scene must match byte for byte, including trig
scenes: since v0.83 both targets use the runtime's own rt_*f
libm (glibc sinf/cosf are off by 1 ulp on ~1% of inputs, which
is what made the pendulum differ in the last printed digit
before; see DESIGN v0.63/v0.83).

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
        # byte-identical scenes, trig included (v0.83)
        for scene, args in [
                ("examples/chair.scene", []),
                ("examples/materials.scene", ["--summary"]),
                ("examples/procedural_materials.scene", []),
                ("examples/pendulum.scene",
                 ["--frames", "24", "--dt", "0.0416667"]),
                ("examples/geometry.scene", []),
                ("examples/fractal_tree.scene", []),
                ("examples/cloth.scene", ["--time", "1.0"]),
                # exact mesh distance/intersection (v0.97):
                # double arithmetic + BVH traversal must agree
                ("examples/mesh_gap.scene", []),
                ("examples/instanced_chairs.scene", []),
                # partial paint (v1.02): prototype_paint line
                # and scoped override must agree byte for byte
                ("examples/book_paint.scene", []),
                # quat values (v1.04): slerp/log/exp blends
                # authored in scene code, same runtime helpers
                ("examples/quat_motion.scene",
                 ["--frames", "24", "--dt", "0.3333333"]),
                # field gradient + smooth intersect (v1.05):
                # analytic tree differentiation and smax blend
                ("examples/field_gradient.scene", []),
                # domain warps (v1.06): twist/bend/mirror point
                # mapping (atan2 in bend) and warp gradients
                ("examples/field_warp.scene", []),
                # mandelbulb (v1.07): escape-time iteration in
                # double with the runtime's own rt_d* libm
                ("examples/mandelbulb.scene", []),
                # adaptive extraction (v1.08): octree refinement
                # order and hash/bitset decisions must agree
                ("examples/field_adaptive.scene", []),
                # field diagnostics (v1.10): probe estimation and
                # open-mesh queries are integer/sort work plus
                # the same field evaluation
                ("examples/field_diagnostics.scene", []),
                # quat[] + keyframe_quat (v1.16): slerp /
                # smoothstep / spherical-Bezier segments and a
                # checkpointed quat[] fold, same runtime code
                ("tests/cases/126_quat_array_keyframe.scene", []),
                # karakuri head bow via keyframe_quat_smooth
                # (v1.16 rewrite), mid-bow frame
                ("experiments/exp_m_karakuri.scene",
                 ["--time", "0.3"]),
                # joint hierarchy idiom (v1.19): FK chain fold
                # over mat4[] state, same composition order
                ("examples/joint_chain.scene",
                 ["--time", "1.3"]),
                ("tests/cases/128_joint.scene", []),
                # raycast placement (v1.24): BVH traversal,
                # tie-breaking and double arithmetic must
                # agree byte for byte
                ("examples/raycast_placement.scene", []),
                ("tests/cases/129_raycast.scene", [])]:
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
