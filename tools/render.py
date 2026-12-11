#!/usr/bin/env python3
"""Deterministic ray-traced render of a scene (instances + geometry).

Usage: render.py <scene-file> [-o out.png] [--width N] [--height N]
                 [--azimuth DEG] [--elevation DEG] [--distance D]
                 [--fov DEG] [--ss N] [--time T] [--gi N]
                 [--bloom S [--bloom-threshold T] [--bloom-radius R]]
                 [--no-ground] [--no-shadow]

Unlike the isometric previews, this is a perspective ray tracer with
one shadow-casting directional light, hemisphere ambient light, and
Blinn-Phong specular, meant to give a good-looking picture and a
stable view for vision-based quality checks: lighting, camera
defaults, and sampling are fixed, so the same scene always renders
byte-identical output. It is still only a view -- the numeric scene
output remains the source of truth.

Indirect light (v0.71, --gi N, default 0 = off): one diffuse
bounce estimated with N cosine-weighted hemisphere samples per
shading point. Sampling is a fixed Hammersley sequence rotated
per point by a deterministic integer hash of the quantized
position, so --gi renders are byte-identical across runs too.
Secondary hits are shaded with direct light only (directional +
hemisphere ambient + emissive), so emissive parts light their
neighbors, colored surfaces bleed, and occlusion darkens corners
(AO as a side effect). When --gi is on, the hemisphere ambient
term at primary points is replaced by this estimate (miss rays
return the hemisphere environment color), avoiding double
counting. Transparent triangles neither bounce nor occlude,
matching the shadow rule.

Instances (unit boxes under affine transforms, shear included) are
triangulated with flat normals, which is exact for planar faces;
geometry meshes get vertex-averaged smooth normals. Splats are not
rendered here (see preview_splats.py).

Materials (v0.37 instances, v0.38 geometry): an element / mesh
face with an explicit material is shaded with its linear-RGB
color; roughness drives the Blinn-Phong specular (power/strength),
and opacity < 1 is composited back-to-front over the opaque image
(depth-peeled, up to 8 layers) and casts no shadow. Emissive
(v0.57) is added unshaded after lighting; without --gi it casts
no light on neighbors, with --gi the bounce estimate picks it
up. Shadow behavior is unchanged (opaque emissive parts still
cast). Elements and faces without
a material keep shape-name coloring at the default roughness,
so existing scenes render byte-identically.

Bloom (v0.82, --bloom S, default 0 = off): deterministic
post-process on the linear HDR image before tone mapping. The
part of each pixel whose luminance exceeds --bloom-threshold
(default 1.0) is extracted with its hue preserved, blurred at
four scales up to --bloom-radius pixels (default 16, the widest
Gaussian sigma), and added back scaled by S. Emissive parts
(linear values above 1) and hard speculars glow; ordinary lit
surfaces stay below the default threshold and do not. Like
--gi it is opt-in: --bloom 0 renders byte-identically to the
default, and a threshold above every pixel is a no-op.
"""
import argparse
import math
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from preview_iso import CORNERS, FACES, shape_color  # noqa: E402

# fixed lighting (world space): direction TO the light
LIGHT_DIR = np.array([-0.45, 0.85, 0.35], dtype=np.float64)
LIGHT_DIR /= np.linalg.norm(LIGHT_DIR)
LIGHT_COLOR = np.array([1.15, 1.08, 0.98])
SKY_COLOR = np.array([0.38, 0.44, 0.54])
GROUND_AMBIENT = np.array([0.30, 0.27, 0.24])
BG_TOP = np.array([0.62, 0.70, 0.80])
BG_BOTTOM = np.array([0.42, 0.45, 0.49])
GROUND_COLOR = np.array([0.52, 0.52, 0.50])
SPEC_STRENGTH = 0.22
SPEC_POWER = 42.0
# roughness -> specular mapping, anchored so the default roughness
# (0.6, also the language default) reproduces SPEC_POWER/STRENGTH:
# power = 2 + (1-r)^2 * 250  (r=0.6 -> 42), strength scaled by
# (1-r) / 0.4  (r=0.6 -> 1, r=0 -> 2.5, r=1 -> 0)
DEFAULT_ROUGHNESS = 0.6


def srgb_to_linear(rgb255):
    c = np.asarray(rgb255, dtype=np.float64) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def run_scene(scene, time_t, params=()):
    cmd = [sys.executable, os.path.join(ROOT, "dcc.py"), "run", scene]
    if time_t is not None:
        cmd += ["--time", str(time_t)]
    for param in params:
        cmd += ["--param", param]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout + r.stderr)
        raise SystemExit(1)
    if "assert FAIL" in r.stdout:
        sys.stderr.write("error: scene has failing asserts; not rendering\n")
        raise SystemExit(1)
    return r.stdout


