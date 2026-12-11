#!/usr/bin/env python3
"""Bake per-face materials into a texture (v0.72).

Usage: bake_texture.py <scene-file> [--geometry NAME]
                       [--size N] [--time T]
                       [-o out.glb] [--png out.png]

The procedural-material idiom (v0.62) evaluates color as a
function of position at generation time, one flat material
per element / face, so a fine pattern carries hundreds of
materials (examples/texture_bake.scene: a 768-strip plank
floor). This tool collapses one named geometry value -- which
must carry UVs (geometry_uv_planar / geometry_uv_cylindrical,
v0.72) and per-face materials -- into a single material plus
an embedded PNG texture in a GLB, and writes the PNG alongside.

What is baked: face material color (linear RGB -> sRGB, the
glTF baseColorTexture encoding) and opacity (alpha). What is
not: roughness and emissive stay material parameters -- when
every face agrees they are carried over, otherwise roughness
falls back to 0.6 and emissive to black, and the tool says so.
Faces without a material slot are skipped (left transparent)
and counted. Rasterization is deterministic: pixel centers,
barycentric inside test, faces in emission order, later faces
overwrite earlier ones where UVs overlap -- so the author
controls overlap by construction (planar UVs: a strip's top
face covers its footprint after its bottom face). UV triangles
crossing the u wrap (cylindrical seam) need --wrap: they are
shifted by +1 on the low side and rasterized modulo the
texture size, matching a REPEAT sampler, which the emitted
material uses. Wrap is opt-in because a triangle spanning
most of the texture (a large planar face) is indistinguishable
from a seam sliver by UV values alone; the author states which
reading is meant.

Standard library only (PNG via zlib + struct), like the other
exporters. tests/test_bake_texture.py reads the GLB back and
checks the single material, the texture, and sampled texels
against the face materials.
"""
import math
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from export_gltf import (ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER,  # noqa: E402
                         UNSIGNED_INT, BufferBuilder, pack_glb,
                         run_scene)
from export_obj import vertex_normals  # noqa: E402
from preview_geometry import linear_to_srgb255  # noqa: E402


def encode_png(width, height, rgba):
    """RGBA bytes (row-major, top row first) -> PNG bytes."""
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # filter: none
        raw += rgba[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        out = struct.pack(">I", len(data)) + tag + data
        out += struct.pack(">I", zlib.crc32(tag + data)
                           & 0xFFFFFFFF)
        return out

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))


def bake_pixels(geo, size, wrap=False):
    """Rasterize face materials through UVs.

    geo: (name, verts, faces, materials, face_mats, uvs).
    Returns (rgba bytearray size*size*4, stats dict)."""
    name, verts, faces, table, face_mats, uvs = geo
    if not uvs:
        raise ValueError(
            f"geometry {name!r} has no UVs; assign them with "
            f"geometry_uv_planar / geometry_uv_cylindrical")
    if len(uvs) != len(verts):
        raise ValueError(
            f"geometry {name!r}: {len(uvs)} UV pairs for "
            f"{len(verts)} vertices")
    rgba = bytearray(size * size * 4)
    painted = bytearray(size * size)
    skipped = 0
    for face, slot in zip(faces, face_mats):
        if not (0 <= slot < len(table)):
            skipped += 1
            continue
        mat = table[slot]
        r, g, b = linear_to_srgb255(mat[:3])
        a = int(round(min(max(mat[3], 0.0), 1.0) * 255))
        pts = [list(uvs[i]) for i in face]
        # Wrap handling (--wrap only, u axis: the cylindrical
        # seam): a triangle spanning more than half the texture
        # in u crosses the seam; shift the low side by +1 and
        # take pixels modulo size. The v axis is not wrapped --
        # a full-height triangle is the common case there, and
        # the two readings cannot be told apart by UV alone.
        for axis in (0,) if wrap else ():
            vals = [p[axis] for p in pts]
            if max(vals) - min(vals) > 0.5:
                for p in pts:
                    if p[axis] < 0.5:
                        p[axis] += 1.0
        px = [(p[0] * size, p[1] * size) for p in pts]
        (x0, y0), (x1, y1), (x2, y2) = px
        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if denom == 0.0:
            continue  # degenerate in UV space (an edge-on face)
        min_x = int(math.floor(min(x0, x1, x2)))
        max_x = int(math.ceil(max(x0, x1, x2)))
        min_y = int(math.floor(min(y0, y1, y2)))
        max_y = int(math.ceil(max(y0, y1, y2)))
        for py in range(min_y, max_y):
            cy = py + 0.5
            for pxx in range(min_x, max_x):
                cx = pxx + 0.5
                w0 = ((y1 - y2) * (cx - x2)
                      + (x2 - x1) * (cy - y2)) / denom
                w1 = ((y2 - y0) * (cx - x2)
                      + (x0 - x2) * (cy - y2)) / denom
                w2 = 1.0 - w0 - w1
                if w0 < -1e-9 or w1 < -1e-9 or w2 < -1e-9:
                    continue
                ix = pxx % size
                iy = py % size
                off = (iy * size + ix) * 4
                rgba[off:off + 4] = bytes((r, g, b, a))
                painted[iy * size + ix] = 1
    stats = {
        "faces": len(faces),
        "skipped_faces": skipped,
        "materials_before": len(table),
        "coverage": sum(painted) / float(size * size),
    }
    return rgba, stats


