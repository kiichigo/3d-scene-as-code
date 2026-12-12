#!/usr/bin/env python3
"""Material shader generation (v1.21, feasibility spike).

The procedural materials in lib/procedural.scene are position ->
color expressions evaluated at generation time, once per element
center. This module generates the same expression as a WGSL
fragment-shader function so the playground's WebGPU preview can
evaluate it per fragment instead: the element size stops being
the texel size, and an existing part set can be recolored after
the fact by designating a provenance-path prefix (the numeric
output itself is unchanged; the shader is a view, like the rest
of the playground).

v1.21 was a one-pattern spike (wood grain); v1.35 made the
designation a scene-side note convention (SPEC "material.shader
note") with a second pattern (stone: fbm mottle with dark
veins, lib/procedural.scene stone_factor) and multiple
designations per scene. The seam is the same one the spike
found, and it turns out to be
exact where it matters: hash01 is integer mixing, so the WGSL
u32 arithmetic reproduces the runtime C hash bit for bit, and
the noise / fbm / wood arithmetic on top is plain f32 math whose
rounding may differ in the last ulp from the native evaluation.
At an element center the shader color therefore equals the
generation-time material color (tests/test_material_shader.py
pins the Python mirror below against the scene's numeric output,
and the template's JS mirror against the same values; the WGSL
itself is not executed here -- no browser / WGSL validator in
the VM, same limitation as v0.79).

Because the pattern is a 3D position function, no UVs are
involved and triplanar projection is not needed for this path:
triplanar is a way to sample a 2D texture on an un-UV'd mesh,
while a volumetric pattern has no seams to hide on any
orientation. Triplanar only returns if texture sampling without
UVs is wanted (DESIGN v1.21).

Usage from playground.py:
  --material-shader wood:prefix=shader/planks,freq=6,seed=3,\
      dark=0.16/0.09/0.045,light=0.42/0.27/0.14
Colors are linear RGB, matching the material values in the
numeric output. freq is rings per metre across X, as in
wood_factor.
"""
import math

# The hash constants are shared verbatim with runtime/runtime.c
# (rt_hash_mix / rt_hash_cell) and the template's JS mirror.
HASH_CONSTANTS = (0x7FEB352D, 0x846CA68B, 0x9E3779B9,
                  0x85EBCA6B, 0xC2B2AE35, 0x27D4EB2F)

KINDS = ("wood", "stone")

# Per-kind defaults. A designation config is a plain dict:
# {kind, prefix (path prefix or None), shape (shape name or
# None), freq (wood) / scale (stone), seed, dark, light}.
# Exactly one of prefix / shape is set.
DEFAULTS = {
    "wood": {"freq": 6.0, "seed": 3.0,
             "dark": (0.16, 0.09, 0.045),
             "light": (0.42, 0.27, 0.14)},
    "stone": {"scale": 2.5, "seed": 5.0,
              "dark": (0.08, 0.08, 0.09),
              "light": (0.55, 0.54, 0.52)},
}

# field name -> kind it belongs to (None = both kinds)
_FIELDS = {"shape": None, "prefix": None, "seed": None,
           "dark": None, "light": None,
           "freq": "wood", "scale": "stone"}


def _finish_cfg(cfg, where):
    """Validate a designation config in place; raises
    ValueError with a readable message."""
    if bool(cfg.get("prefix")) == bool(cfg.get("shape")):
        raise ValueError(
            f"{where}: designate exactly one of prefix=<path> "
            f"or shape=<name>")
    rate = "freq" if cfg["kind"] == "wood" else "scale"
    if not math.isfinite(cfg[rate]) or cfg[rate] <= 0:
        raise ValueError(f"{where}: {rate} must be > 0")
    if not math.isfinite(cfg["seed"]):
        raise ValueError(f"{where}: seed must be finite")
    for field in ("dark", "light"):
        if (len(cfg[field]) != 3
                or not all(math.isfinite(c) and c >= 0
                           for c in cfg[field])):
            raise ValueError(
                f"{where}: {field} is a linear RGB color, "
                f"components >= 0")
    return cfg


