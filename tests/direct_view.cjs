// Inspect generated HTML in the same DOM-free mode as the playground tests.
const fs = require('node:fs');
const assert = require('node:assert/strict');
async function test(file) {
  const js = fs.readFileSync(file, 'utf8').split('<script>')[1].split('</script>')[0];
  const mod = {exports:{}};
  const pg = new Function('module', js + '\nreturn module.exports;')(mod);
  const {directImports, directFrame} = require("../tools/wasm/direct.js");
  const snapshot = directFrame();
  let e, text = '';
  const env = {...directImports(() => e.memory, snapshot.sink),
    host_exit(code) {throw Error(String(code));},
    host_write(fd,p,n) {text += Buffer.from(e.memory.buffer,p,n).toString();}};
  e = (await WebAssembly.instantiate(pg.b64ToBytes(pg.WASM_B64), {env})).instance.exports;
  assert.equal(e.dcc_eval_direct_v1(0), 0);
  const frame = Object.assign(pg.parseOutput(text), snapshot.frame);
  const diagnostics = text;
  text = '';
  assert.equal(e.dcc_eval(0), 0);
  const ref = pg.parseOutput(text);
  const view = {azimuth:35, elevation:24};
  const a = pg.buildVertexData(frame, view), b = pg.buildVertexData(ref, view);
  assert.deepEqual(a.counts, b.counts);
  assert.deepEqual(frame.outputs, ref.outputs);
  assert.equal(frame.assertOk, ref.assertOk);
  for (const k of ['opaque','transparent','grid']) {
    for (let i=0; i<a[k].length; ++i)
      if (Math.abs(a[k][i]-b[k][i]) > 1e-4) assert.fail(k+' '+i);
  }
  console.log(file, 'text bytes', text.length, 'direct diagnostics', diagnostics.length);
}
(async()=>{for(const path of process.argv.slice(2)) await test(path);})();
