// Optional Three.js adapter. Pass the caller's THREE namespace (tested r180).
// The caller owns the returned resources and the renderer/camera/lights.
export function threeFrame(THREE, frame) {
  const root = new THREE.Group();
  const meshes = new Map(), paints = new Map();
  function paint(v) {
    const key = v ? v.join(',') : '';
    if (!paints.has(key)) {
      const m = new THREE.MeshStandardMaterial({
        side: THREE.DoubleSide, flatShading: true,
        roughness: v ? v[4] : .6, opacity: v ? v[3] : 1,
        transparent: !!v && v[3] < 1,
      });
      if (v) {
        m.color.fromArray(v);
        m.emissive.fromArray(v, 5);
      }
      paints.set(key, m);
    }
    return paints.get(key);
  }
  function geometry(g) {
    if (!meshes.has(g)) {
      const geo = g ? new THREE.BufferGeometry() : new THREE.BoxGeometry();
      if (g) {
        geo.setAttribute('position', new THREE.BufferAttribute(g.positions, 3));
        if (g.uv) geo.setAttribute('uv', new THREE.BufferAttribute(g.uv, 2));
        geo.setIndex(new THREE.BufferAttribute(g.indices, 1));
        geo.computeVertexNormals();
        geo.userData.paths = g.faces.map(f => g.paths[f.pathSlot] ?? null);
      }
      meshes.set(g, geo);
    }
    return meshes.get(g);
  }
  const plain = new Map();
  function object(g, override) {
    if (!g) return new THREE.Mesh(geometry(null), paint(override));
    const geo = geometry(g);
    if (!override && plain.has(g)) return new THREE.Mesh(geo, plain.get(g));
    // Partial-paint overrides depend on the instance. Never modify a
    // prototype's shared groups when constructing another instance.
    const materials = [], slots = new Map();
    const target = override ? geo.clone() : geo;
    target.clearGroups();
    let last;
    for (const face of g.faces) {
      const path = g.paths[face.pathSlot];
      const use = override && (!g.paint || path === g.paint || path?.startsWith(g.paint+'/'));
      const slot = use ? -2 : face.slot;
      if (!slots.has(slot)) {
        slots.set(slot, materials.length);
        materials.push(paint(use ? override : g.materials[slot]));
      }
      const id = slots.get(slot);
      if (!last || last.materialIndex !== id) {
        target.addGroup(last ? last.start + last.count : 0, 0, id);
        last = target.groups.at(-1);
      }
      last.count += 3;
    }
    if (!override) plain.set(g, materials);
    return new THREE.Mesh(target, materials);
  }
  for (const g of frame.geometries) {
    const obj = object(g, null);
    obj.name = g.name || '';
    root.add(obj);
  }
  const boxes = new Map();
  for (const inst of frame.instances) {
    const matrix = new THREE.Matrix4().fromArray(inst.m);
    // Three.InstancedMesh does not support negative determinants.
    if (!inst.prototype && matrix.determinant() >= 0) {
      const mat = paint(inst.material);
      if (!boxes.has(mat)) boxes.set(mat, []);
      boxes.get(mat).push(inst);
      continue;
    }
    const obj = object(inst.prototype, inst.material);
    obj.matrixAutoUpdate = false;
    obj.matrix.copy(matrix);
    obj.name = inst.name || '';
    root.add(obj);
  }
  for (const [material, items] of boxes) {
    const obj = new THREE.InstancedMesh(geometry(null), material, items.length);
    obj.userData.names = items.map((inst, i) => {
      obj.instanceMatrix.array.set(inst.m, 16*i);
      return inst.name;
    });
    root.add(obj);
  }
  return root;
}

export function disposeThreeFrame(root) {
  const geometries = new Set(), materials = new Set();
  root.traverse(obj => {
    if (obj.isInstancedMesh) obj.dispose();
    if (!obj.isMesh) return;
    geometries.add(obj.geometry);
    for (const m of [].concat(obj.material)) materials.add(m);
  });
  root.removeFromParent();
  for (const resource of [...geometries, ...materials]) resource.dispose();
}
