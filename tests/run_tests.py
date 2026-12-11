#!/usr/bin/env python3
"""Test harness: compile each case scene, run it, compare numeric output.

Case format: tests/cases/<name>.scene plus <name>.json:
  {"instances": [{"name": "root" (optional), "m": [16 floats column-major],
                  "material": [r, g, b, opacity, roughness] or
                  [r, g, b, opacity, roughness, er, eg, eb] or null
                  (optional; checked only when present, v0.37;
                  emissive v0.57, omitted triplet = zero)}],
   "outputs":   [{"kind": "f32", "v": 1.5},
                 {"kind": "vec3", "v": [x, y, z]},
                 {"kind": "bool", "v": 1},
                 {"kind": "shape", "v": "leg"},
                 {"kind": "path", "v": "room/chair1"},
                 {"kind": "mat4", "v": [16 floats]}]}
or for compile-error cases:
  {"error_contains": "substring of the expected error message"}
Optional keys:
  "args": ["--time", "1.0"]  -- passed to the scene executable
  "frames": {"count": N, "instances_per_frame": M}
      -- for --frames runs: frame marker lines and per-frame counts
  "assert_fail_contains": ["substring", ...]
      -- the run must exit nonzero and its stdout must contain each
         substring (labeled assert / failure value display checks);
         instances/outputs expectations still apply
  "stdout_count": {"substring": n, ...}
      -- each substring must occur exactly n times in stdout
         (v0.43: require FAIL lines are silent on success and
         deduplicated to one per require site on failure)
  "stderr_contains": ["substring", ...]
      -- the run must exit nonzero and its stderr must contain each
         substring (runtime errors, e.g. array index out of range);
         stdout expectations still apply
  "summary": {"instances": N, "shapes": {"leg": 4, ...},
              "bounds_min": [x, y, z], "bounds_max": [x, y, z],
              "splats": M, "splat_bounds_min": [...],
              "splat_bounds_max": [...]}
      -- for --summary runs: the compact outliner block
  "splats": [[13 floats], ...]
      -- expected `splat` lines (pos3, cov6, opacity, color3), v0.10
  "notes": [[target-or-null, key, text], ...]
      -- expected `note` lines in emission order (v0.39); the
         summary block may carry the same list under "notes"
  "geometries": [{"name": "vase", "vertices": N, "faces": M,
                  "materials": [[r,g,b,opacity,roughness] or
                                [r,g,b,opacity,roughness,er,eg,eb],
                                ...],
                  "face_materials": [slot or -1 per face],
                  "uvs": [[u, v], ...] or null,
                  "paths": ["room/armchair", ...],
                  "face_paths": [slot or -1 per face]}, ...]
      -- expected geometry blocks (header counts; vertex/face lines
         are counted and cross-checked), v0.12; materials /
         face_materials checked only when present, v0.38; uvs
         checked only when present (null = no UV attribute), v0.72;
         paths / face_paths checked only when present, v0.75

Also verifies whole-graph optimization: after opt -O2, no call to a
compound__ function may remain (boundaries erased by inlining).
"""
import importlib.util
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = os.path.join(ROOT, "tests", "cases")
TOL = 1e-5

spec = importlib.util.spec_from_file_location(
    "dcc_cli", os.path.join(ROOT, "dcc.py"))
dcc_cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dcc_cli)
from dcc.lexer import CompileError  # noqa: E402


def close(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=TOL)


