#!/usr/bin/env python3
"""Tests for tools/bake_texture.py (texture bake, v0.72;
roughness/emissive channels v0.86; USD exit v0.91) and UV
plumbing in the exporters.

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
from bake_texture import (bake_channels, bake_pixels,  # noqa: E402
                          build_baked_glb, build_baked_usda,
                          encode_png)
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
    # Seam-split UVs (v0.89): the same triangle after the
    # runtime split reads u 0.9 -> 1.1 and bakes correctly
    # with no --wrap (pixel modulo handles the part past 1).
    uvs_split = [(0.9, 0.0), (1.1, 0.0), (1.0, 1.0)]
    geo_split = ("seam", verts, faces, table, [0], uvs_split)
    rgba2, stats2 = bake_pixels(geo_split, 64)
    check(pixel(rgba2, 64, 63, 2) == red,
          "split seam right edge")
    check(pixel(rgba2, 64, 1, 2) == red, "split seam left edge")
    check(pixel(rgba2, 64, 32, 2) == (0, 0, 0, 0),
          "split seam middle untouched")
    check(rgba2 == rgba, "split bake matches --wrap bake")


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
    check("metallicRoughnessTexture"
          not in mat["pbrMetallicRoughness"],
          "uniform roughness: no texture (v0.86 compat)")
    check("emissiveTexture" not in mat
          and "emissiveFactor" not in mat,
          "zero emissive: nothing emitted")
    check(len(gltf["textures"]) == 1
          and len(gltf["images"]) == 1,
          "uniform: single texture/image")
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


def halves_geo(mat_a, mat_b, extra_table=()):
    """Two side-by-side quads, UV halves, one material each."""
    verts = [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1),
             (1, 0, 0), (2, 0, 0), (2, 0, 1), (1, 0, 1)]
    faces = [(0, 1, 2), (0, 2, 3), (4, 5, 6), (4, 6, 7)]
    uvs = [(0, 0), (0.5, 0), (0.5, 1), (0, 1),
           (0.5, 0), (1, 0), (1, 1), (0.5, 1)]
    return ("halves", verts, faces,
            [mat_a, mat_b] + list(extra_table),
            [0, 0, 1, 1], uvs)


def test_roughness_emissive_channels():
    """Varying roughness/emissive bake into their glTF slots
    (v0.86); texels read back through the independent PNG/GLB
    decoders match the face materials."""
    mat_a = (0.2, 0.2, 0.2, 1.0, 0.2, 2.4, 1.2, 0.3)
    mat_b = (0.4, 0.4, 0.4, 1.0, 0.8, 0.0, 0.0, 0.0)
    geo = halves_geo(mat_a, mat_b)
    channels, stats = bake_channels(geo, 64)
    check(stats["roughness_baked"] and stats["emissive_baked"],
          "both channels baked")
    check(abs(stats["emissive_strength"] - 2.4) < 1e-9,
          f"strength {stats['emissive_strength']}")
    mr = channels["metallic_roughness"]
    em = channels["emissive"]
    check(mr is not None and em is not None, "channel buffers")
    # G = roughness (linear), R occlusion-neutral, B non-metal
    check(pixel(mr, 64, 16, 32) == (255, 51, 0, 255),
          f"mr left {pixel(mr, 64, 16, 32)}")
    check(pixel(mr, 64, 48, 32) == (255, 204, 0, 255),
          f"mr right {pixel(mr, 64, 48, 32)}")
    # emissive texel = sRGB(emissive / strength), right black
    expect_em = linear_to_srgb255((1.0, 0.5, 0.125)) + (255,)
    check(pixel(em, 64, 16, 32) == expect_em,
          f"em left {pixel(em, 64, 16, 32)} != {expect_em}")
    check(pixel(em, 64, 48, 32) == (0, 0, 0, 255),
          "em right black")
    # GLB structure + independent readback
    pngs = {k: encode_png(64, 64, v)
            for k, v in channels.items()}
    gltf, bin_data, notes = build_baked_glb(
        geo, pngs["base"],
        metallic_roughness_png=pngs["metallic_roughness"],
        emissive_png=pngs["emissive"])
    check(not notes, f"notes {notes}")
    mat = gltf["materials"][0]
    pbr = mat["pbrMetallicRoughness"]
    check(pbr["roughnessFactor"] == 1.0,
          "baked roughness: factor 1")
    check(pbr["metallicRoughnessTexture"] == {"index": 1},
          "metallicRoughnessTexture slot")
    check(mat["emissiveTexture"] == {"index": 2},
          "emissiveTexture slot")
    check(mat["emissiveFactor"] == [1.0, 1.0, 1.0],
          "baked emissive: white factor")
    check(abs(mat["extensions"]
              ["KHR_materials_emissive_strength"]
              ["emissiveStrength"] - 2.4) < 1e-9,
          "emissive strength extension")
    check(gltf["extensionsUsed"]
          == ["KHR_materials_emissive_strength"],
          "extensionsUsed")
    check(len(gltf["textures"]) == 3
          and len(gltf["images"]) == 3, "three textures")
    check([im["name"] for im in gltf["images"]]
          == ["halves_baked", "halves_roughness",
              "halves_emissive"], "image names")
    gltf2, bin2 = read_glb(pack_glb(gltf, bin_data))
    for idx, key in ((1, "metallic_roughness"),
                     (2, "emissive")):
        view = gltf2["bufferViews"][
            gltf2["images"][idx]["bufferView"]]
        embedded = bin2[view["byteOffset"]:
                        view["byteOffset"] + view["byteLength"]]
        check(embedded == pngs[key], f"embedded {key} PNG")
        w, h, rgba = decode_png(embedded)
        check((w, h) == (64, 64), f"{key} PNG size")
    # mismatch between analysis and passed PNGs is an error,
    # never a silent drop
    for kwargs in ({}, {"metallic_roughness_png": pngs[
            "metallic_roughness"]}):
        try:
            build_baked_glb(geo, pngs["base"], **kwargs)
            check(False, f"expected ValueError {kwargs.keys()}")
        except ValueError:
            check(True, "missing channel PNG rejected")
    # varying emissive within [0, 1]: texture, no extension
    geo2 = halves_geo((0.2,) * 3 + (1.0, 0.5, 0.8, 0.4, 0.0),
                      (0.4,) * 3 + (1.0, 0.5, 0.0, 0.0, 0.0))
    channels2, stats2 = bake_channels(geo2, 32)
    check(stats2["emissive_baked"]
          and not stats2["roughness_baked"],
          "emissive-only bake")
    check(channels2["metallic_roughness"] is None,
          "uniform roughness: no buffer")
    gltf3, _, _ = build_baked_glb(
        geo2, encode_png(32, 32, channels2["base"]),
        emissive_png=encode_png(32, 32, channels2["emissive"]))
    mat3 = gltf3["materials"][0]
    check("extensions" not in mat3
          and "extensionsUsed" not in gltf3,
          "strength <= 1: no extension")
    check(mat3["pbrMetallicRoughness"]["roughnessFactor"]
          == 0.5, "uniform roughness beside emissive texture")
    check(mat3["emissiveFactor"] == [0.8, 0.8, 0.8],
          "sub-1 varying emissive: gray factor restores "
          "the normalization scale (v0.91)")
    # uniform HDR emissive stays factor+extension, no texture
    geo3 = halves_geo((0.2,) * 3 + (1.0, 0.5, 2.0, 1.0, 0.0),
                      (0.4,) * 3 + (1.0, 0.5, 2.0, 1.0, 0.0))
    channels3, stats3 = bake_channels(geo3, 32)
    check(not stats3["emissive_baked"]
          and channels3["emissive"] is None,
          "uniform emissive: no bake")
    gltf4, _, _ = build_baked_glb(
        geo3, encode_png(32, 32, channels3["base"]))
    mat4 = gltf4["materials"][0]
    check("emissiveTexture" not in mat4
          and mat4["emissiveFactor"] == [1.0, 0.5, 0.0]
          and mat4["extensions"]
          ["KHR_materials_emissive_strength"]
          ["emissiveStrength"] == 2.0,
          "uniform HDR emissive factor form")
    # an unreferenced table entry must not force a texture
    geo4 = halves_geo(mat_a, mat_a,
                      extra_table=[mat_b])
    channels4, stats4 = bake_channels(geo4, 32)
    check(not stats4["roughness_baked"]
          and not stats4["emissive_baked"],
          "unused table entry ignored")
    try:
        build_baked_glb(geo4,
                        encode_png(32, 32, channels4["base"]),
                        emissive_png=pngs["emissive"])
        check(False, "expected ValueError for spare PNG")
    except ValueError:
        check(True, "spare channel PNG rejected")


def test_baked_usda():
    """USD exit (v0.91): the same bake as USDA text + PNG
    file names. UsdPreviewSurface fed by UsdUVTexture nodes
    through a primvar reader; repeat wrap, sRGB/raw color
    spaces, emissive scale; uniform channels stay plain
    inputs; opacity alpha only when transparent. Real-pxr
    readback is in tests/test_usd_pxr.py."""
    mat_a = (0.2, 0.2, 0.2, 1.0, 0.2, 2.4, 1.2, 0.3)
    mat_b = (0.4, 0.4, 0.4, 1.0, 0.8, 0.0, 0.0, 0.0)
    geo = halves_geo(mat_a, mat_b)
    usda = build_baked_usda(
        geo, "halves.png",
        roughness_file="halves_roughness.png",
        emissive_file="halves_emissive.png")
    check(usda.startswith("#usda 1.0"), "usda header")
    check(usda.count('"UsdUVTexture"') == 3,
          "three texture nodes")
    check("asset inputs:file = @halves.png@" in usda,
          "diffuse asset path")
    check("asset inputs:file = @halves_roughness.png@"
          in usda, "roughness asset path")
    check("asset inputs:file = @halves_emissive.png@"
          in usda, "emissive asset path")
    check(usda.count('inputs:wrapS = "repeat"') == 3
          and usda.count('inputs:wrapT = "repeat"') == 3,
          "repeat wrap on every texture")
    check(usda.count('inputs:sourceColorSpace = "sRGB"') == 2,
          "sRGB diffuse + emissive")
    check(usda.count('inputs:sourceColorSpace = "raw"') == 1,
          "raw roughness")
    check("inputs:diffuseColor.connect = "
          "</World/Materials/baked/diffuse_tex.outputs:rgb>"
          in usda, "diffuse connection")
    check("inputs:roughness.connect = "
          "</World/Materials/baked/roughness_tex.outputs:g>"
          in usda, "roughness from G channel")
    check("inputs:emissiveColor.connect = "
          "</World/Materials/baked/emissive_tex.outputs:rgb>"
          in usda, "emissive connection")
    check("float4 inputs:scale = (2.4, 2.4, 2.4, 1)" in usda,
          "emissive strength as texture scale")
    check("float inputs:opacity = 1" in usda
          and "opacity.connect" not in usda,
          "opaque bake: no alpha connection")
    check("float inputs:metallic = 0" in usda, "metallic 0")
    check('"UsdPrimvarReader_float2"' in usda
          and 'inputs:varname = "st"' in usda,
          "primvar reader on st")
    check("primvars:st" in usda, "st primvar authored")
    # v flipped: uv (0.5, 0) -> st (0.5, 1), (0.5, 1) -> (0.5, 0)
    check("(0.5, 1)" in usda and "(0.5, 0)" in usda,
          "st v flip")
    check("rel material:binding = </World/Materials/baked>"
          in usda, "material binding")
    check("doubleSided = true" in usda, "double-sided mesh")
    check("normal3f[] normals" in usda, "authored normals")
    check('def Mesh "halves"' in usda, "mesh prim name")
    # uniform channels: single texture, plain surface inputs
    usda_u = build_baked_usda(quad_geo(), "quad.png")
    check(usda_u.count('"UsdUVTexture"') == 1,
          "uniform: single texture node")
    check("float inputs:roughness = 0.4" in usda_u,
          "uniform roughness as plain input")
    check("emissiveColor" not in usda_u,
          "zero emissive omitted")
    # uniform HDR emissive stays a plain input, as authored
    geo_e = halves_geo((0.2,) * 3 + (1.0, 0.5, 2.0, 1.0, 0.0),
                       (0.4,) * 3 + (1.0, 0.5, 2.0, 1.0, 0.0))
    usda_e = build_baked_usda(geo_e, "e.png")
    check("color3f inputs:emissiveColor = (2, 1, 0)"
          in usda_e, "uniform HDR emissive plain input")
    check(usda_e.count('"UsdUVTexture"') == 1,
          "uniform emissive: no texture node")
    # varying emissive below 1: scale restores it
    geo_s = halves_geo((0.2,) * 3 + (1.0, 0.5, 0.8, 0.4, 0.0),
                       (0.4,) * 3 + (1.0, 0.5, 0.0, 0.0, 0.0))
    usda_s = build_baked_usda(geo_s, "s.png",
                              emissive_file="s_emissive.png")
    check("float4 inputs:scale = (0.8, 0.8, 0.8, 1)"
          in usda_s, "sub-1 emissive scale")
    check("float inputs:roughness = 0.5" in usda_s,
          "uniform roughness beside emissive texture")
    # transparent material: opacity from the diffuse alpha
    geo_t = halves_geo((0.2,) * 3 + (0.5, 0.5, 0.0, 0.0, 0.0),
                       (0.4,) * 3 + (1.0, 0.5, 0.0, 0.0, 0.0))
    usda_t = build_baked_usda(geo_t, "t.png")
    check("inputs:opacity.connect = "
          "</World/Materials/baked/diffuse_tex.outputs:a>"
          in usda_t, "transparent: opacity from alpha")
    # analysis/file mismatch is an error, mirroring the GLB
    for kwargs in ({}, {"roughness_file": "r.png"}):
        try:
            build_baked_usda(geo, "h.png", **kwargs)
            check(False, f"expected ValueError {kwargs.keys()}")
        except ValueError:
            check(True, "missing channel file rejected")
    try:
        build_baked_usda(quad_geo(), "q.png",
                         emissive_file="e.png")
        check(False, "expected ValueError for spare file")
    except ValueError:
        check(True, "spare channel file rejected")
    try:
        build_baked_usda(
            ("x", geo[1], geo[2], geo[3], geo[4], None),
            "x.png")
        check(False, "expected ValueError for missing UVs")
    except ValueError as e:
        check("no UVs" in str(e), f"error message: {e}")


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
        # panel (v0.86): roughness + emissive channels bake,
        # extra PNGs land next to the base PNG
        out2 = os.path.join(td, "panel.glb")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             os.path.join(ROOT, "examples",
                          "texture_bake.scene"),
             "--geometry", "panel", "--size", "256",
             "-o", out2],
            capture_output=True, text=True, cwd=ROOT)
        check(r.returncode == 0, r.stdout + r.stderr)
        check("roughness+emissive channels baked" in r.stdout,
              f"channel report: {r.stdout}")
        with open(out2, "rb") as f:
            gltf, bin_data = read_glb(f.read())
        mat = gltf["materials"][0]
        check("metallicRoughnessTexture"
              in mat["pbrMetallicRoughness"]
              and mat["pbrMetallicRoughness"]
              ["roughnessFactor"] == 1.0,
              "CLI metallicRoughnessTexture")
        check("emissiveTexture" in mat, "CLI emissiveTexture")
        strength = mat["extensions"][
            "KHR_materials_emissive_strength"][
            "emissiveStrength"]
        check(abs(strength - 2.4) < 0.01,
              f"CLI emissive strength {strength}")
        check(len(gltf["textures"]) == 3, "CLI three textures")
        rough_png = os.path.join(td, "panel_roughness.png")
        em_png = os.path.join(td, "panel_emissive.png")
        check(os.path.exists(rough_png)
              and os.path.exists(em_png), "CLI channel PNGs")
        with open(rough_png, "rb") as f:
            w, h, rgba = decode_png(f.read())
        greens = {rgba[i + 1] for i in range(0, len(rgba), 4)}
        check(38 in greens and 217 in greens,
              f"checker roughness texels {sorted(greens)}")
        with open(em_png, "rb") as f:
            w, h, rgba = decode_png(f.read())
        lit = linear_to_srgb255((1.0, 0.5, 0.125)) + (255,)
        texels = {tuple(rgba[i:i + 4])
                  for i in range(0, len(rgba), 4)}
        check(lit in texels and (0, 0, 0, 255) in texels,
              "emissive stripe texels")
        # globe (v0.87, seam split v0.89): spherical UVs bake
        # with no --wrap; the split seam faces read u past 1
        # and the rasterizer's pixel modulo wraps them
        out3 = os.path.join(td, "globe.glb")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             os.path.join(ROOT, "examples",
                          "uv_projections.scene"),
             "--geometry", "globe", "--size", "512",
             "-o", out3],
            capture_output=True, text=True, cwd=ROOT)
        check(r.returncode == 0, r.stdout + r.stderr)
        check("materials -> 1" in r.stdout,
              f"globe collapse report: {r.stdout}")
        with open(os.path.join(td, "globe.png"), "rb") as f:
            w, h, rgba = decode_png(f.read())
        check((w, h) == (512, 512), "globe PNG size")
        texels = {tuple(rgba[i:i + 4])
                  for i in range(0, len(rgba), 4)}
        ice = linear_to_srgb255((0.85, 0.88, 0.90)) + (255,)
        check(ice in texels, "globe ice-cap texel")
        check(any(t[2] > t[0] and t[2] > 100 for t in texels),
              "globe ocean texel")
        check(any(t[1] > t[2] and t[1] > 80 for t in texels),
              "globe land texel")
        # polar rows are ice across the whole width
        top = [pixel(rgba, 512, x, 4) for x in range(0, 512, 64)]
        check(all(t == ice for t in top),
              f"globe north polar row {top}")
        # crate (v0.87): box UVs; six identical panels agree
        # in uv space, so one texture dresses every side
        out4 = os.path.join(td, "crate.glb")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             os.path.join(ROOT, "examples",
                          "uv_projections.scene"),
             "--geometry", "crate", "--size", "256",
             "-o", out4],
            capture_output=True, text=True, cwd=ROOT)
        check(r.returncode == 0, r.stdout + r.stderr)
        check("6 materials -> 1" in r.stdout,
              f"crate collapse report: {r.stdout}")
        with open(os.path.join(td, "crate.png"), "rb") as f:
            w, h, rgba = decode_png(f.read())
        batten = linear_to_srgb255((0.22, 0.13, 0.06)) + (255,)
        texels = {tuple(rgba[i:i + 4])
                  for i in range(0, len(rgba), 4)}
        check(batten in texels, "crate batten texel")
        center = pixel(rgba, 256, 128, 128)
        check(center[3] == 255 and center[0] > center[2],
              f"crate plank texel {center}")
        # panel as USDA (v0.91): same bake, USDA text plus
        # the PNGs, asset paths relative to the USDA file
        out_usd = os.path.join(td, "panel.usda")
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             os.path.join(ROOT, "examples",
                          "texture_bake.scene"),
             "--geometry", "panel", "--size", "256",
             "-o", out_usd],
            capture_output=True, text=True, cwd=ROOT)
        check(r.returncode == 0, r.stdout + r.stderr)
        check("roughness+emissive channels baked" in r.stdout,
              f"USD channel report: {r.stdout}")
        with open(out_usd) as f:
            usda = f.read()
        check("asset inputs:file = @panel.png@" in usda,
              "CLI diffuse asset is a bare relative name")
        check("asset inputs:file = @panel_roughness.png@"
              in usda, "CLI roughness asset")
        check("asset inputs:file = @panel_emissive.png@"
              in usda, "CLI emissive asset")
        check('def Mesh "panel"' in usda, "CLI mesh prim")
        check(usda.count('"UsdUVTexture"') == 3,
              "CLI three texture nodes")
        # unknown output extension is a clean error
        r = subprocess.run(
            [sys.executable,
             os.path.join(ROOT, "tools", "bake_texture.py"),
             os.path.join(ROOT, "examples",
                          "texture_bake.scene"),
             "--geometry", "panel",
             "-o", os.path.join(td, "panel.obj")],
            capture_output=True, text=True, cwd=ROOT)
        check(r.returncode == 2 and ".glb or .usda"
              in r.stderr, f"bad extension error: {r.stderr}")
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
    test_roughness_emissive_channels()
    test_baked_usda()
    test_exporter_uv()
    test_cli_end_to_end()
    print(f"bake_texture: {CHECKS} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
