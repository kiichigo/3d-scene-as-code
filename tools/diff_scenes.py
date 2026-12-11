#!/usr/bin/env python3
"""Structural diff between two evaluated scenes (v0.21, rigid-group matching v0.29, prototype definitions v1.14).

Usage: diff_scenes.py <before.scene> <after.scene>
                      [--eps <eps>] [--time <t>] [--show-unchanged]
                      [--by-name]

Both scenes are built and run exactly like the other tools; the
emitted instance lines are compared keyed by full name
(provenance path + shape name, e.g. "room/chairs/chair1/leg";
path-less elements key on the shape name alone, unnamed elements
on "(none)"). The report is line-oriented for LLM consumption:

  diff <before> -> <after> eps <eps>
  instances before <n> after <m>
  renamed <old-name> -> <new-name>
  material-changed <name>   (same transform, different explicit
                             material; v0.37)
  binding-changed <name>    (same transform/material, but the
                             element gained or lost its prototype
                             binding; v1.14)
  prototype-added <shape> [count <n>]
  prototype-removed <shape> [count <n>]
  prototype-changed <shape> [paint <a> -> <b>] [faces <a> -> <b>]
              [vertices <a> -> <b>] [materials-changed]
              [paths-changed] [maxdiff <x>]
                             (instanced-block prototype
                             definitions, v1.14: a definition-only
                             edit -- reshaped prototype, changed
                             paint scope -- is a difference even
                             when every element line is unchanged)
  note-added [target] <key> "<text>"     (semantic annotations,
  note-removed [target] <key> "<text>"    v0.39; a changed text on
  note-changed [target] <key> "<before>" -> "<after>"
                                          the same (target, key))
  moved-group <parent> count <n> delta <dx> <dy> <dz> dist <d>
              [rotation <angle-rad> axis <ax> <ay> <az>]
  moved <name> delta <dx> <dy> <dz> dist <d> maxdiff <x>
  added <name> at <x> <y> <z>
  removed <name> at <x> <y> <z>
  summary unchanged <n> moved <n> renamed <n> added <n> removed <n>
          [material-changed <n>] [binding-changed <n>]
          [prototypes-changed <n>] [notes-changed <n>]
          (only when nonzero; prototypes-changed counts added,
          removed and changed definitions together)
  result identical|different

Matching rules (deterministic; identity is only as good as the
names the author assigned):

  1. Same full name, transforms equal within eps (max abs element
     difference): unchanged. This is matched first, so a part that
     did not move is never paired with a different part.
  2. Rigid-group matching (v0.29): if a strict majority of the
     remaining elements under one ancestor path (e.g.
     "chairs/chair1") are carried onto same-name elements by one
     common rigid transform (rotation + translation; the
     candidate is derived from element pairs as
     after * inverse(before) and must be orthonormal with
     determinant +1), they are matched as a group and reported
     as one moved-group line with the centroid displacement and,
     when present, the rotation angle/axis. This resolves the
     same-name repetition ambiguity (four chair legs) whenever
     the compound moved as a rigid unit, which is the common
     case: the pairing is then forced by the shared transform,
     not a nearest-neighbour convention. A group needs at least
     2 elements; parts of the group that changed non-rigidly
     (taller chair back) stay unmatched here and fall through to
     rule 3. If two different rigid transforms cover the same
     maximal number of elements under one path, the group is
     ambiguous and is not taken. Matching tolerance is
     max(eps, 1e-6) (f32 print noise floor). Reflection and
     scale changes are not rigid and never group.
  3. Remaining same-name elements are paired greedily by nearest
     transform (smallest max-abs element difference, ties broken
     by appearance order) and reported as moved, with the
     translation delta. If two candidates are equally near
     (within eps), the line is marked "ambiguous-match": the
     pairing is a convention, not a recovered identity.
  4. Leftovers whose name exists on only one side are added /
     removed -- except that a removed and an added element with
     the same parent path and equal transform (within eps) are
     reported as renamed (material override via instances_rename
     shows up this way). A rename combined with a move is not
     detected; it appears as removed + added.
  5. Prototype definitions (v1.14) are compared per shape name
     as a multiset across all instanced blocks (block order and
     which block an element sat in are not identity): definitions
     equal within eps (vertices, materials, UVs; topology, face
     slots, path table and paint scope exact) match first, then
     same-shape leftovers pair up as prototype-changed, and any
     surplus is prototype-added / prototype-removed. An element
     whose transform and material are unchanged but whose
     binding (bound shape vs plain box) flipped is
     binding-changed, not unchanged.

Exit code: 0 = identical (within eps), 1 = different,
2 = usage / build error. Assert failures in either scene are
reported on stderr but do not stop the diff: comparing a scene
whose asserts fail is often exactly what you want. Geometry and
splat output lines are not diffed (counted in a note line when
present); the numeric output remains the source of truth.
"""
import math
import os
import shlex
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from export_usd import parse_instanced_block  # noqa: E402


