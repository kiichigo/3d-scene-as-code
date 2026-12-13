#!/usr/bin/env python3
"""Browser playground generator (v0.65, WebGPU preview v0.79,
prototype expansion v1.13):
one self-contained HTML file per scene -- the freestanding
wasm32 module (v0.63, base64) plus a host page whose parameter
UI is generated in the browser from the module's own
dcc_param_* metadata (v0.64). Changing a control calls
dcc_set_param + dcc_eval and redraws the numeric output as an
isometric preview (instanced blocks expand bound elements to
their prototype triangles, partial paint included): WebGPU with a depth buffer when available,
Canvas 2D (painter's algorithm, like preview_iso.py's SVG
mode) as fallback. No compiler in the browser, no external
requests: the file works from file:// as-is.

Usage: python3 tools/wasm/playground.py <scene> [-o out.html]
       [--title TITLE] [--no-source]
       [--material-shader wood:prefix=<path>,freq=<f>,seed=<f>,
           dark=<r/g/b>,light=<r/g/b>]
       [--no-material-shader]
Default output: build/<scene>_playground.html

Material shaders (v1.21 wood, v1.35 scene-side designation +
stone): elements under a designated provenance-path prefix (or
with a designated shape name) get their base color recomputed
per fragment in the WebGPU preview from a generated WGSL
position -> color function (tools/wasm/material_shader.py),
instead of the numeric output's flat material color. The
Canvas 2D fallback evaluates the same expression at face
centers. Designations normally come from the scene itself --
material.shader notes, read from a --values-only evaluation at
generation time (SPEC "material.shader note") -- so a scene
that declares them needs no flags. --material-shader
designates one pattern from the command line instead and
overrides the notes; --no-material-shader ignores the notes.
The scene and its numeric output are unchanged either way.
"""
import argparse
import base64
import html
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
WASM_DIR = os.path.join(ROOT, "tools", "wasm")
sys.path.insert(0, WASM_DIR)
import build_wasm  # noqa: E402
import material_shader  # noqa: E402

TEMPLATE = os.path.join(WASM_DIR, "playground_template.html")


def scene_material_shaders(scene_path):
    """Designations declared by the scene's material.shader
    notes, read from a --values-only evaluation (notes are
    literals; default parameters). Raises ValueError on a
    malformed reserved note or a scene that does not
    evaluate."""
    r = subprocess.run(
        [sys.executable, os.path.join(ROOT, "dcc.py"), "run",
         scene_path, "--values-only"],
        capture_output=True, text=True)
    if r.returncode != 0:
        raise ValueError(
            "scene evaluation failed while reading "
            f"material.shader notes:\n{r.stdout}{r.stderr}")
    return material_shader.parse_material_notes(r.stdout)


def generate(scene_path, out_html, title=None, include_source=True,
             material_shader_cfgs=None, direct=False):
    """Build the scene's wasm module and write the playground HTML.
    material_shader_cfgs: None reads the scene's material.shader
    notes, a list designates exactly those (empty = none).
    Returns (html_size, wasm_size)."""
    name = os.path.splitext(os.path.basename(scene_path))[0]
    build_dir = os.path.join(ROOT, "build")
    os.makedirs(build_dir, exist_ok=True)
    artifact = name + (".direct" if direct else "")
    wasm_path = os.path.join(build_dir, artifact + ".wasm")
    build_wasm.build_wasm(
        scene_path, wasm_path, os.path.join(build_dir, "wasm-" + artifact),
        direct=direct)
    with open(wasm_path, "rb") as f:
        wasm = f.read()
    b64 = base64.b64encode(wasm).decode("ascii")
    # wrapped quoted string so the embedded module stays diffable
    # in chunks rather than one multi-hundred-KB line
    chunks = [b64[i:i + 76] for i in range(0, len(b64), 76)]
    b64_js = " +\n  ".join(json.dumps(c) for c in chunks) or '""'
    if include_source:
        with open(scene_path, encoding="utf-8") as f:
            source = html.escape(f.read())
    else:
        source = "(--no-source で省略)"
    with open(TEMPLATE, encoding="utf-8") as f:
        page = f.read()
    if material_shader_cfgs is None:
        material_shader_cfgs = scene_material_shaders(scene_path)
    with open(os.path.join(WASM_DIR, "direct.js"), encoding="utf-8") as f:
        direct_js = f.read() if direct else ""
    replacements = {
        "__DIRECT_JS__": direct_js,
        "__DIRECT_MODE__": json.dumps(direct),
        "__TITLE__": html.escape(
            title or f"{name} — llvm-dcc playground"),
        "__SCENE_NAME__": html.escape(os.path.basename(scene_path)),
        "__SCENE_NAME_JSON__": json.dumps(
            os.path.basename(scene_path)),
        "__WASM_B64__": b64_js,
        "__WASM_SIZE__": f"{len(wasm):,}",
        "__SOURCE__": source,
        "__MATERIAL_SHADERS_JSON__": json.dumps(
            material_shader_cfgs),
        "__PREVIEW_WGSL__": material_shader.preview_wgsl(
            material_shader_cfgs),
    }
    for placeholder, value in replacements.items():
        if placeholder not in page:
            raise RuntimeError(
                f"template placeholder missing: {placeholder}")
        page = page.replace(placeholder, value)
    out_dir = os.path.dirname(os.path.abspath(out_html))
    os.makedirs(out_dir, exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(page)
    return os.path.getsize(out_html), len(wasm)


def main(argv):
    parser = argparse.ArgumentParser(
        description="Generate a single-file browser playground "
                    "for a scene (Wasm module + parameter UI).")
    parser.add_argument("scene", help="scene file (.scene)")
    parser.add_argument("-o", "--output",
                        help="output HTML "
                             "(default build/<scene>_playground.html)")
    parser.add_argument("--direct", action="store_true",
                        help="read instances and meshes via WASM memory callbacks")
    parser.add_argument("--title", help="page title")
    parser.add_argument("--no-source", action="store_true",
                        help="do not embed the scene source text")
    parser.add_argument(
        "--material-shader", metavar="SPEC",
        help="wood:prefix=<path>,freq=<f>,seed=<f>,"
             "dark=<r/g/b>,light=<r/g/b> (or stone:shape=<name>,"
             "scale=<f>,...) -- designate one per-fragment "
             "material pattern, overriding the scene's "
             "material.shader notes (v1.21/v1.35)")
    parser.add_argument(
        "--no-material-shader", action="store_true",
        help="ignore the scene's material.shader notes")
    args = parser.parse_args(argv[1:])
    if not os.path.exists(args.scene):
        print(f"error: scene file not found: {args.scene}",
              file=sys.stderr)
        return 2
    if args.material_shader and args.no_material_shader:
        print("error: --material-shader and "
              "--no-material-shader conflict", file=sys.stderr)
        return 2
    cfgs = None
    if args.material_shader:
        try:
            cfgs = [material_shader.parse_spec(
                args.material_shader)]
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    elif args.no_material_shader:
        cfgs = []
    name = os.path.splitext(os.path.basename(args.scene))[0]
    out = args.output or os.path.join(
        ROOT, "build", name + "_playground.html")
    try:
        html_size, wasm_size = generate(
            args.scene, out, title=args.title,
            include_source=not args.no_source,
            material_shader_cfgs=cfgs, direct=args.direct)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"wrote {out} ({html_size:,} bytes; "
          f"wasm module {wasm_size:,} bytes, base64 embedded)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
