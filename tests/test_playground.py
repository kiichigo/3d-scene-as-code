#!/usr/bin/env python3
"""Tests for the browser playground generator (v0.65, WebGPU
preview v0.79, prototype expansion v1.13, material shader
v1.21).

Generates the single-file HTML for examples/scene_params.scene,
checks it is self-contained (no external references), then runs
the embedded script under Node: pure helpers (md5 / shape colors
against preview_iso.py, numeric-output parsing), the embedded
Wasm module end to end (metadata -> set -> eval -> parse),
drawScene against a stub 2D context, vertex-buffer construction
and view-projection math, and the WebGPU renderer against a
recording stub GPU (pipeline descriptors, WGSL entry points,
draw calls). DOM wiring runs against a stub DOM, which has no
navigator.gpu, so the Canvas 2D fallback path is exercised.
Real-browser rendering and real WGSL compilation are not
covered here (no browser / WGSL validator in the VM); the page
itself is the deliverable for that check.

Skips cleanly when node or the LLVM toolchain is not available.
Run: python3 tests/test_playground.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import preview_iso  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"{'ok' if cond else 'FAIL'}: {name}"
          + (f" ({detail})" if detail and not cond else ""))
    if not cond:
        failures.append(name)


HARNESS = r"""
const fs = require('node:fs');
const pg = require(process.argv[2]);
const expectedColors = JSON.parse(process.argv[3]);
const result = {};

// md5 test vectors (RFC 1321)
result.md5Empty = pg.md5hex('');
result.md5Abc = pg.md5hex('abc');
// shape colors must match preview_iso.py exactly (palette + hash)
result.colors = {};
for (const name of Object.keys(expectedColors)) {
  result.colors[name] = pg.shapeColor(name);
}
result.linearWhite = pg.linearToSrgb255([1, 1, 1]);
result.srgbRoundTrip = pg.srgb255ToLinear(
  pg.linearToSrgb255([0.8, 0.25, 0.2]));

// parser: instance+material, geometry block, splat, assert/note
const sample = [
  'instance room/chair1/leg 1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1',
  'material 0.8 0.25 0.2 1 0.6',
  'instance 1 0 0 0 0 1 0 0 0 0 1 0 2 0 0 1',
  'geometry vase 3 1',
  'geometry_material 0.1 0.35 0.55 1 0.08 0.1 0.05 0.0',
  'vertex 0 0 0',
  'vertex 1 0 0',
  'vertex 0 1 0',
  'face 0 1 2 0',
  'splat 0 1 0 0.01 0 0 0.01 0 0.01 0.5 1 0 0',
  'output i32 12',
  'assert ok "fine"',
  'assert FAIL "bad": 1 == 2 is false',
  'require FAIL chair "seat_h > 0": -1 > 0 is false',
  'note params "hello"',
].join('\n');
const parsed = pg.parseOutput(sample);
result.parsed = {
  instances: parsed.instances.length,
  material: parsed.instances[0].material,
  unnamed: parsed.instances[1].name,
  geometries: parsed.geometries.length,
  geoFaces: parsed.geometries[0].faces.length,
  geoSlot: parsed.geometries[0].faces[0].slot,
  splats: parsed.splats.length,
  assertOk: parsed.assertOk,
  assertFails: parsed.assertFails.length,
  requireFails: parsed.requireFails.length,
  notes: parsed.notes.length,
  outputs: parsed.outputs.length,
};

// v1.12 text path: decodeChunks joins byte chunks before one
// decode (multibyte split across chunks survives), and the fast
// parser keeps instanced-block elements (drawn as boxes),
// UV-carrying vertices and path-slot faces straight.
const enc = new TextEncoder();
const noteBytes = enc.encode('note key "日本語"\n');
result.decodeChunks = pg.decodeChunks(
  [noteBytes.subarray(0, 11), noteBytes.subarray(11),
   new Uint8Array(0)]);
result.decodeChunksEmpty = pg.decodeChunks([]);
const sample2 = [
  'instanced 1 2',
  'prototype leg 3 1',
  'prototype_material 0.9 0.8 0.7 1 0.6',
  'prototype_vertex 0 0 0 0.25 0.75',
  'prototype_vertex 1 0 0',
  'prototype_vertex 0 1 0',
  'prototype_face 0 1 2 0',
  'instance hall/chair1/leg 1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1',
  'material 0.2 0.1 0.05 1 0.6 0.5 0.25 0',
  'instance hall/chair2/leg 1 0 0 0 0 1 0 0 0 0 1 0 1 0 0 1',
  'geometry (none) 3 1',
  'geometry_material 0.1 0.2 0.3 0.5 0.4',
  'geometry_path room/armchair',
  'vertex 0 0 0 0 0',
  'vertex 1 0 0 1 0',
  'vertex 0 1 0 0 1',
  'face 0 1 2 0 0',
  'assert ok line=3',
].join('\n');
const parsed2 = pg.parseOutput(sample2);
result.parsed2 = {
  instances: parsed2.instances.length,
  prototypes: parsed2.prototypes.length,
  expandedFaces: parsed2.expandedFaces,
  bound: parsed2.instances.map((i) => i.prototype !== null),
  emissive: parsed2.instances[0].material.slice(5, 8),
  geometries: parsed2.geometries.length,
  geoName: parsed2.geometries[0].name,
  geoVerts: parsed2.geometries[0].verts.length,
  geoSlot: parsed2.geometries[0].faces[0].slot,
  assertOk: parsed2.assertOk,
};

