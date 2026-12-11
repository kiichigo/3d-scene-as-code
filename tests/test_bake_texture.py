#!/usr/bin/env python3
"""Tests for tools/bake_texture.py (texture bake, v0.72) and
UV plumbing in the exporters.

Synthetic geometries (no scene compile) cover the rasterizer:
flat-color quad coverage, cylindrical seam wrap, unmaterialed
face skipping, sRGB encoding, and the baked GLB structure
(single material, embedded PNG, TEXCOORD_0) read back with an
independent decoder. A final end-to-end check bakes the floor
of examples/texture_bake.scene through the CLI and verifies
the material collapse (hundreds -> 1) and texel colors against
the face materials. Exporter UV checks: glTF TEXCOORD_0
values, USD primvars:st (v flipped), OBJ vt (v flipped).

Run: python3 tests/test_bake_texture.py
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from bake_texture import bake_pixels, build_baked_glb, encode_png  # noqa: E402
from export_gltf import build_gltf, pack_glb  # noqa: E402
from export_obj import build_obj  # noqa: E402
from export_usd import build_usda  # noqa: E402
from preview_geometry import linear_to_srgb255  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    assert cond, msg


def decode_png(data):
    """Minimal PNG reader for our encoder's output (RGBA8,
    filter none). Returns (width, height, rgba bytes)."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    off = 8
    idat = b""
    width = height = None
    while off < len(data):
        length, tag = struct.unpack_from(">I4s", data, off)
        body = data[off + 8:off + 8 + length]
        if tag == b"IHDR":
            width, height = struct.unpack_from(">II", body)
            assert body[8] == 8 and body[9] == 6  # RGBA8
        elif tag == b"IDAT":
            idat += body
        off += 12 + length
    raw = zlib.decompress(idat)
    stride = width * 4 + 1
    rgba = bytearray()
    for y in range(height):
        assert raw[y * stride] == 0  # filter none
        rgba += raw[y * stride + 1:(y + 1) * stride]
    return width, height, bytes(rgba)


def pixel(rgba, size, x, y):
    off = (y * size + x) * 4
    return tuple(rgba[off:off + 4])


def quad_geo():
    """Unit quad in XZ, UV = (x, z), two materials: left half
    red-ish, right half blue-ish (two triangles each would
    need 6 verts; here one quad, one material, plus an
    unmaterialed triangle beside it)."""
    verts = [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1),
             (2, 0, 0), (3, 0, 0), (3, 0, 1)]
    faces = [(0, 1, 2), (0, 2, 3), (4, 5, 6)]
    uvs = [(0, 0), (1, 0), (1, 1), (0, 1),
           (0, 0), (1, 0), (1, 1)]
    table = [(0.5, 0.25, 0.125, 1.0, 0.4, 0.0, 0.0, 0.0)]
    return ("quad", verts, faces, table, [0, 0, -1], uvs)


def test_rasterizer():
    geo = quad_geo()
    rgba, stats = bake_pixels(geo, 64)
    expect = linear_to_srgb255((0.5, 0.25, 0.125)) + (255,)
    check(pixel(rgba, 64, 32, 32) == expect,
          f"center texel {pixel(rgba, 64, 32, 32)} != {expect}")
    check(pixel(rgba, 64, 2, 2) == expect, "corner texel")
    check(stats["coverage"] > 0.99,
          f"coverage {stats['coverage']}")
    check(stats["skipped_faces"] == 1, "unmaterialed skipped")
    check(stats["materials_before"] == 1, "materials_before")
    # PNG round-trip
    png = encode_png(64, 64, rgba)
    w, h, back = decode_png(png)
    check((w, h) == (64, 64) and back == bytes(rgba),
          "PNG round-trip")
    # no UVs -> error, not a silent blank texture
    try:
        bake_pixels(("x", geo[1], geo[2], geo[3], geo[4], None),
                    16)
        check(False, "expected ValueError for missing UVs")
    except ValueError as e:
        check("no UVs" in str(e), f"error message: {e}")


def test_seam_wrap():
    """A triangle crossing the u seam (u 0.9 -> 0.1) paints
    both edges and nothing in the middle."""
    verts = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
    faces = [(0, 1, 2)]
    uvs = [(0.9, 0.0), (0.1, 0.0), (0.0, 1.0)]
    table = [(1.0, 0.0, 0.0, 1.0, 0.6, 0.0, 0.0, 0.0)]
    geo = ("seam", verts, faces, table, [0], uvs)
    rgba, stats = bake_pixels(geo, 64, wrap=True)
    red = (255, 0, 0, 255)
    check(pixel(rgba, 64, 63, 2) == red, "seam right edge")
    check(pixel(rgba, 64, 1, 2) == red, "seam left edge")
    check(pixel(rgba, 64, 32, 2) == (0, 0, 0, 0),
          "seam middle untouched")
    check(stats["coverage"] < 0.2,
          f"seam coverage {stats['coverage']} (wrap smeared?)")


def read_glb(data):
    magic, version, length = struct.unpack_from("<III", data)
    assert magic == 0x46546C67 and version == 2
    assert length == len(data)
    off = 12
    chunks = {}
    while off < len(data):
        clen, ctype = struct.unpack_from("<II", data, off)
        chunks[ctype] = data[off + 8:off + 8 + clen]
        off += 8 + clen
    return json.loads(chunks[0x4E4F534A]), chunks[0x004E4942]