def build_baked_glb(geo, png, source_name=None):
    """One geometry + baked PNG -> (gltf dict, bin bytes) with a
    single material. Roughness/emissive carry over only when
    uniform across the material table (see module docstring);
    returns also a list of notes about what was dropped."""
    name, verts, faces, table, face_mats, uvs = geo
    notes = []
    roughnesses = {mat[4] for mat in table}
    if len(roughnesses) == 1:
        roughness = roughnesses.pop()
    else:
        roughness = 0.6
        notes.append(
            f"roughness varies over {len(roughnesses)} values; "
            f"baked material uses 0.6 (roughness is not baked)")
    emissives = {tuple(mat[5:8]) if len(mat) > 5 else (0, 0, 0)
                 for mat in table}
    emissive = emissives.pop() if len(emissives) == 1 else None
    if emissive is None:
        notes.append("emissive varies per face; baked material "
                     "drops it (emissive is not baked)")
    buf = BufferBuilder()
    pos_acc = buf.add_vecs(verts, "VEC3", target=ARRAY_BUFFER,
                           min_max=True)
    nor_acc = buf.add_vecs(vertex_normals(verts, faces), "VEC3",
                           target=ARRAY_BUFFER)
    uv_acc = buf.add_vecs(uvs, "VEC2", target=ARRAY_BUFFER)
    idx_acc = buf.add([i for face in faces for i in face],
                      "SCALAR", component_type=UNSIGNED_INT,
                      target=ELEMENT_ARRAY_BUFFER)
    # PNG image bytes as a bufferView (no target)
    while len(buf.data) % 4:
        buf.data.append(0)
    img_offset = len(buf.data)
    buf.data += png
    buf.views.append({"buffer": 0, "byteOffset": img_offset,
                      "byteLength": len(png)})
    img_view = len(buf.views) - 1
    material = {
        "name": "baked",
        "pbrMetallicRoughness": {
            "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
            "baseColorTexture": {"index": 0},
            "metallicFactor": 0.0,
            "roughnessFactor": roughness,
        },
        "doubleSided": True,
    }
    if any(mat[3] < 1.0 for mat in table):
        material["alphaMode"] = "BLEND"
    if emissive and any(emissive):
        strength = max(emissive)
        if strength > 1.0:
            material["emissiveFactor"] = [c / strength
                                          for c in emissive]
            material["extensions"] = {
                "KHR_materials_emissive_strength": {
                    "emissiveStrength": strength}}
        else:
            material["emissiveFactor"] = list(emissive)
    gltf = {
        "asset": {"version": "2.0",
                  "generator": "llvm-dcc tools/bake_texture.py"
                  + (f" from {source_name}" if source_name
                     else "")},
        "scene": 0,
        "scenes": [{"name": "scene", "nodes": [0]}],
        "nodes": [{"name": name if name else "unnamed",
                   "mesh": 0}],
        "meshes": [{"name": name if name else "unnamed",
                    "primitives": [{
                        "attributes": {"POSITION": pos_acc,
                                       "NORMAL": nor_acc,
                                       "TEXCOORD_0": uv_acc},
                        "indices": idx_acc,
                        "material": 0}]}],
        "materials": [material],
        "textures": [{"sampler": 0, "source": 0}],
        "images": [{"bufferView": img_view,
                    "mimeType": "image/png",
                    "name": (name or "unnamed") + "_baked"}],
        "samplers": [{"magFilter": 9729, "minFilter": 9987,
                      "wrapS": 10497, "wrapT": 10497}],
        "accessors": buf.accessors,
        "bufferViews": buf.views,
        "buffers": [{"byteLength": len(buf.data)}],
    }
    if "extensions" in material:
        gltf["extensionsUsed"] = [
            "KHR_materials_emissive_strength"]
    return gltf, bytes(buf.data), notes


