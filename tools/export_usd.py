#!/usr/bin/env python3
"""Export evaluated instances and geometry to USD (USDA text).

Usage: export_usd.py <scene-file> [-o out.usda] [--time T]
                     [--frames N --dt D]

The scene is built and run exactly like the preview tools; the
numeric instance output (the source of truth) is then written as
USDA text. Mapping (see DESIGN.md "USDエクスポート (v0.9)"):

  /World                     Xform, defaultPrim
  /World/<shape>             Scope grouping instances by shape name
  /World/<shape>/inst_<n>    Xform with xformOp:transform (matrix4d)
  .../inst_<n>/cube          Cube, size = 1 (unit box -0.5..0.5),
                             primvars:displayColor from the shape name

Geometry values (v0.12) become Mesh prims under /World:
  /World/<name>              Mesh with points, faceVertexCounts (all
                             3), faceVertexIndices, displayColor,
                             subdivisionScheme = "none"
With --frames, points become timeSamples (topology -- vertex/face
counts and indices -- must be identical across frames).

Per-instance full matrices are used instead of UsdGeomPointInstancer
because our mat4 may contain shear or rotation * non-uniform scale,
which does not decompose losslessly into position/orientation/scale.

With --frames N --dt D the scene is evaluated N times and each
instance's transform becomes timeSamples at timeCodes 0..N-1 with
timeCodesPerSecond = 1/D (timeCode 0 is scene time --time, default
0). Instance count and shape sequence must be identical across
frames; otherwise export fails rather than guessing identities.

No USD library is used: this is text generation only, so "opens in a
real renderer" is not verified here (see DESIGN.md).
"""
import colorsys
import hashlib
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Base colors (RGB 0-255) for known shape names; others get a hashed
# hue. Mirrors tools/preview_iso.py so USD and preview agree; kept as
# a local copy so the exporter does not depend on preview internals.
PALETTE = {
    "seat": (196, 132, 74),
    "leg": (146, 96, 52),
    "back_post": (146, 96, 52),
    "back_slat": (176, 116, 64),
    "stretcher": (126, 84, 46),
    "desk_top": (180, 140, 96),
    "desk_leg": (110, 110, 118),
    "desk_drawer": (160, 120, 84),
    "floor": (150, 150, 158),
    "whiteboard": (235, 238, 240),
    "roof": (120, 90, 80),
    "pillar": (170, 170, 180),
    "tread": (196, 150, 96),
    "riser": (160, 116, 72),
    "stringer": (110, 78, 50),
    "handrail": (70, 74, 84),
    "baluster": (130, 134, 144),
    "center_pole": (90, 92, 102),
    "landing": (176, 132, 88),
    "frame": (110, 114, 124),
    "rod": (70, 74, 84),
    "bob": (206, 164, 76),
    # geometry example names, mirroring tools/preview_geometry.py
    "vase": (176, 116, 64),
    "vase_tall": (150, 100, 130),
    "vase_squat": (110, 140, 110),
    "ring": (206, 164, 76),
    "column": (170, 170, 180),
    "tower": (150, 120, 90),
    "pedestal": (130, 130, 140),
    "sphere": (196, 132, 74),
}


def shape_color(name):
    if name in PALETTE:
        return PALETTE[name]
    if name is None:
        return (160, 160, 170)
    h = int(hashlib.md5(name.encode()).hexdigest()[:6], 16) / 0xFFFFFF
    r, g, b = colorsys.hls_to_rgb(h, 0.58, 0.45)
    return (int(r * 255), int(g * 255), int(b * 255))


def sanitize_prim_name(name):
    """Shape name -> USD prim name.

    Shape names may contain letters, digits, '_', '.', '-' (checker
    rule); USD prim names are identifiers ([A-Za-z_][A-Za-z0-9_]*).
    Replace anything else with '_', prefix '_' if it would start
    with a digit. Unnamed instances group under "unnamed".
    Collisions between distinct shape names are resolved by the
    caller with numeric suffixes.
    """
    if name is None:
        return "unnamed"
    s = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not s or s[0].isdigit():
        s = "_" + s
    return s


def group_prim_names(shape_names):
    """Map each distinct shape name (first-appearance order) to a
    unique prim name, suffixing _2, _3, ... on sanitize collisions."""
    result = {}
    used = set()
    for name in shape_names:
        if name in result:
            continue
        base = sanitize_prim_name(name)
        prim = base
        n = 2
        while prim in used:
            prim = f"{base}_{n}"
            n += 1
        used.add(prim)
        result[name] = prim
    return result


def fmt(x):
    if x == 0:
        x = 0.0  # normalize -0
    return "%.9g" % x


