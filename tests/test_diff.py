#!/usr/bin/env python3
"""Tests for the structural diff tool (v0.21, rigid-group
matching v0.29).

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

    # material-only change (v0.37): same transform, different
    # explicit material -> material_changed, not unchanged; gaining
    # a material where there was none counts too
    green = (0.1, 0.5, 0.15, 1.0, 0.6)
    red = (0.5, 0.05, 0.05, 1.0, 0.6)
    r = d([("plant/leaf", mat(), green), ("room/floor", mat())],
          [("plant/leaf", mat(), red), ("room/floor", mat(), green)],
          1e-6)
    assert len(r["material_changed"]) == 2, r
    assert not r["unchanged"] and not r["moved"], r
    checks += 1
    r = d([("plant/leaf", mat(), green)],
          [("plant/leaf", mat(), green)], 1e-6)
    assert len(r["unchanged"]) == 1 \
        and not r["material_changed"], r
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


    # rigid-group matching (v0.29): a chair-like set with
    # duplicate legs moved as one unit groups instead of
    # ambiguous nearest pairing
    def chair_parts(dx=0.0, dz=0.0, back_sy=1.0):
        parts = [("p/chair/leg", mat(x=-0.2 + dx, z=-0.2 + dz)),
                 ("p/chair/leg", mat(x=0.2 + dx, z=-0.2 + dz)),
                 ("p/chair/leg", mat(x=-0.2 + dx, z=0.2 + dz)),
                 ("p/chair/leg", mat(x=0.2 + dx, z=0.2 + dz)),
                 ("p/chair/seat", mat(x=dx, y=0.45, z=dz)),
                 ("p/chair/back", mat(x=dx, y=0.7, z=-0.2 + dz))]
        if back_sy != 1.0:
            name, m = parts[-1]
            m = list(m)
            m[5] = back_sy
            m[13] = 0.45 + 0.25 * back_sy
            parts[-1] = (name, tuple(m))
        return parts

    r = d(chair_parts(), chair_parts(dz=1.0), 1e-6)
    assert len(r["groups"]) == 1 and not r["moved"], r
    g = r["groups"][0]
    assert g["parent"] == "p/chair" and len(g["pairs"]) == 6, g
    assert abs(g["delta"][2] - 1.0) < 1e-9 and g["angle"] == 0.0, g
    checks += 1

    # rotation group: quarter turn about Y through the origin
    rot = (0.0, 0.0, -1.0, 0.0, 0.0, 1.0, 0.0, 0.0,
           1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    before = chair_parts()
    after = [(n, diff_scenes.mat_mult(rot, m)) for n, m in before]
    r = d(before, after, 1e-6)
    assert len(r["groups"]) == 1 and not r["moved"], r
    g = r["groups"][0]
    assert abs(g["angle"] - 1.5707963267948966) < 1e-9, g
    assert abs(abs(g["axis"][1]) - 1.0) < 1e-9, g
    checks += 1

    # partial change inside a moved group: the rigid majority
    # groups, the resized back falls through to moved
    r = d(chair_parts(), chair_parts(dz=1.0, back_sy=2.0), 1e-6)
    assert len(r["groups"]) == 1, r
    assert len(r["groups"][0]["pairs"]) == 5, r
    assert [n for n, _, _, _ in r["moved"]] == ["p/chair/back"], r
    checks += 1

    # ambiguous group is not taken: two posts symmetric about
    # the origin can reach the after set by +90 or -90 degrees
    before = [("g/post", mat(x=1)), ("g/post", mat(x=-1))]
    after = [("g/post", mat(z=1)), ("g/post", mat(z=-1))]
    r = d(before, after, 1e-6)
    assert not r["groups"] and len(r["moved"]) == 2, r
    checks += 1

    # scale change is not rigid: no group, plain moved pairing
    before = [("g/a", mat(x=0)), ("g/b", mat(x=1)), ("g/c", mat(x=2))]
    after = [("g/a", mat(x=0, sx=2.0)), ("g/b", mat(x=2, sx=2.0)),
             ("g/c", mat(x=4, sx=2.0))]
    r = d(before, after, 1e-6)
    assert not r["groups"] and len(r["moved"]) == 3, r
    checks += 1

    # unnamed elements key on "(none)" and still diff
    r = d([("(none)", mat())], [("(none)", mat(x=3))], 1e-6)
    assert len(r["moved"]) == 1, r
    checks += 1

    # binding flip (v1.14): same transform/material, bound vs
    # plain box is binding-changed, not unchanged
    r = d([("shelf/book", mat(), None, "book")],
          [("shelf/book", mat(), None, None)], 1e-6)
    assert len(r["binding_changed"]) == 1, r
    assert not r["unchanged"] and not r["moved"], r
    checks += 1
    r = d([("shelf/book", mat(), None, "book")],
          [("shelf/book", mat(), None, "book")], 1e-6)
    assert len(r["unchanged"]) == 1 \
        and not r["binding_changed"], r
    checks += 1

    # prototype definitions (v1.14): identical, reshaped,
    # paint-scope change, added/removed, multiset matching
    def proto(verts, paint=None, faces=((0, 1, 2),)):
        return ("book", list(verts), list(faces), [], [-1] * len(faces),
                [], [], [-1] * len(faces), paint)
    tri = [(-0.5, -0.5, 0.5), (0.5, -0.5, 0.5), (0.0, 0.5, 0.5)]
    dp = diff_scenes.diff_prototypes
    added, removed, changed = dp({"book": [proto(tri)]},
                                 {"book": [proto(tri)]}, 1e-6)
    assert not added and not removed and not changed
    checks += 1
    wider = [(-0.4, -0.5, 0.5), (0.5, -0.5, 0.5), (0.0, 0.5, 0.5)]
    added, removed, changed = dp({"book": [proto(tri)]},
                                 {"book": [proto(wider)]}, 1e-6)
    assert len(changed) == 1 and not added and not removed
    checks += 1
    added, removed, changed = dp(
        {"book": [proto(tri)]},
        {"book": [proto(tri, paint="cover")]}, 1e-6)
    assert len(changed) == 1 and changed[0][2][8] == "cover"
    checks += 1
    added, removed, changed = dp({}, {"book": [proto(tri)]}, 1e-6)
    assert added == [("book", 1)] and not removed and not changed
    added, removed, changed = dp({"book": [proto(tri)]}, {}, 1e-6)
    assert removed == [("book", 1)] and not added and not changed
    checks += 1
    # same definition twice on one side, once on the other:
    # one exact match, one surplus -- not a change
    added, removed, changed = dp(
        {"book": [proto(tri), proto(tri)]},
        {"book": [proto(tri)]}, 1e-6)
    assert removed == [("book", 1)] and not changed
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


    # experiment 2 (v0.29): the chair move is one rigid group
    # with the true 1.0 m delta; summary counts are unchanged
    r = cli("examples/room.scene",
            "experiments/exp_c_room_edit.scene", "--by-name")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "moved-group chairs/chair1 count 13 delta 0 0 " \
        "0.999999998 dist 0.999999998" in r.stdout, r.stdout
    assert "chairs/chair1/leg" not in r.stdout, r.stdout
    assert "summary unchanged 28 moved 40 renamed 0 added 7 " \
        "removed 0" in r.stdout, r.stdout
    checks += 1

    # rotation example: quarter turn reported as a group
    r = cli("examples/room.scene", "examples/room_chair_rotated.scene")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "moved-group chairs/chair1 count 13" in r.stdout, r.stdout
    assert "rotation 1.57079637 axis 0 1 0" in r.stdout, r.stdout
    assert "summary unchanged 55 moved 13 renamed 0 added 0 " \
        "removed 0" in r.stdout, r.stdout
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

    # semantic annotations (v0.39): a changed note text is a
    # difference even when no instance moved
    with tempfile.TemporaryDirectory() as td:
        def noted(name, window, extra=""):
            path = os.path.join(td, name)
            with open(path, "w") as f:
                f.write('scene { note "window_side" '
                        f'"{window}"; {extra} '
                        'instance "box" mat4_identity(); }')
            return path
        a = noted("a.scene", "north wall")
        b = noted("b.scene", "south wall",
                  'note "chairs/chair1" "role" "guest chair";')
        r = cli(a, b)
        assert r.returncode == 1, r.stdout + r.stderr
        assert 'note-changed window_side "north wall" -> ' \
            '"south wall"' in r.stdout, r.stdout
        assert 'note-added chairs/chair1 role "guest chair"' \
            in r.stdout, r.stdout
        assert "notes-changed 2" in r.stdout, r.stdout
        assert "result different" in r.stdout
        r = cli(a, a)
        assert r.returncode == 0 and "note-" not in r.stdout, \
            r.stdout + r.stderr
    checks += 1

    # prototype-only changes (v1.14): reshaping the prototype
    # or flipping the paint scope is a difference even though
    # every element line is unchanged; gaining/losing the
    # binding reports binding-changed + prototype-added/removed
    with tempfile.TemporaryDirectory() as td:
        def proto_scene(name, size="1.0", bind="prototypes_bind",
                        extra=""):
            path = os.path.join(td, name)
            with open(path, "w") as f:
                f.write(
                    "scene {"
                    f" let proto = geometry_box(vec3({size}, 1.0, 1.0));"
                    f" let table = {bind}(prototypes_empty(),"
                    f' "box", proto{extra});'
                    ' let parts = instances_one("box",'
                    " mat4_identity());"
                    " instanced parts with table; }")
            return path
        a = proto_scene("a.scene")
        b = proto_scene("b.scene", size="0.8")
        r = cli(a, b)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "prototype-changed box maxdiff" in r.stdout, r.stdout
        assert "summary unchanged 1" in r.stdout, r.stdout
        assert "prototypes-changed 1" in r.stdout, r.stdout
        c = proto_scene("c.scene", bind="prototypes_bind_paint",
                        extra=', "cover"')
        r = cli(a, c)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "prototype-changed box paint (full) -> cover" \
            in r.stdout, r.stdout
        plain = os.path.join(td, "plain.scene")
        with open(plain, "w") as f:
            f.write('scene { instance instances_one("box",'
                    " mat4_identity()); }")
        r = cli(a, plain)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "binding-changed box" in r.stdout, r.stdout
        assert "prototype-removed box" in r.stdout, r.stdout
        r = cli(plain, a)
        assert "binding-changed box" in r.stdout, r.stdout
        assert "prototype-added box" in r.stdout, r.stdout
        r = cli(a, a)
        assert r.returncode == 0 and "prototype-" not in r.stdout, \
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
