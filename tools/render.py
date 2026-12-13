#!/usr/bin/env python3
"""Deterministic ray-traced render of a scene (instances + geometry)
or of a glTF file (GLB / .gltf) with texture sampling.

Usage: render.py <scene-file|.glb|.gltf> [-o out.png]
                 [--width N] [--height N]
                 [--azimuth DEG] [--elevation DEG] [--distance D]
                 [--fov DEG] [--target X,Y,Z] [--ss N] [--time T]
                 [--gi N] [--bloom S [--bloom-threshold T]
                 [--bloom-radius R]] [--no-ground] [--no-shadow]
                 [--no-view-notes]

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

Emissive direct sampling (v0.93): the emissive part of the
bounce -- the high-variance part, since a small lamp is hit by
few hemisphere samples -- is additionally estimated by
max(1, N // 2) explicit samples on the opaque emissive
triangles (chosen with probability proportional to
area x peak emissive component,
uniform point on the triangle, visibility by an any-hit ray),
and the two estimates of that part are combined with the MIS
balance heuristic, so the emissive energy is counted once.
Everything else (color bleeding, occlusion, environment) stays
hemisphere-only. Scenes without opaque emissive triangles take
the old path unchanged, and --gi 0 is still byte-identical to
the default. The light samples are a fixed low-discrepancy
sequence rotated per point like the hemisphere sequence, so
renders stay byte-identical across runs.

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

glTF input and texture sampling (v0.88): a .glb / .gltf input
renders the exported artifact itself -- node hierarchy (matrix
or TRS), mesh primitives, and PBR materials with
baseColorTexture, metallicRoughnessTexture (G channel) and
emissiveTexture sampled bilinearly (NEAREST honored) through
TEXCOORD_0 with the sampler's wrap modes, so a texture baked
by tools/bake_texture.py can be checked against the
face-material render of the same scene. Base-color and
emissive texels are sRGB and linearized before use; the
metallic-roughness texel is linear, per glTF. Factors multiply
texels, alphaMode BLEND composites through the transparent
peel, MASK binarizes alpha at alphaCutoff in the same peel
(shadows and indirect light still treat it as transparent),
and KHR_materials_emissive_strength scales emissive. This is
a verification view of our own exports, not a general glTF
viewer: metallic is ignored (dielectric shading only, as in
scene mode), normal / occlusion textures are ignored with a
note, animations / skins / morph targets render the rest /
bind pose with a note, minification uses plain bilinear
without mipmaps, and unsupported constructs (sparse
accessors, texCoord != 0, non-triangle primitives, unknown
required extensions) are clean errors. UVs assigned by
geometry_uv_cylindrical / geometry_uv_spherical carry split
seam vertices since v0.89 (u continuous per face, seam faces
reading past 1), so they interpolate correctly under the
REPEAT sampler with no flag. Legacy unsplit UVs (shared seam
vertices, u jumping 1 -> 0) still sweep the whole texture
under plain interpolation, exactly as in an engine;
--texture-wrap-u applies the bake tool's --wrap reading to
interpolation as an opt-in for those, which fixes this
render but not the exported UVs. Scene (.scene) input
is unchanged: UVs in the numeric output do not affect shading
there -- the texture lives in the GLB, so render the GLB to
see it. Untextured renders are byte-identical to before.

Scene view notes (v1.23): a .scene may declare its recommended
camera, sun and sky with reserved notes (view.camera / view.sun /
view.sky, tools/view_notes.py). They fill in whatever the command
line does not specify -- explicit flags always win, and
--no-view-notes ignores the declaration entirely. Scenes without
view notes render byte-identically to before. glTF input has no
scene notes; the defaults (or flags) apply.
"""
import argparse
import base64
import io
import json
import math
import os
import struct
import subprocess
import sys
import urllib.parse

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from preview_iso import CORNERS, FACES, shape_color  # noqa: E402
from export_usd import (parse_instanced_block,  # noqa: E402
                        prototype_face_materials)
from view_notes import parse_view_notes, sun_direction  # noqa: E402
import time_report  # noqa: E402

# fixed lighting (world space): direction TO the light
LIGHT_DIR = np.array([-0.45, 0.85, 0.35], dtype=np.float64)
LIGHT_DIR /= np.linalg.norm(LIGHT_DIR)
LIGHT_COLOR = np.array([1.15, 1.08, 0.98])
SKY_COLOR = np.array([0.38, 0.44, 0.54])
GROUND_AMBIENT = np.array([0.30, 0.27, 0.24])
BG_TOP = np.array([0.62, 0.70, 0.80])
BG_BOTTOM = np.array([0.42, 0.45, 0.49])


class Lighting:
    """Directional light + hemisphere ambient + background
    gradient. The default is the fixed lighting every render
    used before v1.23; a scene's view.sun / view.sky notes
    override individual fields (see lighting_from_view)."""

    def __init__(self, light_dir=LIGHT_DIR, light_color=LIGHT_COLOR,
                 sky_color=SKY_COLOR, ground_ambient=GROUND_AMBIENT,
                 bg_top=BG_TOP, bg_bottom=BG_BOTTOM):
        self.light_dir = np.asarray(light_dir, dtype=np.float64)
        self.light_color = np.asarray(light_color, dtype=np.float64)
        self.sky_color = np.asarray(sky_color, dtype=np.float64)
        self.ground_ambient = np.asarray(ground_ambient,
                                          dtype=np.float64)
        self.bg_top = np.asarray(bg_top, dtype=np.float64)
        self.bg_bottom = np.asarray(bg_bottom, dtype=np.float64)


DEFAULT_LIGHTING = Lighting()


def lighting_from_view(view):
    """Lighting with view.sun / view.sky fields applied over
    the default. Undeclared fields keep the default values, so
    a scene with no view notes gets DEFAULT_LIGHTING itself."""
    sun = view.get("sun", {})
    sky = view.get("sky", {})
    if not sun and not sky:
        return DEFAULT_LIGHTING
    kw = {}
    direction = sun_direction(sun)
    if direction is not None:
        kw["light_dir"] = direction
    if "color" in sun:
        kw["light_color"] = sun["color"]
    if "ambient" in sun:
        kw["sky_color"] = sun["ambient"]
    if "ground" in sun:
        kw["ground_ambient"] = sun["ground"]
    if "top" in sky:
        kw["bg_top"] = sky["top"]
    if "bottom" in sky:
        kw["bg_bottom"] = sky["bottom"]
    return Lighting(**kw)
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


# glTF sampler wrap modes
WRAP_REPEAT = 10497
WRAP_CLAMP = 33071
WRAP_MIRRORED = 33648
# per-triangle alpha modes (glTF alphaMode)
ALPHA_OPAQUE = 0
ALPHA_BLEND = 1
ALPHA_MASK = 2


def _wrap_index(idx, size, mode):
    """Map integer texel indices (array) into [0, size) per the
    sampler wrap mode."""
    if mode == WRAP_REPEAT:
        return idx % size
    if mode == WRAP_MIRRORED:
        m = idx % (2 * size)
        return np.where(m < size, m, 2 * size - 1 - m)
    return np.clip(idx, 0, size - 1)  # CLAMP_TO_EDGE (default)


