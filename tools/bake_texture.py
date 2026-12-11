#!/usr/bin/env python3
"""Bake per-face materials into textures (v0.72, channels
v0.86, USD exit v0.91).

Usage: bake_texture.py <scene-file> [--geometry NAME]
                       [--size N] [--time T]
                       [-o out.glb|out.usda] [--png out.png]

The procedural-material idiom (v0.62) evaluates color as a
function of position at generation time, one flat material
per element / face, so a fine pattern carries hundreds of
materials (examples/texture_bake.scene: a 768-strip plank
floor). This tool collapses one named geometry value -- which
must carry UVs (geometry_uv_planar / geometry_uv_cylindrical /
geometry_uv_spherical / geometry_uv_box, v0.72/v0.87) and per-face materials -- into a single material plus
an embedded PNG texture in a GLB, and writes the PNG alongside.
With -o out.usda the same bake comes out as USDA text plus the
PNG files next to it (v0.91): one Mesh with primvars:st and a
single UsdPreviewSurface fed by UsdUVTexture nodes (diffuse /
roughness / emissive as baked), asset paths relative to the
USDA file. The PNGs are shared between the two exits -- the
roughness PNG is the metallicRoughness image, of which USD
reads only the G channel.

What is baked: face material color (linear RGB -> sRGB, the
glTF baseColorTexture encoding) and opacity (alpha). Since
v0.86 roughness and emissive bake too, but only when they
actually vary across the referenced face materials: varying
roughness becomes a metallicRoughnessTexture (G channel,
linear; R = 255 occlusion-neutral, B = 0 because metallic is
always 0 here) with roughnessFactor 1.0, and varying emissive
becomes an emissiveTexture (sRGB) normalized by the strongest
component, carried as emissiveFactor white times
KHR_materials_emissive_strength when that exceeds 1. When
roughness / emissive are uniform they stay plain material
parameters and no extra texture is emitted, exactly as before
v0.86 -- a uniform emissive above 1 still uses the strength
extension. Extra channel PNGs are written next to the base
PNG as <stem>_roughness.png / <stem>_emissive.png.
Faces without a material slot are skipped (left transparent)
and counted. Rasterization is deterministic: pixel centers,
barycentric inside test, faces in emission order, later faces
overwrite earlier ones where UVs overlap -- so the author
controls overlap by construction (planar UVs: a strip's top
face covers its footprint after its bottom face). Cylindrical /
spherical assignment splits seam vertices since v0.89 (seam
faces read u past 1), and the rasterizer takes pixels modulo
the texture size, so those bake correctly with no flag,
matching the REPEAT sampler the emitted material uses. --wrap
remains for legacy unsplit UVs: triangles crossing the u wrap
(u jumping 1 -> 0) are shifted by +1 on the low side before
rasterizing. It stays opt-in because a triangle spanning most
of the texture (a large planar face) is indistinguishable from
a seam sliver by UV values alone; the author states which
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
from export_usd import fmt, primvar_lines, sanitize_prim_name  # noqa: E402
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


def analyze_materials(geo):
    """Uniformity of roughness / emissive over the materials
    actually referenced by faces (unused table entries do not
    force a texture). Decides which channels bake (v0.86)."""
    name, verts, faces, table, face_mats, uvs = geo
    used = [table[slot] for slot in sorted(
        {slot for slot in face_mats if 0 <= slot < len(table)})]
    roughnesses = {mat[4] for mat in used}
    emissives = {tuple(mat[5:8]) if len(mat) > 5 else (0, 0, 0)
                 for mat in used}
    return {
        "roughness_baked": len(roughnesses) > 1,
        "roughness_uniform": (next(iter(roughnesses))
                              if len(roughnesses) == 1 else None),
        "roughness_values": len(roughnesses),
        "emissive_baked": len(emissives) > 1,
        "emissive_uniform": (next(iter(emissives))
                             if len(emissives) == 1 else None),
        "emissive_values": len(emissives),
        "emissive_strength": max(
            (max(mat[5:8]) if len(mat) > 5 else 0.0
             for mat in used), default=0.0),
    }


def bake_channels(geo, size, wrap=False):
    """Rasterize face materials through UVs, all channels in
    one pass (v0.86).

    geo: (name, verts, faces, materials, face_mats, uvs).
    Returns (channels, stats): channels maps "base" to an RGBA
    bytearray size*size*4, and "metallic_roughness" /
    "emissive" to RGBA bytearrays or None when that quantity
    is uniform (then it stays a material parameter)."""
    name, verts, faces, table, face_mats, uvs = geo
    if not uvs:
        raise ValueError(
            f"geometry {name!r} has no UVs; assign them with "
            f"geometry_uv_planar / geometry_uv_cylindrical / "
            f"geometry_uv_spherical / geometry_uv_box")
    if len(uvs) != len(verts):
        raise ValueError(
            f"geometry {name!r}: {len(uvs)} UV pairs for "
            f"{len(verts)} vertices")
    analysis = analyze_materials(geo)
    strength = analysis["emissive_strength"]
    if strength <= 0.0:
        strength = 1.0  # varying but all-zero/negative: black
    rgba = bytearray(size * size * 4)
    # Unpainted metallicRoughness texels: occlusion-neutral R,
    # default roughness 0.6 in G, non-metal B. Unpainted
    # emissive texels: black. Alpha is unused by both slots.
    mr = (bytearray(bytes((255, 153, 0, 255)) * (size * size))
          if analysis["roughness_baked"] else None)
    em = (bytearray(bytes((0, 0, 0, 255)) * (size * size))
          if analysis["emissive_baked"] else None)
    painted = bytearray(size * size)
    skipped = 0
    for face, slot in zip(faces, face_mats):
        if not (0 <= slot < len(table)):
            skipped += 1
            continue
        mat = table[slot]
        r, g, b = linear_to_srgb255(mat[:3])
        a = int(round(min(max(mat[3], 0.0), 1.0) * 255))
        base_px = bytes((r, g, b, a))
        mr_px = None
        if mr is not None:
            rough = int(round(min(max(mat[4], 0.0), 1.0) * 255))
            mr_px = bytes((255, rough, 0, 255))
        em_px = None
        if em is not None:
            er, eg, eb = linear_to_srgb255(
                tuple(c / strength for c in
                      (mat[5:8] if len(mat) > 5 else (0, 0, 0))))
            em_px = bytes((er, eg, eb, 255))
        pts = [list(uvs[i]) for i in face]
        # Wrap handling (--wrap only, u axis: legacy unsplit
        # cylindrical / spherical seam): a triangle spanning
        # more than half the texture in u crosses the seam;
        # shift the low side by +1. Pixels are taken modulo
        # size below either way, which is also what makes
        # seam-split UVs (v0.89, u past 1, small span) bake
        # correctly with no flag. The v axis gets no such
        # shift -- a full-height triangle is the common case
        # there, and the two readings cannot be told apart by
        # UV alone.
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
                rgba[off:off + 4] = base_px
                if mr is not None:
                    mr[off:off + 4] = mr_px
                if em is not None:
                    em[off:off + 4] = em_px
                painted[iy * size + ix] = 1
    stats = {
        "faces": len(faces),
        "skipped_faces": skipped,
        "materials_before": len(table),
        "coverage": sum(painted) / float(size * size),
        "roughness_baked": analysis["roughness_baked"],
        "roughness_values": analysis["roughness_values"],
        "emissive_baked": analysis["emissive_baked"],
        "emissive_values": analysis["emissive_values"],
        "emissive_strength": strength,
    }
    channels = {"base": rgba, "metallic_roughness": mr,
                "emissive": em}
    return channels, stats


def bake_pixels(geo, size, wrap=False):
    """Base-color channel only (pre-v0.86 entry point, kept
    for callers that do not need the extra channels)."""
    channels, stats = bake_channels(geo, size, wrap=wrap)
    return channels["base"], stats


def build_baked_glb(geo, png, source_name=None,
                    metallic_roughness_png=None,
                    emissive_png=None):
    """One geometry + baked PNG(s) -> (gltf dict, bin bytes)
    with a single material. Roughness / emissive textures are
    required exactly when those quantities vary across the
    referenced face materials (analyze_materials); uniform
    values stay material parameters as before v0.86. Returns
    also a notes list (kept for the CLI; empty now that no
    channel is dropped)."""
    name, verts, faces, table, face_mats, uvs = geo
    analysis = analyze_materials(geo)
    for baked, extra, label in (
            (analysis["roughness_baked"],
             metallic_roughness_png, "roughness"),
            (analysis["emissive_baked"],
             emissive_png, "emissive")):
        if baked and extra is None:
            raise ValueError(
                f"{label} varies per face; pass the baked "
                f"{label} PNG from bake_channels")
        if not baked and extra is not None:
            raise ValueError(
                f"{label} is uniform; no {label} texture "
                f"should be passed")
    notes = []
    if analysis["roughness_baked"]:
        roughness = 1.0  # texel G carries the value
    elif analysis["roughness_uniform"] is not None:
        roughness = analysis["roughness_uniform"]
    else:
        roughness = 0.6  # no materialed faces at all
    buf = BufferBuilder()
    pos_acc = buf.add_vecs(verts, "VEC3", target=ARRAY_BUFFER,
                           min_max=True)
    nor_acc = buf.add_vecs(vertex_normals(verts, faces), "VEC3",
                           target=ARRAY_BUFFER)
    uv_acc = buf.add_vecs(uvs, "VEC2", target=ARRAY_BUFFER)
    idx_acc = buf.add([i for face in faces for i in face],
                      "SCALAR", component_type=UNSIGNED_INT,
                      target=ELEMENT_ARRAY_BUFFER)
    images = []
    textures = []

    def add_texture(data, suffix):
        # PNG image bytes as a bufferView (no target)
        while len(buf.data) % 4:
            buf.data.append(0)
        offset = len(buf.data)
        buf.data += data
        buf.views.append({"buffer": 0, "byteOffset": offset,
                          "byteLength": len(data)})
        images.append({"bufferView": len(buf.views) - 1,
                       "mimeType": "image/png",
                       "name": (name or "unnamed") + suffix})
        textures.append({"sampler": 0,
                         "source": len(images) - 1})
        return len(textures) - 1

    base_tex = add_texture(png, "_baked")
    pbr = {
        "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
        "baseColorTexture": {"index": base_tex},
        "metallicFactor": 0.0,
        "roughnessFactor": roughness,
    }
    if metallic_roughness_png is not None:
        pbr["metallicRoughnessTexture"] = {
            "index": add_texture(metallic_roughness_png,
                                 "_roughness")}
    material = {
        "name": "baked",
        "pbrMetallicRoughness": pbr,
        "doubleSided": True,
    }
    if any(mat[3] < 1.0 for mat in table):
        material["alphaMode"] = "BLEND"
    if emissive_png is not None:
        # Texels are emissive / strength (sRGB); the scale is
        # restored by the strength extension above 1 and by a
        # gray emissiveFactor at or below 1 (v0.91: the factor
        # used to stay white there, making sub-1 varying
        # emissive too bright by 1 / strength).
        strength = analysis["emissive_strength"]
        if strength <= 0.0:
            strength = 1.0
        material["emissiveTexture"] = {
            "index": add_texture(emissive_png, "_emissive")}
        if strength > 1.0:
            material["emissiveFactor"] = [1.0, 1.0, 1.0]
            material["extensions"] = {
                "KHR_materials_emissive_strength": {
                    "emissiveStrength": strength}}
        else:
            material["emissiveFactor"] = [strength] * 3
    else:
        emissive = analysis["emissive_uniform"]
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
        "textures": textures,
        "images": images,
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


def build_baked_usda(geo, diffuse_file, source_name=None,
                     roughness_file=None, emissive_file=None):
    """One geometry + baked PNG file names -> USDA text with a
    single textured material (v0.91).

    The USD counterpart of build_baked_glb: same bake, same
    PNGs, but USDA text cannot embed images, so the texture
    file names are authored as asset paths (relative to the
    USDA file; the caller writes the PNGs alongside). The
    material is a UsdPreviewSurface fed by UsdUVTexture nodes
    through a UsdPrimvarReader_float2 on primvars:st (vertex
    interpolation, v flipped from the glTF top-left
    convention, as in export_usd). wrapS/wrapT are "repeat"
    on both axes, matching the glTF sampler, so seam-split
    UVs (u past 1, v0.89) sample correctly.
    sourceColorSpace is "sRGB" for diffuse/emissive (the PNG
    encoding) and "raw" for roughness (linear values; the
    roughness PNG is the metallicRoughness image and only
    its G channel is read). Varying emissive texels are
    normalized by the strongest component and restored with
    the texture node's scale, covering strength below 1 as
    well. Uniform roughness / emissive stay plain surface
    inputs, exactly as in the GLB. Opacity connects to the
    diffuse alpha only when some material is transparent,
    mirroring the GLB alphaMode decision (unpainted texels
    are transparent black and must not punch holes in an
    opaque bake). Smooth vertex normals are authored, as in
    the GLB; export_usd leaves normals to the renderer, but
    the baked asset should shade like its glTF twin. No
    displayColor: the binding is the appearance, and a
    constant fallback color would misstate the bake."""
    name, verts, faces, table, face_mats, uvs = geo
    if not uvs:
        raise ValueError(
            f"geometry {name!r} has no UVs; assign them with "
            f"geometry_uv_planar / geometry_uv_cylindrical / "
            f"geometry_uv_spherical / geometry_uv_box")
    analysis = analyze_materials(geo)
    for baked, extra, label in (
            (analysis["roughness_baked"], roughness_file,
             "roughness"),
            (analysis["emissive_baked"], emissive_file,
             "emissive")):
        if baked and extra is None:
            raise ValueError(
                f"{label} varies per face; pass the baked "
                f"{label} PNG file name from bake_channels")
        if not baked and extra is not None:
            raise ValueError(
                f"{label} is uniform; no {label} texture "
                f"should be passed")
    for path in (diffuse_file, roughness_file, emissive_file):
        if path is not None and ("@" in path or "\n" in path):
            raise ValueError(
                f"texture file name cannot be authored as a "
                f"USD asset path: {path!r}")
    prim = sanitize_prim_name(name)
    if prim == "Materials":
        prim = "Materials_2"
    mat_path = "/World/Materials/baked"
    lines = ["#usda 1.0", "(",
             '    defaultPrim = "World"',
             "    metersPerUnit = 1",
             '    upAxis = "Y"',
             ")", ""]
    if source_name:
        lines.append("# Generated by llvm-dcc "
                     "tools/bake_texture.py "
                     f"from {source_name}")
        lines.append("# Baked texture material; the PNG "
                     "files next to this USDA are part of "
                     "the asset.")
        lines.append("")
    lines.append('def Xform "World"')
    lines.append("{")

    def texture_node(node, path, color_space, fallback,
                     scale=None):
        lines.append(f'            def Shader "{node}"')
        lines.append("            {")
        lines.append('                uniform token info:id = '
                     '"UsdUVTexture"')
        lines.append(f"                asset inputs:file = "
                     f"@{path}@")
        lines.append("                float2 inputs:st.connect "
                     f"= <{mat_path}/primvar_st.outputs:result>")
        lines.append('                token inputs:wrapS = '
                     '"repeat"')
        lines.append('                token inputs:wrapT = '
                     '"repeat"')
        lines.append("                token "
                     "inputs:sourceColorSpace = "
                     f'"{color_space}"')
        if scale is not None:
            lines.append("                float4 inputs:scale = "
                         f"({fmt(scale)}, {fmt(scale)}, "
                         f"{fmt(scale)}, 1)")
        lines.append("                float4 inputs:fallback = "
                     f"({', '.join(fmt(c) for c in fallback)})")
        lines.append("                color3f outputs:rgb")
        lines.append("                float outputs:r")
        lines.append("                float outputs:g")
        lines.append("                float outputs:b")
        lines.append("                float outputs:a")
        lines.append("            }")

    lines.append('    def Scope "Materials"')
    lines.append("    {")
    lines.append('        def Material "baked"')
    lines.append("        {")
    lines.append("            token outputs:surface.connect "
                 f"= <{mat_path}/surface.outputs:surface>")
    lines.append('            def Shader "primvar_st"')
    lines.append("            {")
    lines.append('                uniform token info:id = '
                 '"UsdPrimvarReader_float2"')
    lines.append('                token inputs:varname = "st"')
    lines.append("                float2 inputs:fallback = "
                 "(0, 0)")
    lines.append("                float2 outputs:result")
    lines.append("            }")
    texture_node("diffuse_tex", diffuse_file, "sRGB",
                 (1, 1, 1, 1))
    if roughness_file is not None:
        texture_node("roughness_tex", roughness_file, "raw",
                     (0.6, 0.6, 0.6, 1))
    if emissive_file is not None:
        strength = analysis["emissive_strength"]
        if strength <= 0.0:
            strength = 1.0
        texture_node("emissive_tex", emissive_file, "sRGB",
                     (0, 0, 0, 1),
                     scale=strength if strength != 1.0 else None)
    lines.append('            def Shader "surface"')
    lines.append("            {")
    lines.append('                uniform token info:id = '
                 '"UsdPreviewSurface"')
    lines.append("                color3f "
                 "inputs:diffuseColor.connect "
                 f"= <{mat_path}/diffuse_tex.outputs:rgb>")
    if any(mat[3] < 1.0 for mat in table):
        lines.append("                float inputs:opacity.connect"
                     f" = <{mat_path}/diffuse_tex.outputs:a>")
    else:
        lines.append("                float inputs:opacity = 1")
    if roughness_file is not None:
        lines.append("                float "
                     "inputs:roughness.connect "
                     f"= <{mat_path}/roughness_tex.outputs:g>")
    else:
        roughness = analysis["roughness_uniform"]
        if roughness is None:
            roughness = 0.6  # no materialed faces at all
        lines.append("                float inputs:roughness = "
                     f"{fmt(roughness)}")
    lines.append("                float inputs:metallic = 0")
    if emissive_file is not None:
        lines.append("                color3f "
                     "inputs:emissiveColor.connect "
                     f"= <{mat_path}/emissive_tex.outputs:rgb>")
    else:
        emissive = analysis["emissive_uniform"]
        if emissive and any(emissive):
            # HDR values as-is; UsdPreviewSurface allows them
            # (same as export_usd, v0.57)
            lines.append(
                "                color3f inputs:emissiveColor = "
                f"({fmt(emissive[0])}, {fmt(emissive[1])}, "
                f"{fmt(emissive[2])})")
    lines.append("                token outputs:surface")
    lines.append("            }")
    lines.append("        }")
    lines.append("    }")

    lines.append(f'    def Mesh "{prim}"')
    lines.append("    {")
    lines.append('        uniform token subdivisionScheme = '
                 '"none"')
    lines.append("        uniform bool doubleSided = true")
    counts = ", ".join("3" for _ in faces)
    lines.append(f"        int[] faceVertexCounts = [{counts}]")
    indices = ", ".join(str(i) for face in faces for i in face)
    lines.append(f"        int[] faceVertexIndices = [{indices}]")
    points = ", ".join(
        "(" + ", ".join(fmt(c) for c in v) + ")" for v in verts)
    lines.append(f"        point3f[] points = [{points}]")
    normals = ", ".join(
        "(" + ", ".join(fmt(c) for c in n) + ")"
        for n in vertex_normals(verts, faces))
    lines.append(f"        normal3f[] normals = [{normals}] (")
    lines.append('            interpolation = "vertex"')
    lines.append("        )")
    st = ", ".join(f"({fmt(u)}, {fmt(1.0 - vv)})"
                   for u, vv in uvs)
    lines.extend(primvar_lines("        ", "texCoord2f[]",
                               "st", f"[{st}]", "vertex"))
    lines.append(f"        rel material:binding = <{mat_path}>")
    lines.append("    }")
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


USAGE = ("usage: bake_texture.py <scene-file> "
         "[--geometry NAME] [--size N] [--time T] [--wrap] "
         "[-o out.glb|out.usda] [--png out.png]")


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
    base = os.path.splitext(os.path.basename(scene))[0]
    out = opt_value("-o") or os.path.join(
        ROOT, "build",
        f"{base}_{geo[0] or 'unnamed'}_baked.glb")
    if not (out.endswith(".glb") or out.endswith(".usda")):
        print(f"error: output must end in .glb or .usda: "
              f"{out}\n{USAGE}", file=sys.stderr)
        return 2
    png_out = opt_value("--png") or os.path.splitext(out)[0] \
        + ".png"
    stem = os.path.splitext(png_out)[0]
    try:
        channels, stats = bake_channels(
            geo, size, wrap="--wrap" in rest)
        png = encode_png(size, size, channels["base"])
        mr_png = (encode_png(size, size,
                             channels["metallic_roughness"])
                  if channels["metallic_roughness"] is not None
                  else None)
        em_png = (encode_png(size, size, channels["emissive"])
                  if channels["emissive"] is not None else None)
        notes = []
        if out.endswith(".usda"):
            # asset paths relative to the USDA file, so the
            # USDA + PNGs move together as one asset
            out_dir = os.path.dirname(os.path.abspath(out))

            def asset(path):
                return os.path.relpath(
                    os.path.abspath(path),
                    out_dir).replace(os.sep, "/")

            payload = build_baked_usda(
                geo, asset(png_out),
                source_name=os.path.basename(scene),
                roughness_file=(asset(stem + "_roughness.png")
                                if mr_png is not None
                                else None),
                emissive_file=(asset(stem + "_emissive.png")
                               if em_png is not None
                               else None)).encode()
        else:
            gltf, bin_data, notes = build_baked_glb(
                geo, png, source_name=os.path.basename(scene),
                metallic_roughness_png=mr_png,
                emissive_png=em_png)
            payload = pack_glb(gltf, bin_data)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    extra_pngs = []
    if mr_png is not None:
        extra_pngs.append((stem + "_roughness.png", mr_png))
    if em_png is not None:
        extra_pngs.append((stem + "_emissive.png", em_png))
    try:
        with open(out, "wb") as f:
            f.write(payload)
        with open(png_out, "wb") as f:
            f.write(png)
        for path, data in extra_pngs:
            with open(path, "wb") as f:
                f.write(data)
    except OSError as e:
        print(f"error: cannot write output: {e}",
              file=sys.stderr)
        return 1
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
    baked = [label for label, flag in
             (("roughness", stats["roughness_baked"]),
              ("emissive", stats["emissive_baked"])) if flag]
    print(f"baked {geo[0]!r}: {stats['materials_before']} "
          f"materials -> 1, {stats['faces']} faces"
          + (f" ({stats['skipped_faces']} unmaterialed skipped)"
             if stats["skipped_faces"] else "")
          + f", texture {size}x{size} "
          f"({stats['coverage'] * 100:.1f}% painted, "
          f"{len(png)} bytes PNG)"
          + (f", {'+'.join(baked)} channel"
             f"{'s' if len(baked) > 1 else ''} baked"
             if baked else "")
          + f", wrote {out} "
          f"({os.path.getsize(out)} bytes) + {png_out}"
          + "".join(f" + {path}" for path, _ in extra_pngs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
