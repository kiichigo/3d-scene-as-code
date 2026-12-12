"""Resident WebGPU preview for opaque .scene meshes. See tools/WEBGPU.md for formats."""
import argparse
import json
import math
from pathlib import Path
import sys
import time

import numpy as np
from PIL import Image
import render
from wasm import material_shader

# Opaque pass: reuse the playground's alpha slot for the integer path index.
# Each triangle has a constant index. Use flat interpolation.
MRT = """
struct Maps {
    @location(0) color: vec4f,
    @location(1) normal: vec4f,
    @location(2) depth: f32,
    @location(3) part: u32,
}
@fragment fn maps(in: VsOut, @builtin(front_facing) front: bool) -> Maps {
    let n = normalize(in.normal);
    return Maps(vec4f(preview_color(in, front).rgb, 1.0),
                vec4f(select(-n, n, front), 1.0),
                1.0 / in.clip.w, in.part_id);
}
"""
FORMATS = [('rgba8unorm', 'u1', 4), ('rgba16float', '<f2', 4),
           ('r32float', '<f4', 1), ('r32uint', '<u4', 1)]


def shader_index(path, configs):
    best = shape = length = 0
    for i, cfg in enumerate(configs, 1):
        prefix = cfg['prefix']
        if prefix and (path == prefix or path.startswith(prefix + '/')):
            if len(prefix) > length:
                length, best = len(prefix), i
        elif not shape and cfg['shape'] == path.split('/')[-1]:
            shape = i
    return best or shape


def mesh(text, configs):
    instances, geos = render.parse_output(text)
    pos, norm, rgb, opacity, _, glow, *_ = render.build_triangles(instances, geos)
    if not len(pos) or np.any(opacity < 1):
        raise ValueError('expected nonempty opaque geometry')
    paths = []
    for i, inst in enumerate(instances):
        paths.extend([inst[0] or f'instance#{i}'] * 12)
    for i, geo in enumerate(geos):
        name = geo[0] or f'geometry#{i}'
        paths.extend(path or name for path in (geo[7] or [None] * len(geo[2])))
    names = sorted(set(paths))
    ids = {name: i for i, name in enumerate(names, 1)}
    indices = {name: shader_index(name, configs) for name in names}
    attrs = np.column_stack([rgb, [ids[p] for p in paths], glow,
                             [indices[p] for p in paths]])
    return np.column_stack([pos.reshape(-1, 3), norm.reshape(-1, 3),
                            attrs.repeat(3, axis=0)]).astype('<f4'), [None] + names