def sample_texture(tex, uv):
    """Sample a texture at uv (n,2) -> (n,4) float64.

    tex: {"image": (h,w,4) float32 texels already in linear
    space (base-color / emissive linearized at load; the
    metallic-roughness image is stored raw), "wrap_s",
    "wrap_t", "nearest"}. Pixel-center convention: texel
    (i, j) centers at u=(i+0.5)/w, v=(j+0.5)/h with v=0 at
    the image top row, matching glTF and the bake tool's
    rasterization. Bilinear unless the sampler said NEAREST;
    no mipmaps (minification aliases, documented). REPEAT wrap
    interpolates across the u seam, which is what makes the
    cylindrical / spherical seam continuous for seam-split
    UVs (v0.89, seam faces reading u past 1)."""
    img = tex["image"]
    h, w = img.shape[:2]
    if tex["nearest"]:
        ix = _wrap_index(np.floor(uv[:, 0] * w).astype(np.int64),
                         w, tex["wrap_s"])
        iy = _wrap_index(np.floor(uv[:, 1] * h).astype(np.int64),
                         h, tex["wrap_t"])
        return img[iy, ix].astype(np.float64)
    x = uv[:, 0] * w - 0.5
    y = uv[:, 1] * h - 0.5
    x0 = np.floor(x).astype(np.int64)
    y0 = np.floor(y).astype(np.int64)
    fx = (x - x0)[:, None]
    fy = (y - y0)[:, None]
    ix0 = _wrap_index(x0, w, tex["wrap_s"])
    ix1 = _wrap_index(x0 + 1, w, tex["wrap_s"])
    iy0 = _wrap_index(y0, h, tex["wrap_t"])
    iy1 = _wrap_index(y0 + 1, h, tex["wrap_t"])
    top = img[iy0, ix0].astype(np.float64) * (1 - fx) \
        + img[iy0, ix1].astype(np.float64) * fx
    bot = img[iy1, ix0].astype(np.float64) * (1 - fx) \
        + img[iy1, ix1].astype(np.float64) * fx
    return top * (1 - fy) + bot * fy


