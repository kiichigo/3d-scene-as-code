/* Measure the playground text path (v1.12 structured-output
 * decision; v1.13 adds instanced prototype expansion):
 * per-chunk decode vs decodeChunks, parseOutput,
 * buildVertexData, collectFaces, on numeric output files.
 *
 * Usage:
 *   python3 dcc.py build experiments/exp_k_library.scene -o /tmp/lib
 *   /tmp/lib > /tmp/lib.txt
 *   node tools/wasm/bench_output.mjs /tmp/lib.txt [...]
 *
 * Prints one JSON line per file (medians, shared-CPU VM numbers
 * are indicative only; ratios are the point). */
import { readFileSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const tpl = readFileSync(join(here, 'playground_template.html'), 'utf8');
const src = tpl.match(/<script>\n([\s\S]*)\n<\/script>/)[1]
  .replace('__WASM_B64__', '""')
  .replace('__SCENE_NAME_JSON__', '"bench"');
const tmp = join(tmpdir(), 'llvm-dcc-bench-playground.cjs');
writeFileSync(tmp, src);
const pg = createRequire(import.meta.url)(tmp);

function median(xs) {
  const s = [...xs].sort((a, b) => a - b);
  return s[Math.floor(s.length / 2)];
}
function bench(fn, reps) {
  fn(); fn();
  const ts = [];
  for (let i = 0; i < reps; i++) {
    const t0 = performance.now();
    fn();
    ts.push(performance.now() - t0);
  }
  return +median(ts).toFixed(2);
}

const view = { azimuth: 45, elevation: 31, zoom: 1 };
for (const path of process.argv.slice(2)) {
  const bytes = readFileSync(path);
  const text = bytes.toString('utf8');
  const reps = bytes.length > 1e6 ? 15 : 51;
  /* host_write chunks approximated as one per output line;
   * the real printf chunk count is higher (v1.12: 131,832
   * chunks for 126,598 lines of the study scene). */
  const chunks = [];
  let start = 0;
  for (let i = 0; i < bytes.length; i++) {
    if (bytes[i] === 10) {
      chunks.push(bytes.subarray(start, i + 1));
      start = i + 1;
    }
  }
  const decoder = new TextDecoder();
  const parsed = pg.parseOutput(text);
  console.log(JSON.stringify({
    file: path,
    bytes: bytes.length,
    lines: chunks.length,
    instances: parsed.instances.length,
    prototypes: parsed.prototypes.length,
    expandedFaces: parsed.expandedFaces,
    geoFaces: parsed.geometries.reduce((s, g) => s + g.faces.length, 0),
    chunkDecodeMs: bench(() => {
      let s = '';
      for (const c of chunks) s += decoder.decode(c);
      return s.length;
    }, reps),
    decodeChunksMs: bench(() => pg.decodeChunks(chunks).length, reps),
    parseMs: bench(() => pg.parseOutput(text), reps),
    vertexMs: bench(() => pg.buildVertexData(parsed, view), reps),
    collectMs: bench(() => pg.collectFaces(parsed, view), reps),
  }));
}