def parse_output(text):
    instances, outputs, asserts, frames, summaries = [], [], [], [], []
    requires = []
    notes = []
    splats = []
    geometries = []
    instanced = []
    geo = None
    summary = None
    lines = text.strip().splitlines()
    li = 0
    while li < len(lines):
        line = lines[li]
        li += 1
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "summary":
            if parts[1] == "instances":
                summary = {"instances": int(parts[2]), "shapes": {}}
                summaries.append(summary)
            elif parts[1] == "shape":
                summary["shapes"][parts[2]] = int(parts[3])
            elif parts[1] in ("bounds_min", "bounds_max",
                              "splat_bounds_min", "splat_bounds_max"):
                summary[parts[1]] = [float(x) for x in parts[2:5]]
            elif parts[1] == "note":
                toks = shlex.split(line)
                summary.setdefault("notes", []).append(
                    [None, toks[2], toks[3]] if len(toks) == 4
                    else [toks[2], toks[3], toks[4]])
            elif parts[1] == "splats":
                summary["splats"] = int(parts[2])
            elif parts[1] == "geometries":
                summary["geometries"] = int(parts[2])
            elif parts[1] == "geometry_vertices":
                summary["geometry_vertices"] = int(parts[2])
            elif parts[1] == "geometry_faces":
                summary["geometry_faces"] = int(parts[2])
            elif parts[1] == "geometry":
                # face-budget breakdown (v0.78): per emitted
                # geometry, emission order
                summary.setdefault("geometry_list", []).append(
                    [None if parts[2] == "(none)" else parts[2],
                     int(parts[3]), int(parts[4])])
            elif parts[1] == "geometry_path":
                summary.setdefault("geometry_paths", {})[
                    parts[2]] = int(parts[3])
            elif parts[1] == "instanced_prototypes":
                summary["instanced_prototypes"] = int(parts[2])
            elif parts[1] in ("instance_faces", "total_faces"):
                summary[parts[1]] = int(parts[2])
            elif parts[1] in ("geometry_bounds_min",
                              "geometry_bounds_max"):
                summary[parts[1]] = [float(x) for x in parts[2:5]]
            else:
                raise AssertionError(f"unparsed summary line: {line!r}")
        elif parts[0] == "frame":
            frames.append({"index": int(parts[1]),
                           "t": float(parts[2].split("=")[1]),
                           "instances": 0})
        elif parts[0] == "splat":
            splats.append([float(x) for x in parts[1:]])
        elif parts[0] == "instanced":
            nproto, nelem = int(parts[1]), int(parts[2])
            group = {"prototypes": {}, "elements": []}
            instanced.append(group)
            for _ in range(nproto):
                hp = lines[li].split(); li += 1
                assert hp[0] == "prototype", f"bad prototype: {hp}"
                pgeo = {"name": hp[1], "vertices": int(hp[2]),
                        "faces": int(hp[3]), "vertex_lines": 0,
                        "face_lines": 0, "materials": [],
                        "face_materials": [], "uvs": [],
                        "paths": [], "face_paths": [],
                        "paint": None}
                group["prototypes"][hp[1]] = pgeo
                if li < len(lines) and \
                        lines[li].split()[:1] == \
                        ["prototype_paint"]:
                    # partial-paint internal path (v1.02)
                    pgeo["paint"] = lines[li].split()[1]
                    li += 1
                while li < len(lines) and lines[li].split()[:1] in (
                        ["prototype_material"], ["prototype_path"]):
                    pp = lines[li].split(); li += 1
                    if pp[0] == "prototype_material":
                        pgeo["materials"].append(
                            [float(x) for x in pp[1:]])
                    else:
                        pgeo["paths"].append(pp[1])
                for _ in range(pgeo["vertices"]):
                    pp = lines[li].split(); li += 1
                    assert pp[0] == "prototype_vertex", pp
                    if len(pp) == 6:
                        pgeo["uvs"].append([float(pp[4]),
                                            float(pp[5])])
                    pgeo["vertex_lines"] += 1
                for _ in range(pgeo["faces"]):
                    pp = lines[li].split(); li += 1
                    assert pp[0] == "prototype_face", pp
                    idx = [int(x) for x in pp[1:]]
                    assert all(0 <= i < pgeo["vertices"]
                               for i in idx[:3])
                    pgeo["face_materials"].append(
                        idx[3] if len(idx) >= 4 else -1)
                    pgeo["face_paths"].append(
                        idx[4] if len(idx) == 5 else -1)
                    pgeo["face_lines"] += 1
                assert pgeo["vertex_lines"] == pgeo["vertices"]
                assert pgeo["face_lines"] == pgeo["faces"]
            for _ in range(nelem):
                pp = lines[li].split(); li += 1
                assert pp[0] == "instance", pp
                rest = pp[1:]
                name = None
                try:
                    float(rest[0])
                except ValueError:
                    name, rest = rest[0], rest[1:]
                elem = {"name": name,
                        "m": [float(x) for x in rest[:16]],
                        "material": None}
                if li < len(lines) and \
                        lines[li].split()[:1] == ["material"]:
                    mp = lines[li].split(); li += 1
                    elem["material"] = [float(x) for x in mp[1:]]
                group["elements"].append(elem)
                instances.append(elem)
                if frames:
                    frames[-1]["instances"] += 1
            geo = None
        elif parts[0] == "geometry":
            geo = {"name": None if parts[1] == "(none)" else parts[1],
                   "vertices": int(parts[2]), "faces": int(parts[3]),
                   "vertex_lines": 0, "face_lines": 0,
                   "materials": [], "face_materials": [],
                   "uvs": [], "paths": [], "face_paths": []}
            geometries.append(geo)
        elif parts[0] == "vertex":
            assert geo is not None, f"vertex line outside geometry: {line!r}"
            assert len(parts) in (4, 6), \
                f"bad vertex line: {line!r}"
            [float(x) for x in parts[1:]]
            if len(parts) == 6:
                geo["uvs"].append([float(parts[4]),
                                   float(parts[5])])
            geo["vertex_lines"] += 1
        elif parts[0] == "geometry_material":
            assert geo is not None, \
                f"geometry_material outside geometry: {line!r}"
            assert len(parts) in (6, 9), \
                f"bad geometry_material line: {line!r}"
            geo["materials"].append([float(x) for x in parts[1:]])
        elif parts[0] == "geometry_path":
            assert geo is not None, \
                f"geometry_path outside geometry: {line!r}"
            assert len(parts) == 2, \
                f"bad geometry_path line: {line!r}"
            geo["paths"].append(parts[1])
        elif parts[0] == "face":
            assert geo is not None, f"face line outside geometry: {line!r}"
            idx = [int(x) for x in parts[1:]]
            assert len(idx) in (3, 4, 5), f"bad face line: {line!r}"
            assert all(0 <= i < geo["vertices"] for i in idx[:3]), \
                f"face index out of range: {line!r}"
            if len(idx) >= 4:
                assert idx[3] == -1 or 0 <= idx[3] < len(geo["materials"]), \
                    f"face material slot out of range: {line!r}"
                geo["face_materials"].append(idx[3])
            else:
                assert not geo["materials"], \
                    f"face line without material slot: {line!r}"
                geo["face_materials"].append(-1)
            if len(idx) == 5:
                assert -1 <= idx[4] < len(geo["paths"]), \
                    f"face path slot out of range: {line!r}"
                geo["face_paths"].append(idx[4])
            else:
                assert not geo["paths"], \
                    f"face line without path slot: {line!r}"
                geo["face_paths"].append(-1)
            geo["face_lines"] += 1
        elif parts[0] == "material":
            assert instances, "material line before any instance"
            assert len(parts) in (6, 9), \
                f"bad material line: {line!r}"
            instances[-1]["material"] = [float(x) for x in parts[1:]]
        elif parts[0] == "instance":
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            instances.append({"name": name,
                              "m": [float(x) for x in rest[:16]],
                              "material": None})
            if frames:
                frames[-1]["instances"] += 1
        elif parts[0] == "output":
            # named output (v1.25): output <name> <kind> ...;
            # unnamed keeps output <kind> ... (kind names are
            # reserved, so the two forms never collide)
            name = None
            if parts[1] not in ("f32", "i32", "bool", "vec3",
                                "mat4", "frame", "quat", "shape",
                                "path"):
                name, parts = parts[1], [parts[0]] + parts[2:]
            kind = parts[1]
            if kind in ("shape", "path"):
                # output shape <name> (v0.51) / output path <path>
                # (v0.52); the empty path (raycast miss, v1.24)
                # prints as a bare "output path" line
                entry = {"kind": kind,
                         "v": parts[2] if len(parts) > 2 else ""}
            else:
                vals = [float(x) for x in parts[2:]]
                entry = {"kind": kind,
                         "v": vals[0] if kind in ("f32", "bool",
                                                  "i32")
                         else vals}
            if name is not None:
                entry["name"] = name
            outputs.append(entry)
        elif parts[0] == "assert":
            asserts.append(line)
        elif parts[0] == "require":
            requires.append(line)
        elif parts[0] == "note":
            toks = shlex.split(line)
            assert len(toks) in (3, 4), f"bad note line: {line!r}"
            notes.append([None, toks[1], toks[2]] if len(toks) == 3
                         else [toks[1], toks[2], toks[3]])
        else:
            raise AssertionError(f"unparsed output line: {line!r}")
    for g in geometries:
        assert g["vertex_lines"] == g["vertices"], \
            f"geometry {g['name']!r}: {g['vertex_lines']} vertex " \
            f"lines != header {g['vertices']}"
        assert g["face_lines"] == g["faces"], \
            f"geometry {g['name']!r}: {g['face_lines']} face " \
            f"lines != header {g['faces']}"
        assert not g["uvs"] or len(g["uvs"]) == g["vertices"], \
            f"geometry {g['name']!r}: {len(g['uvs'])} UV pairs " \
            f"for {g['vertices']} vertices"
    return instances, outputs, asserts, frames, summaries, splats, \
        geometries, notes, requires, instanced