def fmt_matrix(m):
    """Column-major mat4 (ours) -> USDA matrix4d literal.

    USD transforms are row-vector convention (p' = p * M, translation
    in the last row); ours are column-vector (p' = M * p, translation
    in m[12..14]). The USD matrix is therefore the transpose: USDA
    row i is our column i.
    """
    rows = []
    for i in range(4):
        rows.append("(" + ", ".join(fmt(m[i * 4 + j]) for j in range(4))
                    + ")")
    return "(" + ", ".join(rows) + ")"


def build_usda(frames, dt=None, source_name=None):
    """frames: list of {"instances": [(shape_name|None, m16)],
    "geometries": [(name|None, verts, faces)]}.
    dt is required iff len(frames) > 1. Returns USDA text."""
    animated = len(frames) > 1
    if animated:
        first = [name for name, _ in frames[0]["instances"]]
        for i, frame in enumerate(frames[1:], 1):
            names = [name for name, _ in frame["instances"]]
            if names != first:
                raise ValueError(
                    f"frame {i} has a different instance count/shape "
                    f"sequence than frame 0 ({len(names)} vs "
                    f"{len(first)} instances); timeSamples need a "
                    f"stable instance identity across frames")
        first_g = [(name, len(verts), faces)
                   for name, verts, faces in frames[0]["geometries"]]
        for i, frame in enumerate(frames[1:], 1):
            got = [(name, len(verts), faces)
                   for name, verts, faces in frame["geometries"]]
            if got != first_g:
                raise ValueError(
                    f"frame {i} has different geometry topology "
                    f"than frame 0; points timeSamples need stable "
                    f"vertex/face counts and indices across frames")

    # Group instance indices by shape name, first-appearance order;
    # order within a group follows the numeric output order.
    shape_order = []
    groups = {}
    for idx, (name, _m) in enumerate(frames[0]["instances"]):
        if name not in groups:
            groups[name] = []
            shape_order.append(name)
        groups[name].append(idx)
    prim_names = group_prim_names(shape_order)

    lines = ["#usda 1.0", "("]
    lines.append('    defaultPrim = "World"')
    lines.append("    metersPerUnit = 1")
    lines.append('    upAxis = "Y"')
    if animated:
        lines.append("    startTimeCode = 0")
        lines.append(f"    endTimeCode = {len(frames) - 1}")
        lines.append(f"    timeCodesPerSecond = {fmt(1.0 / dt)}")
    lines.append(")")
    lines.append("")
    if source_name:
        lines.append(f"# Generated by llvm-dcc tools/export_usd.py "
                     f"from {source_name}")
        lines.append("# Numeric instance output is the source of "
                     "truth; this is a view of it.")
        lines.append("")
    lines.append('def Xform "World"')
    lines.append("{")
    for name in shape_order:
        prim = prim_names[name]
        r, g, b = shape_color(name)
        color = f"({fmt(r / 255)}, {fmt(g / 255)}, {fmt(b / 255)})"
        lines.append(f'    def Scope "{prim}"')
        lines.append("    {")
        for n, idx in enumerate(groups[name]):
            lines.append(f'        def Xform "inst_{n}"')
            lines.append("        {")
            if animated:
                samples = ", ".join(
                    f"{f}: {fmt_matrix(frames[f]['instances'][idx][1])}"
                    for f in range(len(frames)))
                lines.append(
                    f"            matrix4d xformOp:transform.timeSamples "
                    f"= {{ {samples} }}")
            else:
                lines.append(
                    f"            matrix4d xformOp:transform = "
                    f"{fmt_matrix(frames[0]['instances'][idx][1])}")
            lines.append('            uniform token[] xformOpOrder = '
                         '["xformOp:transform"]')
            lines.append("")
            lines.append('            def Cube "cube"')
            lines.append("            {")
            lines.append(
                f"                color3f[] primvars:displayColor = "
                f"[{color}]")
            lines.append(
                '                uniform token '
                'primvars:displayColor:interpolation = "constant"')
            lines.append("                double size = 1")
            lines.append("            }")
            lines.append("        }")
        lines.append("    }")
    # Geometry values as Mesh prims (v0.12). Prim names share the
    # /World namespace with the shape Scopes above, so collisions
    # (a geometry named like a shape) get numeric suffixes too.
    geo_names = group_prim_names(
        [name for name, _v, _f in frames[0]["geometries"]])
    used_prims = set(prim_names.values())
    for gi, (name, verts, faces) in enumerate(frames[0]["geometries"]):
        prim = geo_names[name]
        if prim in used_prims:
            n = 2
            while f"{prim}_{n}" in used_prims:
                n += 1
            prim = f"{prim}_{n}"
        used_prims.add(prim)
        r, g, b = shape_color(name)
        color = f"({fmt(r / 255)}, {fmt(g / 255)}, {fmt(b / 255)})"
        lines.append(f'    def Mesh "{prim}"')
        lines.append("    {")
        lines.append('        uniform token subdivisionScheme = "none"')
        counts = ", ".join("3" for _ in faces)
        lines.append(f"        int[] faceVertexCounts = [{counts}]")
        indices = ", ".join(str(i) for face in faces for i in face)
        lines.append(f"        int[] faceVertexIndices = [{indices}]")
        if animated:
            samples = ", ".join(
                f"{f}: [" + ", ".join(
                    "(" + ", ".join(fmt(c) for c in v) + ")"
                    for v in frames[f]["geometries"][gi][1]) + "]"
                for f in range(len(frames)))
            lines.append(
                f"        point3f[] points.timeSamples = "
                f"{{ {samples} }}")
        else:
            points = ", ".join(
                "(" + ", ".join(fmt(c) for c in v) + ")" for v in verts)
            lines.append(f"        point3f[] points = [{points}]")
        lines.append(
            f"        color3f[] primvars:displayColor = [{color}]")
        lines.append(
            '        uniform token '
            'primvars:displayColor:interpolation = "constant"')
        lines.append("    }")
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def run_scene(scene, frames, dt, t0):
    """Build the scene and evaluate it; returns list of frames, each
    {"instances": [...], "geometries": [...]}. Raises SystemExit
    on failure
    (including scene assert failures: exporting a scene that failed
    its own verification would silently bless bad geometry)."""
    exe = os.path.join(ROOT, "build", "export_usd_scene")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "dcc.py"),
                        "build", scene, "-o", exe],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        raise SystemExit(1)
    args = [exe, "--time", str(t0)]
    if frames > 1:
        args += ["--frames", str(frames), "--dt", str(dt)]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout, r.stderr, file=sys.stderr)
        print("error: scene evaluation failed (assert failure?); "
              "not exporting", file=sys.stderr)
        raise SystemExit(1)
    per_frame = []
    current = None
    if frames == 1:
        current = {"instances": [], "geometries": []}
        per_frame.append(current)
    geo = None
    for line in r.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "frame":
            current = {"instances": [], "geometries": []}
            per_frame.append(current)
            geo = None
        elif parts[0] == "geometry" and current is not None:
            name = None if parts[1] == "(none)" else parts[1]
            geo = (name, [], [])
            current["geometries"].append(geo)
        elif parts[0] == "vertex" and geo is not None:
            geo[1].append(tuple(float(x) for x in parts[1:4]))
        elif parts[0] == "face" and geo is not None:
            geo[2].append(tuple(int(x) for x in parts[1:4]))
        elif parts[0] == "instance" and current is not None:
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            current["instances"].append(
                (name, [float(x) for x in rest]))
    if len(per_frame) != frames:
        print(f"expected {frames} frames, got {len(per_frame)}",
              file=sys.stderr)
        raise SystemExit(1)
    return per_frame