def parse_output(text):
    """Return (instances, geometries).

    instances: list of (name, 16 floats column-major,
    material (r, g, b, opacity, roughness, er, eg, eb) or None;
    the emissive triplet is zero-padded when the material line
    omits it, v0.57)
    geometries: list of (name, verts (n,3), faces (m,3) int,
    materials [(r,g,b,opacity,roughness,er,eg,eb)...],
    face_materials (m,) int slot per face, -1 = none)  (v0.38)
    """
    instances, geometries = [], []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        parts = lines[i].split()
        i += 1
        if not parts:
            continue
        if parts[0] == "material" and instances:
            name, m, _ = instances[-1]
            instances[-1] = (name, m,
                             tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)))
        elif parts[0] == "instance":
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            instances.append((name, [float(x) for x in rest[:16]],
                              None))
        elif parts[0] == "geometry":
            name = None if parts[1] == "(none)" else parts[1]
            nv, nf = int(parts[2]), int(parts[3])
            materials = []
            while i < len(lines) and \
                    lines[i].split()[:1] == ["geometry_material"]:
                p = lines[i].split(); i += 1
                materials.append(tuple(float(x) for x in p[1:9])
                               + (0.0,) * (9 - len(p)))
            # provenance-path table (v0.75): identity, not shading;
            # the renderer ignores it (face path slots likewise)
            while i < len(lines) and \
                    lines[i].split()[:1] == ["geometry_path"]:
                i += 1
            verts = np.empty((nv, 3))
            faces = np.empty((nf, 3), dtype=np.int64)
            face_mats = np.full(nf, -1, dtype=np.int64)
            for k in range(nv):
                p = lines[i].split(); i += 1
                verts[k] = [float(p[1]), float(p[2]), float(p[3])]
            for k in range(nf):
                p = lines[i].split(); i += 1
                faces[k] = [int(p[1]), int(p[2]), int(p[3])]
                if len(p) > 4:
                    face_mats[k] = int(p[4])
            geometries.append((name, verts, faces, materials,
                               face_mats))
    return instances, geometries


def build_triangles(instances, geometries):
    """Flatten everything to triangles with per-vertex normals,
    per-triangle linear colors, opacities, roughnesses and
    emissive colors (v0.57)."""
    tris, normals, colors = [], [], []
    opacities, roughnesses, emissives = [], [], []

    def add_mesh(verts, faces, color, smooth,
                 opacity=1.0, roughness=DEFAULT_ROUGHNESS,
                 emissive=(0.0, 0.0, 0.0)):
        # color / emissive / opacity / roughness: scalar-per-mesh
        # values, or per-face arrays (colors/emissives (m,3),
        # opacities/roughnesses (m,)) for geometry materials
        # (v0.38)
        v0 = verts[faces[:, 0]]; v1 = verts[faces[:, 1]]; v2 = verts[faces[:, 2]]
        fn = np.cross(v1 - v0, v2 - v0)
        ln = np.linalg.norm(fn, axis=1, keepdims=True)
        fn = fn / np.maximum(ln, 1e-20)
        if smooth:
            vn = np.zeros_like(verts)
            for c in range(3):
                np.add.at(vn, faces[:, c], fn)
            vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-20)
            n = np.stack([vn[faces[:, 0]], vn[faces[:, 1]], vn[faces[:, 2]]],
                         axis=1)
        else:
            n = np.repeat(fn[:, None, :], 3, axis=1)
        tris.append(np.stack([v0, v1, v2], axis=1))
        normals.append(n)
        color = np.asarray(color, dtype=np.float64)
        colors.append(color if color.ndim == 2 else
                      np.repeat(color[None, :], len(faces), axis=0))
        opacity = np.asarray(opacity, dtype=np.float64)
        opacities.append(opacity if opacity.ndim else
                         np.full(len(faces), opacity))
        roughness = np.asarray(roughness, dtype=np.float64)
        roughnesses.append(roughness if roughness.ndim else
                           np.full(len(faces), roughness))
        emissive = np.asarray(emissive, dtype=np.float64)
        emissives.append(emissive if emissive.ndim == 2 else
                         np.repeat(emissive[None, :], len(faces),
                                   axis=0))

    corners = np.array(CORNERS, dtype=np.float64)
    box_faces = []
    for f in FACES:
        box_faces.append([f[0], f[1], f[2]])
        box_faces.append([f[0], f[2], f[3]])
    box_faces = np.array(box_faces)
    for inst in instances:
        name, m = inst[0], inst[1]
        material = inst[2] if len(inst) > 2 else None
        mat = np.array(m, dtype=np.float64).reshape(4, 4, order="F")
        verts = corners @ mat[:3, :3].T + mat[:3, 3]
        if np.linalg.det(mat[:3, :3]) < 0:
            faces = box_faces[:, ::-1]  # mirror: keep outward winding
        else:
            faces = box_faces
        if material is not None:
            # material color is already linear RGB
            add_mesh(verts, faces, np.asarray(material[:3]),
                     smooth=False, opacity=material[3],
                     roughness=material[4],
                     emissive=np.asarray(
                         material[5:8] if len(material) > 5
                         else (0.0, 0.0, 0.0)))
        else:
            add_mesh(verts, faces,
                     srgb_to_linear(shape_color(name)), smooth=False)
    for geo in geometries:
        name, verts, faces = geo[0], geo[1], geo[2]
        if not len(faces):
            continue
        materials = geo[3] if len(geo) > 3 else []
        face_mats = geo[4] if len(geo) > 4 else None
        if materials and face_mats is not None:
            # per-face material; slot -1 keeps name coloring
            table = np.asarray(materials, dtype=np.float64)
            if table.shape[1] == 5:  # pre-v0.57 tuples
                table = np.concatenate(
                    [table, np.zeros((len(table), 3))], axis=1)
            face_colors = np.repeat(
                srgb_to_linear(shape_color(name))[None, :],
                len(faces), axis=0)
            face_opacities = np.ones(len(faces))
            face_roughnesses = np.full(len(faces),
                                       DEFAULT_ROUGHNESS)
            face_emissives = np.zeros((len(faces), 3))
            hit = face_mats >= 0
            face_colors[hit] = table[face_mats[hit], :3]
            face_opacities[hit] = table[face_mats[hit], 3]
            face_roughnesses[hit] = table[face_mats[hit], 4]
            face_emissives[hit] = table[face_mats[hit], 5:8]
            add_mesh(verts, faces, face_colors, smooth=True,
                     opacity=face_opacities,
                     roughness=face_roughnesses,
                     emissive=face_emissives)
        else:
            add_mesh(verts, faces, srgb_to_linear(shape_color(name)),
                     smooth=True)
    if not tris:
        return (np.empty((0, 3, 3)), np.empty((0, 3, 3)),
                np.empty((0, 3)), np.empty(0), np.empty(0),
                np.empty((0, 3)))
    return (np.concatenate(tris), np.concatenate(normals),
            np.concatenate(colors), np.concatenate(opacities),
            np.concatenate(roughnesses),
            np.concatenate(emissives))