def modulate_textured(texture_sets, tri_tex, tri_alpha_mode,
                      tri_alpha_cutoff, ti, uv, colors, opacities,
                      roughnesses, emissives):
    """Multiply per-hit material factors by sampled texels
    (v0.88): color/opacity by baseColorTexture, roughness by
    metallicRoughnessTexture G, emissive by emissiveTexture.
    MASK alpha binarizes at alphaCutoff. Hits with no texture
    and no MASK pass through untouched, so untextured renders
    stay byte-identical."""
    tex_idx = tri_tex[ti]
    modes = tri_alpha_mode[ti]
    if not (tex_idx >= 0).any() and not (modes == ALPHA_MASK).any():
        return colors, opacities, roughnesses, emissives
    colors = colors.copy()
    opacities = opacities.copy()
    roughnesses = roughnesses.copy()
    emissives = emissives.copy()
    for set_idx in np.unique(tex_idx[tex_idx >= 0]):
        g = np.where(tex_idx == set_idx)[0]
        tset = texture_sets[set_idx]
        if tset["base"] is not None:
            s = sample_texture(tset["base"], uv[g])
            colors[g] *= s[:, :3]
            opacities[g] *= s[:, 3]
        if tset["metallic_roughness"] is not None:
            s = sample_texture(tset["metallic_roughness"], uv[g])
            roughnesses[g] *= s[:, 1]
        if tset["emissive"] is not None:
            s = sample_texture(tset["emissive"], uv[g])
            emissives[g] *= s[:, :3]
    mask = modes == ALPHA_MASK
    if mask.any():
        opacities[mask] = np.where(
            opacities[mask] >= tri_alpha_cutoff[ti][mask], 1.0, 0.0)
    return colors, opacities, roughnesses, emissives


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
    face_materials (m,) int slot per face, -1 = none,  (v0.38)
    uvs (n,2) or None,  (v0.88: parsed for completeness; scene
    shading does not use UVs, texture sampling is glTF-input
    only -- see module docstring)
    None (the glTF shading slot build_triangles reads),
    face_paths [str|None] per face)  (v1.43: provenance path
    kept for measurement tools -- silhouette surface-error
    breakdown by group; shading still ignores it. For an
    expanded instanced element the path is the element name
    nested with the prototype's internal path, bake
    semantics)
    """
    instances, geometries = [], []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        parts = lines[i].split()
        i += 1
        if not parts:
            continue
        if parts[0] == "instanced":
            # Shared-representation block (v0.98): the renderer
            # flattens everything to triangles anyway, so bound
            # elements expand to geometry tuples here (prototype
            # verts under the element matrix, winding flipped on
            # mirror, element material overriding all faces --
            # or only the paint-path faces for a partial-paint
            # binding, v1.02 -- bake semantics); unbound
            # elements stay instances.
            group, i = parse_instanced_block(lines, i - 1)
            for name, m, mat in group["elements"]:
                kind = name.rsplit("/", 1)[-1] if name else None
                geo = group["prototypes"].get(kind) \
                    if kind is not None else None
                if geo is None:
                    instances.append((name, m, mat))
                    continue
                mat4 = np.array(m, dtype=np.float64).reshape(
                    4, 4, order="F")
                verts = np.array(geo[1], dtype=np.float64)
                verts = verts @ mat4[:3, :3].T + mat4[:3, 3]
                faces = np.array(geo[2], dtype=np.int64)
                if np.linalg.det(mat4[:3, :3]) < 0:
                    faces = faces[:, ::-1]
                if mat is not None and not (
                        len(geo) > 8 and geo[8]):
                    materials = [mat]
                    face_mats = np.zeros(len(faces), dtype=np.int64)
                elif mat is not None:
                    # partial paint (v1.02): resolve per face,
                    # deduplicating into a small material table
                    materials = []
                    face_mats = np.full(len(faces), -1,
                                        dtype=np.int64)
                    for fi, eff in enumerate(
                            prototype_face_materials(geo, mat)):
                        if eff is None:
                            continue
                        if eff not in materials:
                            materials.append(eff)
                        face_mats[fi] = materials.index(eff)
                else:
                    materials = geo[3]
                    face_mats = np.array(
                        geo[4] if len(geo) > 4
                        else [-1] * len(faces), dtype=np.int64)
                uvs = np.array(geo[5], dtype=np.float64) \
                    if len(geo) > 5 and geo[5] else None
                proto_paths = geo[6] if len(geo) > 6 else []
                proto_slots = geo[7] if len(geo) > 7 else []
                face_paths = []
                for fi in range(len(faces)):
                    slot = proto_slots[fi] \
                        if fi < len(proto_slots) else -1
                    internal = proto_paths[slot] \
                        if 0 <= slot < len(proto_paths) else None
                    if name and internal:
                        face_paths.append(
                            name + "/" + internal)
                    else:
                        face_paths.append(name or internal)
                geometries.append((kind, verts, faces, materials,
                                   face_mats, uvs, None, face_paths))
        elif parts[0] == "material" and instances:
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
            # provenance-path table (v0.75): identity, not
            # shading; kept since v1.43 for measurement tools
            paths = []
            while i < len(lines) and \
                    lines[i].split()[:1] == ["geometry_path"]:
                paths.append(lines[i].split()[1])
                i += 1
            verts = np.empty((nv, 3))
            uvs = None
            faces = np.empty((nf, 3), dtype=np.int64)
            face_mats = np.full(nf, -1, dtype=np.int64)
            for k in range(nv):
                p = lines[i].split(); i += 1
                verts[k] = [float(p[1]), float(p[2]), float(p[3])]
                if len(p) >= 6:
                    if uvs is None:
                        uvs = np.zeros((nv, 2))
                    uvs[k] = [float(p[4]), float(p[5])]
            face_paths = []
            for k in range(nf):
                p = lines[i].split(); i += 1
                faces[k] = [int(p[1]), int(p[2]), int(p[3])]
                if len(p) > 4:
                    face_mats[k] = int(p[4])
                slot = int(p[5]) if len(p) > 5 else -1
                face_paths.append(
                    paths[slot]
                    if 0 <= slot < len(paths) else None)
            geometries.append((name, verts, faces, materials,
                               face_mats, uvs, None, face_paths))
    return instances, geometries


def build_triangles(instances, geometries, texture_wrap_u=False, flat_paths=()):
    """Flatten everything to triangles with per-vertex normals,
    per-triangle linear colors, opacities, roughnesses and
    emissive colors (v0.57), plus per-vertex UVs, texture-set
    indices and alpha modes for glTF texture sampling (v0.88;
    scene triangles carry tex index -1 / ALPHA_OPAQUE).

    texture_wrap_u mirrors bake_texture.py --wrap: textured
    triangles spanning more than half the texture in u are
    read as crossing the cylindrical / spherical seam, and
    their low-u vertices shift by +1 so interpolation crosses
    the seam instead of sweeping the whole texture. Opt-in
    for the same reason as the bake flag: a large planar face
    legitimately spanning the texture is indistinguishable by
    UV values alone. Note this only fixes this render; it is
    a legacy path for UVs assigned before the v0.89 seam
    split (or by other tools) -- current cylindrical /
    spherical assignment splits seam vertices itself, so
    exported UVs need no flag here or in an engine."""
    tris, normals, colors = [], [], []
    opacities, roughnesses, emissives = [], [], []
    tri_uvs, tri_tex, tri_alpha_mode, tri_alpha_cutoff = [], [], [], []

    def add_mesh(verts, faces, color, smooth,
                 opacity=1.0, roughness=DEFAULT_ROUGHNESS,
                 emissive=(0.0, 0.0, 0.0), uvs=None,
                 vertex_normals=None, tex_set=-1,
                 alpha_mode=ALPHA_OPAQUE, alpha_cutoff=0.5, flat=None):
        # color / emissive / opacity / roughness: scalar-per-mesh
        # values, or per-face arrays (colors/emissives (m,3),
        # opacities/roughnesses (m,)) for geometry materials
        # (v0.38). vertex_normals (glTF NORMAL, v0.88) overrides
        # the smooth/flat derivation when given.
        v0 = verts[faces[:, 0]]; v1 = verts[faces[:, 1]]; v2 = verts[faces[:, 2]]
        if vertex_normals is not None:
            vn = vertex_normals
            n = np.stack([vn[faces[:, 0]], vn[faces[:, 1]],
                          vn[faces[:, 2]]], axis=1)
        else:
            fn = np.cross(v1 - v0, v2 - v0)
            ln = np.linalg.norm(fn, axis=1, keepdims=True)
            fn = fn / np.maximum(ln, 1e-20)
            if smooth:
                vn = np.zeros_like(verts)
                for c in range(3):
                    if flat is None:
                        np.add.at(vn, faces[:, c], fn)
                    else:
                        np.add.at(vn, faces[~flat, c], fn[~flat])
                vn /= np.maximum(
                    np.linalg.norm(vn, axis=1, keepdims=True), 1e-20)
                n = np.stack([vn[faces[:, 0]], vn[faces[:, 1]],
                              vn[faces[:, 2]]], axis=1)
            else:
                n = np.repeat(fn[:, None, :], 3, axis=1)
            if flat is not None:
                n[flat] = fn[flat, None, :]
        tris.append(np.stack([v0, v1, v2], axis=1))
        normals.append(n)
        if uvs is not None:
            tri_uvs.append(np.stack([uvs[faces[:, 0]],
                                     uvs[faces[:, 1]],
                                     uvs[faces[:, 2]]], axis=1))
        else:
            tri_uvs.append(np.zeros((len(faces), 3, 2)))
        tri_tex.append(np.full(len(faces), tex_set, dtype=np.int64))
        tri_alpha_mode.append(
            np.full(len(faces), alpha_mode, dtype=np.int64))
        tri_alpha_cutoff.append(np.full(len(faces), alpha_cutoff))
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
        # glTF primitive (v0.88): a shading dict as 7th element
        # carries material factors + texture set + vertex
        # normals; scene geometries leave it None
        shading = geo[6] if len(geo) > 6 else None
        if shading is not None:
            add_mesh(verts, faces,
                     np.asarray(shading["color"], dtype=np.float64),
                     smooth=shading["normals"] is None,
                     opacity=shading["opacity"],
                     roughness=shading["roughness"],
                     emissive=np.asarray(shading["emissive"],
                                         dtype=np.float64),
                     uvs=geo[5] if len(geo) > 5 else None,
                     vertex_normals=shading["normals"],
                     tex_set=shading["tex_set"],
                     alpha_mode=shading["alpha_mode"],
                     alpha_cutoff=shading["alpha_cutoff"])
            continue
        flat = None
        if flat_paths:
            paths = geo[7] if len(geo) > 7 else [name] * len(faces)
            flat = np.array([any(path == prefix or path.startswith(prefix + "/")
                                 for prefix in flat_paths)
                             if path else False for path in paths], dtype=bool)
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
                     emissive=face_emissives, flat=flat)
        else:
            add_mesh(verts, faces, srgb_to_linear(shape_color(name)),
                     smooth=True, flat=flat)
    if not tris:
        return (np.empty((0, 3, 3)), np.empty((0, 3, 3)),
                np.empty((0, 3)), np.empty(0), np.empty(0),
                np.empty((0, 3)), np.empty((0, 3, 2)),
                np.empty(0, dtype=np.int64),
                np.empty(0, dtype=np.int64), np.empty(0))
    tri_uvs = np.concatenate(tri_uvs)
    tri_tex = np.concatenate(tri_tex)
    if texture_wrap_u:
        u = tri_uvs[:, :, 0]
        seam = (tri_tex >= 0) & (u.max(axis=1) - u.min(axis=1)
                                  > 0.5)
        if seam.any():
            tri_uvs[seam, :, 0] = np.where(
                u[seam] < 0.5, u[seam] + 1.0, u[seam])
    return (np.concatenate(tris), np.concatenate(normals),
            np.concatenate(colors), np.concatenate(opacities),
            np.concatenate(roughnesses),
            np.concatenate(emissives), tri_uvs,
            tri_tex,
            np.concatenate(tri_alpha_mode),
            np.concatenate(tri_alpha_cutoff))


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
          spec=True, roughness=None, emissive=None, indirect=None,
          lighting=DEFAULT_LIGHTING):
    """Lambert + hemisphere ambient + Blinn-Phong, optional
    shadows; emissive (v0.57) is added unshaded at the end.
    indirect (v0.71): incoming diffuse radiance per point from
    the one-bounce estimate; replaces the hemisphere ambient
    term when given."""
    ndl = normals @ lighting.light_dir
    if indirect is not None:
        ambient = indirect
    else:
        ambient = (0.5 + 0.5 * normals[:, 1])[:, None] \
            * lighting.sky_color \
            + (0.5 - 0.5 * normals[:, 1])[:, None] \
            * lighting.ground_ambient
    diffuse = np.maximum(ndl, 0.0)[:, None] * lighting.light_color
    if use_shadow:
        eps = 1e-4
        origins = points + normals * eps
        dirs = np.repeat(lighting.light_dir[None, :],
                         len(points), axis=0)
        blocked = bvh.occluded(origins, dirs,
                               np.full(len(points), np.inf))
        diffuse = diffuse * (~blocked)[:, None]
    else:
        blocked = np.zeros(len(points), dtype=bool)
    out = colors * (ambient + diffuse)
    if spec:
        half = lighting.light_dir[None, :] - view_dirs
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
        out = out + s[:, None] * lighting.light_color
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


def _radical_inverse_3(i):
    """Van der Corput sequence in base 3 for indices i (array)."""
    x = i.astype(np.int64).copy()
    out = np.zeros(len(x))
    place = 1.0 / 3.0
    while (x > 0).any():
        out += (x % 3) * place
        x //= 3
        place /= 3.0
    return out


def _point_rotation(points, seed=0):
    """Deterministic per-point rotation in [0, 1) from an integer
    hash of the quantized position. Decorrelates the fixed
    Hammersley sequence between neighboring points (banding ->
    fine grain) while staying byte-identical across runs. A
    nonzero seed decorrelates a second sequence at the same
    points (v0.93 light sampling); seed 0 keeps the original
    hash, so the hemisphere sequence is unchanged."""
    q = np.floor(points * 512.0).astype(np.int64)
    h = (q[:, 0] * np.int64(0x8DA6B343)
         ^ q[:, 1] * np.int64(0xD8163841)
         ^ q[:, 2] * np.int64(0xCB1AB31F))
    if seed:
        h = h ^ np.int64(seed * 0x9E3779B1)
    h = h ^ (h >> np.int64(13))
    h = h * np.int64(0x165667B1)
    h = h ^ (h >> np.int64(16))
    return (h & np.int64(0xFFFFFF)).astype(np.float64) / 16777216.0


def build_emissive_lights(tris, opaque_idx, tri_emissive):
    """Collect the opaque emissive triangles as area lights
    (v0.93) for explicit direct sampling in indirect_light.

    A triangle is chosen with probability proportional to
    area x peak emissive component (the peak, not luminance,
    so a saturated-color emitter is not under-sampled in its
    strong channel), then a uniform point on it. Returns None
    when there is nothing to sample (no opaque emissive
    triangle with nonzero area), which keeps the hemisphere-
    only path -- and its bytes -- for such scenes. Transparent
    emissive triangles are excluded: they neither bounce nor
    occlude in the indirect estimate (the shadow rule), so
    they must not light either. For textured (glTF) triangles
    the factor emissive is what is collected here; the texel
    modulates the sampled value at shading time, and a zero
    factor correctly excludes the triangle however bright its
    emissive texture is.

    The returned dict carries, per light triangle: global
    triangle index, vertices, unit geometric normal, emissive
    factor, and the area pdf of a sampled point (choice
    probability / area); plus the choice CDF and a per-global-
    triangle area-pdf array (0 for non-lights) so a hemisphere
    hit can look up the light technique's pdf for MIS."""
    if len(opaque_idx) == 0:
        return None
    peak = np.maximum(tri_emissive[opaque_idx].max(axis=1), 0.0)
    cand = opaque_idx[peak > 0.0]
    if len(cand) == 0:
        return None
    v0 = tris[cand, 0]
    e1 = tris[cand, 1] - v0
    e2 = tris[cand, 2] - v0
    cross = np.cross(e1, e2)
    twice_area = np.linalg.norm(cross, axis=1)
    keep = twice_area > 0.0
    if not keep.any():
        return None
    cand = cand[keep]
    cross = cross[keep]
    twice_area = twice_area[keep]
    area = 0.5 * twice_area
    weight = area * np.maximum(tri_emissive[cand].max(axis=1), 0.0)
    total = weight.sum()
    if not total > 0.0:
        return None
    choice_pdf = weight / total
    pdf_area = choice_pdf / area
    pdf_area_by_tri = np.zeros(len(tris))
    pdf_area_by_tri[cand] = pdf_area
    return {
        "tri": cand,
        "verts": tris[cand],
        "normal": cross / twice_area[:, None],
        "emissive": tri_emissive[cand],
        "pdf_area": pdf_area,
        "cdf": np.cumsum(choice_pdf),
        "pdf_area_by_tri": pdf_area_by_tri,
        "normal_by_tri": _scatter_normals(
            len(tris), cand, cross / twice_area[:, None]),
    }


