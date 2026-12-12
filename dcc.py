"""Compiler driver: scene program text -> LLVM IR -> native executable."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dcc.lexer import CompileError
from dcc.loader import load_source
from dcc.checker import Checker
from dcc.codegen import Codegen

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "tools"))
import time_report  # noqa: E402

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
        with tempfile.TemporaryDirectory(dir=os.path.dirname(bc)) as tmp:
            staged = os.path.join(tmp, "runtime.bc")
            _run([os.path.join(LLVM_BIN, "clang"), "-O2", "-emit-llvm",
                  "-c", RUNTIME_C, "-o", staged])
            os.replace(staged, bc)
    return bc


def _publish_executable(src, dst):
    # Replace the directory entry, never truncate a running executable.
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(dst))) as tmp:
        staged = os.path.join(tmp, "scene")
        shutil.copy(src, staged)
        os.replace(staged, dst)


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
        _publish_executable(cached_exe, out_exe)
        return {"cached": True, "key": key}

    os.makedirs(cache_dir, exist_ok=True)
    # Concurrent misses compile privately. Publish the executable last:
    # its presence is the cache-hit marker.
    with tempfile.TemporaryDirectory(dir=cache_dir) as tmp:
        _compile_native(tmp, ir, lto, workdir, runtime_bytes, opt_level)
        for name in os.listdir(tmp):
            if name != "scene":
                os.replace(os.path.join(tmp, name), os.path.join(cache_dir, name))
        os.replace(os.path.join(tmp, "scene"), cached_exe)
    _publish_executable(cached_exe, out_exe)
    return {"cached": False, "key": key,
            "ir": os.path.join(cache_dir, "scene.ll"),
            "opt_ir": os.path.join(cache_dir, "scene.opt.ll")}


def _compile_native(cache_dir, ir, lto, workdir, runtime_bytes, opt_level):
    cached_exe = os.path.join(cache_dir, "scene")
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
    """Interference diagnostic over emitted parts (v0.17; geometry
    path groups v0.96).

    Groups parts and reports, per group pair (including within a
    group), how many element pairs penetrate deeper than eps and
    the deepest pair's per-axis depths. This is the CLI twin of
    the instances_overlap / instances_penetration and
    geometry_penetration builtins: the language side asserts on
    sets the author chose, the CLI side scans the whole emitted
    scene for candidates. Intentional joints (a leg entering a
    seat) show up too -- filter them with the ignore list
    (floor/wall/rug style names) and eps.

    Elements are emitted instances (unit-box AABB each) and, since
    v0.96, emitted geometry: one AABB per connected component
    within a provenance-path group (pathless faces form one group
    named after the geometry output). Baked elements are vertex-
    disjoint (instances_to_geometry duplicates vertices per
    element), so components recover element granularity where a
    plain path-group AABB would fuse every repeated part sharing
    a path -- all shelf posts, all finial balls -- into one room-
    spanning box and report false collisions (the v0.75 fusion
    warning; measured on the experiment-9 kids room). This is
    finer than the geometry_penetration builtin, which stays
    group-AABB; a component AABB is contained in its group's, so
    real contact still always shows. Before v0.96 a scene
    outputting only baked geometry (the prototype-binding idiom,
    experiment 9) had no instances to scan and the check passed
    vacuously with groups 0 / cross 0. Geometry has no shape-
    name kind (v0.75: identity is the path), so its default group
    key is the full path, where instances default to the shape
    name. Splats are not checked (no AABB part semantics); the
    header says so when any were emitted.

    With by_path=<depth> (v0.36), grouping is by provenance-path
    prefix instead, for both kinds: the group key is the first
    <depth> path segments (cafe/chairs/chair1/leg at depth 3
    groups as cafe/chairs/chair1; a shorter path groups by its
    whole path; a part with no path groups by its shape name, a
    pathless geometry group by the geometry name). Elements keep
    their own AABBs under the prefix label, so internal joints
    (same group both sides) separate from cross-part collisions
    without fusing a whole part into one AABB -- the distinction
    shape-name grouping cannot make (experiment 3). The ignore
    list matches shape names / last path segments, whole group
    keys, and full geometry paths. The result line gains
    internal/cross counts in by-path mode.

    Returns (lines, vacuous): report lines (one block per frame)
    and whether no frame compared any element pair at all (fewer
    than two elements after the ignore list in every frame).
    A vacuous frame reports "result no-targets" with what was
    emitted instead of a clean-looking 0; the caller turns an
    overall vacuous check into a nonzero exit, because a check
    that checked nothing must not read as a pass."""
    # per frame: elements [(group, aabb)], emitted counts
    frames = [[]]
    frame_labels = [None]
    emitted = [{"instances": 0, "geometry_faces": 0, "splats": 0}]
    geom = None  # geometry block being parsed

    def finish_geometry():
        nonlocal geom
        if geom is None:
            return
        # one element per connected component within a path
        # group: union faces sharing a vertex (same path only),
        # then AABB per component. Repeated baked elements share
        # a path but no vertices, so they stay separate elements
        # instead of fusing into one group AABB.
        faces = geom["faces"]
        parent = list(range(len(faces)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        first_face_at_vertex = {}
        for fi, ((a, b, c), slot) in enumerate(faces):
            for vi in (a, b, c):
                key = (slot, vi)
                other = first_face_at_vertex.get(key)
                if other is None:
                    first_face_at_vertex[key] = fi
                else:
                    ra, rb = find(fi), find(other)
                    if ra != rb:
                        parent[rb] = ra
        comp_aabbs = {}
        order = []
        for fi, ((a, b, c), slot) in enumerate(faces):
            path = geom["paths"][slot] if slot >= 0 else None
            key = (path, find(fi))
            if key not in comp_aabbs:
                comp_aabbs[key] = [[float("inf")] * 3,
                                   [float("-inf")] * 3]
                order.append(key)
            mn, mx = comp_aabbs[key]
            for vi in (a, b, c):
                v = geom["verts"][vi]
                for k in range(3):
                    mn[k] = min(mn[k], v[k])
                    mx[k] = max(mx[k], v[k])
        for path, _root in order:
            if path is None:
                group = geom["name"]
                names = {group}
            elif by_path is None:
                group = path
                names = {path, path.rsplit("/", 1)[-1]}
            else:
                group = "/".join(path.split("/")[:by_path])
                names = {path, group, path.rsplit("/", 1)[-1]}
            if names & ignore:
                continue
            mn, mx = comp_aabbs[(path, _root)]
            frames[-1].append((group, (mn, mx)))
        geom = None

    for line in stdout_text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if geom is not None and parts[0] in (
                "vertex", "geometry_path", "face",
                "geometry_material"):
            if parts[0] == "vertex":
                geom["verts"].append([float(x) for x in parts[1:4]])
            elif parts[0] == "geometry_path":
                geom["paths"].append(parts[1])
            elif parts[0] == "face":
                idx = tuple(int(x) for x in parts[1:4])
                slot = int(parts[5]) if len(parts) > 5 else -1
                geom["faces"].append((idx, slot))
                if len(geom["faces"]) >= geom["face_count"]:
                    finish_geometry()
            continue
        if parts[0] == "frame":
            finish_geometry()
            if frames[-1] or frame_labels[-1] is not None \
                    or any(emitted[-1].values()):
                frames.append([])
                frame_labels.append(parts[1])
                emitted.append({"instances": 0,
                                "geometry_faces": 0, "splats": 0})
            else:
                frame_labels[-1] = parts[1]
        elif parts[0] == "instance":
            emitted[-1]["instances"] += 1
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
        elif parts[0] == "geometry":
            finish_geometry()
            face_count = int(parts[3])
            emitted[-1]["geometry_faces"] += face_count
            geom = {"name": parts[1], "face_count": face_count,
                    "verts": [], "paths": [], "faces": []}
            if face_count == 0:
                finish_geometry()
        elif parts[0] == "splat":
            emitted[-1]["splats"] += 1
    finish_geometry()
    lines = []
    vacuous = True
    for label, parts_list, emit in zip(frame_labels, frames, emitted):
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
        unchecked = (f" splats-unchecked {emit['splats']}"
                     if emit["splats"] else "")
        lines.append(f"{head} groups {len(names)} "
                     f"elements {len(parts_list)} "
                     f"group-pairs-checked {checked} eps {eps:g}"
                     f"{grouping}{unchecked}")
        for pen, na, nb, pairs, depth in findings:
            lines.append(
                f"overlap {na} {nb} pairs {pairs} "
                f"penetration {pen:.9g} "
                f"depth {depth[0]:.9g} {depth[1]:.9g} {depth[2]:.9g}")
        if len(parts_list) < 2:
            # nothing was compared: say so instead of reporting a
            # clean 0 (experiment 9's vacuous pass)
            lines.append(
                f"{head} result no-targets (nothing checked: "
                f"emitted {emit['instances']} instance(s), "
                f"{emit['geometry_faces']} geometry face(s), "
                f"{emit['splats']} splat(s); "
                f"{len(parts_list)} element(s) after ignore)")
        else:
            vacuous = False
            result = (f"{head} result {len(findings)} "
                      f"overlapping group pair(s)")
            if by_path is not None:
                internal = sum(1 for _, na, nb, _, _ in findings
                               if na == nb)
                result += (f" (internal {internal}, "
                           f"cross {len(findings) - internal})")
            lines.append(result)
    return lines, vacuous


def main(argv):
    if len(argv) < 3 or argv[1] not in ("build", "run", "emit-ir"):
        print("usage: dcc.py (build|run|emit-ir) <scene-file> [-o <exe>] "
              "[--time <t>] [--frames <n> --dt <dt>] "
              "[--param name=value]... [--list-params] [--summary] "
              "[--values-only] [--batch] "
              "[--no-lto] "
              "[--check-overlap] [--overlap-ignore <name,...>] "
              "[--overlap-eps <eps>] [--overlap-by-path <depth>] "
              "[--sim-stats] [--no-sim-cache] [--arena-stats] "
              "[--time-budget <seconds>]",
              file=sys.stderr)
        return 2
    cmd, scene_file = argv[1], argv[2]
    try:
        budget, rest = time_report.extract_budget(argv[3:])
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    timer = time_report.Timer()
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
    if "--values-only" in rest:
        run_args.append("--values-only")
    if "--batch" in rest:
        run_args.append("--batch")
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
            timer.mark("frontend")
            time_report.emit("dcc emit-ir", timer.phases, budget)
            return 0
        workdir = os.path.join(ROOT, "build")
        if out_exe is None:
            base = os.path.splitext(os.path.basename(scene_file))[0]
            out_exe = os.path.join(workdir, base)
        info = build(src, out_exe, workdir, base_dir=base_dir,
                     filename=scene_file, lto="--no-lto" not in rest)
        timer.mark("compile")
        print(f"built {out_exe} ({'cache hit' if info['cached'] else 'compiled'})",
              file=sys.stderr)
        if cmd == "run":
            # Different inputs can share the same output basename.
            executable = os.path.join(workdir, "cache", info["key"], "scene")
            if check_overlap:
                r = subprocess.run([executable] + run_args,
                                   capture_output=True, text=True)
                sys.stdout.write(r.stdout)
                sys.stderr.write(r.stderr)
                report, vacuous = overlap_report(
                    r.stdout, overlap_ignore, overlap_eps,
                    overlap_by_path)
                for line in report:
                    print(line)
                timer.mark("run")
                time_report.emit("dcc run", timer.phases, budget)
                if vacuous and r.returncode == 0:
                    # The diagnostic compared nothing (no instances
                    # or geometry path groups to scan, everything
                    # ignored, or a single element). That is a
                    # failed check, not a pass (v0.96); a scene
                    # that already failed keeps its own exit code.
                    print("overlap-check: no targets checked; "
                          "refusing to report a vacuous pass",
                          file=sys.stderr)
                    return 2
                return r.returncode
            r = subprocess.run([executable] + run_args)
            timer.mark("run")
            time_report.emit("dcc run", timer.phases, budget)
            return r.returncode
        time_report.emit("dcc build", timer.phases, budget)
        return 0
    except CompileError as e:
        print(str(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