USAGE = ("usage: bake_texture.py <scene-file> "
         "[--geometry NAME] [--size N] [--time T] [--wrap] "
         "[-o out.glb] [--png out.png]")


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(USAGE, file=sys.stderr)
        return 0 if len(argv) >= 2 else 2
    scene = argv[1]
    if not os.path.exists(scene):
        print(f"error: scene file not found: {scene}",
              file=sys.stderr)
        return 2
    rest = argv[2:]

    def opt_value(flag):
        if flag not in rest:
            return None
        i = rest.index(flag)
        if i + 1 >= len(rest):
            print(f"error: {flag} needs a value\n{USAGE}",
                  file=sys.stderr)
            raise SystemExit(2)
        return rest[i + 1]

    known = {"--geometry", "--size", "--time", "--wrap",
             "-o", "--png"}
    for tok in rest:
        if tok.startswith("-") and tok not in known:
            print(f"error: unknown option {tok}\n{USAGE}",
                  file=sys.stderr)
            return 2
    try:
        size = int(opt_value("--size") or 512)
        t0 = float(opt_value("--time") or 0.0)
    except ValueError:
        print(f"error: --size/--time need numeric values\n{USAGE}",
              file=sys.stderr)
        return 2
    if size < 1:
        print("error: --size must be >= 1", file=sys.stderr)
        return 2
    frames = run_scene(scene, 1, None, t0)
    geos = frames[0]["geometries"]
    want = opt_value("--geometry")
    if want is not None:
        match = [g for g in geos if g[0] == want]
        if not match:
            names = ", ".join(repr(g[0]) for g in geos) or "(none)"
            print(f"error: no geometry named {want!r}; scene "
                  f"emits: {names}", file=sys.stderr)
            return 2
        geo = match[0]
    elif len(geos) == 1:
        geo = geos[0]
    else:
        names = ", ".join(repr(g[0]) for g in geos) or "(none)"
        print(f"error: --geometry required; scene emits: {names}",
              file=sys.stderr)
        return 2
    # normalize geo tuple to 6 elements
    geo = (geo[0], geo[1], geo[2],
           geo[3] if len(geo) > 3 else [],
           geo[4] if len(geo) > 4 else [-1] * len(geo[2]),
           geo[5] if len(geo) > 5 and geo[5] else None)
    try:
        rgba, stats = bake_pixels(geo, size, wrap="--wrap" in rest)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    png = encode_png(size, size, rgba)
    gltf, bin_data, notes = build_baked_glb(
        geo, png, source_name=os.path.basename(scene))
    base = os.path.splitext(os.path.basename(scene))[0]
    out = opt_value("-o") or os.path.join(
        ROOT, "build",
        f"{base}_{geo[0] or 'unnamed'}_baked.glb")
    if not out.endswith(".glb"):
        print(f"error: output must end in .glb: {out}\n{USAGE}",
              file=sys.stderr)
        return 2
    png_out = opt_value("--png") or os.path.splitext(out)[0] \
        + ".png"
    try:
        with open(out, "wb") as f:
            f.write(pack_glb(gltf, bin_data))
        with open(png_out, "wb") as f:
            f.write(png)
    except OSError as e:
        print(f"error: cannot write output: {e}",
              file=sys.stderr)
        return 1
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
    print(f"baked {geo[0]!r}: {stats['materials_before']} "
          f"materials -> 1, {stats['faces']} faces"
          + (f" ({stats['skipped_faces']} unmaterialed skipped)"
             if stats["skipped_faces"] else "")
          + f", texture {size}x{size} "
          f"({stats['coverage'] * 100:.1f}% painted, "
          f"{len(png)} bytes PNG), wrote {out} "
          f"({os.path.getsize(out)} bytes) + {png_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