def _scatter_normals(n_tris, idx, normals):
    out = np.zeros((n_tris, 3))
    out[idx] = normals
    return out


def _light_pdf_solid_angle(pdf_area, dist, cos_light):
    """Solid-angle pdf of the light technique for a direction
    hitting a sampled point at distance dist whose triangle
    makes |cos_light| with the incoming direction (double-
    sided emission, matching the secondary shading, which
    adds emissive from either face). Capped so the MIS
    weights stay finite at grazing angles."""
    return np.minimum(
        pdf_area * dist * dist
        / np.maximum(np.abs(cos_light), 1e-12), 1e30)


def indirect_light(points, normals, bvh, opaque_idx, tri_normals,
                   tri_colors, tri_emissive, ground_y, use_ground,
                   ground_cell, use_shadow, samples,
                   texture_sets=(), tri_uvs=None, tri_tex=None,
                   tri_alpha_mode=None, tri_alpha_cutoff=None,
                   tri_opacity=None, tri_roughness=None,
                   lights=None, lighting=DEFAULT_LIGHTING):
    """One-bounce diffuse indirect radiance at each point (v0.71).

    Cosine-weighted hemisphere sampling makes the estimator a
    plain mean of incoming radiance: hit rays return the
    secondary surface shaded with direct light only (directional
    + hemisphere ambient + emissive, shadowed), miss rays return
    the hemisphere environment color. The ground plane is an
    analytic secondary surface when enabled.

    Emissive direct sampling (v0.93): when lights (from
    build_emissive_lights) is given, the emissive component of
    the bounce is split out of the hemisphere estimate and
    combined by MIS balance heuristic with explicit samples
    on the emissive triangles. With N hemisphere and
    M = max(1, N // 2) light samples (measured: M = 2N gains
    nothing over M = N, and M = N / 2 keeps nearly all of the
    RMSE gain at half the added cost -- the residual variance
    is the hemisphere-only non-emissive component), a
    direction with hemisphere pdf p_h
    (cosine / pi) and light pdf p_l (solid angle) contributes
    its emissive radiance with weight N p_h / (N p_h + M p_l)
    when found by hemisphere sampling and M p_l / (N p_h +
    M p_l) when found by light sampling, so the emissive
    energy is counted once and each technique dominates where
    its pdf is larger (light sampling for small bright lamps,
    hemisphere sampling for large dim ones). The non-emissive
    component (reflected direct / ambient, environment,
    ground) is untouched hemisphere mean, and lights=None
    reproduces the v0.71 estimator exactly."""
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
    if lights is not None:
        # light-sample sequence (v0.93): triangle choice by
        # van der Corput base 2, point on the triangle by a
        # Hammersley pair (stratified s, base-3 t); both are
        # Cranley-Patterson rotated per point with hashes
        # decorrelated from the hemisphere rotation
        rot_light = _point_rotation(points, seed=1)
        rot_bary = _point_rotation(points, seed=2)
        light_samples = max(1, samples // 2)
        lidx = np.arange(light_samples)
        sel_base = _radical_inverse_2(lidx)
        bary_s_base = (lidx + 0.5) / light_samples
        bary_t_base = _radical_inverse_3(lidx)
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
        env = (0.5 + 0.5 * dirs[:, 1])[:, None] \
            * lighting.sky_color \
            + (0.5 - 0.5 * dirs[:, 1])[:, None] \
            * lighting.ground_ambient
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
            colors2 = tri_colors[ti]
            emissive2 = tri_emissive[ti]
            if texture_sets:
                # textured secondary surface (v0.88): bounce
                # color / emissive come from the texel, same as
                # the primary shading
                uv2 = np.einsum("ij,ijk->ik", wgt, tri_uvs[ti])
                colors2, _, _, emissive2 = modulate_textured(
                    texture_sets, tri_tex, tri_alpha_mode,
                    tri_alpha_cutoff, ti, uv2, colors2,
                    tri_opacity[ti], tri_roughness[ti], emissive2)
            if lights is None:
                incoming[sel] = shade(
                    p2, n2, colors2, dirs[sel], bvh, use_shadow,
                    spec=False, emissive=emissive2,
                    lighting=lighting)
            else:
                # split the emissive component out for MIS
                # (v0.93): the reflected part stays a plain
                # hemisphere mean; the emissive part is weighted
                # by N p_h / (N p_h + M p_l). Hits
                # on non-light triangles have pdf_area 0, hence
                # weight 1 -- but their emissive is 0 anyway
                # (a textured triangle whose factor is 0 emits
                # nothing), so only true light hits are scaled.
                incoming[sel] = shade(
                    p2, n2, colors2, dirs[sel], bvh, use_shadow,
                    spec=False, lighting=lighting)
                cos_x = np.sum(
                    dirs[sel] * normals[s:e][sel // samples],
                    axis=1)
                p_h = np.maximum(cos_x, 0.0) / math.pi
                cos_light = np.sum(
                    lights["normal_by_tri"][ti] * -dirs[sel],
                    axis=1)
                p_l = _light_pdf_solid_angle(
                    lights["pdf_area_by_tri"][ti], t_hit[sel],
                    cos_light)
                w_h = samples * p_h / np.maximum(
                    samples * p_h + light_samples * p_l, 1e-30)
                incoming[sel] += w_h[:, None] * emissive2
        if hit_ground.any():
            sel = np.where(hit_ground)[0]
            p2 = origins[sel] + dirs[sel] * ground_t[sel][:, None]
            n2 = np.tile(np.array([0.0, 1.0, 0.0]), (len(sel), 1))
            chk = ((np.floor(p2[:, 0] / ground_cell)
                    + np.floor(p2[:, 2] / ground_cell)) % 2) \
                .astype(np.float64)
            gcol = GROUND_COLOR[None, :] * (0.94 + 0.10 * chk)[:, None]
            incoming[sel] = shade(p2, n2, gcol, dirs[sel], bvh,
                                  use_shadow, spec=False,
                                  lighting=lighting)
        chunk_total = incoming.reshape(m, samples, 3).mean(axis=1)
        if lights is not None:
            chunk_total = chunk_total + _emissive_direct(
                origins_all[s:e], normals[s:e], bvh, lights,
                samples, rot_light[s:e], rot_bary[s:e],
                sel_base, bary_s_base, bary_t_base,
                ground_y, use_ground, texture_sets, tri_uvs,
                tri_tex, tri_alpha_mode, tri_alpha_cutoff,
                tri_colors, tri_opacity, tri_roughness)
        total[s:e] = chunk_total
    return total


def _emissive_direct(origins, normals, bvh, lights, samples,
                     rot_light, rot_bary, sel_base, bary_s_base,
                     bary_t_base, ground_y, use_ground,
                     texture_sets, tri_uvs, tri_tex,
                     tri_alpha_mode, tri_alpha_cutoff,
                     tri_colors, tri_opacity, tri_roughness):
    """Light-technique half of the MIS emissive estimate
    (v0.93): M = len(sel_base) explicit samples on the
    emissive triangles per point (M = max(1, N // 2) for
    N = samples hemisphere samples), visibility by any-hit
    ray.

    Per sample the balance-heuristic term is
    (1/M) * w_l * L_e * cos_x / (pi * p_l) with
    w_l = M p_l / (N p_h + M p_l), which is
    L_e * cos_x / (pi * (N p_h + M p_l)) summed over samples
    -- the form computed here, finite even where p_l is huge
    (grazing light) or tiny (huge dim light). Visibility is
    geometric occlusion by opaque triangles (plus the ground
    plane when enabled), independent of the shadow toggle:
    the hemisphere technique would hit the occluder first
    either way, so the light technique must agree. The
    target triangle itself is excluded by stopping the ray
    just short of the sampled point."""
    m = len(origins)
    n_light = len(sel_base)
    pick = (sel_base[None, :] + rot_light[:, None]) % 1.0
    li = np.searchsorted(lights["cdf"], pick.ravel(),
                         side="right")
    li = np.minimum(li, len(lights["tri"]) - 1)
    s_bary = (bary_s_base[None, :] + rot_bary[:, None]) % 1.0
    sqrt_s = np.sqrt(s_bary.ravel())
    t_bary = np.tile(bary_t_base, m)
    bary = np.stack([1.0 - sqrt_s, sqrt_s * (1.0 - t_bary),
                     sqrt_s * t_bary], axis=1)
    verts = lights["verts"][li]              # (m*M, 3, 3)
    y = np.einsum("ij,ijk->ik", bary, verts)
    o = np.repeat(origins, n_light, axis=0)
    n = np.repeat(normals, n_light, axis=0)
    delta = y - o
    dist = np.linalg.norm(delta, axis=1)
    ok = dist > 1e-9
    dirs = delta / np.maximum(dist, 1e-20)[:, None]
    cos_x = np.sum(dirs * n, axis=1)
    ok &= cos_x > 0.0
    if use_ground:
        # the ground plane occludes like a surface: a segment
        # crossing it before the light is blocked
        ok &= ~(((o[:, 1] - ground_y) * (y[:, 1] - ground_y)
                  < 0.0))
    contrib = np.zeros((len(o), 3))
    if ok.any():
        sel = np.where(ok)[0]
        t_max = dist[sel] - np.maximum(1e-4, dist[sel] * 1e-4)
        blocked = bvh.occluded(o[sel], dirs[sel], t_max)
        sel = sel[~blocked]
        if len(sel):
            li_sel = li[sel]
            emissive = lights["emissive"][li_sel]
            if texture_sets:
                # textured emitter (v0.88): the texel at the
                # sampled point modulates the factor, as in
                # the hemisphere technique's secondary shading
                ti = lights["tri"][li_sel]
                if (tri_tex[ti] >= 0).any():
                    uv = np.einsum("ij,ijk->ik", bary[sel],
                                   tri_uvs[ti])
                    _, _, _, emissive = modulate_textured(
                        texture_sets, tri_tex, tri_alpha_mode,
                        tri_alpha_cutoff, ti, uv, tri_colors[ti],
                        tri_opacity[ti], tri_roughness[ti],
                        emissive)
            p_h = cos_x[sel] / math.pi
            cos_light = np.sum(lights["normal"][li_sel]
                               * -dirs[sel], axis=1)
            p_l = _light_pdf_solid_angle(
                lights["pdf_area"][li_sel], dist[sel], cos_light)
            denom = samples * p_h + n_light * p_l
            factor = cos_x[sel] / (math.pi
                                   * np.maximum(denom, 1e-30))
            contrib[sel] = factor[:, None] * emissive
    return contrib.reshape(m, n_light, 3).sum(axis=1)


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
           bloom=0.0, bloom_threshold=1.0, bloom_radius=16.0,
           texture_sets=(), texture_wrap_u=False, target=None,
           lighting=DEFAULT_LIGHTING, flat_paths=()):
    (tris, tri_normals, tri_colors, tri_opacity,
     tri_roughness, tri_emissive, tri_uvs, tri_tex,
     tri_alpha_mode, tri_alpha_cutoff) = build_triangles(
         instances, geometries, texture_wrap_u=texture_wrap_u,
         flat_paths=flat_paths)
    if len(tris) == 0:
        raise ValueError("no instances or geometry in scene output")
    pts = tris.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    # look-at point: scene bbox center unless a view.camera
    # note (or --target) names one (v1.23)
    center = (lo + hi) / 2 if target is None \
        else np.asarray(target, dtype=np.float64)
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
    # are depth-peeled and composited over the opaque image.
    # glTF BLEND / MASK triangles (v0.88) peel even at factor
    # alpha 1, since the sampled alpha decides per hit
    opaque_idx = np.where((tri_opacity >= 1.0)
                          & (tri_alpha_mode == ALPHA_OPAQUE))[0]
    trans_idx = np.where((tri_opacity < 1.0)
                         | (tri_alpha_mode != ALPHA_OPAQUE))[0]
    bvh = BVH(tris[opaque_idx])
    trans_bvh = BVH(tris[trans_idx]) if len(trans_idx) else None

    ground_cell = max(radius / 6.0, 1e-6)

    # emissive area lights for direct sampling (v0.93), built
    # once per render; None (no opaque emissive triangle)
    # keeps the hemisphere-only estimator
    gi_lights = build_emissive_lights(tris, opaque_idx,
                                      tri_emissive) \
        if gi_samples > 0 else None

    def gi_at(p, n):
        if gi_samples <= 0:
            return None
        return indirect_light(p, n, bvh, opaque_idx, tri_normals,
                              tri_colors, tri_emissive, ground_y,
                              use_ground, ground_cell, use_shadow,
                              gi_samples,
                              texture_sets=texture_sets,
                              tri_uvs=tri_uvs, tri_tex=tri_tex,
                              tri_alpha_mode=tri_alpha_mode,
                              tri_alpha_cutoff=tri_alpha_cutoff,
                              tri_opacity=tri_opacity,
                              tri_roughness=tri_roughness,
                              lights=gi_lights, lighting=lighting)

    def shade_hits(sel, ti_global, u, v, d, o, t_hit):
        """Shade hits; returns (linear RGB, alpha per hit). The
        alpha is the material factor modulated by the sampled
        texel for textured triangles (v0.88), used by the
        transparent peel composite."""
        wgt = np.stack([1 - u[sel] - v[sel], u[sel], v[sel]], axis=1)
        n = np.einsum("ij,ijk->ik", wgt, tri_normals[ti_global])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True),
                        1e-20)
        flip = np.sum(n * d[sel], axis=1) > 0
        n[flip] *= -1
        p = o[sel] + d[sel] * t_hit[sel][:, None]
        colors = tri_colors[ti_global]
        opacities = tri_opacity[ti_global]
        roughnesses = tri_roughness[ti_global]
        emissives = tri_emissive[ti_global]
        if texture_sets or (tri_alpha_mode[ti_global]
                            == ALPHA_MASK).any():
            uv = np.einsum("ij,ijk->ik", wgt, tri_uvs[ti_global])
            colors, opacities, roughnesses, emissives = \
                modulate_textured(texture_sets, tri_tex,
                                  tri_alpha_mode, tri_alpha_cutoff,
                                  ti_global, uv, colors, opacities,
                                  roughnesses, emissives)
        return shade(p, n, colors, d[sel], bvh,
                     use_shadow, roughness=roughnesses,
                     emissive=emissives,
                     indirect=gi_at(p, n),
                     lighting=lighting), opacities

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
        img = lighting.bg_top[None, :] * (1 - tgrad) \
            + lighting.bg_bottom[None, :] * tgrad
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
                img[s + sel] = shade_hits(sel, ti, u, v, d, o,
                                          t_hit)[0]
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
                                     spec=False, indirect=gi_at(p, n),
                                     lighting=lighting)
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
                    col, alpha = shade_hits(sel, ti, tu, tv, d, o, tt)
                    layers.append((sel, col, alpha))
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


