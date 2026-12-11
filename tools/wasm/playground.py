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
Default output: build/<scene>_playground.html

--material-shader (v1.21) designates elements under a
provenance-path prefix whose base color the WebGPU preview
recomputes per fragment from a generated WGSL position -> color
function (wood grain; tools/wasm/material_shader.py), instead
of the numeric output's flat material color. The Canvas 2D
fallback evaluates the same expression at face centers. The
scene and its numeric output are unchanged.
"""
import argparse
import base64
import html
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
WASM_DIR = os.path.join(ROOT, "tools", "wasm")
sys.path.insert(0, WASM_DIR)
import build_wasm  # noqa: E402
import material_shader  # noqa: E402

TEMPLATE = os.path.join(WASM_DIR, "playground_template.html")


def generate(scene_path, out_html, title=None, include_source=True,
             material_shader_cfg=None):
    """Build the scene's wasm module and write the playground HTML.
    Returns (html_size, wasm_size)."""
    name = os.path.splitext(os.path.basename(scene_path))[0]
    build_dir = os.path.join(ROOT, "build")
    os.makedirs(build_dir, exist_ok=True)
    wasm_path = os.path.join(build_dir, name + ".wasm")
    build_wasm.build_wasm(
        scene_path, wasm_path, os.path.join(build_dir, "wasm-" + name))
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
    replacements = {
        "__TITLE__": html.escape(
            title or f"{name} — llvm-dcc playground"),
        "__SCENE_NAME__": html.escape(os.path.basename(scene_path)),
        "__SCENE_NAME_JSON__": json.dumps(
            os.path.basename(scene_path)),
        "__WASM_B64__": b64_js,
        "__WASM_SIZE__": f"{len(wasm):,}",
        "__SOURCE__": source,
        "__MATERIAL_SHADER_JSON__": json.dumps(
            material_shader_cfg),
        "__MATERIAL_SHADER_WGSL__": (
            material_shader.wood_wgsl(material_shader_cfg)
            if material_shader_cfg
            else material_shader.STUB_WGSL),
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
    parser.add_argument("--title", help="page title")
    parser.add_argument("--no-source", action="store_true",
                        help="do not embed the scene source text")
    parser.add_argument(
        "--material-shader", metavar="SPEC",
        help="wood:prefix=<path>,freq=<f>,seed=<f>,"
             "dark=<r/g/b>,light=<r/g/b> -- per-fragment wood "
             "grain on elements under the path prefix (v1.21)")
    args = parser.parse_args(argv[1:])
    if not os.path.exists(args.scene):
        print(f"error: scene file not found: {args.scene}",
              file=sys.stderr)
        return 2
    cfg = None
    if args.material_shader:
        try:
            cfg = material_shader.parse_spec(args.material_shader)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    name = os.path.splitext(os.path.basename(args.scene))[0]
    out = args.output or os.path.join(
        ROOT, "build", name + "_playground.html")
    html_size, wasm_size = generate(
        args.scene, out, title=args.title,
        include_source=not args.no_source,
        material_shader_cfg=cfg)
    print(f"wrote {out} ({html_size:,} bytes; "
          f"wasm module {wasm_size:,} bytes, base64 embedded)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