class BVH:
    """Simple median-split BVH over triangles, vectorized traversal."""

    def __init__(self, tris):
        self.tris = tris
        self.v0 = tris[:, 0]
        self.e1 = tris[:, 1] - tris[:, 0]
        self.e2 = tris[:, 2] - tris[:, 0]
        centroids = tris.mean(axis=1)
        self.bounds_lo = []   # per node
        self.bounds_hi = []
        self.left = []        # child node index or -1
        self.right = []
        self.start = []       # leaf: range into self.order
        self.count = []
        self.order = np.arange(len(tris))
        if len(tris):
            self._build(0, len(tris), centroids)
        # empty BVH (e.g. a scene of only transparent parts, v0.37):
        # intersect/occluded short-circuit on len(self.tris) == 0
        self.bounds_lo = np.array(self.bounds_lo)
        self.bounds_hi = np.array(self.bounds_hi)
        self.left = np.array(self.left)
        self.right = np.array(self.right)
        self.start = np.array(self.start)
        self.count = np.array(self.count)

    def _build(self, start, count, centroids):
        node = len(self.left)
        idx = self.order[start:start + count]
        pts = self.tris[idx].reshape(-1, 3)
        self.bounds_lo.append(pts.min(axis=0))
        self.bounds_hi.append(pts.max(axis=0))
        self.left.append(-1); self.right.append(-1)
        self.start.append(start); self.count.append(count)
        if count <= 8:
            return node
        c = centroids[idx]
        ext = c.max(axis=0) - c.min(axis=0)
        axis = int(np.argmax(ext))
        if ext[axis] < 1e-12:
            return node
        mid = count // 2
        part = np.argpartition(c[:, axis], mid)
        self.order[start:start + count] = idx[part]
        self.left[node] = self._build(start, mid, centroids)
        self.right[node] = self._build(start + mid, count - mid, centroids)
        self.count[node] = 0
        return node

    def _aabb_hit(self, node, origins, inv_dirs, t_max):
        lo = self.bounds_lo[node]
        hi = self.bounds_hi[node]
        tmin = np.zeros(len(origins))
        tmax = t_max
        for k in range(3):
            a = (lo[k] - origins[:, k]) * inv_dirs[:, k]
            b = (hi[k] - origins[:, k]) * inv_dirs[:, k]
            tmin = np.maximum(tmin, np.minimum(a, b))
            tmax = np.minimum(tmax, np.maximum(a, b))
        return tmin <= tmax

    def intersect(self, origins, dirs, t_min=None):
        """Nearest hit with t > t_min (per-ray array, default 0):
        returns (t, tri_index, u, v); t=inf on miss."""
        n = len(origins)
        best_t = np.full(n, np.inf)
        best_i = np.full(n, -1, dtype=np.int64)
        best_u = np.zeros(n); best_v = np.zeros(n)
        if n == 0 or len(self.tris) == 0:
            return best_t, best_i, best_u, best_v
        inv = 1.0 / np.where(dirs == 0.0, 1e-20, dirs)
        stack = [(0, np.arange(n))]
        while stack:
            node, rays = stack.pop()
            if len(rays) == 0:
                continue
            hit = self._aabb_hit(node, origins[rays],
                                 inv[rays], best_t[rays])
            rays = rays[hit]
            if len(rays) == 0:
                continue
            if self.left[node] >= 0:
                stack.append((self.left[node], rays))
                stack.append((self.right[node], rays))
                continue
            # leaf: test its triangles against these rays
            o = origins[rays]; d = dirs[rays]
            for ti in self.order[self.start[node]:
                                 self.start[node] + self.count[node]]:
                e2 = self.e2[ti]
                pvec = np.empty_like(d)
                pvec[:, 0] = d[:, 1] * e2[2] - d[:, 2] * e2[1]
                pvec[:, 1] = d[:, 2] * e2[0] - d[:, 0] * e2[2]
                pvec[:, 2] = d[:, 0] * e2[1] - d[:, 1] * e2[0]
                det = pvec @ self.e1[ti]
                ok = np.abs(det) > 1e-14
                if not ok.any():
                    continue
                inv_det = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
                tvec = o - self.v0[ti]
                u = (tvec[:, 0] * pvec[:, 0] + tvec[:, 1] * pvec[:, 1]
                     + tvec[:, 2] * pvec[:, 2]) * inv_det
                e1 = self.e1[ti]
                qvec = np.empty_like(d)
                qvec[:, 0] = tvec[:, 1] * e1[2] - tvec[:, 2] * e1[1]
                qvec[:, 1] = tvec[:, 2] * e1[0] - tvec[:, 0] * e1[2]
                qvec[:, 2] = tvec[:, 0] * e1[1] - tvec[:, 1] * e1[0]
                v = (d[:, 0] * qvec[:, 0] + d[:, 1] * qvec[:, 1]
                     + d[:, 2] * qvec[:, 2]) * inv_det
                t = (qvec @ e2) * inv_det
                lo = 1e-9 if t_min is None else t_min[rays]
                m = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) \
                    & (t > lo) & (t < best_t[rays])
                if m.any():
                    sel = rays[m]
                    best_t[sel] = t[m]
                    best_i[sel] = ti
                    best_u[sel] = u[m]
                    best_v[sel] = v[m]
        return best_t, best_i, best_u, best_v

    def occluded(self, origins, dirs, t_max):
        """Any-hit test for shadow rays."""
        n = len(origins)
        blocked = np.zeros(n, dtype=bool)
        if n == 0 or len(self.tris) == 0:
            return blocked
        inv = 1.0 / np.where(dirs == 0.0, 1e-20, dirs)
        stack = [(0, np.arange(n))]
        while stack:
            node, rays = stack.pop()
            rays = rays[~blocked[rays]]
            if len(rays) == 0:
                continue
            hit = self._aabb_hit(node, origins[rays],
                                 inv[rays], t_max[rays])
            rays = rays[hit]
            if len(rays) == 0:
                continue
            if self.left[node] >= 0:
                stack.append((self.left[node], rays))
                stack.append((self.right[node], rays))
                continue
            o = origins[rays]; d = dirs[rays]
            for ti in self.order[self.start[node]:
                                 self.start[node] + self.count[node]]:
                e2 = self.e2[ti]
                pvec = np.empty_like(d)
                pvec[:, 0] = d[:, 1] * e2[2] - d[:, 2] * e2[1]
                pvec[:, 1] = d[:, 2] * e2[0] - d[:, 0] * e2[2]
                pvec[:, 2] = d[:, 0] * e2[1] - d[:, 1] * e2[0]
                det = pvec @ self.e1[ti]
                ok = np.abs(det) > 1e-14
                if not ok.any():
                    continue
                inv_det = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
                tvec = o - self.v0[ti]
                u = (tvec[:, 0] * pvec[:, 0] + tvec[:, 1] * pvec[:, 1]
                     + tvec[:, 2] * pvec[:, 2]) * inv_det
                e1 = self.e1[ti]
                qvec = np.empty_like(d)
                qvec[:, 0] = tvec[:, 1] * e1[2] - tvec[:, 2] * e1[1]
                qvec[:, 1] = tvec[:, 2] * e1[0] - tvec[:, 0] * e1[2]
                qvec[:, 2] = tvec[:, 0] * e1[1] - tvec[:, 1] * e1[0]
                v = (d[:, 0] * qvec[:, 0] + d[:, 1] * qvec[:, 1]
                     + d[:, 2] * qvec[:, 2]) * inv_det
                t = (qvec @ e2) * inv_det
                m = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) \
                    & (t > 1e-6) & (t < t_max[rays])
                if m.any():
                    blocked[rays[m]] = True
        return blocked