_GLTF_COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16,
                   5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_GLTF_COMPONENTS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4,
                    "MAT2": 4, "MAT3": 9, "MAT4": 16}


def _gltf_uri_bytes(uri, base_dir, what):
    if uri.startswith("data:"):
        head, _, payload = uri.partition(",")
        if ";base64" not in head:
            raise ValueError(f"{what}: only base64 data URIs "
                             f"are supported")
        return base64.b64decode(payload)
    path = os.path.join(base_dir, urllib.parse.unquote(uri))
    with open(path, "rb") as f:
        return f.read()


def load_gltf(path):
    """Load a .glb / .gltf file as render input (v0.88).

    Returns (instances, geometries, texture_sets, notes):
    instances is always empty; geometries carry a shading dict
    as 7th element (material factors, texture-set index,
    vertex normals, alpha mode) consumed by build_triangles.
    Raises ValueError with a clean message on unsupported or
    malformed input. See the module docstring for scope."""
    notes = []
    base_dir = os.path.dirname(os.path.abspath(path))
    bin_chunk = None
    if path.lower().endswith(".glb"):
        with open(path, "rb") as f:
            data = f.read()
        if len(data) < 20 or data[:4] != b"glTF":
            raise ValueError("not a GLB file (bad magic)")
        version, total = struct.unpack_from("<II", data, 4)
        if version != 2:
            raise ValueError(f"GLB version {version} unsupported "
                             f"(want 2)")
        gltf = None
        off = 12
        while off + 8 <= min(total, len(data)):
            clen, ctype = struct.unpack_from("<II", data, off)
            body = data[off + 8:off + 8 + clen]
            if ctype == 0x4E4F534A:  # JSON
                gltf = json.loads(body.decode("utf-8"))
            elif ctype == 0x004E4942:  # BIN\0
                bin_chunk = body
            off += 8 + clen
        if gltf is None:
            raise ValueError("GLB has no JSON chunk")
    else:
        with open(path, "rb") as f:
            gltf = json.loads(f.read().decode("utf-8"))
    for ext in gltf.get("extensionsRequired", []):
        if ext != "KHR_materials_emissive_strength":
            raise ValueError(f"required extension {ext} unsupported")

    buffers = []
    for i, buf in enumerate(gltf.get("buffers", [])):
        uri = buf.get("uri")
        if uri is None:
            if i == 0 and bin_chunk is not None:
                buffers.append(bin_chunk)
            else:
                raise ValueError(f"buffer {i} has no uri and no "
                                 f"GLB binary chunk")
        else:
            buffers.append(_gltf_uri_bytes(uri, base_dir,
                                           f"buffer {i}"))

    def accessor(idx, raw=False):
        acc = gltf["accessors"][idx]
        if "sparse" in acc:
            raise ValueError("sparse accessors unsupported")
        dtype = _GLTF_COMPONENT.get(acc["componentType"])
        if dtype is None:
            raise ValueError("unsupported componentType "
                             f"{acc['componentType']}")
        comps = _GLTF_COMPONENTS[acc["type"]]
        count = acc["count"]
        view = gltf["bufferViews"][acc["bufferView"]]
        buf = buffers[view.get("buffer", 0)]
        itemsize = np.dtype(dtype).itemsize * comps
        stride = view.get("byteStride", itemsize)
        start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        if start + stride * (count - 1) + itemsize > len(buf) \
                and count > 0:
            raise ValueError("accessor overruns its buffer")
        flat = np.frombuffer(buf, dtype=dtype, count=-1,
                             offset=start)
        if stride == itemsize:
            arr = flat[:count * comps].reshape(count, comps)
        else:
            arr = np.lib.stride_tricks.as_strided(
                flat, shape=(count, comps),
                strides=(stride, np.dtype(dtype).itemsize))
        if raw:
            return np.array(arr)
        out = arr.astype(np.float64)
        if acc.get("normalized"):
            info = np.iinfo(dtype)
            if info.min < 0:
                out = np.maximum(out / info.max, -1.0)
            else:
                out = out / info.max
        return out

    image_cache = {}

    def image_rgba(idx):
        if idx not in image_cache:
            img = gltf["images"][idx]
            if "bufferView" in img:
                view = gltf["bufferViews"][img["bufferView"]]
                buf = buffers[view.get("buffer", 0)]
                start = view.get("byteOffset", 0)
                raw = buf[start:start + view["byteLength"]]
            elif "uri" in img:
                raw = _gltf_uri_bytes(img["uri"], base_dir,
                                      f"image {idx}")
            else:
                raise ValueError(f"image {idx} has neither "
                                 f"bufferView nor uri")
            from PIL import Image
            try:
                pil = Image.open(io.BytesIO(raw)).convert("RGBA")
            except Exception as e:
                raise ValueError(f"image {idx} undecodable: {e}")
            image_cache[idx] = np.asarray(pil)
        return image_cache[idx]

    texture_cache = {}

    def texture(tex_idx, srgb):
        """Decoded texture for a glTF texture index. srgb slots
        (base color, emissive) linearize RGB; the
        metallic-roughness slot stays raw (linear per glTF)."""
        key = (tex_idx, srgb)
        if key not in texture_cache:
            tex = gltf["textures"][tex_idx]
            rgba = image_rgba(tex["source"]).astype(np.float64)
            img = np.empty(rgba.shape, dtype=np.float32)
            if srgb:
                img[:, :, :3] = srgb_to_linear(rgba[:, :, :3])
            else:
                img[:, :, :3] = rgba[:, :, :3] / 255.0
            img[:, :, 3] = rgba[:, :, 3] / 255.0
            sampler = {}
            if "sampler" in tex:
                sampler = gltf.get("samplers", [])[tex["sampler"]]
            texture_cache[key] = {
                "image": img,
                "wrap_s": sampler.get("wrapS", WRAP_REPEAT),
                "wrap_t": sampler.get("wrapT", WRAP_REPEAT),
                "nearest": sampler.get("magFilter") == 9728,
            }
        return texture_cache[key]

    texture_sets = []
    material_cache = {}

    def material_shading(mat_idx):
        """(factors dict, tex_set index) for a material index,
        or the glTF default material for None."""
        if mat_idx in material_cache:
            return material_cache[mat_idx]
        mat = gltf.get("materials", [])[mat_idx] \
            if mat_idx is not None else {}
        pbr = mat.get("pbrMetallicRoughness", {})
        base_factor = pbr.get("baseColorFactor", [1, 1, 1, 1])
        emissive = list(mat.get("emissiveFactor", [0, 0, 0]))
        strength = mat.get("extensions", {}).get(
            "KHR_materials_emissive_strength", {}).get(
                "emissiveStrength", 1.0)
        emissive = [c * strength for c in emissive]
        alpha_mode = {"OPAQUE": ALPHA_OPAQUE, "BLEND": ALPHA_BLEND,
                      "MASK": ALPHA_MASK}.get(
                          mat.get("alphaMode", "OPAQUE"))
        if alpha_mode is None:
            raise ValueError("unsupported alphaMode "
                             f"{mat.get('alphaMode')!r}")
        for label in ("normalTexture", "occlusionTexture"):
            if label in mat:
                notes.append(f"{label} ignored (no normal / "
                             f"occlusion shading)")
        tset = {"base": None, "metallic_roughness": None,
                "emissive": None}
        for slot, info, srgb in (
                ("base", pbr.get("baseColorTexture"), True),
                ("metallic_roughness",
                 pbr.get("metallicRoughnessTexture"), False),
                ("emissive", mat.get("emissiveTexture"), True)):
            if info is None:
                continue
            if info.get("texCoord", 0) != 0:
                raise ValueError("texCoord != 0 unsupported")
            tset[slot] = texture(info["index"], srgb)
        tex_set = -1
        if any(tset.values()):
            tex_set = len(texture_sets)
            texture_sets.append(tset)
        shading = {
            "color": base_factor[:3],
            "opacity": base_factor[3] if len(base_factor) > 3
                       else 1.0,
            "roughness": pbr.get("roughnessFactor", 1.0),
            "emissive": emissive,
            "tex_set": tex_set,
            "alpha_mode": alpha_mode,
            "alpha_cutoff": mat.get("alphaCutoff", 0.5),
            "normals": None,
        }
        material_cache[mat_idx] = shading
        return shading

    def node_matrix(node):
        if "matrix" in node:
            return np.array(node["matrix"], dtype=np.float64) \
                .reshape(4, 4, order="F")
        m = np.eye(4)
        if "scale" in node:
            m = np.diag(list(node["scale"]) + [1.0]) @ m
        if "rotation" in node:
            x, y, z, w = node["rotation"]
            r = np.array([
                [1 - 2 * (y * y + z * z), 2 * (x * y - z * w),
                 2 * (x * z + y * w)],
                [2 * (x * y + z * w), 1 - 2 * (x * x + z * z),
                 2 * (y * z - x * w)],
                [2 * (x * z - y * w), 2 * (y * z + x * w),
                 1 - 2 * (x * x + y * y)]])
            rot = np.eye(4)
            rot[:3, :3] = r
            m = rot @ m
        if "translation" in node:
            tr = np.eye(4)
            tr[:3, 3] = node["translation"]
            m = tr @ m
        return m

    if gltf.get("animations"):
        notes.append("animations ignored (rest pose rendered)")
    geometries = []
    nodes = gltf.get("nodes", [])
    scenes = gltf.get("scenes", [])
    if not scenes:
        raise ValueError("glTF has no scenes")
    roots = scenes[gltf.get("scene", 0)].get("nodes", [])
    stack = [(idx, np.eye(4)) for idx in reversed(roots)]
    while stack:
        node_idx, parent = stack.pop()
        node = nodes[node_idx]
        world = parent @ node_matrix(node)
        if "skin" in node:
            notes.append("skinning ignored (bind pose rendered)")
        if "mesh" in node:
            mesh = gltf["meshes"][node["mesh"]]
            for prim in mesh.get("primitives", []):
                if prim.get("mode", 4) != 4:
                    raise ValueError(
                        "non-triangle primitive mode "
                        f"{prim.get('mode')} unsupported")
                if prim.get("targets"):
                    notes.append("morph targets ignored "
                                 "(rest shape rendered)")
                attrs = prim["attributes"]
                if "POSITION" not in attrs:
                    raise ValueError("primitive without POSITION")
                verts = accessor(attrs["POSITION"])
                verts = verts @ world[:3, :3].T + world[:3, 3]
                normals = None
                if "NORMAL" in attrs:
                    try:
                        inv = np.linalg.inv(world[:3, :3])
                    except np.linalg.LinAlgError:
                        raise ValueError("singular node transform")
                    normals = accessor(attrs["NORMAL"]) @ inv
                    normals /= np.maximum(
                        np.linalg.norm(normals, axis=1,
                                       keepdims=True), 1e-20)
                uvs = accessor(attrs["TEXCOORD_0"]) \
                    if "TEXCOORD_0" in attrs else None
                if "indices" in prim:
                    idx = accessor(prim["indices"], raw=True) \
                        .ravel().astype(np.int64)
                else:
                    idx = np.arange(len(verts), dtype=np.int64)
                if len(idx) % 3:
                    raise ValueError("index count not a multiple "
                                     "of 3")
                faces = idx.reshape(-1, 3)
                shading = dict(material_shading(
                    prim.get("material")))
                if shading["tex_set"] >= 0 and uvs is None:
                    raise ValueError(
                        "textured material on a primitive "
                        "without TEXCOORD_0")
                shading["normals"] = normals
                name = node.get("name") or mesh.get("name") \
                    or f"mesh{node['mesh']}"
                geometries.append((name, verts, faces, [], None,
                                   uvs, shading))
        for child in reversed(node.get("children", [])):
            stack.append((child, world))
    if not geometries:
        raise ValueError("no mesh primitives in glTF scene")
    # dedupe notes, keep order
    notes = list(dict.fromkeys(notes))
    return [], geometries, texture_sets, notes