class Preview:
    """One device and reusable targets per resolution, one mesh per load."""
    def __init__(self, width, height):
        import wgpu
        self.w, self.h = width, height
        adapter = wgpu.gpu.request_adapter_sync()
        self.info = dict(adapter.info)
        self.dev = d = adapter.request_device_sync()
        if min(width, height) < 1 or max(width, height) > d.limits['max-texture-dimension-2d']:
            d.destroy()
            raise ValueError('unsupported image dimensions')
        usage = wgpu.TextureUsage
        self.targets = [d.create_texture(size=(width, height, 1), format=fmt,
                        usage=usage.RENDER_ATTACHMENT | usage.COPY_SRC)
                        for fmt, _, _ in FORMATS]
        self.depth = d.create_texture(size=(width, height, 1), format='depth32float',
                                      usage=usage.RENDER_ATTACHMENT)
        self.uniform = d.create_buffer(size=80, usage=wgpu.BufferUsage.UNIFORM |
                                       wgpu.BufferUsage.COPY_DST)
        self.configs = self.vertices = None

    def load(self, text):
        import wgpu
        cfg = material_shader.parse_material_notes(text)
        data, names = mesh(text, cfg)
        view = render.parse_view_notes(text)
        if cfg != self.configs:
            shader = self.dev.create_shader_module(code=material_shader.preview_wgsl(cfg) + MRT)
            attrs = [dict(shader_location=i, offset=off, format=fmt)
                     for i, (off, fmt) in enumerate([(0, 'float32x3'), (12, 'float32x3'),
                         (24, 'float32x4'), (40, 'float32x3'), (52, 'float32')])]
            self.pipeline = self.dev.create_render_pipeline(
                layout='auto', vertex=dict(module=shader, entry_point='vs_main',
                    buffers=[dict(array_stride=56, attributes=attrs)]),
                depth_stencil=dict(format='depth32float', depth_write_enabled=True,
                                   depth_compare='greater'),
                fragment=dict(module=shader, entry_point='maps',
                              targets=[dict(format=f) for f, _, _ in FORMATS]))
            self.group = self.dev.create_bind_group(layout=self.pipeline.get_bind_group_layout(0),
                entries=[dict(binding=0, resource=dict(buffer=self.uniform))])
            self.configs = cfg
        if self.vertices is None or self.vertices.size < data.nbytes:
            if self.vertices is not None:
                self.vertices.destroy()
            self.vertices = self.dev.create_buffer(size=data.nbytes,
                usage=wgpu.BufferUsage.VERTEX | wgpu.BufferUsage.COPY_DST)
        self.dev.queue.write_buffer(self.vertices, 0, data)
        self.names, self.count = names, len(data)
        self.cam = view.get('camera', {})
        self.cam = dict(self.cam)
        self.light = render.lighting_from_view(view)
        lo, hi = data[:, :3].min(0), data[:, :3].max(0)
        self.center = np.array(self.cam.get('target', (lo + hi) / 2))
        self.radius = max(float(np.linalg.norm(data[:, :3] - self.center, axis=1).max()), 1e-5)

    def draw(self, azimuth=None, elevation=None):
        cam = self.cam
        a = math.radians(cam.get('azimuth', 35) if azimuth is None else azimuth)
        e = math.radians(cam.get('elevation', 24) if elevation is None else elevation)
        back = np.array([math.sin(a)*math.cos(e), math.sin(e), math.cos(a)*math.cos(e)])
        right = np.array([math.cos(a), 0, -math.sin(a)])
        aspect = self.w / self.h
        tan = math.tan(math.radians(cam.get('fov', 40)) / 2)
        fit = self.radius * 1.05 / math.sin(math.atan(tan * min(aspect, 1)))
        eye = self.center + cam.get('distance', fit) * back
        m = np.zeros((4, 4))
        m[0, :3] = right / (tan * aspect)
        m[1, :3] = np.cross(back, right) / tan
        m[3, :3] = -back
        m[:, 3] = -m[:, :3] @ eye
        m[2, 3] = self.radius * 1e-5
        self.matrix = m
        q = self.dev.queue
        q.write_buffer(self.uniform, 0, np.r_[m.T.ravel(), self.light.light_dir, 0].astype('<f4'))
        enc = self.dev.create_command_encoder()
        rp = enc.begin_render_pass(color_attachments=[
            dict(view=t.create_view(), load_op='clear', store_op='store',
                 clear_value=(0, 0, 0, 0)) for t in self.targets],
            depth_stencil_attachment=dict(view=self.depth.create_view(), depth_clear_value=0,
                                          depth_load_op='clear', depth_store_op='discard'))
        rp.set_pipeline(self.pipeline)
        rp.set_bind_group(0, self.group)
        rp.set_vertex_buffer(0, self.vertices)
        rp.draw(self.count)
        rp.end()
        q.submit([enc.finish()])
        maps = []
        for tex, (_, dtype, channels) in zip(self.targets, FORMATS):
            stride = self.w * channels * np.dtype(dtype).itemsize
            raw = q.read_texture(dict(texture=tex), dict(bytes_per_row=stride), (self.w, self.h, 1))
            maps.append(np.frombuffer(raw, dtype).reshape(self.h, self.w, channels))
        color, normal, depth, part = maps
        return color, normal[:, :, :3], depth[:, :, 0], part[:, :, 0]


