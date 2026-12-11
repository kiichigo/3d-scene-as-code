#!/usr/bin/env python3
"""Scene view notes: recommended camera / sun / sky (v1.23).

A scene declares its presentation intent with reserved note keys
(SPEC "view notes"); the numeric output carries them as ordinary
note lines, and view tools (render.py, preview_iso.py) parse them
here.  The keys are:

    note "view.camera" "azimuth=30 elevation=19 distance=36 target=0,2.5,0";
    note "view.sun" "azimuth=-55 elevation=32 color=1.25,1.0,0.78 ambient=0.32,0.38,0.5";
    note "view.sky" "top=0.3,0.45,0.7 bottom=0.72,0.74,0.76";

Fields are space-separated name=value pairs; every field is
optional but a note must carry at least one.  Angles are degrees.
Camera azimuth/elevation follow render.py's convention (azimuth 0
looks from +Z toward the target, positive azimuth moves the eye
toward +X; elevation is the eye height angle).  Sun azimuth /
elevation give the direction TO the sun in the same convention.
Colors are linear RGB.  `ambient` is the hemisphere sky color,
`ground` the hemisphere ground color.

Parsing is strict on purpose: an unknown view.* key, an unknown
field, a malformed number or an out-of-range value raises
ValueError instead of being silently ignored -- a misspelled
presentation note that does nothing is exactly the friction this
convention exists to remove (experiment 13).  Notes with a target
(provenance path) are not view notes and are ignored here, as are
all non-view keys.
"""
import math
import re

# field name -> kind: "float" or "vec3" (comma triple)
_FIELDS = {
    "view.camera": {
        "azimuth": "float",
        "elevation": "float",
        "distance": "float",
        "target": "vec3",
        "fov": "float",
    },
    "view.sun": {
        "azimuth": "float",
        "elevation": "float",
        "color": "vec3",
        "ambient": "vec3",
        "ground": "vec3",
    },
    "view.sky": {
        "top": "vec3",
        "bottom": "vec3",
    },
}

# note line: note [target] key "text"  (text backslash-escaped)
_NOTE_RE = re.compile(
    r'^note\s+(?:(\S+)\s+)?(\S+)\s+"((?:\\.|[^"\\])*)"\s*$')


def _unescape(text):
    return text.replace('\\"', '"').replace("\\\\", "\\")


def _parse_fields(key, text):
    spec = _FIELDS[key]
    out = {}
    for token in text.split():
        if "=" not in token:
            raise ValueError(
                f"{key} note: expected name=value field, got "
                f"{token!r} (fields: {', '.join(sorted(spec))})")
        name, _, raw = token.partition("=")
        if name not in spec:
            raise ValueError(
                f"{key} note: unknown field {name!r} "
                f"(fields: {', '.join(sorted(spec))})")
        if name in out:
            raise ValueError(f"{key} note: duplicate field {name!r}")
        try:
            if spec[name] == "vec3":
                parts = raw.split(",")
                if len(parts) != 3:
                    raise ValueError
                value = tuple(float(p) for p in parts)
            else:
                value = float(raw)
        except ValueError:
            kind = "x,y,z triple" if spec[name] == "vec3" else "number"
            raise ValueError(
                f"{key} note: field {name} expects a {kind}, "
                f"got {raw!r}") from None
        flat = value if isinstance(value, tuple) else (value,)
        if not all(math.isfinite(v) for v in flat):
            raise ValueError(
                f"{key} note: field {name} must be finite, "
                f"got {raw!r}")
        out[name] = value
    if not out:
        raise ValueError(f"{key} note: no fields "
                         f"(fields: {', '.join(sorted(spec))})")
    _validate(key, out)
    return out


def _validate(key, f):
    def bad(field, why):
        raise ValueError(f"{key} note: {field} {why}, "
                         f"got {f[field]!r}")

    if "elevation" in f and not -90.0 <= f["elevation"] <= 90.0:
        bad("elevation", "must be in [-90, 90] degrees")
    if key == "view.camera":
        if "distance" in f and f["distance"] <= 0:
            bad("distance", "must be > 0")
        if "fov" in f and not 0.0 < f["fov"] < 180.0:
            bad("fov", "must be in (0, 180) degrees")
    for field in ("color", "ambient", "ground", "top", "bottom"):
        if field in f and any(v < 0 for v in f[field]):
            bad(field, "is a linear RGB color, components >= 0")


def parse_view_notes(text):
    """View notes from scene numeric output text.

    Returns {"camera": {...}, "sun": {...}, "sky": {...}} with
    only the declared notes present ({} when the scene declares
    none).  Raises ValueError on a malformed reserved note."""
    view = {}
    for line in text.splitlines():
        m = _NOTE_RE.match(line.strip())
        if not m:
            continue
        target, key, raw_text = m.groups()
        if target is not None or not key.startswith("view."):
            continue
        if key not in _FIELDS:
            raise ValueError(
                f"unknown view note {key!r} (reserved keys: "
                f"{', '.join(sorted(_FIELDS))})")
        # the language rejects duplicate (target, key) notes at
        # compile time, but a note in a for body (or evaluated
        # per frame) repeats in the output: identical repeats
        # fold, conflicting ones are an error
        name = key[len("view."):]
        fields = _parse_fields(key, _unescape(raw_text))
        if name in view and view[name] != fields:
            raise ValueError(f"conflicting {key} notes")
        view[name] = fields
    return view


def sun_direction(sun):
    """Unit direction TO the sun from a view.sun field dict, or
    None when azimuth/elevation are not both declared.  Same
    convention as the render camera: azimuth 0 is +Z, positive
    azimuth toward +X, elevation up."""
    if "azimuth" not in sun or "elevation" not in sun:
        return None
    az = math.radians(sun["azimuth"])
    el = math.radians(sun["elevation"])
    return (math.cos(el) * math.sin(az), math.sin(el),
            math.cos(el) * math.cos(az))
