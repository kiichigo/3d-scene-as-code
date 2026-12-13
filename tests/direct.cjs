const assert = require('node:assert/strict');
const fs = require('node:fs');
const {directImports} = require('../tools/wasm/direct.js');
async function check(file) {
  let e, text = '', rows = [];
  const sink = {
    geometry(g) {
      const k = g.prototype ? 'prototype' : 'geometry';
      rows.push([k, g.name || '(none)', g.positions.length/3, g.indices.length/3]);
      if (g.paint) rows.push(['prototype_paint', g.paint]);
      for (let i=0; i<g.materials.length; i+=8)
        rows.push([k+'_material', ...g.materials.slice(i,i+8)]);
      for (const path of g.paths) rows.push([k+'_path', path]);
      for (let i=0; i<g.positions.length/3; ++i)
        rows.push([g.prototype ? 'prototype_vertex' : 'vertex',
          ...g.positions.slice(i*3,i*3+3), ...(g.uv ? g.uv.slice(i*2,i*2+2) : [])]);
      for (let i=0; i<g.indices.length/3; ++i) {
        const face = [g.prototype ? 'prototype_face' : 'face', ...g.indices.slice(i*3,i*3+3)];
        if (g.materials.length || g.paths.length) face.push(g.slots[i]);
        if (g.paths.length) face.push(g.groups[i]);
        rows.push(face);
      }
    },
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
    const expected = text.split('\n').filter(l => /^(instance|material|vertex|face|geometry\w*|prototype\w*) /.test(l));
    text = '';
    assert.equal(e.dcc_eval_direct_v1(t), 0);
    assert.doesNotMatch(text, /^(instance|material|vertex|face|geometry\w*|prototype\w*) /m);
    assert.ok(expected.length);
    assert.equal(rows.length, expected.length);
    rows.forEach((row, i) => {
      const tokens = expected[i].split(' ');
      if (row[0].endsWith('material') && tokens.length === 6) tokens.push('0','0','0');
      assert.equal(row.length, tokens.length);
      row.forEach((v, j) => assert.equal(v, typeof v === 'number' ?
        Math.fround(Number(tokens[j])) : tokens[j]));
    });
  }
  console.log('OK', file);
}
(async () => {for (const file of process.argv.slice(2)) await check(file);})();
