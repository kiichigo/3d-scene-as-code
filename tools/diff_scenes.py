#!/usr/bin/env python3
"""Structural diff between two evaluated scenes (v0.21).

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
  moved <name> delta <dx> <dy> <dz> dist <d> maxdiff <x>
  added <name> at <x> <y> <z>
  removed <name> at <x> <y> <z>
  summary unchanged <n> moved <n> renamed <n> added <n> removed <n>
  result identical|different

Matching rules (deterministic; identity is only as good as the
names the author assigned):

  1. Same full name, transforms equal within eps (max abs element
     difference): unchanged. This is matched first, so a part that
     did not move is never paired with a different part.
  2. Remaining same-name elements are paired greedily by nearest
     transform (smallest max-abs element difference, ties broken
     by appearance order) and reported as moved, with the
     translation delta. If two candidates are equally near
     (within eps), the line is marked "ambiguous-match": the
     pairing is a convention, not a recovered identity.
  3. Leftovers whose name exists on only one side are added /
     removed -- except that a removed and an added element with
     the same parent path and equal transform (within eps) are
     reported as renamed (material override via instances_rename
     shows up this way). A rename combined with a move is not
     detected; it appears as removed + added.

Exit code: 0 = identical (within eps), 1 = different,
2 = usage / build error. Assert failures in either scene are
reported on stderr but do not stop the diff: comparing a scene
whose asserts fail is often exactly what you want. Geometry and
splat output lines are not diffed (counted in a note line when
present); the numeric output remains the source of truth.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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
    """Returns (instances, other_counts). Instance = (name, mat16)."""
    instances = []
    other = {"geometry": 0, "splat": 0}
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "instance":
            rest = parts[1:]
            try:
                float(rest[0])
                name = "(none)"
            except (ValueError, IndexError):
                name, rest = rest[0], rest[1:]
            instances.append((name, tuple(float(x) for x in rest)))
        elif parts[0] in other:
            other[parts[0]] += 1
    return instances, other


def maxdiff(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def diff_instances(before, after, eps):
    """Classify elements. Returns dict of lists:
    unchanged [(name, mat)], renamed [(old, new, mat)],
    moved [(name, before_mat, after_mat, ambiguous)],
    added [(name, mat)], removed [(name, mat)]."""
    def group(items):
        g = {}
        for name, mat in items:
            g.setdefault(name, []).append(mat)
        return g

    gb, ga = group(before), group(after)
    names = list(gb) + [n for n in ga if n not in gb]
    unchanged, moved, added, removed = [], [], [], []
    for name in names:
        lb = list(gb.get(name, []))
        la = list(ga.get(name, []))
        # 1. exact (within eps) matching first
        rest_b = []
        for mb in lb:
            hit = None
            for i, ma in enumerate(la):
                if maxdiff(mb, ma) <= eps:
                    hit = i
                    break
            if hit is None:
                rest_b.append(mb)
            else:
                unchanged.append((name, la.pop(hit)))
        # 2. greedy nearest pairing of the remainder -> moved
        while rest_b and la:
            best = None  # (cost, bi, ai)
            for bi, mb in enumerate(rest_b):
                for ai, ma in enumerate(la):
                    cost = maxdiff(mb, ma)
                    if best is None or cost < best[0]:
                        best = (cost, bi, ai)
            cost, bi, ai = best
            # ambiguity: another candidate equally near for either side
            ambiguous = False
            for aj, ma in enumerate(la):
                if aj != ai and abs(maxdiff(rest_b[bi], ma) - cost) <= eps:
                    ambiguous = True
            for bj, mb in enumerate(rest_b):
                if bj != bi and abs(maxdiff(mb, la[ai]) - cost) <= eps:
                    ambiguous = True
            moved.append((name, rest_b.pop(bi), la.pop(ai), ambiguous))
        removed += [(name, m) for m in rest_b]
        added += [(name, m) for m in la]

    # 3. rename detection: same parent path, equal transform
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
    return {"unchanged": unchanged, "renamed": renamed, "moved": moved,
            "added": rest_added, "removed": removed_pool}


def fmt(v):
    return f"{v:.9g}"


def report(before_name, after_name, before, after, other_b, other_a,
           eps, show_unchanged, by_name):
    d = diff_instances(before, after, eps)
    lines = [f"diff {before_name} -> {after_name} eps {eps:g}",
             f"instances before {len(before)} after {len(after)}"]
    if other_b["geometry"] or other_a["geometry"] \
            or other_b["splat"] or other_a["splat"]:
        lines.append(
            "note geometry/splat lines not diffed "
            f"(before geometry {other_b['geometry']} "
            f"splat {other_b['splat']}; after geometry "
            f"{other_a['geometry']} splat {other_a['splat']})")
    if show_unchanged:
        for name, mat in sorted(d["unchanged"]):
            lines.append(f"unchanged {name} at {fmt(mat[12])} "
                         f"{fmt(mat[13])} {fmt(mat[14])}")
    for old, new, _ in sorted(d["renamed"]):
        lines.append(f"renamed {old} -> {new}")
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
    n_diff = len(d["moved"]) + len(d["renamed"]) + len(d["added"]) \
        + len(d["removed"])
    lines.append(
        f"summary unchanged {len(d['unchanged'])} "
        f"moved {len(d['moved'])} renamed {len(d['renamed'])} "
        f"added {len(d['added'])} removed {len(d['removed'])}")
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
    before, other_b = parse_instances(run_scene(scenes[0], time_t))
    after, other_a = parse_instances(run_scene(scenes[1], time_t))
    lines, n_diff = report(scenes[0], scenes[1], before, after,
                           other_b, other_a, eps, show_unchanged,
                           by_name)
    print("\n".join(lines))
    return 0 if n_diff == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