def _apply_field(cfg, key, value, where, color_sep):
    if key not in _FIELDS:
        raise ValueError(
            f"{where}: unknown field {key!r} "
            f"(fields: {', '.join(sorted(_FIELDS))})")
    owner = _FIELDS[key]
    if owner is not None and owner != cfg["kind"]:
        raise ValueError(
            f"{where}: field {key!r} belongs to kind={owner}, "
            f"not kind={cfg['kind']}")
    if key in ("prefix", "shape"):
        if not value:
            raise ValueError(f"{where}: {key} is empty")
        cfg[key] = value
    elif key in ("dark", "light"):
        comps = value.split(color_sep)
        if len(comps) != 3:
            raise ValueError(
                f"{where}: {key} must be "
                f"r{color_sep}g{color_sep}b: {value!r}")
        try:
            cfg[key] = tuple(float(c) for c in comps)
        except ValueError:
            raise ValueError(
                f"{where}: {key} is not numeric: "
                f"{value!r}") from None
    else:
        try:
            cfg[key] = float(value)
        except ValueError:
            raise ValueError(
                f"{where}: {key} is not a number: "
                f"{value!r}") from None


def _new_cfg(kind):
    cfg = {"kind": kind, "prefix": None, "shape": None}
    cfg.update(DEFAULTS[kind])
    return cfg


def parse_spec(spec):
    """Parse a --material-shader flag spec:
    'wood:prefix=<path>,freq=<f>,seed=<f>,dark=<r/g/b>,
    light=<r/g/b>' or 'stone:shape=<name>,scale=<f>,...'.
    Raises ValueError with a readable message."""
    if not spec or ":" not in spec:
        raise ValueError(
            "material shader spec must look like "
            "'wood:prefix=<path>,freq=<f>,seed=<f>,"
            "dark=<r/g/b>,light=<r/g/b>' or "
            "'stone:shape=<name>,scale=<f>,...'")
    kind, _, rest = spec.partition(":")
    if kind not in KINDS:
        raise ValueError(
            f"unknown material shader kind: {kind!r} "
            f"(kinds: {', '.join(KINDS)})")
    cfg = _new_cfg(kind)
    for part in rest.split(","):
        if not part:
            continue
        key, eq, value = part.partition("=")
        if not eq:
            raise ValueError(
                f"material shader option without '=': {part!r}")
        _apply_field(cfg, key, value, "material shader", "/")
    return _finish_cfg(cfg, "material shader")


# note line: note [target] key "text" (text backslash-escaped),
# same shape tools/view_notes.py parses.
import re as _re
_NOTE_RE = _re.compile(
    r'^note\s+(?:(\S+)\s+)?(\S+)\s+"((?:\\.|[^"\\])*)"\s*$')