def check_case(name, src, expected, workdir):
    case_path = os.path.join(CASES, name + ".scene")
    if "error_contains" in expected:
        try:
            dcc_cli.compile_to_ir(src, base_dir=CASES, filename=case_path)
        except CompileError as e:
            assert expected["error_contains"] in str(e), \
                f"error {e!r} does not contain {expected['error_contains']!r}"
            return "error ok: " + str(e)
        raise AssertionError("expected a compile error, but it compiled")

    exe = os.path.join(workdir, name)
    info = dcc_cli.build(src, exe, os.path.join(ROOT, "build"),
                         use_cache=False, base_dir=CASES,
                         filename=case_path)
    # whole-graph optimization check: compounds must be inlined away.
    # Match actual calls only: inlined block labels like
    # "compound__stairs.exit728" legitimately remain in the IR.
    with open(info["opt_ir"]) as f:
        opt_ir = f.read()
    assert not re.search(r"call [^@]*@compound__", opt_ir), \
        "compound call survived optimization (boundary not erased)"

    r = subprocess.run([exe] + expected.get("args", []),
                       capture_output=True, text=True)
    if "assert_fail_contains" in expected:
        assert r.returncode != 0, \
            f"expected assert failure, exit 0: {r.stdout}{r.stderr}"
        for sub in expected["assert_fail_contains"]:
            assert sub in r.stdout, \
                f"stdout does not contain {sub!r}:\n{r.stdout}"
    elif "stderr_contains" in expected:
        assert r.returncode != 0, \
            f"expected runtime error, exit 0: {r.stdout}{r.stderr}"
        for sub in expected["stderr_contains"]:
            assert sub in r.stderr, \
                f"stderr does not contain {sub!r}:\n{r.stderr}"
    else:
        assert r.returncode == 0, f"exit {r.returncode}: {r.stdout}{r.stderr}"
    instances, outputs, asserts, frames, summaries, splats, \
        geometries, notes, requires, instanced = \
        parse_output(r.stdout)
    for sub, n in expected.get("stdout_count", {}).items():
        assert r.stdout.count(sub) == n, \
            f"stdout contains {sub!r} {r.stdout.count(sub)}x, " \
            f"expected {n}x:\n{r.stdout}"
    if "assert_fail_contains" not in expected and \
            "stderr_contains" not in expected:
        for a in asserts:
            assert a.startswith("assert ok"), f"scene assert failed: {a}"

    if "summary" in expected:
        exp = expected["summary"]
        assert len(summaries) == 1, \
            f"summary block count {len(summaries)} != 1"
        got = summaries[0]
        assert got["instances"] == exp["instances"], \
            f"summary instances {got['instances']} != {exp['instances']}"
        assert got["shapes"] == exp["shapes"], \
            f"summary shapes {got['shapes']} != {exp['shapes']}"
        if "splats" in exp:
            assert got.get("splats") == exp["splats"], \
                f"summary splats {got.get('splats')} != {exp['splats']}"
        for key in ("geometries", "geometry_vertices",
                    "geometry_faces", "instance_faces",
                    "total_faces", "instanced_prototypes"):
            if key in exp:
                assert got.get(key) == exp[key], \
                    f"summary {key} {got.get(key)} != {exp[key]}"
        for key in ("geometry_list", "geometry_paths"):
            if key in exp:
                assert got.get(key) == exp[key], \
                    f"summary {key} {got.get(key)} != {exp[key]}"
        if "notes" in exp:
            assert got.get("notes", []) == exp["notes"], \
                f"summary notes {got.get('notes')} != {exp['notes']}"
        for key in ("bounds_min", "bounds_max",
                    "splat_bounds_min", "splat_bounds_max",
                    "geometry_bounds_min", "geometry_bounds_max"):
            if key in exp:
                for g, e in zip(got[key], exp[key]):
                    assert close(g, e), f"summary {key} {got[key]} != {exp[key]}"

    if "frames" in expected:
        exp_frames = expected["frames"]
        assert len(frames) == exp_frames["count"], \
            f"frame count {len(frames)} != expected {exp_frames['count']}"
        for fr in frames:
            assert fr["instances"] == exp_frames["instances_per_frame"], \
                f"frame {fr['index']} instance count {fr['instances']} " \
                f"!= expected {exp_frames['instances_per_frame']}"

    # Flat instance list comparison; skipped for frame cases that set
    # "instances": null (per-frame counts checked above instead).
    exp_inst = expected.get("instances", [])
    if exp_inst is not None:
        assert len(instances) == len(exp_inst), \
            f"instance count {len(instances)} != expected {len(exp_inst)}"
        for got, exp in zip(instances, exp_inst):
            if "name" in exp:
                assert got["name"] == exp["name"], \
                    f"instance name {got['name']!r} != {exp['name']!r}"
            assert len(got["m"]) == 16
            for i, (g, e) in enumerate(zip(got["m"], exp["m"])):
                assert close(g, e), f"instance matrix[{i}] {g} != {e}"
            if "material" in exp:
                if exp["material"] is None:
                    assert got["material"] is None, \
                        f"instance material {got['material']} != None"
                else:
                    assert got["material"] is not None, \
                        "instance material missing"
                    got_m = got["material"] + [0.0] * (
                        8 - len(got["material"]))
                    exp_m = exp["material"] + [0.0] * (
                        8 - len(exp["material"]))
                    for i, (g, e) in enumerate(zip(got_m, exp_m)):
                        assert close(g, e), \
                            f"instance material[{i}] {g} != {e}"

    exp_splats = expected.get("splats", [])
    assert len(splats) == len(exp_splats), \
        f"splat count {len(splats)} != expected {len(exp_splats)}"
    for got, exp in zip(splats, exp_splats):
        assert len(got) == 13
        for i, (g, e) in enumerate(zip(got, exp)):
            assert close(g, e), f"splat[{i}] {g} != {e}"

    exp_geo = expected.get("geometries", [])
    assert len(geometries) == len(exp_geo), \
        f"geometry count {len(geometries)} != expected {len(exp_geo)}"
    for got, exp in zip(geometries, exp_geo):
        if "name" in exp:
            assert got["name"] == exp["name"], \
                f"geometry name {got['name']!r} != {exp['name']!r}"
        assert got["vertices"] == exp["vertices"], \
            f"geometry vertices {got['vertices']} != {exp['vertices']}"
        assert got["faces"] == exp["faces"], \
            f"geometry faces {got['faces']} != {exp['faces']}"
        if "materials" in exp:
            assert len(got["materials"]) == len(exp["materials"]), \
                f"geometry materials {got['materials']} != " \
                f"{exp['materials']}"
            for gm, em in zip(got["materials"], exp["materials"]):
                gm = gm + [0.0] * (8 - len(gm))
                em = em + [0.0] * (8 - len(em))
                for g, e in zip(gm, em):
                    assert close(g, e), \
                        f"geometry material {gm} != {em}"
        if "face_materials" in exp:
            assert got["face_materials"] == exp["face_materials"], \
                f"face materials {got['face_materials']} != " \
                f"{exp['face_materials']}"
        if "paths" in exp:
            assert got["paths"] == exp["paths"], \
                f"geometry paths {got['paths']} != {exp['paths']}"
        if "face_paths" in exp:
            assert got["face_paths"] == exp["face_paths"], \
                f"face paths {got['face_paths']} != " \
                f"{exp['face_paths']}"
        if "uvs" in exp:
            if exp["uvs"] is None:
                assert not got["uvs"], \
                    f"geometry uvs {got['uvs']} != null"
            else:
                assert len(got["uvs"]) == len(exp["uvs"]), \
                    f"geometry uvs {got['uvs']} != {exp['uvs']}"
                for gu, eu in zip(got["uvs"], exp["uvs"]):
                    assert close(gu[0], eu[0]) and \
                        close(gu[1], eu[1]), \
                        f"geometry uv {gu} != {eu}"

    exp_instanced = expected.get("instanced", [])
    assert len(instanced) == len(exp_instanced), \
        f"instanced group count {len(instanced)} != " \
        f"{len(exp_instanced)}"
    for got_g, exp_g in zip(instanced, exp_instanced):
        assert sorted(got_g["prototypes"]) == \
            sorted(exp_g["prototypes"]), \
            f"prototype shapes {sorted(got_g['prototypes'])} != " \
            f"{sorted(exp_g['prototypes'])}"
        for shape, exp_p in exp_g["prototypes"].items():
            got_p = got_g["prototypes"][shape]
            assert got_p["vertices"] == exp_p["vertices"], \
                f"prototype {shape} vertices {got_p['vertices']} " \
                f"!= {exp_p['vertices']}"
            assert got_p["faces"] == exp_p["faces"], \
                f"prototype {shape} faces {got_p['faces']} != " \
                f"{exp_p['faces']}"
            if "materials" in exp_p:
                assert len(got_p["materials"]) == \
                    len(exp_p["materials"])
                for gm, em in zip(got_p["materials"],
                                  exp_p["materials"]):
                    gm = gm + [0.0] * (8 - len(gm))
                    em = em + [0.0] * (8 - len(em))
                    for g, e in zip(gm, em):
                        assert close(g, e)
            if "paths" in exp_p:
                assert got_p["paths"] == exp_p["paths"]
            if "paint" in exp_p:
                assert got_p["paint"] == exp_p["paint"], \
                    f"prototype {shape} paint {got_p['paint']} " \
                    f"!= {exp_p['paint']}"
        assert len(got_g["elements"]) == len(exp_g["elements"]), \
            f"instanced element count " \
            f"{len(got_g['elements'])} != {len(exp_g['elements'])}"
        for got_e, exp_e in zip(got_g["elements"],
                                exp_g["elements"]):
            if "name" in exp_e:
                assert got_e["name"] == exp_e["name"]
            if "m" in exp_e:
                for g, e in zip(got_e["m"], exp_e["m"]):
                    assert close(g, e)
            if "material" in exp_e:
                if exp_e["material"] is None:
                    assert got_e["material"] is None
                else:
                    gm = got_e["material"] + [0.0] * \
                        (8 - len(got_e["material"]))
                    em = exp_e["material"] + [0.0] * \
                        (8 - len(exp_e["material"]))
                    for g, e in zip(gm, em):
                        assert close(g, e)

    exp_notes = expected.get("notes", [])
    assert notes == exp_notes, f"notes {notes} != {exp_notes}"

    exp_out = expected.get("outputs", [])
    assert len(outputs) == len(exp_out), \
        f"output count {len(outputs)} != expected {len(exp_out)}: {outputs}"
    for got, exp in zip(outputs, exp_out):
        assert got["kind"] == exp["kind"], \
            f"output kind {got['kind']} != {exp['kind']}"
        if "name" in exp:
            assert got.get("name") == exp["name"], \
                f"output name {got.get('name')!r} != {exp['name']!r}"
        gv = got["v"] if isinstance(got["v"], list) else [got["v"]]
        ev = exp["v"] if isinstance(exp["v"], list) else [exp["v"]]
        assert len(gv) == len(ev)
        for g, e in zip(gv, ev):
            if isinstance(e, str):  # shape output: exact name
                assert g == e, f"output {got['kind']} {g} != {e}"
            else:
                assert close(g, e), f"output {got['kind']} {g} != {e}"
    return f"{len(instances)} instance(s), {len(splats)} splat(s), " \
           f"{len(geometries)} geometr(ies), " \
           f"{len(outputs)} output(s), {len(asserts)} assert(s)"


def main():
    names = sorted(f[:-6] for f in os.listdir(CASES) if f.endswith(".scene"))
    only = sys.argv[1] if len(sys.argv) > 1 else None
    passed = failed = 0
    with tempfile.TemporaryDirectory() as workdir:
        for name in names:
            if only and only not in name:
                continue
            with open(os.path.join(CASES, name + ".scene")) as f:
                src = f.read()
            with open(os.path.join(CASES, name + ".json")) as f:
                expected = json.load(f)
            try:
                detail = check_case(name, src, expected, workdir)
                print(f"PASS {name} ({detail})")
                passed += 1
            except Exception as e:
                print(f"FAIL {name}: {e}")
                failed += 1
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