def run_scene(scene, time_t):
    cmd = [sys.executable, os.path.join(ROOT, "dcc.py"), "run", scene]
    if time_t is not None:
        cmd += ["--time", str(time_t)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if "instance " not in r.stdout and r.returncode != 0 \
            and "assert FAIL" not in r.stdout:
        sys.stderr.write(r.stdout)
        sys.stderr.write(r.stderr)
        raise SystemExit(2)
    if "assert FAIL" in r.stdout:
        for line in r.stdout.splitlines():
            if "assert FAIL" in line:
                print(f"warning: {scene}: {line}", file=sys.stderr)
    return r.stdout


def parse_instances(text):
    """Returns (instances, other_counts).
    Instance = (name, mat16, material|None, bound_shape|None):
    bound_shape is the prototype shape an instanced-block
    element is bound to (its kind, when the block defines it),
    None for plain and unbound elements (v1.14)."""
    instances = []
    other = {"geometry": 0, "splat": 0}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        parts = lines[i].split()
        i += 1
        if not parts:
            continue
        if parts[0] == "instanced":
            group, i = parse_instanced_block(lines, i - 1)
            for name, mat, material in group["elements"]:
                kind = name.rsplit("/", 1)[-1] if name else None
                bound = kind if kind in group["prototypes"] \
                    else None
                instances.append((name or "(none)", tuple(mat),
                                  material, bound))
        elif parts[0] == "material" and instances:
            name, mat, _, bound = instances[-1]
            instances[-1] = (name, mat,
                             tuple(float(x) for x in parts[1:9])
                             + (0.0,) * (9 - len(parts)), bound)
        elif parts[0] == "instance":
            rest = parts[1:]
            try:
                float(rest[0])
                name = "(none)"
            except (ValueError, IndexError):
                name, rest = rest[0], rest[1:]
            instances.append((name,
                              tuple(float(x) for x in rest[:16]),
                              None, None))
        elif parts[0] in other:
            other[parts[0]] += 1
    return instances, other


def parse_prototypes(text):
    """Prototype definitions from instanced blocks (v1.14):
    {shape: [geo, ...]} in appearance order, geo as in
    export_usd.parse_instanced_block. Definitions are pooled
    across blocks: which block defined a shape is not part of
    its identity (elements bind by kind within their block,
    and the binding itself is tracked per element)."""
    protos = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        parts = lines[i].split()
        i += 1
        if parts[:1] == ["instanced"]:
            group, i = parse_instanced_block(lines, i - 1)
            for shape, geo in group["prototypes"].items():
                protos.setdefault(shape, []).append(geo)
    return protos


def parse_notes(text):
    """Semantic annotations (v0.39): {(target|None, key): text}.

    Note lines are `note <key> "<text>"` or
    `note <target> <key> "<text>"`; shlex recovers the quoted text
    exactly (the runtime backslash-escapes it). Duplicate lines
    (note inside a for loop / frame sequence) collapse."""
    notes = {}
    for line in text.splitlines():
        if not line.startswith("note "):
            continue
        toks = shlex.split(line)
        if len(toks) == 3:
            notes[(None, toks[1])] = toks[2]
        elif len(toks) == 4:
            notes[(toks[1], toks[2])] = toks[3]
    return notes


def diff_notes(before, after):
    """(added, removed, changed) note lists, sorted by (target, key).
    Changed = same (target, key), different text: the recorded
    intent itself was edited, which is exactly what a reviewer of
    a partial edit needs to see."""
    added = [(t, k, after[(t, k)]) for t, k in sorted(
        after, key=lambda p: (p[0] or "", p[1])) if (t, k) not in before]
    removed = [(t, k, before[(t, k)]) for t, k in sorted(
        before, key=lambda p: (p[0] or "", p[1])) if (t, k) not in after]
    changed = [(t, k, before[(t, k)], after[(t, k)]) for t, k in sorted(
        before, key=lambda p: (p[0] or "", p[1]))
        if (t, k) in after and before[(t, k)] != after[(t, k)]]
    return added, removed, changed


def _quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def maxdiff(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


# --- 4x4 matrix helpers (column-major, m[col*4+row]) ---

IDENTITY = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)


def mat_mult(a, b):
    """a * b (b applied first), column-major."""
    out = [0.0] * 16
    for col in range(4):
        for row in range(4):
            out[col * 4 + row] = sum(
                a[k * 4 + row] * b[col * 4 + k] for k in range(4))
    return tuple(out)


def mat_inverse(m):
    """General 4x4 inverse (Gauss-Jordan); None if singular."""
    rows = [[m[col * 4 + row] for col in range(4)]
            + [1.0 if i == row else 0.0 for i in range(4)]
            for row in range(4)]
    for col in range(4):
        piv = max(range(col, 4), key=lambda r: abs(rows[r][col]))
        if abs(rows[piv][col]) < 1e-12:
            return None
        rows[col], rows[piv] = rows[piv], rows[col]
        d = rows[col][col]
        rows[col] = [x / d for x in rows[col]]
        for r in range(4):
            if r != col and rows[r][col] != 0.0:
                f = rows[r][col]
                rows[r] = [x - f * y
                           for x, y in zip(rows[r], rows[col])]
    return tuple(rows[row][4 + col]
                 for col in range(4) for row in range(4))


def is_rigid(m, tol):
    """Rotation + translation: orthonormal columns, det +1."""
    if abs(m[3]) > tol or abs(m[7]) > tol or abs(m[11]) > tol \
            or abs(m[15] - 1.0) > tol:
        return False
    cols = [[m[c * 4 + r] for r in range(3)] for c in range(3)]
    for i in range(3):
        for j in range(3):
            dot = sum(cols[i][r] * cols[j][r] for r in range(3))
            if abs(dot - (1.0 if i == j else 0.0)) > tol:
                return False
    det = sum(cols[0][r] * (cols[1][(r + 1) % 3] * cols[2][(r + 2) % 3]
                            - cols[1][(r + 2) % 3]
                            * cols[2][(r + 1) % 3])
              for r in range(3))
    return abs(det - 1.0) <= tol


def rotation_angle_axis(m):
    """(angle rad in [0, pi], unit axis) of the rotation part."""
    tr = m[0] + m[5] + m[10]
    angle = math.acos(max(-1.0, min(1.0, (tr - 1.0) / 2.0)))
    if angle < 1e-6:
        return 0.0, (0.0, 1.0, 0.0)
    if math.pi - angle < 1e-4:
        # near pi: axis from the diagonal of R + I
        diag = [max(0.0, (m[i * 4 + i] + 1.0) / 2.0) for i in range(3)]
        axis = [math.sqrt(d) for d in diag]
        # signs from off-diagonal sums
        if m[1] + m[4] < 0:
            axis[1] = -axis[1]
        if m[2] + m[8] < 0:
            axis[2] = -axis[2]
        if m[6] + m[9] < 0 and axis[1] * axis[2] > 0:
            axis[2] = -axis[2]
    else:
        s = 2.0 * math.sin(angle)
        axis = [(m[6] - m[9]) / s, (m[8] - m[2]) / s,
                (m[1] - m[4]) / s]
    n = math.sqrt(sum(x * x for x in axis)) or 1.0
    return angle, tuple(x / n for x in axis)


def _prefixes(name):
    parts = name.split("/")
    return ["/".join(parts[:i]) for i in range(len(parts))]


def _under(name, prefix):
    return prefix == "" or name.startswith(prefix + "/")


def _group_candidates(rem_b, rem_a, tol):
    """All maximal rigid-group candidates over ancestor paths.

    Returns list of (coverage, depth, prefix, transform, pairs)
    where pairs are (before_index, after_index) into rem_b/rem_a.
    A candidate must cover >= 2 elements and a strict majority
    of the remaining before-elements under its prefix. If two
    different transforms tie for best coverage under one prefix,
    that prefix yields no candidate (ambiguous group)."""
    prefixes = []
    for name, _, _ in rem_b:
        for p in _prefixes(name):
            if p not in prefixes:
                prefixes.append(p)
    inv_cache = {}
    out = []
    for prefix in prefixes:
        lb = [i for i, e in enumerate(rem_b) for n in [e[0]] if _under(n, prefix)]
        la = [i for i, e in enumerate(rem_a) for n in [e[0]] if _under(n, prefix)]
        if len(lb) < 2 or not la:
            continue
        by_name_a = {}
        for ai in la:
            by_name_a.setdefault(rem_a[ai][0], []).append(ai)
        seen = set()
        cands = []
        for bi in lb:
            name_b, mat_b = rem_b[bi][0], rem_b[bi][1]
            if name_b not in by_name_a:
                continue
            if bi not in inv_cache:
                inv_cache[bi] = mat_inverse(mat_b)
            inv_b = inv_cache[bi]
            if inv_b is None:
                continue
            for ai in by_name_a[name_b]:
                g = mat_mult(rem_a[ai][1], inv_b)
                key = tuple(round(x, 5) for x in g)
                if key in seen:
                    continue
                seen.add(key)
                if maxdiff(g, IDENTITY) <= tol:
                    continue
                if not is_rigid(g, max(tol, 1e-4)):
                    continue
                # coverage: greedy same-name multiset matching
                pool = {n: list(v) for n, v in by_name_a.items()}
                pairs = []
                for bj in lb:
                    name_j, mat_j = rem_b[bj][0], rem_b[bj][1]
                    moved = mat_mult(g, mat_j)
                    hit = None
                    for k, aj in enumerate(pool.get(name_j, [])):
                        if maxdiff(moved, rem_a[aj][1]) <= tol:
                            hit = k
                            break
                    if hit is not None:
                        pairs.append((bj, pool[name_j].pop(hit)))
                if len(pairs) >= 2 and len(pairs) * 2 > len(lb):
                    cands.append((len(pairs), g, pairs))
        if not cands:
            continue
        best_cov = max(c[0] for c in cands)
        best = [c for c in cands if c[0] == best_cov]
        if any(maxdiff(best[0][1], c[1]) > tol for c in best[1:]):
            continue  # ambiguous group under this prefix
        depth = 0 if prefix == "" else prefix.count("/") + 1
        out.append((best_cov, depth, prefix, best[0][1],
                    best[0][2]))
    return out


def diff_instances(before, after, eps):
    """Classify elements. Returns dict of lists:
    unchanged [(name, mat)], renamed [(old, new, mat)],
    material_changed [(name, mat, before_material, after_material)]
    (same name and transform, different explicit material),
    binding_changed [(name, mat, before_bound, after_bound)]
    (same name, transform and material, prototype binding
    gained or lost, v1.14),
    groups [{parent, pairs [(name, before_mat, after_mat)],
             transform, delta, angle, axis}],
    moved [(name, before_mat, after_mat, ambiguous)],
    added [(name, mat)], removed [(name, mat)].
    Grouped elements are not in moved; summary counts include
    them in the moved total (see report())."""
    def norm(items):
        return [(e[0], e[1], e[2] if len(e) > 2 else None,
                 e[3] if len(e) > 3 else None)
                for e in items]

    def group(items):
        g = {}
        for name, mat, material, bound in items:
            g.setdefault(name, []).append((mat, material, bound))
        return g

    def material_equal(a, b):
        if a is None or b is None:
            return a is None and b is None
        return maxdiff(a, b) <= eps

    gb, ga = group(norm(before)), group(norm(after))
    names = list(gb) + [n for n in ga if n not in gb]
    unchanged = []
    material_changed = []
    binding_changed = []
    rem_b, rem_a = [], []  # (name, mat, material) not exact-matched
    for name in names:
        lb = list(gb.get(name, []))
        la = list(ga.get(name, []))
        # 1. exact (within eps) matching first; a transform match
        # with a different material is material-changed, not
        # unchanged (a pure recolor must not diff as identical),
        # and one with a flipped prototype binding is
        # binding-changed (v1.14; box <-> prototype is a shape
        # change the element line alone does not show)
        rest_b = []
        for mb, matb, boundb in lb:
            hit = None
            for i, (ma, mata, bounda) in enumerate(la):
                if maxdiff(mb, ma) <= eps and \
                        material_equal(matb, mata) and \
                        boundb == bounda:
                    hit = i
                    break
            if hit is not None:
                unchanged.append((name, la.pop(hit)[0]))
                continue
            for i, (ma, mata, bounda) in enumerate(la):
                if maxdiff(mb, ma) <= eps and \
                        material_equal(matb, mata):
                    hit = i
                    break
            if hit is not None:
                ma, _mata, bounda = la.pop(hit)
                binding_changed.append((name, ma, boundb, bounda))
                continue
            for i, (ma, mata, bounda) in enumerate(la):
                if maxdiff(mb, ma) <= eps and boundb == bounda:
                    hit = i
                    break
            if hit is None:
                rest_b.append((mb, matb, boundb))
            else:
                ma, mata, _bounda = la.pop(hit)
                material_changed.append((name, ma, matb, mata))
        rem_b += [(name, m, material)
                  for m, material, _bound in rest_b]
        rem_a += [(name, m, material)
                  for m, material, _bound in la]

    # 2. rigid-group matching: repeatedly take the candidate
    # covering the most elements (ties: deeper path first, then
    # path name, for determinism)
    groups = []
    tol = max(eps, 1e-6)
    while True:
        cands = _group_candidates(rem_b, rem_a, tol)
        if not cands:
            break
        cands.sort(key=lambda c: (-c[0], -c[1], c[2]))
        _, _, prefix, g, pairs = cands[0]
        pair_list = [(rem_b[bi][0], rem_b[bi][1], rem_a[ai][1])
                     for bi, ai in pairs]
        delta = tuple(
            sum(ma[12 + k] - mb[12 + k] for _, mb, ma in pair_list)
            / len(pair_list) for k in range(3))
        angle, axis = rotation_angle_axis(g)
        groups.append({"parent": prefix, "pairs": pair_list,
                       "transform": g, "delta": delta,
                       "angle": angle, "axis": axis})
        used_b = {bi for bi, _ in pairs}
        used_a = {ai for _, ai in pairs}
        rem_b = [e for i, e in enumerate(rem_b) if i not in used_b]
        rem_a = [e for i, e in enumerate(rem_a) if i not in used_a]

    # 3. greedy nearest pairing of the remainder, per name
    moved, added, removed = [], [], []
    gb, ga = group(norm(rem_b)), group(norm(rem_a))
    names = list(gb) + [n for n in ga if n not in gb]
    for name in names:
        rest_b = list(gb.get(name, []))
        la = list(ga.get(name, []))
        while rest_b and la:
            best = None  # (cost, bi, ai)
            for bi, (mb, _, _) in enumerate(rest_b):
                for ai, (ma, _, _) in enumerate(la):
                    cost = maxdiff(mb, ma)
                    if best is None or cost < best[0]:
                        best = (cost, bi, ai)
            cost, bi, ai = best
            # ambiguity: another candidate equally near either side
            ambiguous = False
            for aj, (ma, _, _) in enumerate(la):
                if aj != ai and abs(maxdiff(rest_b[bi][0], ma)
                                    - cost) <= eps:
                    ambiguous = True
            for bj, (mb, _, _) in enumerate(rest_b):
                if bj != bi and abs(maxdiff(mb, la[ai][0])
                                    - cost) <= eps:
                    ambiguous = True
            moved.append((name, rest_b.pop(bi)[0], la.pop(ai)[0],
                          ambiguous))
        removed += [(name, m) for m, _, _ in rest_b]
        added += [(name, m) for m, _, _ in la]

    # 4. rename detection: same parent path, equal transform
    def parent(name):
        return name.rsplit("/", 1)[0] if "/" in name else ""

    renamed = []
    rest_added = []
    removed_pool = list(removed)
    for name_a, mat_a in added:
        hit = None
        for i, (name_r, mat_r) in enumerate(removed_pool):
            if name_r != name_a and parent(name_r) == parent(name_a) \
                    and maxdiff(mat_r, mat_a) <= eps:
                hit = i
                break
        if hit is None:
            rest_added.append((name_a, mat_a))
        else:
            renamed.append((removed_pool.pop(hit)[0], name_a, mat_a))
    return {"unchanged": unchanged, "renamed": renamed,
            "material_changed": material_changed,
            "binding_changed": binding_changed,
            "groups": groups, "moved": moved,
            "added": rest_added, "removed": removed_pool}

def _proto_maxdiff(a, b):
    """Largest float difference between two prototype
    definitions (vertices, materials, UVs), or None when the
    shapes are not comparable element-wise (different counts).
    Topology, face slots, path table and paint scope are exact
    and compared separately."""
    if len(a[1]) != len(b[1]) or len(a[3]) != len(b[3]) \
            or len(a[5]) != len(b[5]):
        return None
    d = 0.0
    for va, vb in zip(a[1], b[1]):
        d = max(d, maxdiff(va, vb))
    for ma, mb in zip(a[3], b[3]):
        d = max(d, maxdiff(ma, mb))
    for ua, ub in zip(a[5], b[5]):
        d = max(d, maxdiff(ua, ub))
    return d


def _proto_equal(a, b, eps):
    if a[2] != b[2] or a[4] != b[4] or a[6] != b[6] \
            or a[7] != b[7] or a[8] != b[8]:
        return False
    d = _proto_maxdiff(a, b)
    return d is not None and d <= eps


def diff_prototypes(before, after, eps):
    """Compare prototype definitions (v1.14). before/after are
    {shape: [geo, ...]} from parse_prototypes. Returns
    (added, removed, changed): added/removed are
    [(shape, count)], changed is [(shape, before_geo,
    after_geo)] with same-shape leftovers paired in appearance
    order after exact (within eps) definitions match off --
    so reordering blocks or re-emitting the same definition
    is not a difference, and a reshaped prototype or a changed
    paint scope is, even when no element line moved."""
    added, removed, changed = [], [], []
    for shape in sorted(set(before) | set(after)):
        lb = list(before.get(shape, []))
        la = list(after.get(shape, []))
        rest_b = []
        for gb in lb:
            hit = None
            for i, ga in enumerate(la):
                if _proto_equal(gb, ga, eps):
                    hit = i
                    break
            if hit is None:
                rest_b.append(gb)
            else:
                la.pop(hit)
        pairs = min(len(rest_b), len(la))
        for gb, ga in zip(rest_b[:pairs], la[:pairs]):
            changed.append((shape, gb, ga))
        if len(la) > pairs:
            added.append((shape, len(la) - pairs))
        if len(rest_b) > pairs:
            removed.append((shape, len(rest_b) - pairs))
    return added, removed, changed


def fmt(v):
    return f"{v:.9g}"


def report(before_name, after_name, before, after, other_b, other_a,
           eps, show_unchanged, by_name, notes_b=None, notes_a=None,
           protos_b=None, protos_a=None):
    d = diff_instances(before, after, eps)
    lines = [f"diff {before_name} -> {after_name} eps {eps:g}",
             f"instances before {len(before)} after {len(after)}"]
    if other_b["geometry"] or other_a["geometry"] \
            or other_b["splat"] or other_a["splat"]:
        lines.append(
            "geometry/splat lines not diffed "
            f"(before geometry {other_b['geometry']} "
            f"splat {other_b['splat']}; after geometry "
            f"{other_a['geometry']} splat {other_a['splat']})")
    if show_unchanged:
        for name, mat in sorted(d["unchanged"]):
            lines.append(f"unchanged {name} at {fmt(mat[12])} "
                         f"{fmt(mat[13])} {fmt(mat[14])}")
    for old, new, _ in sorted(d["renamed"]):
        lines.append(f"renamed {old} -> {new}")
    for name, _mat, _mb, _ma in sorted(d["material_changed"]):
        lines.append(f"material-changed {name}")
    for name, _mat, _bb, _ba in sorted(d["binding_changed"]):
        lines.append(f"binding-changed {name}")
    p_added, p_removed, p_changed = diff_prototypes(
        protos_b or {}, protos_a or {}, eps)
    for shape, count in p_added:
        lines.append(f"prototype-added {shape}"
                     + (f" count {count}" if count > 1 else ""))
    for shape, count in p_removed:
        lines.append(f"prototype-removed {shape}"
                     + (f" count {count}" if count > 1 else ""))
    for shape, gb, ga in p_changed:
        line = f"prototype-changed {shape}"
        if gb[8] != ga[8]:
            line += f" paint {gb[8] or '(full)'} -> " \
                    f"{ga[8] or '(full)'}"
        if len(gb[2]) != len(ga[2]):
            line += f" faces {len(gb[2])} -> {len(ga[2])}"
        if len(gb[1]) != len(ga[1]):
            line += f" vertices {len(gb[1])} -> {len(ga[1])}"
        if gb[3] != ga[3] or gb[4] != ga[4]:
            line += " materials-changed"
        if gb[6] != ga[6] or gb[7] != ga[7]:
            line += " paths-changed"
        md = _proto_maxdiff(gb, ga)
        if md is not None and md > eps:
            line += f" maxdiff {fmt(md)}"
        lines.append(line)
    n_grouped = 0
    for grp in sorted(d["groups"], key=lambda g: g["parent"]):
        n_grouped += len(grp["pairs"])
        delta = grp["delta"]
        dist = sum(x * x for x in delta) ** 0.5
        line = (f"moved-group {grp['parent'] or '(root)'} "
                f"count {len(grp['pairs'])} "
                f"delta {fmt(delta[0])} {fmt(delta[1])} "
                f"{fmt(delta[2])} dist {fmt(dist)}")
        if grp["angle"] > 1e-4:
            ax = grp["axis"]
            line += (f" rotation {fmt(grp['angle'])} "
                     f"axis {fmt(ax[0])} {fmt(ax[1])} {fmt(ax[2])}")
        lines.append(line)
    if by_name:
        agg = {}
        for name, mb, ma, amb in d["moved"]:
            delta = [ma[12 + k] - mb[12 + k] for k in range(3)]
            dist = sum(x * x for x in delta) ** 0.5
            e = agg.setdefault(name, [0, 0.0, 0.0, False])
            e[0] += 1
            e[1] = max(e[1], dist)
            e[2] = max(e[2], maxdiff(mb, ma))
            e[3] = e[3] or amb
        for name in sorted(agg):
            n, maxdist, md, amb = agg[name]
            line = (f"moved {name} count {n} maxdist {fmt(maxdist)} "
                    f"maxdiff {fmt(md)}")
            if amb:
                line += " ambiguous-match"
            lines.append(line)
        for kind in ("added", "removed"):
            agg = {}
            for name, _ in d[kind]:
                agg[name] = agg.get(name, 0) + 1
            for name in sorted(agg):
                lines.append(f"{kind} {name} count {agg[name]}")
    else:
        moved_lines = []
        for name, mb, ma, amb in d["moved"]:
            delta = [ma[12 + k] - mb[12 + k] for k in range(3)]
            dist = sum(x * x for x in delta) ** 0.5
            line = (f"moved {name} delta {fmt(delta[0])} {fmt(delta[1])} "
                    f"{fmt(delta[2])} dist {fmt(dist)} "
                    f"maxdiff {fmt(maxdiff(mb, ma))}")
            if amb:
                line += " ambiguous-match"
            moved_lines.append((name, mb[12], mb[13], mb[14], line))
        lines += [entry[4] for entry in sorted(moved_lines)]
        for kind in ("added", "removed"):
            entries = sorted(
                (name, mat[12], mat[13], mat[14],
                 f"{kind} {name} at {fmt(mat[12])} {fmt(mat[13])} "
                 f"{fmt(mat[14])}")
                for name, mat in d[kind])
            lines += [entry[4] for entry in entries]
    n_moved = len(d["moved"]) + n_grouped
    n_mat = len(d["material_changed"])
    n_bind = len(d["binding_changed"])
    n_proto = len(p_changed) + sum(c for _, c in p_added) \
        + sum(c for _, c in p_removed)
    n_added, n_removed, n_changed = diff_notes(notes_b or {},
                                               notes_a or {})
    for target, key, text in n_added:
        lines.append(f"note-added {target + ' ' if target else ''}"
                     f"{key} {_quote(text)}")
    for target, key, text in n_removed:
        lines.append(f"note-removed {target + ' ' if target else ''}"
                     f"{key} {_quote(text)}")
    for target, key, tb, ta in n_changed:
        lines.append(f"note-changed {target + ' ' if target else ''}"
                     f"{key} {_quote(tb)} -> {_quote(ta)}")
    n_notes = len(n_added) + len(n_removed) + len(n_changed)
    n_diff = n_moved + len(d["renamed"]) + len(d["added"]) \
        + len(d["removed"]) + n_mat + n_bind + n_proto + n_notes
    summary = (f"summary unchanged {len(d['unchanged'])} "
               f"moved {n_moved} renamed {len(d['renamed'])} "
               f"added {len(d['added'])} removed {len(d['removed'])}")
    if n_mat:
        summary += f" material-changed {n_mat}"
    if n_bind:
        summary += f" binding-changed {n_bind}"
    if n_proto:
        summary += f" prototypes-changed {n_proto}"
    if n_notes:
        summary += f" notes-changed {n_notes}"
    lines.append(summary)
    lines.append("result " + ("identical" if n_diff == 0 else "different"))
    return lines, n_diff


USAGE = ("usage: diff_scenes.py <before.scene> <after.scene> "
         "[--eps <eps>] [--time <t>] [--show-unchanged] "
         "[--by-name]")


def main(argv):
    args = argv[1:]
    if any(a in ("--help", "-h") for a in args):
        print(USAGE)
        return 0
    eps = 1e-6
    time_t = None
    show_unchanged = "--show-unchanged" in args
    by_name = "--by-name" in args
    scenes = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--show-unchanged", "--by-name"):
            i += 1
        elif a == "--eps" and i + 1 < len(args):
            try:
                eps = float(args[i + 1])
            except ValueError:
                print(f"invalid --eps value: {args[i + 1]}",
                      file=sys.stderr)
                return 2
            i += 2
        elif a == "--time" and i + 1 < len(args):
            time_t = args[i + 1]
            i += 2
        elif a.startswith("--"):
            print(f"unknown option: {a}", file=sys.stderr)
            return 2
        else:
            scenes.append(a)
            i += 1
    if len(scenes) != 2:
        print(USAGE, file=sys.stderr)
        return 2
    for scene in scenes:
        if not os.path.exists(scene):
            print(f"no such scene file: {scene}", file=sys.stderr)
            return 2
    out_b = run_scene(scenes[0], time_t)
    out_a = run_scene(scenes[1], time_t)
    before, other_b = parse_instances(out_b)
    after, other_a = parse_instances(out_a)
    lines, n_diff = report(scenes[0], scenes[1], before, after,
                           other_b, other_a, eps, show_unchanged,
                           by_name, parse_notes(out_b),
                           parse_notes(out_a),
                           parse_prototypes(out_b),
                           parse_prototypes(out_a))
    print("\n".join(lines))
    return 0 if n_diff == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