def parse_material_notes(text):
    """Material-shader designations from scene numeric output.

    Reserved key material.shader (or material.shader.<label>
    for several untargeted designations). A targeted note's
    target is the provenance-path prefix; an untargeted note
    must carry shape=<name>. Fields are space-separated
    name=value pairs with comma-triple colors, kind= required.
    Returns a list of configs in note order ([] when the scene
    declares none). Strict like view notes: unknown
    material.* keys, unknown fields, malformed values and
    conflicting repeats raise ValueError; identical repeats
    (for body / frame rows) fold."""
    cfgs = []
    for line in text.splitlines():
        m = _NOTE_RE.match(line.strip())
        if not m:
            continue
        target, key, raw = m.groups()
        if not key.startswith("material."):
            continue
        if key != "material.shader" and not (
                key.startswith("material.shader.")
                and len(key) > len("material.shader.")):
            raise ValueError(
                f"unknown material note {key!r} (reserved keys: "
                f"material.shader, material.shader.<label>)")
        body = raw.replace('\\"', '"').replace("\\\\", "\\")
        fields = {}
        for token in body.split():
            name, eq, value = token.partition("=")
            if not eq:
                raise ValueError(
                    f"{key} note: expected name=value field, "
                    f"got {token!r}")
            if name in fields:
                raise ValueError(
                    f"{key} note: duplicate field {name!r}")
            fields[name] = value
        kind = fields.pop("kind", None)
        if kind is None:
            raise ValueError(
                f"{key} note: kind= is required "
                f"(kinds: {', '.join(KINDS)})")
        if kind not in KINDS:
            raise ValueError(
                f"{key} note: unknown kind {kind!r} "
                f"(kinds: {', '.join(KINDS)})")
        if target is not None and "shape" in fields:
            raise ValueError(
                f"{key} note: target {target!r} already "
                f"designates a path prefix; shape= belongs to "
                f"the untargeted form")
        if target is not None and "prefix" in fields:
            raise ValueError(
                f"{key} note: prefix= repeats the note target; "
                f"write the path as the target")
        cfg = _new_cfg(kind)
        if target is not None:
            cfg["prefix"] = target
        for name, value in fields.items():
            _apply_field(cfg, name, value, f"{key} note", ",")
        _finish_cfg(cfg, f"{key} note")
        if cfg in cfgs:
            continue
        for other in cfgs:
            if (other["prefix"] is not None
                    and other["prefix"] == cfg["prefix"]) or (
                    other["shape"] is not None
                    and other["shape"] == cfg["shape"]):
                raise ValueError(
                    f"conflicting {key} notes for "
                    f"{cfg['prefix'] or cfg['shape']!r}")
        cfgs.append(cfg)
    return cfgs


def _f32(x):
    """Format a float as a WGSL f32 literal that round-trips."""
    s = repr(float(x))
    if "e" in s or "E" in s:
        s = f"{float(x):.9g}"
    if "." not in s:
        s += ".0"
    return s


_COMMON_WGSL = """fn ms_hash_mix(h_in: u32) -> u32 {{
  var h = h_in;
  h ^= h >> 16u;
  h *= 0x7feb352du;
  h ^= h >> 15u;
  h *= 0x846ca68bu;
  h ^= h >> 16u;
  return h;
}}
fn ms_lattice(v: f32) -> i32 {{
  return i32(clamp(floor(v), -1073741824.0, 1073741824.0));
}}
fn ms_hash_cell(ix: i32, iy: i32, iz: i32, seed: i32) -> f32 {{
  var h = bitcast<u32>(seed) * 0x9e3779b9u;
  h ^= bitcast<u32>(ix) * 0x85ebca6bu;
  h = ms_hash_mix(h);
  h ^= bitcast<u32>(iy) * 0xc2b2ae35u;
  h = ms_hash_mix(h);
  h ^= bitcast<u32>(iz) * 0x27d4eb2fu;
  h = ms_hash_mix(h);
  return f32(h >> 8u) * (1.0 / 16777216.0);
}}
fn ms_seed(seed: f32) -> i32 {{
  return i32(clamp(floor(seed + 0.5),
                   -1073741824.0, 1073741824.0));
}}
fn ms_smooth01(t: f32) -> f32 {{ return t * t * (3.0 - 2.0 * t); }}
fn ms_noise(p: vec3<f32>, seed: f32) -> f32 {{
  let ix = ms_lattice(p.x);
  let iy = ms_lattice(p.y);
  let iz = ms_lattice(p.z);
  let s = ms_seed(seed);
  let fx = ms_smooth01(p.x - f32(ix));
  let fy = ms_smooth01(p.y - f32(iy));
  let fz = ms_smooth01(p.z - f32(iz));
  let c000 = ms_hash_cell(ix, iy, iz, s);
  let c100 = ms_hash_cell(ix + 1, iy, iz, s);
  let c010 = ms_hash_cell(ix, iy + 1, iz, s);
  let c110 = ms_hash_cell(ix + 1, iy + 1, iz, s);
  let c001 = ms_hash_cell(ix, iy, iz + 1, s);
  let c101 = ms_hash_cell(ix + 1, iy, iz + 1, s);
  let c011 = ms_hash_cell(ix, iy + 1, iz + 1, s);
  let c111 = ms_hash_cell(ix + 1, iy + 1, iz + 1, s);
  let x00 = c000 + (c100 - c000) * fx;
  let x10 = c010 + (c110 - c010) * fx;
  let x01 = c001 + (c101 - c001) * fx;
  let x11 = c011 + (c111 - c011) * fx;
  let y0 = x00 + (x10 - x00) * fy;
  let y1 = x01 + (x11 - x01) * fy;
  return y0 + (y1 - y0) * fz;
}}
fn ms_fbm(p: vec3<f32>, seed: f32) -> f32 {{
  let n = ms_noise(p, seed)
    + 0.5 * ms_noise(p * 2.0, seed + 1.0)
    + 0.25 * ms_noise(p * 4.0, seed + 2.0)
    + 0.125 * ms_noise(p * 8.0, seed + 3.0);
  return n / 1.875;
}}
"""


