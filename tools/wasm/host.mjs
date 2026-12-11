#!/usr/bin/env node
// Host for the Wasm feasibility experiment (v0.63).
// Usage: node host.mjs <scene.wasm> [scene args...]
// The module imports env.host_write / env.host_exit and exports
// main + memory + malloc/free. argv is built in module memory,
// exactly the shape a browser page would use.
import { readFileSync, writeSync } from 'node:fs';

const [wasmPath, ...args] = process.argv.slice(2);
const bytes = readFileSync(wasmPath);

let memory = null;
const decoder = new TextDecoder();
let stdout = '';
let stderr = '';
class Exit extends Error {
  constructor(code) { super('exit'); this.code = code; }
}

const imports = {
  env: {
    host_write(fd, ptr, len) {
      const text = decoder.decode(new Uint8Array(memory.buffer, ptr, len));
      if (fd === 2) stderr += text; else stdout += text;
    },
    host_exit(code) { throw new Exit(code); },
  },
};

const t0 = performance.now();
const { instance } = await WebAssembly.instantiate(bytes, imports);
const tInstantiate = performance.now() - t0;
memory = instance.exports.memory;
const main = instance.exports.__main_argc_argv || instance.exports.main;
const { malloc } = instance.exports;

// Build argv: ["scene", ...args] as char* array in module memory.
const encoder = new TextEncoder();
const argvStrings = ['scene', ...args];
const ptrs = argvStrings.map((s) => {
  const encoded = encoder.encode(s + '\0');
  const p = malloc(encoded.length);
  new Uint8Array(memory.buffer, p, encoded.length).set(encoded);
  return p;
});
const argv = malloc(4 * (ptrs.length + 1));
const view = new DataView(memory.buffer);
ptrs.forEach((p, i) => view.setUint32(argv + 4 * i, p, true));
view.setUint32(argv + 4 * ptrs.length, 0, true);

let code = 0;
const t1 = performance.now();
try {
  code = main(ptrs.length, argv);
} catch (e) {
  if (e instanceof Exit) code = e.code;
  else throw e;
}
const tRun = performance.now() - t1;

writeSync(1, stdout);
writeSync(2, stderr);
writeSync(2,
  `host: instantiate=${tInstantiate.toFixed(2)}ms run=${tRun.toFixed(2)}ms ` +
  `memory=${memory.buffer.byteLength}B exit=${code}\n`);
process.exit(code);