USAGE = ("usage: export_usd.py <scene-file> [-o out.usda] [--time T] "
         "[--frames N --dt D]")


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(USAGE, file=sys.stderr)
        return 0 if len(argv) >= 2 else 2
    scene = argv[1]
    if not os.path.exists(scene):
        print(f"error: scene file not found: {scene}", file=sys.stderr)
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

    known = {"-o", "--time", "--frames", "--dt"}
    for tok in rest:
        if tok.startswith("-") and tok not in known:
            print(f"error: unknown option {tok}\n{USAGE}",
                  file=sys.stderr)
            return 2
    try:
        frames = int(opt_value("--frames") or 1)
        dt = float(opt_value("--dt")) if opt_value("--dt") else None
        t0 = float(opt_value("--time") or 0.0)
    except ValueError:
        print(f"error: --frames/--dt/--time need numeric values\n"
              f"{USAGE}", file=sys.stderr)
        return 2
    if frames < 1:
        print("error: --frames must be >= 1", file=sys.stderr)
        return 2
    if frames > 1 and (dt is None or dt <= 0):
        print("error: --frames > 1 needs --dt > 0 (it defines "
              "timeCodesPerSecond)", file=sys.stderr)
        return 2
    out = opt_value("-o")
    if out is None:
        base = os.path.splitext(os.path.basename(scene))[0]
        out = os.path.join(ROOT, "build", base + ".usda")

    per_frame = run_scene(scene, frames, dt, t0)
    if not per_frame[0]["instances"] and not per_frame[0]["geometries"]:
        print("warning: scene emitted no instances or geometry; "
              "writing an empty stage", file=sys.stderr)
    try:
        text = build_usda(per_frame, dt=dt,
                          source_name=os.path.basename(scene))
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        with open(out, "w") as f:
            f.write(text)
    except OSError as e:
        print(f"error: cannot write {out}: {e}", file=sys.stderr)
        return 1
    shapes = sorted({n for n, _ in per_frame[0]["instances"] if n})
    geos = per_frame[0]["geometries"]
    print(f"wrote {out} ({len(per_frame[0]['instances'])} instances, "
          f"{len(geos)} geometries"
          + (f", {frames} frames" if frames > 1 else "")
          + f", shapes: {', '.join(shapes)})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