def _color_fn_wgsl(index, cfg):
    """One designation's position -> color function,
    ms_color_<index>(p). Mirrors lib/procedural.scene
    wood_factor / stone_factor over fbm_f32 and the runtime
    hash01 / noise_f32 exactly (integer hash) / to f32
    rounding (the arithmetic on top)."""
    dark = ", ".join(_f32(c) for c in cfg["dark"])
    light = ", ".join(_f32(c) for c in cfg["light"])
    if cfg["kind"] == "wood":
        body = f"""  let warp = ms_fbm(
    vec3<f32>(p.x * 1.5, p.y * 1.5, p.z * 0.35),
    {_f32(cfg["seed"])});
  let u = p.x * {_f32(cfg["freq"])} + (warp - 0.5) * 1.6;
  let frac = u - floor(u);
  let grain = 1.0 - abs(2.0 * frac - 1.0);"""
        factor = "grain"
    else:
        body = f"""  let m = ms_fbm(p * {_f32(cfg["scale"])},
    {_f32(cfg["seed"])});
  let vein = pow(1.0 - abs(2.0 * m - 1.0), 8.0);
  let grain = clamp(0.2 + 0.8 * m - 0.45 * vein, 0.0, 1.0);"""
        factor = "grain"
    return f"""fn ms_color_{index}(p: vec3<f32>) -> vec3<f32> {{
{body}
  let dark = vec3<f32>({dark});
  let light = vec3<f32>({light});
  return dark * (1.0 - {factor}) + light * {factor};
}}
"""


def material_wgsl(cfgs):
    """WGSL for a list of designations: the shared hash/noise
    helpers, one ms_color_<n> per designation (1-based, in
    list order), and the ms_material_color(id, p) dispatcher
    the fragment shader calls with the vertex shader_id.
    Constants are baked in. An empty list yields the stub."""
    if not cfgs:
        return STUB_WGSL
    parts = ["""/* Material shaders (v1.21 wood, v1.35 stone + scene-side
 * designation): position -> color functions generated by
 * tools/wasm/material_shader.py from lib/procedural.scene
 * wood_factor / stone_factor over fbm_f32 and the runtime
 * hash01 / noise_f32. The integer lattice hash is identical
 * to runtime/runtime.c, so at an element center a designation
 * returns the generation-time material color (f32 rounding
 * aside). shader_id 0 = no designation (vertex color). */""",
             _COMMON_WGSL]
    for i, cfg in enumerate(cfgs, 1):
        parts.append(_color_fn_wgsl(i, cfg))
    dispatch = ["fn ms_material_color(id: i32, p: vec3<f32>)"
                " -> vec3<f32> {"]
    for i in range(1, len(cfgs) + 1):
        dispatch.append(
            f"  if (id == {i}) {{ return ms_color_{i}(p); }}")
    dispatch.append("  return vec3<f32>(0.0);")
    dispatch.append("}")
    parts.append("\n".join(dispatch) + "\n")
    return "\n".join(parts)