def shade(points, normals, colors, view_dirs, bvh, use_shadow,
          spec=True, roughness=None, emissive=None, indirect=None):
    """Lambert + hemisphere ambient + Blinn-Phong, optional
    shadows; emissive (v0.57) is added unshaded at the end.
    indirect (v0.71): incoming diffuse radiance per point from
    the one-bounce estimate; replaces the hemisphere ambient
    term when given."""
    ndl = normals @ LIGHT_DIR
    if indirect is not None:
        ambient = indirect
    else:
        ambient = (0.5 + 0.5 * normals[:, 1])[:, None] * SKY_COLOR \
            + (0.5 - 0.5 * normals[:, 1])[:, None] * GROUND_AMBIENT
    diffuse = np.maximum(ndl, 0.0)[:, None] * LIGHT_COLOR
    if use_shadow:
        eps = 1e-4
        origins = points + normals * eps
        dirs = np.repeat(LIGHT_DIR[None, :], len(points), axis=0)
        blocked = bvh.occluded(origins, dirs,
                               np.full(len(points), np.inf))
        diffuse = diffuse * (~blocked)[:, None]
    else:
        blocked = np.zeros(len(points), dtype=bool)
    out = colors * (ambient + diffuse)
    if spec:
        half = LIGHT_DIR[None, :] - view_dirs
        half /= np.maximum(np.linalg.norm(half, axis=1, keepdims=True), 1e-20)
        ndh = np.maximum(np.sum(normals * half, axis=1), 0.0)
        if roughness is None:
            power = SPEC_POWER
            strength = SPEC_STRENGTH
        else:
            power = 2.0 + (1.0 - roughness) ** 2 * 250.0
            strength = SPEC_STRENGTH * (1.0 - roughness) / 0.4
        s = strength * ndh ** power * np.maximum(ndl, 0.0)
        s = s * (~blocked)
        out = out + s[:, None] * LIGHT_COLOR
    if emissive is not None:
        out = out + emissive
    return out


def _radical_inverse_2(i):
    """Van der Corput sequence in base 2 for indices i (array)."""
    x = i.astype(np.uint64)
    x = ((x & np.uint64(0x55555555)) << np.uint64(1)) \
        | ((x >> np.uint64(1)) & np.uint64(0x55555555))
    x = ((x & np.uint64(0x33333333)) << np.uint64(2)) \
        | ((x >> np.uint64(2)) & np.uint64(0x33333333))
    x = ((x & np.uint64(0x0F0F0F0F)) << np.uint64(4)) \
        | ((x >> np.uint64(4)) & np.uint64(0x0F0F0F0F))
    x = ((x & np.uint64(0x00FF00FF)) << np.uint64(8)) \
        | ((x >> np.uint64(8)) & np.uint64(0x00FF00FF))
    x = (x << np.uint64(16)) | (x >> np.uint64(16))
    return x.astype(np.float64) / 4294967296.0