def save(folder, maps, preview):
    folder.mkdir(parents=True, exist_ok=True)
    rgba, normal, depth, part = maps
    hit = part > 0
    # Keep the raw channels lossless; PNGs are visualizations only.
    np.savez(folder / 'maps.npz', rgba=rgba, normal=normal, depth=depth, part=part,
             mvp=preview.matrix.astype('f'), names=np.asarray(preview.names[1:]))
    Image.fromarray(rgba).save(folder / 'color.png')
    normals = np.where(hit[:, :, None], (normal.astype('f') + 1) * 127.5, 0)
    Image.fromarray(normals.clip(0, 255).astype('u1')).save(folder / 'normal.png')
    gray = np.zeros_like(depth, dtype='u1')
    if hit.any():
        z = depth[hit]
        gray[hit] = 255 - 220 * (z - z.min()) / max(float(np.ptp(z)), 1e-8)
    Image.fromarray(gray).save(folder / 'depth.png')
    palette = np.random.default_rng(17).integers(45, 256, (len(preview.names), 3), dtype='u1')
    palette[0] = 0
    Image.fromarray(palette[part]).save(folder / 'part.png')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scene')
    parser.add_argument('-o', type=Path, default=Path('build/views'))
    parser.add_argument('--width', type=int, default=640)
    parser.add_argument('--height', type=int, default=480)
    parser.add_argument('--azimuth', type=float, nargs='+', default=[None])
    parser.add_argument('--elevation', type=float)
    parser.add_argument("--fit", action="store_true", help="fit bounding sphere at all angles")
    parser.add_argument('--param', action='append', default=[])
    parser.add_argument('--time', type=float, default=0)
    parser.add_argument('--stdin', action='store_true', help='read JSON requests until EOF')
    args = parser.parse_args()
    start = time.perf_counter()
    preview = Preview(args.width, args.height)

    def load(params, t):
        if not isinstance(params, list) or not all(isinstance(v, str) for v in params):
            raise ValueError("param must be a list of name=value strings")
        if not isinstance(t, (int, float)) or not math.isfinite(t):
            raise ValueError("expected finite time")
        preview.load(render.run_scene(args.scene, t, params))
        if args.fit:
            preview.cam.pop("distance", None)

    def batch(folder, angles, elevation):
        records = []
        for i, az in enumerate(angles):
            begin = time.perf_counter()
            maps = preview.draw(az, elevation)
            elapsed = time.perf_counter() - begin
            save(folder / f'{i:03}', maps, preview)
            records.append(dict(azimuth=preview.cam.get('azimuth', 35) if az is None else az,
                                elevation=preview.cam.get('elevation', 24) if elevation is None else elevation,
                                draw_read_ms=round(elapsed * 1000, 2)))
        report = dict(adapter=preview.info, paths=preview.names, views=records)
        (folder / 'views.json').write_text(json.dumps(report, indent=2), encoding='utf8')
        print(json.dumps(dict(output=str(folder), views=records)), flush=True)

    try:
        load(args.param, args.time)
        print(preview.info['device'], 'setup seconds', round(time.perf_counter()-start, 3),
              file=sys.stderr)
        if not args.stdin:
            batch(args.o, args.azimuth, args.elevation)
            return
        for i, line in enumerate(sys.stdin):
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError('expected JSON object')
                angles = req.get('azimuth', args.azimuth)
                elevation = req.get('elevation', args.elevation)
                if not isinstance(angles, list) or not angles:
                    raise ValueError('azimuth must be a nonempty list')
                if any(v is not None and not math.isfinite(v) for v in angles + [elevation]):
                    raise ValueError('angles must be finite')
                if req.get('reload') or 'param' in req or 'time' in req:
                    load(req.get('param', args.param), req.get('time', args.time))
                batch(args.o / f'job-{i:04}', angles, elevation)
            except (ValueError, TypeError, SystemExit, OSError) as exc:
                print(json.dumps(dict(error=str(exc))), flush=True)
    finally:
        preview.dev.destroy()


if __name__ == '__main__':
    try:
        main()
    except (ImportError, RuntimeError, ValueError) as exc:
        sys.exit(f'WebGPU preview: {exc}')