def main(argv):
    ap = argparse.ArgumentParser(
        description="Deterministic ray-traced render of a .scene file "
                    "(instances + geometry; splats not included) or "
                    "of a .glb/.gltf file with texture sampling "
                    "(v0.88).")
    ap.add_argument("scene", help="scene file (.scene) or glTF "
                    "file (.glb/.gltf)")
    ap.add_argument("-o", "--output", help="output PNG "
                    "(default build/<scene>_render.png)")
    ap.add_argument("--width", type=int, default=800)
    ap.add_argument("--height", type=int, default=600)
    ap.add_argument("--azimuth", type=float, default=None,
                    help="camera azimuth in degrees (default: scene "
                    "view.camera note, else 35)")
    ap.add_argument("--elevation", type=float, default=None,
                    help="camera elevation in degrees (default: "
                    "scene view.camera note, else 24)")
    ap.add_argument("--distance", type=float, default=None,
                    help="camera distance (default: scene "
                    "view.camera note, else fit bounding box)")
    ap.add_argument("--fov", type=float, default=None,
                    help="vertical field of view in degrees "
                    "(default: scene view.camera note, else 40)")
    ap.add_argument("--target", default=None, metavar="X,Y,Z",
                    help="look-at point (default: scene "
                    "view.camera note, else bounding box center)")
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
                    "hemisphere samples per shading point, plus "
                    "N/2 explicit emissive-triangle samples combined "
                    "by MIS when the scene has emissive parts "
                    "(v0.93; default 0 = off; 16 is a reasonable "
                    "start, 64 for final quality)")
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
    ap.add_argument("--texture-wrap-u", action="store_true",
                    help="glTF input: read textured triangles "
                    "spanning >half the texture in u as crossing "
                    "the cylindrical/spherical seam (mirror of "
                    "bake_texture.py --wrap; legacy unsplit UVs, "
                    "v0.88)")
    ap.add_argument("--no-ground", action="store_true",
                    help="do not draw the ground plane")
    ap.add_argument("--no-shadow", action="store_true",
                    help="disable shadow rays")
    ap.add_argument("--time-budget", type=float, default=None,
                    metavar="SECONDS",
                    help="time budget; exceeding it is a warning "
                         "in the stderr time-report line, not "
                         "an error (v1.31)")
    ap.add_argument("--flat-path", action="append", default=[],
                    help="shade scene faces at this provenance path or below as flat; repeatable")
    ap.add_argument("--no-view-notes", action="store_true",
                    help="ignore the scene's view.camera / view.sun "
                    "/ view.sky notes (v1.23); fixed defaults "
                    "apply unless flags say otherwise")
    args = ap.parse_args(argv[1:])
    timer = time_report.Timer()
    budget = args.time_budget if args.time_budget is not None \
        else time_report.env_budget()
    if budget is not None and budget <= 0:
        print("error: --time-budget must be positive",
              file=sys.stderr)
        return 2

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

    target = None
    if args.target is not None:
        try:
            parts = [float(x) for x in args.target.split(",")]
            if len(parts) != 3:
                raise ValueError
            target = tuple(parts)
        except ValueError:
            print(f"error: --target expects X,Y,Z, got "
                  f"{args.target!r}", file=sys.stderr)
            return 2
    is_gltf = args.scene.lower().endswith((".glb", ".gltf"))
    texture_sets = ()
    view = {}
    if is_gltf:
        if args.time is not None or args.param:
            print("error: --time/--param apply to .scene "
                  "input only", file=sys.stderr)
            return 2
        try:
            instances, geometries, texture_sets, notes = \
                load_gltf(args.scene)
        except (ValueError, KeyError, IndexError, OSError) as e:
            print(f"error: cannot load glTF: {e}",
                  file=sys.stderr)
            return 1
        for note in notes:
            print(f"note: {note}", file=sys.stderr)
    else:
        if args.texture_wrap_u:
            print("error: --texture-wrap-u applies to glTF "
                  "input only", file=sys.stderr)
            return 2
        text = run_scene(args.scene, args.time, args.param)
        instances, geometries = parse_output(text)
        if not args.no_view_notes:
            try:
                view = parse_view_notes(text)
            except ValueError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
            if view:
                print("view notes applied: "
                      + ", ".join(sorted(view))
                      + " (flags override)", file=sys.stderr)
    timer.mark("scene_eval" if not is_gltf else "load")
    cam = view.get("camera", {})

    def pick(flag, field, default):
        return flag if flag is not None else cam.get(field, default)

    try:
        img = render(instances, geometries, args.width, args.height,
                     args.ss, pick(args.azimuth, "azimuth", 35.0),
                     pick(args.elevation, "elevation", 24.0),
                     pick(args.distance, "distance", None),
                     pick(args.fov, "fov", 40.0),
                     not args.no_ground, not args.no_shadow,
                     gi_samples=args.gi, bloom=args.bloom,
                     bloom_threshold=args.bloom_threshold,
                     bloom_radius=args.bloom_radius,
                     texture_sets=texture_sets,
                     texture_wrap_u=args.texture_wrap_u,
                     target=target if target is not None
                     else cam.get("target"),
                     lighting=lighting_from_view(view), flat_paths=args.flat_path)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    timer.mark("render")
    from PIL import Image
    Image.fromarray(img, "RGB").save(out)
    timer.mark("write")
    n_faces = sum(len(geo[2]) for geo in geometries)
    if is_gltf:
        n_tex = sum(1 for tset in texture_sets
                    for tex in tset.values() if tex is not None)
        print(f"wrote {out} ({len(geometries)} meshes/"
              f"{n_faces} faces, {n_tex} textures, "
              f"{args.width}x{args.height} ss={args.ss})")
    else:
        print(f"wrote {out} ({len(instances)} instances, "
              f"{len(geometries)} geometries/{n_faces} faces, "
              f"{args.width}x{args.height} ss={args.ss})")
    time_report.emit("render", timer.phases, budget,
                     extra={"width": args.width,
                            "height": args.height,
                            "ss": args.ss, "gi": args.gi})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
