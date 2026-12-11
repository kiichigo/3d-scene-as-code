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


def _runtime_bitcode(workdir, runtime_bytes):
    """runtime.c as LLVM bitcode, cached by content hash.

    Compiling runtime.c at -O2 takes ~0.9s; that is a
    once-per-runtime.c cost, not per scene, so it lives in the
    build cache next to the per-scene entries."""
    key = hashlib.sha256(runtime_bytes).hexdigest()[:16]
    bc = os.path.join(workdir, "cache", f"runtime-{key}.bc")
    if not os.path.exists(bc):
        os.makedirs(os.path.dirname(bc), exist_ok=True)
        tmp = bc + ".tmp"
        _run([os.path.join(LLVM_BIN, "clang"), "-O2", "-emit-llvm",
              "-c", RUNTIME_C, "-o", tmp])
        os.replace(tmp, bc)
    return bc


def build(src, out_exe, workdir, opt_level="-O2", use_cache=True,
          base_dir=None, filename="<scene>", lto=True):
    """Compile scene source to an executable. Returns dict of artifacts.

    Build cache: keyed by hash of (root source, every imported file's
    source, runtime.c, compiler sources, opt level, pipeline). If the
    cached executable exists, compilation is skipped entirely -- the
    incremental-evaluation seed at whole-program granularity.

    Pipeline (v0.66): with lto=True (default) the runtime is linked
    as LLVM bitcode and the whole program -- scene IR + runtime C --
    is optimized together (internalize + opt), so the runtime
    boundary dissolves the same way compound boundaries do: small
    rt_* functions inline into scene code and unused runtime code is
    dead-stripped. Measured in tools/lto_experiment.py: cloth
    evaluation ~3.5x faster, executable ~1/3 the size, stdout
    byte-identical, backend compile ~0.2s longer per scene (build
    cache hits unaffected). lto=False restores the pre-v0.66
    pipeline (scene IR optimized alone, runtime.c compiled
    separately by clang) for comparison/debugging.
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
    h.update(b"lto-internalize" if lto else b"separate-runtime")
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
    if lto:
        # Whole-program optimization: link scene IR with the runtime
        # bitcode, internalize everything except main (the native
        # executable's only entry; the Wasm pipeline keeps its own
        # dcc_* exports), then the usual opt pipeline. opt_ir is
        # the whole-program IR the boundary-erasure test reads.
        linked_path = os.path.join(cache_dir, "linked.bc")
        _run([os.path.join(LLVM_BIN, "llvm-link"), ir_path,
              _runtime_bitcode(workdir, runtime_bytes),
              "-o", linked_path])
        _run([os.path.join(LLVM_BIN, "opt"),
              "-passes=internalize,default<O2>",
              "-internalize-public-api-list=main",
              "-S", linked_path, "-o", opt_ir_path])
        _run([os.path.join(LLVM_BIN, "llc"), "-relocation-model=pic",
              opt_ir_path, "-o", asm_path])
        _run([os.path.join(LLVM_BIN, "clang"), asm_path,
              "-o", cached_exe, "-lm"])
    else:
        _run([os.path.join(LLVM_BIN, "opt"), opt_level, ir_path,
              "-o", bc_path])
        _run([os.path.join(LLVM_BIN, "opt"), opt_level, "-S", ir_path,
              "-o", opt_ir_path])
        _run([os.path.join(LLVM_BIN, "llc"), "-relocation-model=pic",
              bc_path, "-o", asm_path])
        _run([os.path.join(LLVM_BIN, "clang"), asm_path, RUNTIME_C,
              "-o", cached_exe, "-lm"])
    _run(["cp", cached_exe, out_exe])
    return {"cached": False, "key": key, "ir": ir_path,
            "opt_ir": opt_ir_path}


def _part_aabb(m):
    """AABB (min, max) of the unit box under column-major mat4 m."""
    mn = [float("inf")] * 3
    mx = [float("-inf")] * 3
    for corner in range(8):
        for row in range(3):
            acc = m[12 + row]
            for col in range(3):
                s = 0.5 if corner & (1 << col) else -0.5
                acc += m[col * 4 + row] * s
            mn[row] = min(mn[row], acc)
            mx[row] = max(mx[row], acc)
    return mn, mx


def overlap_report(stdout_text, ignore, eps, by_path=None):
    """Interference diagnostic over emitted instances (v0.17).

    Groups parts by shape name and reports, per group pair (including
    within a group), how many part pairs penetrate deeper than eps
    and the deepest pair's per-axis depths. This is the CLI twin of
    the instances_overlap / instances_penetration builtins: the
    language side asserts on sets the author chose, the CLI side
    scans the whole emitted scene for candidates. Intentional
    joints (a leg entering a seat) show up too -- filter them with
    the ignore list (floor/wall/rug style names) and eps.

    With by_path=<depth> (v0.36), grouping is by provenance-path
    prefix instead: the group key is the first <depth> path
    segments of the full name (cafe/chairs/chair1/leg at depth 3
    groups as cafe/chairs/chair1; a shorter path groups by its
    whole path; a part with no path groups by its shape name).
    A finding whose two groups are the same is then a joint inside
    one part, and a finding across groups is a collision between
    parts -- the distinction shape-name grouping cannot make
    (experiment 3). The ignore list matches shape names as before,
    and in by-path mode also whole group keys. The result line
    gains internal/cross counts in by-path mode.
    Returns report lines (one block per frame)."""
    frames = [[]]  # list of [(name, aabb)]
    frame_labels = [None]
    for line in stdout_text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "frame":
            if frames[-1] or frame_labels[-1] is not None:
                frames.append([])
                frame_labels.append(parts[1])
            else:
                frame_labels[-1] = parts[1]
        elif parts[0] == "instance":
            rest = parts[1:]
            try:
                float(rest[0])
                name = "(none)"
            except ValueError:
                name, rest = rest[0], rest[1:]
            # group by shape kind (last path segment, v0.20) so
            # provenance does not split groups or defeat the ignore
            # list ("room/floor" is still "floor"); with by_path,
            # group by provenance-path prefix instead (v0.36)
            shape = name.rsplit("/", 1)[-1]
            if by_path is None:
                group = shape
            else:
                path_segs = name.split("/")[:-1]
                group = ("/".join(path_segs[:by_path])
                         if path_segs else shape)
            if shape in ignore or group in ignore:
                continue
            m = [float(x) for x in rest]
            frames[-1].append((group, _part_aabb(m)))
    lines = []
    for label, parts_list in zip(frame_labels, frames):
        groups = {}
        for name, aabb in parts_list:
            groups.setdefault(name, []).append(aabb)
        names = list(groups)  # first-appearance order
        findings = []
        checked = 0
        for i, na in enumerate(names):
            for nb in names[i:]:
                checked += 1
                pairs = 0
                best_pen = None
                best_depth = None
                la, lb = groups[na], groups[nb]
                for ii, (amn, amx) in enumerate(la):
                    for jj, (bmn, bmx) in enumerate(lb):
                        if na == nb and jj <= ii:
                            continue
                        depth = [min(amx[k], bmx[k]) - max(amn[k], bmn[k])
                                 for k in range(3)]
                        pen = min(depth)
                        if pen > eps:
                            pairs += 1
                            if best_pen is None or pen > best_pen:
                                best_pen = pen
                                best_depth = depth
                if pairs:
                    findings.append((best_pen, na, nb, pairs, best_depth))
        findings.sort(key=lambda f: -f[0])
        head = "overlap-check"
        if label is not None:
            head += f" frame {label}"
        grouping = (f" grouping path-depth {by_path}"
                    if by_path is not None else "")
        lines.append(f"{head} groups {len(names)} "
                     f"group-pairs-checked {checked} eps {eps:g}"
                     f"{grouping}")
        for pen, na, nb, pairs, depth in findings:
            lines.append(
                f"overlap {na} {nb} pairs {pairs} "
                f"penetration {pen:.9g} "
                f"depth {depth[0]:.9g} {depth[1]:.9g} {depth[2]:.9g}")
        result = (f"{head} result {len(findings)} "
                  f"overlapping group pair(s)")
        if by_path is not None:
            internal = sum(1 for _, na, nb, _, _ in findings
                           if na == nb)
            result += (f" (internal {internal}, "
                       f"cross {len(findings) - internal})")
        lines.append(result)
    return lines


def main(argv):
    if len(argv) < 3 or argv[1] not in ("build", "run", "emit-ir"):
        print("usage: dcc.py (build|run|emit-ir) <scene-file> [-o <exe>] "
              "[--time <t>] [--frames <n> --dt <dt>] "
              "[--param name=value]... [--list-params] [--summary] "
              "[--no-lto] "
              "[--check-overlap] [--overlap-ignore <name,...>] "
              "[--overlap-eps <eps>] [--overlap-by-path <depth>] "
              "[--sim-stats] [--no-sim-cache] [--arena-stats]",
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
    # scene parameters (v0.64): --param is repeatable, forwarded in
    # order (a repeated name's last value wins, like --time)
    for i, arg in enumerate(rest):
        if arg == "--param" and i + 1 < len(rest):
            run_args += ["--param", rest[i + 1]]
    if "--list-params" in rest:
        run_args.append("--list-params")
    if "--summary" in rest:
        run_args.append("--summary")
    for opt in ("--sim-stats", "--no-sim-cache",
                "--arena-stats"):
        if opt in rest:
            run_args.append(opt)
    # interference diagnostic (v0.17): handled here, not forwarded
    check_overlap = "--check-overlap" in rest
    overlap_ignore = set()
    if "--overlap-ignore" in rest:
        overlap_ignore = {s for s in
                          rest[rest.index("--overlap-ignore") + 1]
                          .split(",") if s}
    overlap_eps = 0.0001
    if "--overlap-eps" in rest:
        overlap_eps = float(rest[rest.index("--overlap-eps") + 1])
    # provenance-path grouping (v0.36); implies --check-overlap
    overlap_by_path = None
    if "--overlap-by-path" in rest:
        try:
            overlap_by_path = int(
                rest[rest.index("--overlap-by-path") + 1])
        except (IndexError, ValueError):
            overlap_by_path = 0
        if overlap_by_path < 1:
            print("--overlap-by-path needs a positive integer depth",
                  file=sys.stderr)
            return 2
        check_overlap = True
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
                     filename=scene_file, lto="--no-lto" not in rest)
        print(f"built {out_exe} ({'cache hit' if info['cached'] else 'compiled'})",
              file=sys.stderr)
        if cmd == "run":
            if check_overlap:
                r = subprocess.run([out_exe] + run_args,
                                   capture_output=True, text=True)
                sys.stdout.write(r.stdout)
                sys.stderr.write(r.stderr)
                for line in overlap_report(r.stdout, overlap_ignore,
                                           overlap_eps,
                                           overlap_by_path):
                    print(line)
                return r.returncode
            r = subprocess.run([out_exe] + run_args)
            return r.returncode
        return 0
    except CompileError as e:
        print(str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