def accessor_values(gltf, bin_data, idx):
    acc = gltf["accessors"][idx]
    view = gltf["bufferViews"][acc["bufferView"]]
    ncomp = {"SCALAR": 1, "VEC2": 2, "VEC3": 3}[acc["type"]]
    fmt = "f" if acc["componentType"] == 5126 else "I"
    size = struct.calcsize(fmt)
    out = []
    base = view.get("byteOffset", 0)
    for i in range(acc["count"]):
        vals = struct.unpack_from(
            "<" + fmt * ncomp, bin_data,
            base + i * ncomp * size)
        out.append(vals[0] if ncomp == 1 else vals)
    return out


def test_baked_glb():
    geo = quad_geo()
    rgba, _ = bake_pixels(geo, 64)
    png = encode_png(64, 64, rgba)
    gltf, bin_data, notes = build_baked_glb(geo, png)
    check(len(gltf["materials"]) == 1, "single material")
    mat = gltf["materials"][0]
    check(mat["pbrMetallicRoughness"]["baseColorTexture"]
          == {"index": 0}, "baseColorTexture")
    check(mat["pbrMetallicRoughness"]["roughnessFactor"] == 0.4,
          "uniform roughness carried over")
    check(not notes, f"unexpected notes {notes}")
    prim = gltf["meshes"][0]["primitives"][0]
    check("TEXCOORD_0" in prim["attributes"], "TEXCOORD_0")
    uvs = accessor_values(gltf, bin_data,
                          prim["attributes"]["TEXCOORD_0"])
    check(uvs[2] == (1.0, 1.0), f"uv readback {uvs[2]}")
    img = gltf["images"][0]
    view = gltf["bufferViews"][img["bufferView"]]
    embedded = bin_data[view["byteOffset"]:
                        view["byteOffset"] + view["byteLength"]]
    check(embedded == png, "embedded PNG identical")
    check(gltf["samplers"][0]["wrapS"] == 10497, "REPEAT wrap")
    # whole-file pack + independent readback
    gltf2, bin2 = read_glb(pack_glb(gltf, bin_data))
    check(len(gltf2["materials"]) == 1
          and len(gltf2["textures"]) == 1, "GLB readback")


def test_exporter_uv():
    geo = quad_geo()
    frames = [{"instances": [], "geometries": [geo]}]
    gltf, bin_data = build_gltf(frames)
    prims = gltf["meshes"][0]["primitives"]
    check(all("TEXCOORD_0" in p["attributes"] for p in prims),
          "export_gltf TEXCOORD_0 on every primitive")
    uvs = accessor_values(
        gltf, bin_data, prims[0]["attributes"]["TEXCOORD_0"])
    check(uvs[1] == (1.0, 0.0), f"gltf uv {uvs[1]}")
    usda = build_usda(frames)
    check("primvars:st" in usda, "USD primvars:st")
    # v flipped: uv (1, 0) -> st (1, 1); uv (1, 1) -> (1, 0)
    check("(1, 1)" in usda and "(1, 0)" in usda,
          "USD st v flip")
    obj, _mtl = build_obj([geo])
    check("\nvt 1 1\n" in obj and "\nvt 1 0\n" in obj,
          "OBJ vt v flip")
    check("f 1/1/1 2/2/2 3/3/3" in obj, "OBJ f a/a/a form")
    # no UVs: exporters unchanged (no TEXCOORD / st / vt)
    bare = (geo[0], geo[1], geo[2], geo[3], geo[4], None)
    gltf, _ = build_gltf([{"instances": [],
                           "geometries": [bare]}])
    prims = gltf["meshes"][0]["primitives"]
    check(all("TEXCOORD_0" not in p["attributes"]
              for p in prims), "no TEXCOORD without UVs")
    check("primvars:st" not in build_usda(
        [{"instances": [], "geometries": [bare]}]),
        "no st without UVs")
    obj, _ = build_obj([bare])
    check("\nvt " not in obj and "//" in obj,
          "OBJ unchanged without UVs")


def test_cli_end_to_end():
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "floor.glb")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             os.path.join(ROOT, "examples",
                          "texture_bake.scene"),
             "--geometry", "floor", "--size", "256",
             "-o", out],
            capture_output=True, text=True, cwd=ROOT)
        check(r.returncode == 0, r.stdout + r.stderr)
        check("768 materials -> 1" in r.stdout,
              f"collapse report: {r.stdout}")
        with open(out, "rb") as f:
            gltf, bin_data = read_glb(f.read())
        check(len(gltf["materials"]) == 1, "CLI single material")
        png_path = os.path.join(td, "floor.png")
        with open(png_path, "rb") as f:
            w, h, rgba = decode_png(f.read())
        check((w, h) == (256, 256), "CLI PNG size")
        # a wood texel: warm brown, opaque, somewhere central
        center = pixel(rgba, 256, 128, 128)
        check(center[3] == 255 and center[0] > center[2],
              f"center texel {center}")
        # missing geometry name is a clean error
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             os.path.join(ROOT, "examples",
                          "texture_bake.scene"),
             "--geometry", "nope", "-o", out],
            capture_output=True, text=True, cwd=ROOT)
        check(r.returncode == 2 and "no geometry named"
              in r.stderr, f"bad name error: {r.stderr}")


def main():
    test_rasterizer()
    test_seam_wrap()
    test_baked_glb()
    test_exporter_uv()
    test_cli_end_to_end()
    print(f"bake_texture: {CHECKS} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