def _point_rotation(points):
    """Deterministic per-point rotation in [0, 1) from an integer
    hash of the quantized position. Decorrelates the fixed
    Hammersley sequence between neighboring points (banding ->
    fine grain) while staying byte-identical across runs."""
    q = np.floor(points * 512.0).astype(np.int64)
    h = (q[:, 0] * np.int64(0x8DA6B343)
         ^ q[:, 1] * np.int64(0xD8163841)
         ^ q[:, 2] * np.int64(0xCB1AB31F))
    h = h ^ (h >> np.int64(13))
    h = h * np.int64(0x165667B1)
    h = h ^ (h >> np.int64(16))
    return (h & np.int64(0xFFFFFF)).astype(np.float64) / 16777216.0


def indirect_light(points, normals, bvh, opaque_idx, tri_normals,
                   tri_colors, tri_emissive, ground_y, use_ground,
                   ground_cell, use_shadow, samples):
    """One-bounce diffuse indirect radiance at each point (v0.71).

    Cosine-weighted hemisphere sampling makes the estimator a
    plain mean of incoming radiance: hit rays return the
    secondary surface shaded with direct light only (directional
    + hemisphere ambient + emissive, shadowed), miss rays return
    the hemisphere environment color. The ground plane is an
    analytic secondary surface when enabled."""
    n_pts = len(points)
    total = np.zeros((n_pts, 3))
    if n_pts == 0 or samples <= 0:
        return total
    # tangent frame per point
    helper = np.where(np.abs(normals[:, 1:2]) < 0.9,
                      np.array([0.0, 1.0, 0.0]),
                      np.array([1.0, 0.0, 0.0]))
    tangent = np.cross(helper, normals)
    tangent /= np.maximum(np.linalg.norm(tangent, axis=1,
                                         keepdims=True), 1e-20)
    bitangent = np.cross(normals, tangent)
    rot = _point_rotation(points)
    idx = np.arange(samples)
    u1 = (idx + 0.5) / samples
    u2 = _radical_inverse_2(idx)
    r = np.sqrt(u1)
    z = np.sqrt(1.0 - u1)
    eps = 1e-4
    origins_all = points + normals * eps
    # chunk points so ray batches stay bounded
    per_chunk = max(1, (1 << 19) // samples)
    for s in range(0, n_pts, per_chunk):
        e = min(n_pts, s + per_chunk)
        m = e - s
        phi = 2.0 * math.pi * (u2[None, :] + rot[s:e, None])
        lx = r[None, :] * np.cos(phi)
        ly = r[None, :] * np.sin(phi)
        dirs = (lx[:, :, None] * tangent[s:e, None, :]
                + ly[:, :, None] * bitangent[s:e, None, :]
                + z[None, :, None] * normals[s:e, None, :])
        dirs = dirs.reshape(m * samples, 3)
        origins = np.repeat(origins_all[s:e], samples, axis=0)
        t_hit, tri_i, u, v = bvh.intersect(origins, dirs)
        ground_t = np.full(len(dirs), np.inf)
        if use_ground:
            with np.errstate(divide="ignore", invalid="ignore"):
                gt = (ground_y - origins[:, 1]) / dirs[:, 1]
            gt[(dirs[:, 1] >= -1e-12) | (gt <= 0)] = np.inf
            ground_t = gt
        # environment for misses
        env = (0.5 + 0.5 * dirs[:, 1])[:, None] * SKY_COLOR \
            + (0.5 - 0.5 * dirs[:, 1])[:, None] * GROUND_AMBIENT
        incoming = env.copy()
        hit_mesh = np.isfinite(t_hit) & (t_hit <= ground_t)
        hit_ground = np.isfinite(ground_t) & (ground_t < t_hit)
        if hit_mesh.any():
            sel = np.where(hit_mesh)[0]
            ti = opaque_idx[tri_i[sel]]
            wgt = np.stack([1 - u[sel] - v[sel], u[sel], v[sel]],
                           axis=1)
            n2 = np.einsum("ij,ijk->ik", wgt, tri_normals[ti])
            n2 /= np.maximum(np.linalg.norm(n2, axis=1,
                                             keepdims=True), 1e-20)
            flip = np.sum(n2 * dirs[sel], axis=1) > 0
            n2[flip] *= -1
            p2 = origins[sel] + dirs[sel] * t_hit[sel][:, None]
            incoming[sel] = shade(
                p2, n2, tri_colors[ti], dirs[sel], bvh, use_shadow,
                spec=False, emissive=tri_emissive[ti])
        if hit_ground.any():
            sel = np.where(hit_ground)[0]
            p2 = origins[sel] + dirs[sel] * ground_t[sel][:, None]
            n2 = np.tile(np.array([0.0, 1.0, 0.0]), (len(sel), 1))
            chk = ((np.floor(p2[:, 0] / ground_cell)
                    + np.floor(p2[:, 2] / ground_cell)) % 2) \
                .astype(np.float64)
            gcol = GROUND_COLOR[None, :] * (0.94 + 0.10 * chk)[:, None]
            incoming[sel] = shade(p2, n2, gcol, dirs[sel], bvh,
                                  use_shadow, spec=False)
        total[s:e] = incoming.reshape(m, samples, 3).mean(axis=1)
    return total


def _box_blur_axis(img, radius, axis):
    """Box blur of half-width radius along one axis, edge-clamped,
    via cumulative sums (O(n) at any radius)."""
    if radius <= 0:
        return img
    pad_width = [(0, 0)] * img.ndim
    pad_width[axis] = (radius, radius)
    padded = np.pad(img, pad_width, mode="edge")
    csum = np.cumsum(padded, axis=axis)
    zero_width = [(0, 0)] * img.ndim
    zero_width[axis] = (1, 0)
    csum = np.pad(csum, zero_width, mode="constant")
    hi = [slice(None)] * img.ndim
    lo = [slice(None)] * img.ndim
    hi[axis] = slice(2 * radius + 1, None)
    lo[axis] = slice(None, -(2 * radius + 1))
    return (csum[tuple(hi)] - csum[tuple(lo)]) / (2 * radius + 1)


def _gaussian_blur(img, sigma):
    """Gaussian blur approximated by three box passes (the
    standard box width for the target sigma), separable."""
    if sigma <= 0:
        return img
    # box width whose threefold convolution has variance sigma^2
    width = math.sqrt(4.0 * sigma * sigma + 1.0)
    radius = max(1, int(round((width - 1.0) / 2.0)))
    out = img
    for _ in range(3):
        out = _box_blur_axis(out, radius, 0)
        out = _box_blur_axis(out, radius, 1)
    return out


def _downsample2(img):
    """2x2 mean downsample, edge-replicating odd sizes."""
    h, w = img.shape[:2]
    if h % 2 or w % 2:
        img = np.pad(img, ((0, h % 2), (0, w % 2), (0, 0)),
                     mode="edge")
    return img.reshape(img.shape[0] // 2, 2,
                       img.shape[1] // 2, 2, 3).mean(axis=(1, 3))


def _upsample_bilinear(img, shape):
    """Bilinear resize to shape (h, w), align-corners=False
    (pixel-center) convention."""
    h, w = shape
    ih, iw = img.shape[:2]
    if (ih, iw) == (h, w):
        return img
    ys = (np.arange(h) + 0.5) * ih / h - 0.5
    xs = (np.arange(w) + 0.5) * iw / w - 0.5
    y0 = np.floor(ys).astype(np.int64)
    x0 = np.floor(xs).astype(np.int64)
    fy = (ys - y0)[:, None, None]
    fx = (xs - x0)[None, :, None]
    y0c = np.clip(y0, 0, ih - 1)
    y1c = np.clip(y0 + 1, 0, ih - 1)
    x0c = np.clip(x0, 0, iw - 1)
    x1c = np.clip(x0 + 1, 0, iw - 1)
    top = img[y0c][:, x0c] * (1 - fx) + img[y0c][:, x1c] * fx
    bot = img[y1c][:, x0c] * (1 - fx) + img[y1c][:, x1c] * fx
    return top * (1 - fy) + bot * fy


def apply_bloom(img, strength, threshold=1.0, radius=16.0):
    """Add bloom to a linear HDR image (v0.82).

    Bright pass: the luminance excess over threshold, hue
    preserved (continuous at the threshold, so no hard edge).
    The excess is blurred at four octaves up to sigma=radius
    and summed with equal weights, giving a tight core plus a
    wide faint halo; each blur preserves the mean, so strength
    is the fraction of the excess energy added back. Wide
    octaves are computed on a downsampled pyramid level (blur
    sigma ~4 px there) and upsampled, the standard mip-chain
    bloom: same look, cost dominated by the tightest octave.
    Pure function of the image: deterministic, no randomness."""
    lum = img @ np.array([0.2126, 0.7152, 0.0722])
    excess = np.maximum(lum - threshold, 0.0)
    if not excess.any():
        return img
    bright = img * (excess / np.maximum(lum, 1e-6))[:, :, None]
    # accumulate the glow at half resolution and upsample once
    # at the end (the bilinear upsample adds its own smoothing,
    # so even the tightest octave starts one level down)
    half_shape = _downsample2(bright).shape[:2]
    glow = np.zeros(half_shape + (3,))
    sigma = radius
    for _ in range(4):
        # pyramid level where this octave's sigma is ~4 px
        level = max(1, int(round(math.log2(sigma / 4.0)))) \
            if sigma > 4.0 else 1
        small = bright
        for _ in range(level):
            small = _downsample2(small)
        blurred = _gaussian_blur(small, sigma / (2 ** level))
        glow += _upsample_bilinear(blurred, half_shape)
        sigma *= 0.5
    return img + strength * _upsample_bilinear(glow,
                                               img.shape[:2]) / 4.0


def render(instances, geometries, width, height, ss, azimuth, elevation,
           distance, fov_deg, use_ground, use_shadow, gi_samples=0,
           bloom=0.0, bloom_threshold=1.0, bloom_radius=16.0):
    (tris, tri_normals, tri_colors, tri_opacity,
     tri_roughness, tri_emissive) = build_triangles(instances,
                                                      geometries)
    if len(tris) == 0:
        raise ValueError("no instances or geometry in scene output")
    pts = tris.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    center = (lo + hi) / 2
    radius = max(np.linalg.norm(hi - lo) / 2, 1e-6)
    ground_y = min(0.0, lo[1])

    az = math.radians(azimuth)
    el = math.radians(elevation)
    view_dir = np.array([math.cos(el) * math.sin(az), math.sin(el),
                         math.cos(el) * math.cos(az)])
    fwd = -view_dir
    right = np.cross(fwd, [0.0, 1.0, 0.0])
    if np.linalg.norm(right) < 1e-9:
        right = np.array([1.0, 0.0, 0.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    tan_half = math.tan(math.radians(fov_deg) / 2)
    aspect = width / height
    if distance is None:
        # smallest distance that keeps all bbox corners in frame
        corners = np.array([[x, y, z] for x in (lo[0], hi[0])
                            for y in (lo[1], hi[1])
                            for z in (lo[2], hi[2])]) - center
        margin = 0.92
        need_x = np.abs(corners @ right) / (margin * tan_half * aspect) \
            - corners @ fwd
        need_y = np.abs(corners @ up) / (margin * tan_half) \
            - corners @ fwd
        distance = max(float(need_x.max()), float(need_y.max()),
                       radius * 0.6)
    eye = center + distance * view_dir
    # opaque and transparent triangles get separate BVHs: shadows
    # are cast by opaque geometry only, and transparent surfaces
    # are depth-peeled and composited over the opaque image
    opaque_idx = np.where(tri_opacity >= 1.0)[0]
    trans_idx = np.where(tri_opacity < 1.0)[0]
    bvh = BVH(tris[opaque_idx])
    trans_bvh = BVH(tris[trans_idx]) if len(trans_idx) else None

    ground_cell = max(radius / 6.0, 1e-6)

    def gi_at(p, n):
        if gi_samples <= 0:
            return None
        return indirect_light(p, n, bvh, opaque_idx, tri_normals,
                              tri_colors, tri_emissive, ground_y,
                              use_ground, ground_cell, use_shadow,
                              gi_samples)

    def shade_hits(sel, ti_global, u, v, d, o, t_hit):
        wgt = np.stack([1 - u[sel] - v[sel], u[sel], v[sel]], axis=1)
        n = np.einsum("ij,ijk->ik", wgt, tri_normals[ti_global])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True),
                        1e-20)
        flip = np.sum(n * d[sel], axis=1) > 0
        n[flip] *= -1
        p = o[sel] + d[sel] * t_hit[sel][:, None]
        return shade(p, n, tri_colors[ti_global], d[sel], bvh,
                     use_shadow, roughness=tri_roughness[ti_global],
                     emissive=tri_emissive[ti_global],
                     indirect=gi_at(p, n))

    def trace(fx, fy):
        """Trace rays through fractional pixel coords; return
        (linear RGB, hit id) where hit id is triangle index, -2 for
        ground, -1 for background."""
        gx = (fx / width * 2 - 1) * tan_half * aspect
        gy = (1 - fy / height * 2) * tan_half
        dirs = (fwd[None, :] + gx[:, None] * right[None, :]
                + gy[:, None] * up[None, :])
        dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
        origins = np.repeat(eye[None, :], len(dirs), axis=0)
        tgrad = (fy / height)[:, None]
        img = BG_TOP[None, :] * (1 - tgrad) + BG_BOTTOM[None, :] * tgrad
        img = img.copy()
        hit_id = np.full(len(dirs), -1, dtype=np.int64)
        chunk = 1 << 18
        for s in range(0, len(dirs), chunk):
            d = dirs[s:s + chunk]
            o = origins[s:s + chunk]
            t_hit, tri_i, u, v = bvh.intersect(o, d)
            ground_t = np.full(len(d), np.inf)
            if use_ground:
                with np.errstate(divide="ignore", invalid="ignore"):
                    gt = (ground_y - o[:, 1]) / d[:, 1]
                gt[(d[:, 1] >= -1e-12) | (gt <= 0)] = np.inf
                ground_t = gt
            hit_mesh = np.isfinite(t_hit) & (t_hit <= ground_t)
            hit_ground = np.isfinite(ground_t) & (ground_t < t_hit)
            if hit_mesh.any():
                sel = np.where(hit_mesh)[0]
                ti = opaque_idx[tri_i[sel]]
                img[s + sel] = shade_hits(sel, ti, u, v, d, o, t_hit)
                hit_id[s + sel] = ti
            if hit_ground.any():
                sel = np.where(hit_ground)[0]
                p = o[sel] + d[sel] * ground_t[sel][:, None]
                n = np.tile(np.array([0.0, 1.0, 0.0]), (len(sel), 1))
                cell = ground_cell
                chk = ((np.floor(p[:, 0] / cell)
                        + np.floor(p[:, 2] / cell)) % 2).astype(np.float64)
                gcol = GROUND_COLOR[None, :] * (0.94 + 0.10 * chk)[:, None]
                img[s + sel] = shade(p, n, gcol, d[sel], bvh, use_shadow,
                                     spec=False, indirect=gi_at(p, n))
                hit_id[s + sel] = -2
            if trans_bvh is not None:
                # depth-peel transparent layers near-to-far, then
                # composite far-to-near over the opaque image
                base_t = np.minimum(t_hit, ground_t)
                layers = []
                t_min = np.zeros(len(d))
                for _ in range(8):
                    tt, ttri, tu, tv = trans_bvh.intersect(
                        o, d, t_min=t_min)
                    hit = np.isfinite(tt) & (tt < base_t)
                    if not hit.any():
                        break
                    sel = np.where(hit)[0]
                    ti = trans_idx[ttri[sel]]
                    col = shade_hits(sel, ti, tu, tv, d, o, tt)
                    layers.append((sel, col, tri_opacity[ti]))
                    if len(layers) == 1:
                        hit_id[s + sel] = 1000000 + ti
                    t_min = np.where(hit, tt + 1e-5, t_min)
                for sel, col, alpha in reversed(layers):
                    a = alpha[:, None]
                    img[s + sel] = a * col + (1.0 - a) * img[s + sel]
        return img, hit_id

    if ss <= 1:
        fx, fy = np.meshgrid(np.arange(width) + 0.5,
                             np.arange(height) + 0.5)
        img, _ = trace(fx.ravel(), fy.ravel())
        img = img.reshape(height, width, 3)
    elif ss == 2:
        # adaptive 2x2 supersampling: only edge pixels (hit id or
        # color change vs. a neighbor) get the extra samples
        fx, fy = np.meshgrid(np.arange(width) + 0.5,
                             np.arange(height) + 0.5)
        img, hit_id = trace(fx.ravel(), fy.ravel())
        img = img.reshape(height, width, 3)
        hid = hit_id.reshape(height, width)
        edge = np.zeros((height, width), dtype=bool)
        edge[:, :-1] |= hid[:, :-1] != hid[:, 1:]
        edge[:, 1:] |= hid[:, :-1] != hid[:, 1:]
        edge[:-1, :] |= hid[:-1, :] != hid[1:, :]
        edge[1:, :] |= hid[:-1, :] != hid[1:, :]
        cdiff = np.abs(np.diff(img, axis=1)).max(axis=2) > 0.08
        edge[:, :-1] |= cdiff
        edge[:, 1:] |= cdiff
        cdiff = np.abs(np.diff(img, axis=0)).max(axis=2) > 0.08
        edge[:-1, :] |= cdiff
        edge[1:, :] |= cdiff
        ey, ex = np.where(edge)
        if len(ex):
            acc = np.zeros((len(ex), 3))
            for dx, dy in ((-0.25, -0.25), (0.25, -0.25),
                           (-0.25, 0.25), (0.25, 0.25)):
                c, _ = trace(ex + 0.5 + dx, ey + 0.5 + dy)
                acc += c
            img[ey, ex] = acc / 4.0
    else:
        fx, fy = np.meshgrid((np.arange(width * ss) + 0.5) / ss,
                             (np.arange(height * ss) + 0.5) / ss)
        img, _ = trace(fx.ravel(), fy.ravel())
        img = img.reshape(height, ss, width, ss, 3).mean(axis=(1, 3))

    if bloom > 0:
        img = apply_bloom(img, bloom, bloom_threshold, bloom_radius)
    # soft tone map + gamma
    img = img / (1.0 + img * 0.55)
    img = np.clip(img, 0.0, 1.0) ** (1.0 / 2.2)
    return (img * 255 + 0.5).astype(np.uint8)


def main(argv):
    ap = argparse.ArgumentParser(
        description="Deterministic ray-traced render of a .scene file "
                    "(instances + geometry; splats not included).")
    ap.add_argument("scene", help="scene file (.scene)")
    ap.add_argument("-o", "--output", help="output PNG "
                    "(default build/<scene>_render.png)")
    ap.add_argument("--width", type=int, default=800)
    ap.add_argument("--height", type=int, default=600)
    ap.add_argument("--azimuth", type=float, default=35.0,
                    help="camera azimuth in degrees (default 35)")
    ap.add_argument("--elevation", type=float, default=24.0,
                    help="camera elevation in degrees (default 24)")
    ap.add_argument("--distance", type=float, default=None,
                    help="camera distance (default: fit bounding box)")
    ap.add_argument("--fov", type=float, default=40.0,
                    help="vertical field of view in degrees (default 40)")
    ap.add_argument("--ss", type=int, default=2,
                    help="supersampling factor (default 2, adaptive at edges)")
    ap.add_argument("--time", type=float, default=None,
                    help="evaluation time for scene(t) scenes")
    ap.add_argument("--param", action="append", default=[],
                    metavar="name=value",
                    help="scene parameter (repeatable), forwarded "
                         "to dcc.py run; e.g. --param detail=0.5 "
                         "for a cheaper iteration render (v0.78)")
    ap.add_argument("--gi", type=int, default=0, metavar="N",
                    help="one-bounce diffuse indirect light with N "
                    "hemisphere samples per shading point "
                    "(default 0 = off; 16 is a reasonable start, "
                    "64 for final quality)")
    ap.add_argument("--bloom", type=float, default=0.0, metavar="S",
                    help="bloom strength: glow added back from "
                    "pixels above the luminance threshold "
                    "(default 0 = off; 0.5 is a reasonable start)")
    ap.add_argument("--bloom-threshold", type=float, default=1.0,
                    metavar="T",
                    help="linear luminance above which pixels "
                    "bloom (default 1.0; emissive parts exceed "
                    "it, ordinary lit surfaces do not)")
    ap.add_argument("--bloom-radius", type=float, default=16.0,
                    metavar="R",
                    help="widest bloom blur sigma in pixels "
                    "(default 16)")
    ap.add_argument("--no-ground", action="store_true",
                    help="do not draw the ground plane")
    ap.add_argument("--no-shadow", action="store_true",
                    help="disable shadow rays")
    args = ap.parse_args(argv[1:])

    if not os.path.exists(args.scene):
        print(f"error: scene file not found: {args.scene}", file=sys.stderr)
        return 2
    if args.width <= 0 or args.height <= 0 or args.ss <= 0:
        print("error: --width/--height/--ss must be positive",
              file=sys.stderr)
        return 2
    if args.gi < 0:
        print("error: --gi must be >= 0", file=sys.stderr)
        return 2
    if args.bloom < 0 or args.bloom_threshold < 0 \
            or args.bloom_radius <= 0:
        print("error: --bloom/--bloom-threshold must be >= 0 and "
              "--bloom-radius > 0", file=sys.stderr)
        return 2
    out = args.output
    if out is None:
        base = os.path.splitext(os.path.basename(args.scene))[0]
        out = os.path.join(ROOT, "build", base + "_render.png")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    instances, geometries = parse_output(
        run_scene(args.scene, args.time, args.param))
    try:
        img = render(instances, geometries, args.width, args.height,
                     args.ss, args.azimuth, args.elevation, args.distance,
                     args.fov, not args.no_ground, not args.no_shadow,
                     gi_samples=args.gi, bloom=args.bloom,
                     bloom_threshold=args.bloom_threshold,
                     bloom_radius=args.bloom_radius)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    from PIL import Image
    Image.fromarray(img, "RGB").save(out)
    n_faces = sum(len(geo[2]) for geo in geometries)
    print(f"wrote {out} ({len(instances)} instances, "
          f"{len(geometries)} geometries/{n_faces} faces, "
          f"{args.width}x{args.height} ss={args.ss})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