def wood_wgsl(cfg):
    """Single-designation WGSL (kept for the v1.21 callers)."""
    return material_wgsl([cfg])


STUB_WGSL = """/* No material shader designated for this playground; the
 * fragment shader's shader_id branch is never taken. */
fn ms_material_color(id: i32, p: vec3<f32>) -> vec3<f32> {
  return vec3<f32>(0.0);
}
"""


# ---- Python mirror (comparison rendering + tests) ----
# Same integer hash; arithmetic in float64, so values may differ
# from the f32 evaluations by ~1e-7 relative.

def _hash_mix(h):
    h &= 0xFFFFFFFF
    h ^= h >> 16
    h = (h * 0x7FEB352D) & 0xFFFFFFFF
    h ^= h >> 15
    h = (h * 0x846CA68B) & 0xFFFFFFFF
    h ^= h >> 16
    return h


def _lattice(v):
    if not math.isfinite(v):
        return -1073741824
    return max(-1073741824, min(1073741824, math.floor(v)))


def hash01(p, seed):
    if not all(math.isfinite(c) for c in (*p, seed)):
        return 0.0
    ix, iy, iz = (_lattice(p[0]), _lattice(p[1]), _lattice(p[2]))
    s = _lattice(seed + 0.5)
    h = ((s & 0xFFFFFFFF) * 0x9E3779B9) & 0xFFFFFFFF
    h ^= ((ix & 0xFFFFFFFF) * 0x85EBCA6B) & 0xFFFFFFFF
    h = _hash_mix(h)
    h ^= ((iy & 0xFFFFFFFF) * 0xC2B2AE35) & 0xFFFFFFFF
    h = _hash_mix(h)
    h ^= ((iz & 0xFFFFFFFF) * 0x27D4EB2F) & 0xFFFFFFFF
    h = _hash_mix(h)
    return (h >> 8) / 16777216.0


def _smooth01(t):
    return t * t * (3.0 - 2.0 * t)


def noise_f32(p, seed):
    if not all(math.isfinite(c) for c in (*p, seed)):
        return 0.0
    ix, iy, iz = (_lattice(p[0]), _lattice(p[1]), _lattice(p[2]))
    fx = _smooth01(p[0] - ix)
    fy = _smooth01(p[1] - iy)
    fz = _smooth01(p[2] - iz)

    def cell(dx, dy, dz):
        return hash01((ix + dx, iy + dy, iz + dz), seed)

    x00 = cell(0, 0, 0) + (cell(1, 0, 0) - cell(0, 0, 0)) * fx
    x10 = cell(0, 1, 0) + (cell(1, 1, 0) - cell(0, 1, 0)) * fx
    x01 = cell(0, 0, 1) + (cell(1, 0, 1) - cell(0, 0, 1)) * fx
    x11 = cell(0, 1, 1) + (cell(1, 1, 1) - cell(0, 1, 1)) * fx
    y0 = x00 + (x10 - x00) * fy
    y1 = x01 + (x11 - x01) * fy
    return y0 + (y1 - y0) * fz


def fbm(p, seed):
    n = (noise_f32(p, seed)
         + 0.5 * noise_f32(tuple(c * 2.0 for c in p), seed + 1.0)
         + 0.25 * noise_f32(tuple(c * 4.0 for c in p), seed + 2.0)
         + 0.125 * noise_f32(tuple(c * 8.0 for c in p), seed + 3.0))
    return n / 1.875


def wood_color(p, cfg):
    """Linear RGB of the wood material at position p, mirroring
    ms_wood_color / woodColorJS / wood_factor + color_lerp."""
    warp = fbm((p[0] * 1.5, p[1] * 1.5, p[2] * 0.35), cfg["seed"])
    u = p[0] * cfg["freq"] + (warp - 0.5) * 1.6
    frac = u - math.floor(u)
    grain = 1.0 - abs(2.0 * frac - 1.0)
    return tuple(d * (1.0 - grain) + l * grain
                 for d, l in zip(cfg["dark"], cfg["light"]))


