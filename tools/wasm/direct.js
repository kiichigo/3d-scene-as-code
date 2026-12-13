// Synchronous, non-reentrant wasm32 imports. All views expire on return.
// Read memory.buffer anew on each call: the arena can grow between emits.
function directImports(memory, sink) {
  const decoder = new TextDecoder();
  function strings(buffer) {
    const bytes = new Uint8Array(buffer);
    const cache = new Map([[0, null]]);
    return ptr => {
      if (!cache.has(ptr)) {
        const end = bytes.indexOf(0, ptr);
        if (end < 0) throw Error('unterminated name');
        cache.set(ptr, decoder.decode(bytes.subarray(ptr, end)));
      }
      return cache.get(ptr);
    };
  }
  return {
    dcc_geometry_v1(name, nv, xyz, uv, nf, indices, nm, materials, slots,
                    np, paths, groups, prototype, paint) {
      const buffer = memory().buffer;
      const str = strings(buffer);
      sink.geometry({
        name: str(name >>> 0), prototype: !!prototype, paint: str(paint >>> 0),
        positions: new Float32Array(buffer, xyz >>> 0, nv * 3),
        uv: uv ? new Float32Array(buffer, uv >>> 0, nv * 2) : null,
        indices: new Uint32Array(buffer, indices >>> 0, nf * 3),
        materials: new Float32Array(buffer, materials >>> 0, nm * 8),
        slots: new Int32Array(buffer, slots >>> 0, nf),
        paths: Array.from(new Uint32Array(buffer, paths >>> 0, np), str),
        groups: new Int32Array(buffer, groups >>> 0, nf),
      });
    },
    dcc_instances_v1(ptr, count, stride) {
      const buffer = memory().buffer;
      const word = stride / 4;
      const data = new Float32Array(buffer, ptr >>> 0, count * word);
      const ids = new Uint32Array(buffer, ptr >>> 0, data.length);
      const str = strings(buffer);
      sink.instances({
        count, data, stride: word, matrixOffset: 2,
        shape: i => str(ids[i * word]),
        path: i => str(ids[i * word + 1]),
        material: i => ids[i * word + 26]
          ? data.subarray(i * word + 18, i * word + 26) : null,
      });
    },
  };
}
if (typeof module !== 'undefined') module.exports = { directImports };
