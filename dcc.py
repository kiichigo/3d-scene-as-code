"""Compiler driver: scene program text -> LLVM IR -> native executable."""
import hashlib
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dcc.lexer import CompileError
from dcc.loader import load_source
from dcc.checker import Checker
from dcc.codegen import Codegen

ROOT = os.path.dirname(os.path.abspath(__file__))
LLVM_BIN = os.environ.get(
    "LLVM_BIN", os.path.expanduser("~/workspace/tools/llvm/bin"))
RUNTIME_C = os.path.join(ROOT, "runtime", "runtime.c")


def _compile(src, base_dir, display_name):
    """Returns (ir_text, sources) where sources maps every file read
    (root + imports) to its text."""
    program, sources = load_source(src, base_dir, display_name)
    # Simulation checkpoint cache key material: any edit to the scene,
    # its imports, the compiler, or the runtime invalidates cached
    # states (they were computed by different code).
    h = hashlib.sha256()
    for path in sorted(sources):
        h.update(path.encode())
        h.update(sources[path].encode())
    for name in sorted(os.listdir(os.path.join(ROOT, "dcc"))):
        if name.endswith(".py"):
            with open(os.path.join(ROOT, "dcc", name), "rb") as f:
                h.update(f.read())
    with open(RUNTIME_C, "rb") as f:
        h.update(f.read())
    program.cache_key = h.hexdigest()[:16]
    Checker(program).check()
    return Codegen(program).generate(), sources


def compile_to_ir(src, base_dir=None, filename="<scene>"):
    ir, _ = _compile(src, base_dir or os.getcwd(), filename)
    return ir


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(
            f"command failed: {' '.join(cmd)}\n{r.stdout}{r.stderr}")
    return r


def build(src, out_exe, workdir, opt_level="-O2", use_cache=True,
          base_dir=None, filename="<scene>"):
    """Compile scene source to an executable. Returns dict of artifacts.

    Build cache: keyed by hash of (root source, every imported file's
    source, runtime.c, compiler sources, opt level). If the cached
    executable exists, compilation is skipped entirely -- the
    incremental-evaluation seed at whole-program granularity.
    """
    os.makedirs(workdir, exist_ok=True)
    # Resolve imports first so their contents enter the cache key;
    # editing a library file must invalidate scenes that import it.
    ir, sources = _compile(src, base_dir or os.getcwd(), filename)
    with open(RUNTIME_C, "rb") as f:
        runtime_bytes = f.read()
    compiler_bytes = b""
    for name in sorted(os.listdir(os.path.join(ROOT, "dcc"))):
        if name.endswith(".py"):
            with open(os.path.join(ROOT, "dcc", name), "rb") as f:
                compiler_bytes += f.read()
    h = hashlib.sha256()
    for path in sorted(sources):
        h.update(path.encode())
        h.update(sources[path].encode())
    h.update(runtime_bytes + compiler_bytes + opt_level.encode())
    key = h.hexdigest()[:16]
    cache_dir = os.path.join(workdir, "cache", key)
    cached_exe = os.path.join(cache_dir, "scene")
    if use_cache and os.path.exists(cached_exe):
        _run(["cp", cached_exe, out_exe])
        return {"cached": True, "key": key}

    os.makedirs(cache_dir, exist_ok=True)
    ir_path = os.path.join(cache_dir, "scene.ll")
    bc_path = os.path.join(cache_dir, "scene.opt.bc")
    opt_ir_path = os.path.join(cache_dir, "scene.opt.ll")
    asm_path = os.path.join(cache_dir, "scene.s")
    with open(ir_path, "w") as f:
        f.write(ir)
    _run([os.path.join(LLVM_BIN, "opt"), opt_level, ir_path, "-o", bc_path])
    _run([os.path.join(LLVM_BIN, "opt"), opt_level, "-S", ir_path,
          "-o", opt_ir_path])
    _run([os.path.join(LLVM_BIN, "llc"), "-relocation-model=pic",
          bc_path, "-o", asm_path])
    _run([os.path.join(LLVM_BIN, "clang"), asm_path, RUNTIME_C,
          "-o", cached_exe, "-lm"])
    _run(["cp", cached_exe, out_exe])
    return {"cached": False, "key": key, "ir": ir_path, "opt_ir": opt_ir_path}


def main(argv):
    if len(argv) < 3 or argv[1] not in ("build", "run", "emit-ir"):
        print("usage: dcc.py (build|run|emit-ir) <scene-file> [-o <exe>] "
              "[--time <t>] [--frames <n> --dt <dt>] [--summary] "
              "[--sim-stats] [--no-sim-cache]",
              file=sys.stderr)
        return 2
    cmd, scene_file = argv[1], argv[2]
    rest = argv[3:]
    out_exe = None
    if "-o" in rest:
        out_exe = rest[rest.index("-o") + 1]
    # time/frame options are forwarded to the scene executable
    run_args = []
    for opt in ("--time", "--frames", "--dt"):
        if opt in rest:
            run_args += [opt, rest[rest.index(opt) + 1]]
    if "--summary" in rest:
        run_args.append("--summary")
    for opt in ("--sim-stats", "--no-sim-cache"):
        if opt in rest:
            run_args.append(opt)
    with open(scene_file) as f:
        src = f.read()
    base_dir = os.path.dirname(os.path.abspath(scene_file))
    try:
        if cmd == "emit-ir":
            print(compile_to_ir(src, base_dir, scene_file))
            return 0
        workdir = os.path.join(ROOT, "build")
        if out_exe is None:
            base = os.path.splitext(os.path.basename(scene_file))[0]
            out_exe = os.path.join(workdir, base)
        info = build(src, out_exe, workdir, base_dir=base_dir,
                     filename=scene_file)
        print(f"built {out_exe} ({'cache hit' if info['cached'] else 'compiled'})",
              file=sys.stderr)
        if cmd == "run":
            r = subprocess.run([out_exe] + run_args)
            return r.returncode
        return 0
    except CompileError as e:
        print(str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