def stone_color(p, cfg):
    """Linear RGB of the stone material at position p,
    mirroring ms_color_<n> for kind=stone / stoneColorJS /
    stone_factor + color_lerp."""
    m = fbm(tuple(c * cfg["scale"] for c in p), cfg["seed"])
    vein = (1.0 - abs(2.0 * m - 1.0)) ** 8.0
    grain = max(0.0, min(1.0, 0.2 + 0.8 * m - 0.45 * vein))
    return tuple(d * (1.0 - grain) + l * grain
                 for d, l in zip(cfg["dark"], cfg["light"]))


def material_color(p, cfg):
    """Linear RGB of a designation at position p, by kind."""
    if cfg["kind"] == "wood":
        return wood_color(p, cfg)
    return stone_color(p, cfg)


def _linear_to_srgb255(c):
    def one(v):
        v = max(0.0, min(1.0, v))
        s = (12.92 * v if v <= 0.0031308
             else 1.055 * v ** (1.0 / 2.4) - 0.055)
        return int(round(max(0.0, min(1.0, s)) * 255))
    return tuple(one(v) for v in c)


def render_comparison_png(path, cfg, width=4.0, depth=3.0,
                          planks=8):
    """Top-down comparison of the same wood floor three ways:
    generation-time at one sample per plank (coarse), generation
    at 24x24 samples per plank (fine), and per-pixel shader
    evaluation (the Python mirror standing in for the fragment
    shader). Returns the path written. PIL is used when present
    (the renderer already depends on it); the panels are plain
    rasterization of wood_color, no scene evaluation."""
    from PIL import Image, ImageDraw

    panel_w, panel_h, gap, label_h = 360, 270, 12, 22
    img = Image.new("RGB", (panel_w * 3 + gap * 4,
                            panel_h + label_h + gap * 2),
                    (24, 26, 30))
    draw = ImageDraw.Draw(img)
    labels = ["generation 1 sample/plank",
              "generation 24x24 samples/plank",
              "shader per fragment (mirror)"]
    plank_w = width / planks
    for panel in range(3):
        ox = gap + panel * (panel_w + gap)
        oy = gap + label_h
        draw.text((ox + 2, gap + 4), labels[panel],
                  fill=(200, 198, 189))
        for py in range(panel_h):
            z = (py / panel_h - 0.5) * depth
            for px in range(panel_w):
                x = (px / panel_w - 0.5) * width
                if panel == 2:
                    sx, sz = x, z
                else:
                    n = 1 if panel == 0 else 24
                    i = min(planks - 1,
                            max(0, int((x + width / 2) / plank_w)))
                    cx = (i - planks / 2) * plank_w
                    # sample at the generation element's center
                    cell_w = plank_w / n
                    cell_d = depth / n
                    sx = cx + (int((x - cx) / cell_w) + 0.5) * cell_w
                    sz = (-depth / 2
                          + (int((z + depth / 2) / cell_d) + 0.5)
                          * cell_d)
                img.putpixel((ox + px, oy + py),
                             _linear_to_srgb255(
                                 wood_color((sx, 0.0, sz), cfg)))
        # plank seams
        for i in range(planks + 1):
            x = ox + int(i / planks * panel_w)
            draw.line([(x, oy), (x, oy + panel_h - 1)],
                      fill=(16, 17, 20))
    img.save(path)
    return path


def preview_wgsl(cfgs):
    """Shared WebGPU vertex transform, procedural materials and lighting."""
    from pathlib import Path
    source = Path(__file__).with_name("preview.wgsl").read_text(encoding="utf8")
    return source.replace("__MATERIAL_SHADER_WGSL__", material_wgsl(cfgs))