// v1.13 prototype expansion: partial paint (cover + cover/band
// take the element material, pages keep the prototype's), no
// element material (prototype materials, shape-name fallback
// for a material-less face), empty prototype (suppressed, not
// boxed), unbound element (box), and a plain instance with a
// bound shape name outside the block (still a box: binding is
// scoped to the block).
const ident = '1 0 0 0 0 1 0 0 0 0 1 0';
const sample3 = [
  'instanced 2 4',
  'prototype book 6 3',
  'prototype_paint cover',
  'prototype_material 0.72 0.64 0.47 1 0.9',
  'prototype_material 0.5 0.4 0.1 1 0.35',
  'prototype_path cover',
  'prototype_path pages',
  'prototype_path cover/band',
  'prototype_vertex 0 0 0',
  'prototype_vertex 1 0 0',
  'prototype_vertex 0 1 0',
  'prototype_vertex 2 0 0',
  'prototype_vertex 3 0 0',
  'prototype_vertex 2 1 0',
  'prototype_face 0 1 2 0 1',
  'prototype_face 3 4 5 -1 0',
  'prototype_face 0 1 2 1 2',
  'prototype empty 0 0',
  `instance a/book ${ident} 0 0 0 1`,
  'material 0.8 0.1 0.1 1 0.6',
  `instance b/book ${ident} 5 0 0 1`,
  `instance shelf/empty ${ident} 9 0 0 1`,
  `instance shelf/rock ${ident} 12 0 0 1`,
  `instance other/book ${ident} 20 0 0 1`,
].join('\n');
const parsed3 = pg.parseOutput(sample3);
const vd3 = pg.buildVertexData(
  parsed3, { azimuth: 45, elevation: 31, zoom: 1 });
const faceColor = (vd, f) => [...vd.opaque.slice(
  f * 3 * pg.VERTEX_STRIDE + 6, f * 3 * pg.VERTEX_STRIDE + 9)];
result.paint = {
  instances: parsed3.instances.length,
  prototypes: parsed3.prototypes.length,
  paintPath: parsed3.prototypes[0].paint,
  expandedFaces: parsed3.expandedFaces,
  bound: parsed3.instances.map((i) => i.prototype !== null),
  opaqueVertices: vd3.counts.opaqueVertices,
  transparentVertices: vd3.counts.transparentVertices,
  // book1: pages keep prototype, cover + cover/band painted
  book1Colors: [faceColor(vd3, 0), faceColor(vd3, 1),
                faceColor(vd3, 2)],
  // book2 (no element material): pages + band keep prototype,
  // material-less cover falls back to the shape-name color
  book2Colors: [faceColor(vd3, 3), faceColor(vd3, 4),
                faceColor(vd3, 5)],
  book2Fallback: pg.srgb255ToLinear(pg.shapeColor('b/book')),
  boundsMax: vd3.bounds.max,
  collectedFaces: pg.collectFaces(
    parsed3, { azimuth: 45, elevation: 31, zoom: 1 }).faces.length,
};
// full override (no paint path): sample2 element 1 material
// replaces the prototype face, element 2 keeps it
const vd2 = pg.buildVertexData(
  parsed2, { azimuth: 45, elevation: 31, zoom: 1 });
result.fullOverride = {
  opaqueVertices: vd2.counts.opaqueVertices,
  colors: [faceColor(vd2, 0), faceColor(vd2, 1)],
  emissive: [...vd2.opaque.slice(10, 13)],
};
// transparent element material under partial paint: only the
// painted face goes to the transparent set
const sample4 = [
  'instanced 1 1',
  'prototype book 6 2',
  'prototype_paint cover',
  'prototype_material 0.72 0.64 0.47 1 0.9',
  'prototype_path cover',
  'prototype_path pages',
  'prototype_vertex 0 0 0',
  'prototype_vertex 1 0 0',
  'prototype_vertex 0 1 0',
  'prototype_vertex 2 0 0',
  'prototype_vertex 3 0 0',
  'prototype_vertex 2 1 0',
  'prototype_face 0 1 2 0 1',
  'prototype_face 3 4 5 -1 0',
  `instance shelf/book ${ident} 0 0 0 1`,
  'material 0.8 0.1 0.1 0.3 0.6',
].join('\n');
const vd4 = pg.buildVertexData(
  pg.parseOutput(sample4), { azimuth: 45, elevation: 31, zoom: 1 });
result.paintTransparent = {
  opaqueVertices: vd4.counts.opaqueVertices,
  transparentVertices: vd4.counts.transparentVertices,
  alpha: vd4.transparent[9],
};
// mirrored element: winding flips (bake semantics), so the
// Canvas backface cull keeps both triangles; bounds come from
// prototype vertices, not the unit box
const sample5 = [
  'instanced 1 2',
  'prototype tri 3 1',
  'prototype_vertex 0 0 0',
  'prototype_vertex 1 0 0',
  'prototype_vertex 0 1 0',
  'prototype_face 0 1 2',
  `instance a/tri ${ident} 0 0 0 1`,
  'instance b/tri -1 0 0 0 0 1 0 0 0 0 1 0 3 0 0 1',
].join('\n');
const parsed5 = pg.parseOutput(sample5);
const vd5 = pg.buildVertexData(
  parsed5, { azimuth: 45, elevation: 31, zoom: 1 });
result.mirror = {
  opaqueVertices: vd5.counts.opaqueVertices,
  boundsMin: vd5.bounds.min,
  boundsMax: vd5.bounds.max,
  collectedFaces: pg.collectFaces(
    parsed5, { azimuth: 45, elevation: 31, zoom: 1 }).faces.length,
};
result.pathUnder = [
  pg.pathUnder('cover', 'cover'), pg.pathUnder('cover/band', 'cover'),
  pg.pathUnder('cover2', 'cover'), pg.pathUnder(null, 'cover'),
];

