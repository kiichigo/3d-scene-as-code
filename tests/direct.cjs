const assert = require('node:assert/strict');
const fs = require('node:fs');
const {directImports} = require('../tools/wasm/direct.js');
async function check(file) {
  let e, text = '', rows = [];
  const sink = {
    instances(batch) {
      const {count, data, stride, matrixOffset} = batch;
      for (let i = 0; i < count; ++i) {
        const name = [batch.path(i), batch.shape(i)].filter(Boolean).join('/');
        const start = i * stride + matrixOffset;
        rows.push(['instance', name, ...data.slice(start, start + 16)].filter(x => x !== ''));
        const m = batch.material(i);
        if (m) rows.push(['material', ...m]);
      }
    },
  };
  const env = {...directImports(() => e.memory, sink),
    host_write(fd, p, n) {text += Buffer.from(e.memory.buffer, p, n).toString();},
    host_exit(code) {throw Error(String(code));}};
  e = (await WebAssembly.instantiate(fs.readFileSync(file), {env})).instance.exports;
  for (const t of [0, .25, 0]) {
    text = ''; rows = [];
    assert.equal(e.dcc_eval(t), 0);
    const expected = text.split('\n').filter(l => /^(instance|material) /.test(l));
    text = '';
    assert.equal(e.dcc_eval_direct_v1(t), 0);
    assert.doesNotMatch(text, /^(instance|material) /m);
    assert.ok(expected.length);
    assert.equal(rows.length, expected.length);
    rows.forEach((row, i) => {
      const tokens = expected[i].split(' ');
      if (row[0] === 'material' && tokens.length === 6) tokens.push('0','0','0');
      assert.equal(row.length, tokens.length);
      row.forEach((v, j) => assert.equal(v, typeof v === 'number' ?
        Math.fround(Number(tokens[j])) : tokens[j]));
    });
  }
  console.log('OK', file);
}
(async () => {for (const file of process.argv.slice(2)) await check(file);})();
