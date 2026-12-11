#!/usr/bin/env python3
"""Tests for the structural diff tool (v0.21).

Unit checks drive diff_instances directly (unchanged / moved /
renamed / added / removed / ambiguous pairing / exact-match-first
for same-name duplicates); CLI checks run real scenes: identical
scenes exit 0, the override pair reports exactly the intended
changes with everything else unchanged, and eps controls whether
a tiny shift counts as a move.

Run: python3 tests/test_diff.py
"""
import importlib.util
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "diff_scenes", os.path.join(ROOT, "tools", "diff_scenes.py"))
diff_scenes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diff_scenes)


def mat(x=0.0, y=0.0, z=0.0, sx=1.0):
    m = [0.0] * 16
    m[0] = sx
    m[5] = m[10] = m[15] = 1.0
    m[12], m[13], m[14] = x, y, z
    return tuple(m)


def unit_checks():
    checks = 0
    d = diff_scenes.diff_instances

    # unchanged + moved + added + removed + renamed in one scene
    before = [("room/floor", mat()), ("room/chair1/leg", mat(x=1)),
              ("room/desk/desk_top", mat(y=0.7)),
              ("room/rug", mat(z=-1))]
    after = [("room/floor", mat()),
             ("room/chair1/leg", mat(x=1.5)),
             ("room/desk/desk_top_walnut", mat(y=0.7)),
             ("room/lamp", mat(x=2))]
    r = d(before, after, 1e-6)
    assert len(r["unchanged"]) == 1, r
    assert len(r["moved"]) == 1 and r["moved"][0][0] == "room/chair1/leg"
    assert r["renamed"] == [("room/desk/desk_top",
                             "room/desk/desk_top_walnut", mat(y=0.7))], r
    assert [n for n, _ in r["added"]] == ["room/lamp"], r
    assert [n for n, _ in r["removed"]] == ["room/rug"], r
    checks += 1

    # rename + move is not a rename: removed + added
    r = d([("a/top", mat())], [("a/top_walnut", mat(x=1))], 1e-6)
    assert not r["renamed"] and len(r["added"]) == 1 \
        and len(r["removed"]) == 1, r
    checks += 1

    # same-name duplicates: exact match first, so the unmoved leg
    # stays unchanged and only the other is reported moved
    before = [("leg", mat(x=0)), ("leg", mat(x=1))]
    after = [("leg", mat(x=1)), ("leg", mat(x=2))]
    r = d(before, after, 1e-6)
    assert len(r["unchanged"]) == 1 and len(r["moved"]) == 1, r
    assert r["moved"][0][1] == mat(x=0) and r["moved"][0][2] == mat(x=2)
    checks += 1

    # count change within one name: nearest pairing, leftover added
    before = [("tread", mat(y=0)), ("tread", mat(y=1))]
    after = [("tread", mat(y=0)), ("tread", mat(y=1)),
             ("tread", mat(y=2))]
    r = d(before, after, 1e-6)
    assert len(r["unchanged"]) == 2 and len(r["added"]) == 1 \
        and not r["moved"], r
    checks += 1

    # ambiguous pairing is flagged, not hidden: one post, two
    # equally near candidates after the change
    before = [("post", mat(x=0))]
    after = [("post", mat(x=1)), ("post", mat(x=-1))]
    r = d(before, after, 1e-6)
    assert len(r["moved"]) == 1 and r["moved"][0][3] is True, r
    assert len(r["added"]) == 1, r
    checks += 1

    # eps: a shift below eps is unchanged, above eps is moved
    before = [("box", mat())]
    after = [("box", mat(x=1e-7))]
    assert len(d(before, after, 1e-6)["unchanged"]) == 1
    assert len(d(before, after, 1e-9)["moved"]) == 1
    checks += 1

    # unnamed elements key on "(none)" and still diff
    r = d([("(none)", mat())], [("(none)", mat(x=3))], 1e-6)
    assert len(r["moved"]) == 1, r
    checks += 1
    return checks


def cli(*args):
    return subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools", "diff_scenes.py")]
        + list(args), capture_output=True, text=True, cwd=ROOT)


def cli_checks():
    checks = 0

    # identical scenes: exit 0
    r = cli("examples/override.scene", "examples/override.scene")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "result identical" in r.stdout
    assert "summary unchanged 68 moved 0 renamed 0 added 0 " \
        "removed 0" in r.stdout
    checks += 1

    # the override pair: exactly the intended changes
    r = cli("examples/override_base.scene", "examples/override.scene")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "renamed room/desk/desk_top -> " \
        "room/desk/desk_top_walnut" in r.stdout
    assert "added room/rug_red" in r.stdout
    assert "removed room/rug " in r.stdout
    # only chair back parts moved; everything else untouched
    moved = [ln for ln in r.stdout.splitlines()
             if ln.startswith("moved ")]
    assert len(moved) == 8, moved
    assert all("back_post" in ln or "back_slat" in ln
               for ln in moved), moved
    assert "summary unchanged 58 moved 8 renamed 1 added 1 " \
        "removed 1" in r.stdout
    checks += 1

    # --by-name aggregates; --show-unchanged lists the rest
    r = cli("examples/override_base.scene", "examples/override.scene",
            "--by-name", "--show-unchanged")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "moved room/chairs/chair1/back_post count 2" in r.stdout
    assert "unchanged room/floor at" in r.stdout
    checks += 1

    # eps through the CLI: 1e-7 shift
    with tempfile.TemporaryDirectory() as td:
        def scene(name, x):
            path = os.path.join(td, name)
            with open(path, "w") as f:
                f.write('scene { instance "box" '
                        f'mat4_translation(vec3({x}, 0.0, 0.0)); }}')
            return path
        a = scene("a.scene", "0.0")
        b = scene("b.scene", "0.0000001")
        r = cli(a, b)
        assert r.returncode == 0 and "result identical" in r.stdout, \
            r.stdout + r.stderr
        r = cli(a, b, "--eps", "1e-9")
        assert r.returncode == 1 and "moved box" in r.stdout, \
            r.stdout + r.stderr
    checks += 1

    # usage / missing file: exit 2, no traceback
    r = cli("examples/override.scene")
    assert r.returncode == 2 and "usage:" in r.stderr
    r = cli("examples/nope.scene", "examples/override.scene")
    assert r.returncode == 2 and "no such scene file" in r.stderr
    assert "Traceback" not in r.stderr
    checks += 1

    # --help is a clean usage print; invalid --eps is not a traceback
    r = cli("--help")
    assert r.returncode == 0 and "usage: diff_scenes.py" in r.stdout
    r = cli("examples/override.scene", "examples/override.scene",
            "--eps", "wide")
    assert r.returncode == 2 and "invalid --eps value" in r.stderr
    assert "Traceback" not in r.stderr
    checks += 1
    return checks


def main():
    checks = unit_checks() + cli_checks()
    print(f"test_diff: {checks} checks passed")


if __name__ == "__main__":
    main()