// embedded wasm end to end, exactly as the page drives it
(async () => {
  let memory = null;
  let stdout = '';
  const decoder = new TextDecoder();
  class ExitError extends Error {
    constructor(code) { super('exit'); this.code = code; }
  }
  const imports = { env: {
    host_write(fd, ptr, len) {
      const s = decoder.decode(new Uint8Array(memory.buffer, ptr, len));
      if (fd !== 2) stdout += s;
    },
    host_exit(code) { throw new ExitError(code); },
  } };
  const bytes = pg.b64ToBytes(pg.WASM_B64);
  result.wasmMagic = [...bytes.slice(0, 4)];
  result.wasmSize = bytes.length;
  const { instance } = await WebAssembly.instantiate(bytes, imports);
  memory = instance.exports.memory;
  const e = instance.exports;
  const cstr = (ptr) => {
    const buf = new Uint8Array(memory.buffer);
    let end = ptr;
    while (buf[end] !== 0) end++;
    return decoder.decode(buf.subarray(ptr, end));
  };
  result.meta = [];
  for (let i = 0; i < e.dcc_param_count(); i++) {
    result.meta.push({
      name: cstr(e.dcc_param_name(i)), type: e.dcc_param_type(i),
      def: [0, 1, 2].map((k) => e.dcc_param_default(i, k)),
      hasRange: e.dcc_param_has_range(i),
      lo: e.dcc_param_range_lo(i), hi: e.dcc_param_range_hi(i),
    });
  }
  result.rejected = e.dcc_set_param(0, 2.0, 0, 0);
  result.sets = [e.dcc_set_param(0, 0.7, 0, 0),
                 e.dcc_set_param(1, 16, 0, 0),
                 e.dcc_set_param(2, 0.2, 0.4, 0.9),
                 e.dcc_set_param(3, 0, 0, 0)];
  result.evalCode = e.dcc_eval(0.0);
  const evaluated = pg.parseOutput(stdout);
  result.evalInstances = evaluated.instances.length;
  result.evalAssertOk = evaluated.assertOk;
  result.evalOutputs = evaluated.outputs;

  // drawScene against a stub 2D context
  let fills = 0, strokes = 0, arcs = 0;
  const ctx = {
    fillStyle: '', strokeStyle: '', globalAlpha: 1, lineWidth: 1,
    font: '',
    fillRect() { fills++; },
    beginPath() {}, moveTo() {}, lineTo() {}, closePath() {},
    fill() { fills++; }, stroke() { strokes++; },
    arc() { arcs++; }, fillText() {},
  };
  const view = { azimuth: 45, elevation: 31, zoom: 1 };
  const stats = pg.drawScene(ctx, 900, 600, evaluated, view, null);
  result.draw = { fills, strokes, arcs,
                  drawnFaces: stats.drawnFaces,
                  faceCount: stats.faceCount,
                  fitScale: stats.fit.scale };
  // re-draw with the returned fit (parameter-change path) and a
  // rotated view must not throw and must keep the fit
  const stats2 = pg.drawScene(
    ctx, 900, 600, evaluated,
    { azimuth: 120, elevation: 10, zoom: 1.5 }, stats.fit);
  result.draw2FitSame = stats2.fit === stats.fit;
  // sample scene (geometry + splat) also draws
  const stats3 = pg.drawScene(ctx, 900, 600, parsed, view, null);
  result.sampleDrawn = stats3.drawnFaces;

  // --- WebGPU vertex data (v0.79) ---
  const vd = pg.buildVertexData(parsed, view);
  result.vertexCounts = vd.counts;
  result.vertexStride = pg.VERTEX_STRIDE;
  result.boundsMin = vd.bounds.min;
  result.boundsMax = vd.bounds.max;
  // transparent + emissive instance goes to the transparent set
  const glass = pg.parseOutput([
    'instance glass 1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1',
    'material 0.5 0.6 0.7 0.3 0.1 2.0 1.0 0.5',
    'instance lamp 1 0 0 0 0 1 0 0 0 0 1 0 3 0 0 1',
    'material 0.1 0.1 0.1 1 0.5 3.0 2.0 1.0',
  ].join('\n'));
  const gvd = pg.buildVertexData(glass, view);
  result.glassCounts = gvd.counts;
  result.glassAlpha = gvd.transparent[9];
  result.glassEmissive = [...gvd.transparent.slice(10, 13)];
  result.lampEmissive = [...gvd.opaque.slice(10, 13)];
  // view-projection: azimuth/elevation 0 looks down -Z from +Z;
  // center maps to NDC origin at z=0.5, nearer point to z=0
  const fit = { center: [0, 0, 0], radius: 2 };
  const mvp = pg.makeViewProjection(
    fit, { azimuth: 0, elevation: 0, zoom: 1 }, 1);
  const apply = (p) => [0, 1, 2, 3].map((row) =>
    mvp[row] * p[0] + mvp[4 + row] * p[1]
    + mvp[8 + row] * p[2] + mvp[12 + row]);
  result.mvpCenter = apply([0, 0, 0]);
  result.mvpNear = apply([0, 0, 2]);
  result.mvpFar = apply([0, 0, -2]);
  result.mvpRight = apply([2, 0, 0]);
  result.gpuFit = pg.computeGpuFit(vd.bounds);
  result.wgslHasEntryPoints =
    pg.WGSL_SOURCE.includes('@vertex')
    && pg.WGSL_SOURCE.includes('fn vs_main')
    && pg.WGSL_SOURCE.includes('@fragment')
    && pg.WGSL_SOURCE.includes('fn fs_main')
    && pg.WGSL_SOURCE.includes('@builtin(front_facing)');

  // --- material shaders (v1.21 wood, v1.35 notes + stone):
  // JS mirror values are pinned against the Python mirror /
  // scene numeric output in test_material_shader.py; here the
  // designation plumbing: shader_id marking in vertex data,
  // Canvas face-center recoloring, and the WGSL branch. This
  // playground's scene declares no material.shader notes, so
  // the designation list is empty and the WGSL carries the
  // stub.
  result.materialShaderDefault = pg.MATERIAL_SHADERS;
  result.wgslHasShaderBranch =
    pg.WGSL_SOURCE.includes('ms_material_color(i32(in.shader_id')
    && pg.WGSL_SOURCE.includes('@location(4) shader_id');
  const msCfg = [{ kind: 'wood', prefix: 'shader/planks',
    shape: null, freq: 6, seed: 3, dark: [0.16, 0.09, 0.045],
    light: [0.42, 0.27, 0.14] }];
  const stoneCfg = { kind: 'stone', prefix: null, shape: 'slab',
    scale: 2.5, seed: 5, dark: [0.08, 0.08, 0.09],
    light: [0.55, 0.54, 0.52] };
  result.stoneSample = pg.stoneColorJS([0.5, 0.18, 2.2],
                                       stoneCfg);
  // designation precedence (v1.35): longest path prefix wins,
  // shape applies only where no path matches
  const msMulti = [stoneCfg,
    { ...msCfg[0], prefix: 'shader' }, msCfg[0]];
  result.msIndex = [
    pg.materialShaderIndex('shader/planks/plank5/plank', msMulti),
    pg.materialShaderIndex('shader/other/plank', msMulti),
    pg.materialShaderIndex('stone/slabs/slab', msMulti),
    pg.materialShaderIndex('stone/slabs/block', msMulti),
    pg.materialShaderIndex('shader/planks/slab', msMulti),
  ];
  result.woodSamples = [
    pg.woodColorJS([-1.75, 0, -1.25], msCfg[0]),
    pg.woodColorJS([0.25, 0, 0.5], msCfg[0]),
    pg.hash01JS([2, -1, 3], 5),
    pg.noiseJS([2, -1, 3], 5),
  ];
  const msScene = pg.parseOutput([
    'instance gen/planks/plank1/plank 0.5 0 0 0 0 0.08 0 0 0 0 3 0 -0.25 -0.04 0 1',
    'material 0.29 0.18 0.09 1 0.55',
    'instance shader/planks/plank5/plank 0.5 0 0 0 0 0.08 0 0 0 0 3 0 0.25 -0.04 0 1',
    'material 0.29 0.18 0.09 1 0.55',
    'instance shader/planks2/plank 0.5 0 0 0 0 0.08 0 0 0 0 3 0 0.75 -0.04 0 1',
    'material 0.29 0.18 0.09 1 0.55',
  ].join('\n'));
  const msVd = pg.buildVertexData(msScene, view, msCfg);
  result.msShaderTriangles = msVd.counts.shaderTriangles;
  result.msOpaqueVertices = msVd.counts.opaqueVertices;
  // shader_id attribute (offset 13) is 1 exactly on the
  // designated plank's 36 vertices, 0 elsewhere (segment
  // boundary: shader/planks2 does not match shader/planks)
  let msOnes = 0, msZeros = 0;
  for (let i = 13; i < msVd.opaque.length; i += pg.VERTEX_STRIDE) {
    if (msVd.opaque[i] === 1) msOnes++;
    else if (msVd.opaque[i] === 0) msZeros++;
  }
  result.msShaderIdOnes = msOnes;
  result.msShaderIdZeros = msZeros;
  const msPlain = pg.buildVertexData(msScene, view, []);
  result.msNoShaderTriangles = msPlain.counts.shaderTriangles;
  // Canvas fallback: designated faces recolor from the
  // expression at face centers, others keep material color
  const msFaces = pg.collectFaces(msScene, view, msCfg).faces;
  const plainFaces = pg.collectFaces(msScene, view, []).faces;
  result.msCanvasFaceCounts = [msFaces.length, plainFaces.length];
  result.msCanvasRecolored = msFaces.some(
    (f, i) => JSON.stringify(f.rgb)
      !== JSON.stringify(plainFaces[i].rgb));

  // --- WebGPU renderer against a recording stub GPU ---
  const gpuLog = { pipelines: [], draws: [], submits: 0,
                   writeBuffers: [], shaderCode: null,
                   configured: null, depthTextures: 0 };
  const stubBuffer = () => ({ destroy() {} });
  const stubDevice = {
    lost: new Promise(() => {}),
    queue: {
      writeBuffer(buf, offset, data) {
        gpuLog.writeBuffers.push(data.byteLength);
      },
      submit(cmds) { gpuLog.submits += cmds.length; },
    },
    createShaderModule(desc) {
      gpuLog.shaderCode = desc.code;
      return {};
    },
    createBindGroupLayout(desc) { return { desc }; },
    createPipelineLayout(desc) { return { desc }; },
    createRenderPipeline(desc) {
      gpuLog.pipelines.push(desc);
      return { desc };
    },
    createBuffer(desc) { return stubBuffer(); },
    createBindGroup(desc) { return { desc }; },
    createTexture(desc) {
      gpuLog.depthTextures++;
      gpuLog.depthDesc = desc;
      return { createView: () => ({}), destroy() {} };
    },
    createCommandEncoder() {
      return {
        beginRenderPass(desc) {
          gpuLog.passDesc = desc;
          return {
            setBindGroup() {},
            setPipeline(p) { this.pipeline = p; },
            setVertexBuffer() {},
            draw(count) {
              gpuLog.draws.push({
                topology: this.pipeline.desc.primitive.topology,
                depthWrite: this.pipeline.desc.depthStencil
                  .depthWriteEnabled,
                blend: Boolean(this.pipeline.desc.fragment
                  .targets[0].blend),
                count,
              });
            },
            end() {},
          };
        },
        finish() { return {}; },
      };
    },
  };
  const stubGpu = {
    requestAdapter: async () => ({
      requestDevice: async () => stubDevice,
    }),
    getPreferredCanvasFormat: () => 'bgra8unorm',
  };
  const stubCanvas = {
    width: 0, height: 0,
    getContext(kind) {
      if (kind !== 'webgpu') return null;
      return {
        configure(desc) { gpuLog.configured = desc; },
        getCurrentTexture: () => ({ createView: () => ({}) }),
      };
    },
  };
  const renderer = await pg.createWebGpuRenderer(
    stubCanvas, stubGpu, null);
  const sceneData = renderer.setScene(evaluated, view);
  result.gpuSceneCounts = sceneData.counts;
  const drawCounts = renderer.draw(
    view, pg.computeGpuFit(sceneData.bounds), 900, 600);
  result.gpuDrawCounts = drawCounts;
  // second draw at same size reuses the depth texture
  renderer.draw(view, pg.computeGpuFit(sceneData.bounds), 900, 600);
  result.gpu = {
    pipelines: gpuLog.pipelines.map((p) => ({
      topology: p.primitive.topology,
      cullMode: p.primitive.cullMode,
      depthFormat: p.depthStencil.format,
      depthWrite: p.depthStencil.depthWriteEnabled,
      blend: Boolean(p.fragment.targets[0].blend),
      vertexEntry: p.vertex.entryPoint,
      fragmentEntry: p.fragment.entryPoint,
      stride: p.vertex.buffers[0].arrayStride,
      locations: p.vertex.buffers[0].attributes
        .map((a) => a.shaderLocation),
    })),
    draws: gpuLog.draws.slice(),
    submits: gpuLog.submits,
    writeBuffers: gpuLog.writeBuffers,
    shaderMatches: gpuLog.shaderCode === pg.WGSL_SOURCE,
    configuredFormat: gpuLog.configured.format,
    depthTextures: gpuLog.depthTextures,
    depthDescFormat: gpuLog.depthDesc.format,
    clearValue: gpuLog.passDesc.colorAttachments[0].clearValue,
    depthClear: gpuLog.passDesc.depthStencilAttachment
      .depthClearValue,
  };
  // transparent scene: grid + opaque + transparent draws
  const drawsBeforeGlass = gpuLog.draws.length;
  const glassData = renderer.setScene(glass, view);
  renderer.draw(view, pg.computeGpuFit(glassData.bounds), 900, 600);
  result.gpuGlassDraws = gpuLog.draws.slice(drawsBeforeGlass);
  // unavailable WebGPU must throw (caller falls back to 2D)
  let gpuError = null;
  try {
    await pg.createWebGpuRenderer(stubCanvas, null, null);
  } catch (err) { gpuError = err.message; }
  result.gpuUnavailableThrows = gpuError !== null;

  process.stdout.write(JSON.stringify(result) + '\n');
})().catch((err) => {
  process.stderr.write(String(err && err.stack || err) + '\n');
  process.exit(1);
});
"""


DOM_HARNESS = r"""
// Minimal DOM stub: run the page script's initPlayground (UI
// generation from metadata, slider re-evaluation, out-of-range
// handling, reset) without a browser. Canvas is a recording stub.
class El {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.listeners = {};
    this.textContent = ''; this.value = ''; this.checked = false;
    this.type = ''; this.className = ''; this.title = '';
    this.clientWidth = 900; this.clientHeight = 600;
    this.width = 0; this.height = 0;
    const classes = new Set();
    this.classList = {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      toggle: (c, force) => {
        if (force === undefined) {
          classes.has(c) ? classes.delete(c) : classes.add(c);
        } else if (force) classes.add(c); else classes.delete(c);
      },
      contains: (c) => classes.has(c),
    };
  }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.children.push(node); return node; }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  dispatch(type) {
    for (const fn of this.listeners[type] || []) fn({ target: this });
  }
  setPointerCapture() {}
  getContext() {
    return {
      fillStyle: '', strokeStyle: '', globalAlpha: 1, lineWidth: 1,
      font: '', setTransform() {}, fillRect() {}, beginPath() {},
      moveTo() {}, lineTo() {}, closePath() {}, fill() {},
      stroke() {}, arc() {}, fillText() {},
    };
  }
}
const registry = {};
for (const id of ['app', 'params', 'status', 'messages', 'outputs',
                  'view', 'view-gpu', 'renderer-status',
                  'time-range', 'time-value', 'play',
                  'reset', 'fit']) {
  registry[id] = new El(id.startsWith('view') ? 'canvas' : 'div');
}
registry['view-gpu'].hidden = true;
registry['time-range'].max = '10';
global.document = {
  getElementById: (id) => registry[id] || null,
  createElement: (tag) => new El(tag),
};
global.window = { devicePixelRatio: 1, addEventListener() {} };
let rafQueue = [];
global.requestAnimationFrame = (cb) => { rafQueue.push(cb); return 1; };
const flushRaf = () => {
  const queue = rafQueue; rafQueue = [];
  for (const cb of queue) cb(performance.now());
};
const walk = (el, out = []) => {
  out.push(el);
  for (const child of el.children) walk(child, out);
  return out;
};
(async () => {
  require(process.argv[2]);  // triggers initPlayground via DOM stub
  await new Promise((r) => setTimeout(r, 200));
  const result = {};
  result.paramWraps = registry.params.children.length;
  result.rendererStatus = registry['renderer-status'].textContent;
  result.gpuCanvasHidden = registry['view-gpu'].hidden === true;
  result.initialStatus = registry.status.textContent;
  result.initialOutputs = registry.outputs.textContent;
  const els = walk(registry.params);
  const ranges = els.filter((e) => e.type === 'range');
  const numbers = els.filter((e) => e.type === 'number');
  result.controls = {
    ranges: ranges.length, numbers: numbers.length,
    checkboxes: els.filter((e) => e.type === 'checkbox').length,
    colors: els.filter((e) => e.type === 'color').length,
  };
  // steps slider 12 -> 20: instances 13 + (4*20+6) = 99
  ranges[1].value = '20';
  ranges[1].dispatch('input');
  flushRaf();
  result.afterSliderStatus = registry.status.textContent;
  // seat_w number out of declared range: no eval, message shown
  numbers[0].value = '2';
  numbers[0].dispatch('input');
  flushRaf();
  result.outOfRangeStatus = registry.status.textContent;
  // reset restores defaults: 13 + (4*12+6) = 67
  registry.reset.dispatch('click');
  flushRaf();
  result.afterResetStatus = registry.status.textContent;
  // play then stop must not hang or throw
  registry.play.dispatch('click');
  flushRaf();
  registry.play.dispatch('click');
  flushRaf();
  result.playLabel = registry.play.textContent;
  process.stdout.write(JSON.stringify(result) + '\n');
})().catch((err) => {
  process.stderr.write(String(err && err.stack || err) + '\n');
  process.exit(1);
});
"""


CHAIRS_HARNESS = r"""
// v1.13 end to end: the instanced_chairs playground module
// evaluates, parses, and expands bound elements to prototype
// triangles in both draw paths.
const pg = require(process.argv[2]);
(async () => {
  let memory = null;
  const chunks = [];
  class ExitError extends Error {
    constructor(code) { super('exit'); this.code = code; }
  }
  const imports = { env: {
    host_write(fd, ptr, len) {
      if (fd !== 2) {
        chunks.push(new Uint8Array(memory.buffer, ptr, len).slice());
      }
    },
    host_exit(code) { throw new ExitError(code); },
  } };
  const { instance } = await WebAssembly.instantiate(
    pg.b64ToBytes(pg.WASM_B64), imports);
  memory = instance.exports.memory;
  const code = instance.exports.dcc_eval(0.0);
  const parsed = pg.parseOutput(pg.decodeChunks(chunks));
  const view = { azimuth: 45, elevation: 31, zoom: 1 };
  const vd = pg.buildVertexData(parsed, view);
  const collected = pg.collectFaces(parsed, view);
  process.stdout.write(JSON.stringify({
    code,
    instances: parsed.instances.length,
    prototypes: parsed.prototypes.length,
    expandedFaces: parsed.expandedFaces,
    bound: parsed.instances.filter((i) => i.prototype).length,
    opaqueVertices: vd.counts.opaqueVertices,
    transparentVertices: vd.counts.transparentVertices,
    collectedFaces: collected.faces.length,
    assertOk: parsed.assertOk,
    assertFails: parsed.assertFails.length,
  }) + '\n');
})().catch((err) => {
  process.stderr.write(String(err && err.stack || err) + '\n');
  process.exit(1);
});
"""


def main():
    llvm_bin = os.environ.get(
        "LLVM_BIN", os.path.expanduser("~/workspace/tools/llvm/bin"))
    if not shutil.which("node"):
        print("skip: node not available")
        return 0
    if not os.path.exists(os.path.join(llvm_bin, "llc")):
        print("skip: LLVM toolchain not available")
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        out_html = os.path.join(tmp, "scene_params_playground.html")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "wasm", "playground.py"),
             os.path.join(ROOT, "examples", "scene_params.scene"),
             "-o", out_html],
            capture_output=True, text=True, timeout=300)
        check("playground generator runs", r.returncode == 0,
              r.stderr[:300])
        if r.returncode != 0:
            print("FAILURES:", failures)
            return 1
        with open(out_html, encoding="utf-8") as f:
            page = f.read()
        size = os.path.getsize(out_html)
        check("playground html size sane", 10_000 < size < 1024 * 1024,
              f"{size} bytes")
        check("playground is self-contained",
              "http://" not in page and "https://" not in page
              and "<script src" not in page and "<link" not in page
              and "url(" not in page)
        check("playground embeds wasm + ui + source",
              "WASM_B64" in page and 'id="params"' in page
              and 'id="view"' in page and 'id="view-gpu"' in page
              and "scene_params" in page
              and "seat_w" in page)
        m = re.search(r"<script>\n(.*)\n</script>", page, re.S)
        check("playground script extractable", m is not None)
        if not m:
            print("FAILURES:", failures)
            return 1
        script = os.path.join(tmp, "playground.js")
        with open(script, "w", encoding="utf-8") as f:
            f.write(m.group(1))
        harness = os.path.join(tmp, "harness.cjs")
        with open(harness, "w", encoding="utf-8") as f:
            f.write(HARNESS)
        names = ["seat", "leg", "room/chair1/leg", "book_red",
                 "zzz_unknown", "glass", "tread"]
        expected = {n: list(preview_iso.shape_color(n)) for n in names}
        r = subprocess.run(
            ["node", harness, script, json.dumps(expected)],
            capture_output=True, text=True, timeout=120)
        check("playground node harness runs", r.returncode == 0,
              r.stderr[:500])
        if r.returncode != 0:
            print("FAILURES:", failures)
            return 1
        info = json.loads(r.stdout)
        check("md5 vectors",
              info["md5Empty"]
              == "d41d8cd98f00b204e9800998ecf8427e"
              and info["md5Abc"]
              == "900150983cd24fb0d6963f7d28e17f72",
              str(info["md5Empty"]))
        check("shape colors match preview_iso.py",
              info["colors"] == expected,
              f"{info['colors']} vs {expected}")
        check("linear/srgb conversion",
              info["linearWhite"] == [255, 255, 255]
              and all(abs(a - b) < 0.01 for a, b in zip(
                  info["srgbRoundTrip"], [0.8, 0.25, 0.2])),
              str(info["srgbRoundTrip"]))
        p = info["parsed"]
        check("parseOutput counts",
              p["instances"] == 2 and p["geometries"] == 1
              and p["geoFaces"] == 1 and p["geoSlot"] == 0
              and p["splats"] == 1 and p["assertOk"] == 1
              and p["assertFails"] == 1 and p["requireFails"] == 1
              and p["notes"] == 1 and p["outputs"] == 1
              and p["unnamed"] is None,
              str(p))
        check("parseOutput material attached + zero-padded",
              p["material"] == [0.8, 0.25, 0.2, 1, 0.6, 0, 0, 0],
              str(p["material"]))
        check("decodeChunks joins before decoding (v1.12)",
              info["decodeChunks"] == 'note key "日本語"\n'
              and info["decodeChunksEmpty"] == "",
              repr(info["decodeChunks"]))
        p2 = info["parsed2"]
        check("parseOutput instanced/UV/path-slot lines (v1.12)",
              p2["instances"] == 2
              and p2["emissive"] == [0.5, 0.25, 0]
              and p2["geometries"] == 1
              and p2["geoName"] is None
              and p2["geoVerts"] == 3
              and p2["geoSlot"] == 0
              and p2["assertOk"] == 1,
              str(p2))
        check("parseOutput prototype binding (v1.13)",
              p2["prototypes"] == 1 and p2["expandedFaces"] == 2
              and p2["bound"] == [True, True],
              str(p2))
        pt = info["paint"]
        check("partial paint expansion (v1.13)",
              pt["instances"] == 5 and pt["prototypes"] == 2
              and pt["paintPath"] == "cover"
              and pt["expandedFaces"] == 6
              and pt["bound"] == [True, True, True, False, False]
              and pt["opaqueVertices"] == 90
              and pt["transparentVertices"] == 0
              and pt["collectedFaces"] == 12,
              str(pt))
        def close3(a, b):
            return all(abs(x - y) < 1e-6 for x, y in zip(a, b))
        check("partial paint material resolution (v1.13)",
              close3(pt["book1Colors"][0], [0.72, 0.64, 0.47])
              and close3(pt["book1Colors"][1], [0.8, 0.1, 0.1])
              and close3(pt["book1Colors"][2], [0.8, 0.1, 0.1])
              and close3(pt["book2Colors"][0], [0.72, 0.64, 0.47])
              and close3(pt["book2Colors"][1], pt["book2Fallback"])
              and close3(pt["book2Colors"][2], [0.5, 0.4, 0.1]),
              str(pt["book1Colors"]) + " " + str(pt["book2Colors"]))
        fo = info["fullOverride"]
        check("full override vs prototype material (v1.13)",
              fo["opaqueVertices"] == 6
              and close3(fo["colors"][0], [0.2, 0.1, 0.05])
              and close3(fo["colors"][1], [0.9, 0.8, 0.7])
              and fo["emissive"] == [0.5, 0.25, 0],
              str(fo))
        ptr = info["paintTransparent"]
        check("partial paint transparent split (v1.13)",
              ptr["opaqueVertices"] == 3
              and ptr["transparentVertices"] == 3
              and abs(ptr["alpha"] - 0.3) < 1e-6,
              str(ptr))
        mir = info["mirror"]
        check("mirrored element winding + prototype bounds (v1.13)",
              mir["opaqueVertices"] == 6
              and mir["collectedFaces"] == 2
              and mir["boundsMin"] == [0, 0, 0]
              and mir["boundsMax"] == [3, 1, 0]
              and info["pathUnder"] == [True, True, False, False],
              str(mir))
        check("embedded wasm magic + size",
              info["wasmMagic"] == [0, 0x61, 0x73, 0x6d]
              and 0 < info["wasmSize"] < 512 * 1024,
              f"{info['wasmMagic']} {info['wasmSize']}")
        check("embedded wasm metadata",
              [(m["name"], m["type"]) for m in info["meta"]] == [
                  ("seat_w", 0), ("steps", 1), ("tint", 3),
                  ("with_back", 2)]
              and info["meta"][0]["hasRange"] == 1
              and info["meta"][1]["def"][0] == 12,
              str(info["meta"]))
        check("embedded wasm set/eval reflects values",
              info["rejected"] == -1
              and info["sets"] == [0, 0, 0, 0]
              and info["evalCode"] == 0
              and info["evalInstances"] == 13 + 4 * 16 + 6
              and info["evalAssertOk"] == 3
              and "output i32 16" in info["evalOutputs"]
              and "output bool 0" in info["evalOutputs"],
              str({k: info[k] for k in
                   ("rejected", "sets", "evalCode", "evalInstances")}))
        d = info["draw"]
        check("drawScene paints faces",
              d["drawnFaces"] > 0 and d["faceCount"] > 0
              and d["fills"] > d["drawnFaces"]
              and d["fitScale"] > 0,
              str(d))
        check("drawScene fit reuse + sample geometry/splat draw",
              info["draw2FitSame"] and info["sampleDrawn"] > 0,
              f"{info['draw2FitSame']} {info['sampleDrawn']}")
        vc = info["vertexCounts"]
        check("buildVertexData counts (2 boxes + 1 face opaque, "
              "splat billboard transparent)",
              vc["opaqueVertices"] == 36 + 36 + 3
              and vc["transparentVertices"] == 6
              and vc["gridVertices"] > 0
              and vc["gridVertices"] % 2 == 0
              and info["vertexStride"] == 14,
              str(vc))
        gc = info["glassCounts"]
        check("buildVertexData transparent/emissive split",
              gc["transparentVertices"] == 36
              and gc["opaqueVertices"] == 36
              and abs(info["glassAlpha"] - 0.3) < 1e-6
              and info["glassEmissive"] == [2.0, 1.0, 0.5]
              and info["lampEmissive"] == [3.0, 2.0, 1.0],
              f"{gc} {info['glassEmissive']} {info['lampEmissive']}")
        check("view-projection maps center/near/far/right",
              info["mvpCenter"] == [0, 0, 0.5, 1]
              and abs(info["mvpNear"][2]) < 1e-6
              and abs(info["mvpFar"][2] - 1) < 1e-6
              and abs(info["mvpRight"][0] - 1) < 1e-6,
              f"{info['mvpCenter']} {info['mvpNear']} "
              f"{info['mvpFar']} {info['mvpRight']}")
        check("WGSL entry points present",
              info["wgslHasEntryPoints"])
        gpu = info["gpu"]
        check("webgpu pipelines (grid/opaque/transparent)",
              [p["topology"] for p in gpu["pipelines"]]
              == ["line-list", "triangle-list", "triangle-list"]
              and [p["depthWrite"] for p in gpu["pipelines"]]
              == [False, True, False]
              and [p["blend"] for p in gpu["pipelines"]]
              == [False, False, True]
              and all(p["cullMode"] == "none"
                      and p["depthFormat"] == "depth24plus"
                      and p["vertexEntry"] == "vs_main"
                      and p["fragmentEntry"] == "fs_main"
                      and p["stride"] == 56
                      and p["locations"] == [0, 1, 2, 3, 4]
                      for p in gpu["pipelines"]),
              str(gpu["pipelines"]))
        check("webgpu draw calls + submit + depth texture reuse",
              len(gpu["draws"]) == 4  # grid+opaque (no transparent
              # parts in scene_params) x 2 frames
              and [d["topology"] for d in gpu["draws"]]
              == ["line-list", "triangle-list"] * 2
              and gpu["submits"] == 2
              and gpu["depthTextures"] == 1
              and gpu["depthDescFormat"] == "depth24plus"
              and gpu["depthClear"] == 1
              and gpu["configuredFormat"] == "bgra8unorm"
              and gpu["shaderMatches"],
              str({k: gpu[k] for k in
                   ("draws", "submits", "depthTextures")}))
        check("webgpu counts match evaluated scene",
              info["gpuSceneCounts"]["opaqueVertices"] > 0
              and info["gpuDrawCounts"] == info["gpuSceneCounts"],
              str(info["gpuSceneCounts"]))
        check("webgpu transparent draw (blend, no depth write)",
              [d["count"] for d in info["gpuGlassDraws"]][-2:]
              == [36, 36]
              and info["gpuGlassDraws"][-1]["blend"]
              and not info["gpuGlassDraws"][-1]["depthWrite"]
              and info["gpuGlassDraws"][-2]["depthWrite"],
              str(info["gpuGlassDraws"]))
        check("webgpu unavailable throws for fallback",
              info["gpuUnavailableThrows"])
        check("material shader default off + WGSL branch (v1.35)",
              info["materialShaderDefault"] == []
              and info["wgslHasShaderBranch"],
              str(info["materialShaderDefault"]))
        check("material shader designation precedence (v1.35)",
              info["msIndex"] == [3, 2, 1, 0, 3],
              str(info["msIndex"]))
        check("material shader designation marking (v1.21)",
              info["msShaderTriangles"] == 12
              and info["msShaderIdOnes"] == 36
              and info["msShaderIdZeros"]
                  == info["msOpaqueVertices"] - 36
              and info["msNoShaderTriangles"] == 0,
              f"{info['msShaderTriangles']} "
              f"{info['msShaderIdOnes']} {info['msShaderIdZeros']}")
        check("material shader canvas recolor (v1.21)",
              info["msCanvasFaceCounts"][0]
                  == info["msCanvasFaceCounts"][1]
              and info["msCanvasRecolored"],
              str(info["msCanvasFaceCounts"]))
        # JS mirror pinned to the Python mirror values
        # (tools/wasm/material_shader.py wood_color / hash01;
        # scene numeric output agreement is checked there)
        sys.path.insert(0, os.path.join(ROOT, "tools", "wasm"))
        import material_shader as _ms
        _cfg = _ms.parse_spec("wood:prefix=shader/planks,"
                              "freq=6,seed=3")
        _exp = [list(_ms.wood_color((-1.75, 0, -1.25), _cfg)),
                list(_ms.wood_color((0.25, 0, 0.5), _cfg)),
                _ms.hash01((2, -1, 3), 5),
                _ms.noise_f32((2, -1, 3), 5)]
        _got = info["woodSamples"]
        _stone = _ms.parse_spec("stone:shape=slab")
        check("material shader JS mirror == Python mirror (v1.35)",
              all(abs(a - b) < 1e-12
                  for row_g, row_e in zip(_got[:2], _exp[:2])
                  for a, b in zip(row_g, row_e))
              and abs(_got[2] - _exp[2]) < 1e-12
              and abs(_got[3] - _exp[3]) < 1e-12
              and all(abs(a - b) < 1e-12 for a, b in zip(
                  info["stoneSample"],
                  _ms.stone_color((0.5, 0.18, 2.2), _stone))),
              f"{_got} vs {_exp}")
        # DOM-stub run of the page script itself: UI generation
        # from metadata, slider re-evaluation, range rejection,
        # reset, play/stop.
        dom_harness = os.path.join(tmp, "dom_harness.cjs")
        with open(dom_harness, "w", encoding="utf-8") as f:
            f.write(DOM_HARNESS)
        r = subprocess.run(["node", dom_harness, script],
                           capture_output=True, text=True, timeout=120)
        check("playground dom harness runs", r.returncode == 0,
              r.stderr[:500])
        if r.returncode == 0:
            dom = json.loads(r.stdout)
            check("dom ui generated from metadata",
                  dom["paramWraps"] == 4
                  and dom["controls"] == {"ranges": 2, "numbers": 5,
                                          "checkboxes": 1,
                                          "colors": 1},
                  str(dom))
            check("dom initial eval + outputs",
                  "instance 67" in dom["initialStatus"]
                  and "output i32 12" in dom["initialOutputs"],
                  dom["initialStatus"])
            check("dom slider re-evaluates",
                  "instance 99" in dom["afterSliderStatus"],
                  dom["afterSliderStatus"])
            check("dom out-of-range rejected without eval",
                  "範囲外" in dom["outOfRangeStatus"],
                  dom["outOfRangeStatus"])
            check("dom reset + play/stop",
                  "instance 67" in dom["afterResetStatus"]
                  and "再生" in dom["playLabel"],
                  dom["afterResetStatus"] + " / " + dom["playLabel"])
            check("dom falls back to Canvas 2D without WebGPU",
                  "Canvas 2D" in dom["rendererStatus"]
                  and dom["gpuCanvasHidden"],
                  dom["rendererStatus"])
        # v1.13: instanced_chairs playground end to end (313
        # elements, 5 prototypes, 90,432 expanded faces + one
        # unbound box = 90,444 triangles, the bake face count)
        chairs_html = os.path.join(tmp, "instanced_chairs.html")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "wasm", "playground.py"),
             os.path.join(ROOT, "examples",
                          "instanced_chairs.scene"),
             "-o", chairs_html],
            capture_output=True, text=True, timeout=300)
        check("instanced_chairs playground generates",
              r.returncode == 0, r.stderr[:300])
        if r.returncode == 0:
            with open(chairs_html, encoding="utf-8") as f:
                chairs_page = f.read()
            m = re.search(r"<script>\n(.*)\n</script>",
                          chairs_page, re.S)
            chairs_js = os.path.join(tmp, "chairs.js")
            with open(chairs_js, "w", encoding="utf-8") as f:
                f.write(m.group(1))
            chairs_harness = os.path.join(tmp, "chairs_harness.cjs")
            with open(chairs_harness, "w", encoding="utf-8") as f:
                f.write(CHAIRS_HARNESS)
            r = subprocess.run(["node", chairs_harness, chairs_js],
                               capture_output=True, text=True,
                               timeout=120)
            check("instanced_chairs node harness runs",
                  r.returncode == 0, r.stderr[:500])
            if r.returncode == 0:
                ch = json.loads(r.stdout)
                check("instanced_chairs expands prototypes (v1.13)",
                      ch["code"] == 0 and ch["instances"] == 313
                      and ch["prototypes"] == 5
                      and ch["expandedFaces"] == 90432
                      and ch["bound"] == 312
                      and ch["opaqueVertices"]
                      + ch["transparentVertices"] == 90444 * 3
                      and 30000 < ch["collectedFaces"] <= 90444
                      and ch["assertFails"] == 0,
                      str(ch))
    print("FAILURES:" if failures else "all ok", failures or "")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
