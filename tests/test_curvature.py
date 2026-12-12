#!/usr/bin/env python3
"""Tests for curvature / continuity diagnostics (v1.39):
tools/curvature.py.

Unit checks use analytic shapes built directly as meshes:
a lathe sphere (mean curvature ~1/R, angle-defect total
4*pi, no sharp edges), a box (dihedral exactly 90 on its
12 edges, defect total 4*pi), an open plane (G0 open
edges), and a kinked strip vs a smooth strip (curvature
variation separates them). Intent-note parsing is strict.
End-to-end checks run the CLI on examples/curvature_vase
(all three declared intents pass, zebra PNG has both
stripe colours and red sharp edges) and check that a
smooth declaration on the pedestal fails as a measurement
(exit 0, pass false), while an unknown intent path is a
tool error (exit 2).

Run: python3 tests/test_curvature.py
"""
import importlib.util
import json
import math
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, rel):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


curv = load("curvature_tool", "tools/curvature.py")

passed = 0


def check(cond, msg):
    global passed
    assert cond, msg
    passed += 1


def sphere_mesh(radius=0.5, segments=48, rings=32):
    verts = [[0.0, -radius, 0.0]]
    for r in range(1, rings):
        phi = -math.pi / 2 + math.pi * r / rings
        for s in range(segments):
            theta = 2 * math.pi * s / segments
            verts.append([
                radius * math.cos(phi) * math.cos(theta),
                radius * math.sin(phi),
                radius * math.cos(phi) * math.sin(theta)])
    verts.append([0.0, radius, 0.0])
    top = len(verts) - 1
    faces = []
    for s in range(segments):
        faces.append([0, 1 + (s + 1) % segments, 1 + s])
    for r in range(rings - 2):
        a0 = 1 + r * segments
        b0 = a0 + segments
        for s in range(segments):
            s1 = (s + 1) % segments
            faces.append([a0 + s, b0 + s1, b0 + s])
            faces.append([a0 + s, a0 + s1, b0 + s1])
    last = 1 + (rings - 2) * segments
    for s in range(segments):
        faces.append([last + s, last + (s + 1) % segments, top])
    return (np.array(verts), np.array(faces),
            ["ball"] * len(faces))


# --- unit: sphere, analytic curvature ---
verts, faces, groups = sphere_mesh()
report, _mesh = curv.analyze(verts, faces, groups, [])
ov = report["overall"]
check(ov["open_edges"] == 0 and ov["nonmanifold_edges"] == 0,
      "sphere is manifold")
check(ov["sharp_edges"] == 0,
      f"sphere has no sharp edges ({ov['sharp_edges']})")
check(abs(ov["curvature"]["angle_defect_total"]
          - 4 * math.pi) < 1e-6,
      "sphere angle defect total is 4*pi (Gauss-Bonnet)")
h_mean = ov["curvature"]["mean_curvature_abs"]["mean"]
check(abs(h_mean - 2.0) < 0.05,
      f"sphere |H| mean ~ 1/R = 2 ({h_mean})")
g_mean = ov["curvature"]["gaussian_curvature_abs"]["mean"]
check(abs(g_mean - 4.0) < 0.2,
      f"sphere |K| mean ~ 1/R^2 = 4 ({g_mean})")
check(ov["curvature"]["curvature_variation_normalized"]
      < 0.05,
      "sphere curvature variation is small (fair surface)")

# --- unit: box, exact 90 degree dihedrals ---
box_text = ("instance crate 1 0 0 0 0 1 0 0 0 0 1 0 "
            "0 0 0 1\n")
verts, faces, groups, _notes = curv.parse_output(box_text)
report, _mesh = curv.analyze(verts, faces, groups, [])
ov = report["overall"]
check(ov["sharp_edges"] == 12,
      f"box has 12 sharp edges ({ov['sharp_edges']})")
check(abs(ov["dihedral_deg"]["max"] - 90.0) < 1e-9,
      "box max dihedral is exactly 90")
check(abs(ov["curvature"]["angle_defect_total"]
          - 4 * math.pi) < 1e-6,
      "box angle defect total is 4*pi")
check(groups == ["crate"] * 12,
      "instance faces group under the element name")

# --- unit: open plane is a G0 defect ---
verts = np.array([[0, 0, 0], [1, 0, 0], [1, 0, 1],
                  [0, 0, 1]], dtype=float)
faces = np.array([[0, 2, 1], [0, 3, 2]])
report, _mesh = curv.analyze(verts, faces, ["sheet"] * 2, [])
check(report["overall"]["open_edges"] == 4,
      "open plane reports its 4 boundary edges")
check(report["overall"]["dihedral_deg"]["max"] == 0.0,
      "flat plane dihedral is 0")

# --- unit: positional weld closes an index seam ---
# two triangles sharing an edge by position only
verts = np.array([[0, 0, 0], [1, 0, 0], [0, 0, 1],
                  [1, 0, 0], [1, 0, 1], [0, 0, 1]], dtype=float)
faces = np.array([[0, 1, 2], [3, 4, 5]])
report, _mesh = curv.analyze(verts, faces, ["s"] * 2, [])
check(report["vertices_merged"] == 2,
      "seam vertices weld by position")
check(report["overall"]["open_edges"] == 4,
      "welded seam is not an open edge")

# --- unit: kinked vs smooth strip, G2 proxy ---
def strip(profile):
    # 3 rows across, so the middle row has interior
    # vertices (boundary vertices carry no curvature)
    verts, faces = [], []
    for x, y in profile:
        for z in (0.0, 0.5, 1.0):
            verts.append([x, y, z])
    for i in range(len(profile) - 1):
        for row in range(2):
            a = 3 * i + row
            b = a + 3
            faces.append([a, b, b + 1])
            faces.append([a, b + 1, a + 1])
    return np.array(verts), np.array(faces)


smooth_profile = [(i / 10, 0.1 * math.sin(i / 10 * math.pi))
                  for i in range(11)]
kink_profile = [(i / 10, 0.1 * math.sin(i / 10 * math.pi)
                 + (0.08 if i == 5 else 0.0))
                for i in range(11)]
sv, sf = strip(smooth_profile)
kv, kf = strip(kink_profile)
s_rep, _ = curv.analyze(sv, sf, ["s"] * len(sf), [])
k_rep, _ = curv.analyze(kv, kf, ["s"] * len(kf), [])
s_var = s_rep["overall"]["curvature"][
    "curvature_variation_normalized"]
k_var = k_rep["overall"]["curvature"][
    "curvature_variation_normalized"]
check(k_var > 2 * s_var,
      f"kink raises curvature variation ({s_var} -> {k_var})")

# --- unit: intent note parsing is strict ---
notes = [(None, "surface.intent",
          "smooth=vase/body sharp=vase/lip,pedestal"),
         (None, "surface.intent",
          "smooth=vase/body sharp=vase/lip,pedestal")]
intents = curv.parse_intent_notes(notes)
check(len(intents) == 3, "identical intent notes fold")
for bad in ("glossy=vase/body", "smooth", "smooth=",
            "smooth=vase/body sharp=vase/body"):
    try:
        curv.parse_intent_notes([(None, "surface.intent", bad)])
        check(False, f"bad intent accepted: {bad!r}")
    except ValueError:
        check(True, f"bad intent rejected: {bad!r}")
check(curv.parse_intent_notes(
    [("vase/body", "surface.intent", "smooth=x")]) == [],
    "targeted surface.intent note is not a declaration")

# --- unit: group prefix is segment-boundary ---
mask = curv.group_mask(
    ["vase/body", "vase/body/outer", "vase/body2"], "vase/body")
check(list(mask) == [True, True, False],
      "intent path matches segment-boundary prefix")

# --- unit: zebra image has stripes and red creases ---
verts, faces, groups, _ = curv.parse_output(box_text)
_report, mesh = curv.analyze(verts, faces, groups, [])
img = curv.zebra_image(mesh, resolution=128)
colors = set(map(tuple, img.reshape(-1, 3)))
check((245, 245, 245) in colors and (25, 25, 25) in colors,
      "zebra has both stripe colours")
check((220, 30, 30) in colors,
      "zebra draws sharp edges red")


# --- end to end: the vase example ---
def run_cli(*extra):
    cmd = [sys.executable, os.path.join(ROOT, "tools",
                                        "curvature.py"),
           os.path.join(ROOT, "examples",
                        "curvature_vase.scene")] + list(extra)
    r = subprocess.run(cmd, capture_output=True, text=True,
                       cwd=ROOT)
    return r


zebra_path = os.path.join(ROOT, "build",
                          "test_curvature_zebra.png")
r = run_cli("--zebra-out", zebra_path)
check(r.returncode == 0, f"CLI exit 0 ({r.stderr[-300:]})")
check("time-report" in r.stderr,
      "CLI emits a time report on stderr")
result = json.loads(r.stdout)
check(result["overall"]["open_edges"] == 0
      and result["overall"]["nonmanifold_edges"] == 0,
      "vase + pedestal are manifold")
check(abs(result["overall"]["curvature"]
          ["angle_defect_total"] - 8 * math.pi) < 1e-4,
      "two closed components: defect total 8*pi")
verdicts = {(d["kind"], d["path"]): d["pass"]
            for d in result["intents"]}
check(verdicts == {("smooth", "vase/body"): True,
                   ("sharp", "vase/lip"): True,
                   ("sharp", "pedestal"): True},
      f"declared intents all pass ({verdicts})")
body = result["groups"]["vase/body"]
check(body["sharp_edges"] == 0
      and body["dihedral_deg"]["p95"] < 30.0,
      "smooth body: no sharp internal edges")
check(body["boundary_max_dihedral_deg"] > 30.0,
      "the neck corner shows as a boundary edge, "
      "not against the smooth body")
lip = result["groups"]["vase/lip"]
check(lip["sharp_edges"] == 48
      and lip["dihedral_deg"]["max"] > 60.0,
      "lip crease ring is measured sharp")
check(os.path.getsize(zebra_path) > 1000,
      "zebra PNG written")

# a wrong intent is a measurement, not an error
r = run_cli("--no-intent-notes", "--smooth", "pedestal")
check(r.returncode == 0, "failed intent still exits 0")
result = json.loads(r.stdout)
check(result["intents"][0]["pass"] is False,
      "smooth declaration on the box pedestal fails")

# an unknown intent path is a tool error
r = run_cli("--smooth", "vase/nope")
check(r.returncode == 2, "unknown intent path exits 2")
check(json.loads(r.stdout)["status"] == "error",
      "unknown intent path reports an error object")

# --- unit: partial intent selectors (v1.43) ---
# a Y-axis cylinder as one group: smooth side, sharp cap
# rims -- the experiment-15 shaft shape neither whole-path
# declaration fit
seg = 24
cyl_verts = []
for y in (0.0, 1.0):
    for k in range(seg):
        a = 2.0 * math.pi * k / seg
        cyl_verts.append([0.5 * math.cos(a), y,
                          0.5 * math.sin(a)])
cyl_verts.append([0.0, 0.0, 0.0])
cyl_verts.append([0.0, 1.0, 0.0])
cyl_faces = []
for k in range(seg):
    k2 = (k + 1) % seg
    cyl_faces.append([k, seg + k, seg + k2])
    cyl_faces.append([k, seg + k2, k2])
    cyl_faces.append([2 * seg, k2, k])
    cyl_faces.append([2 * seg + 1, seg + k, seg + k2])
cyl_groups = ["shaft"] * len(cyl_faces)
partial = curv.parse_intent_notes(
    [(None, "surface.intent",
      "smooth=shaft#side sharp=shaft#cap")])
check([(d["kind"], d["selector"]) for d in partial]
      == [("smooth", "side"), ("sharp", "cap")],
      "selector declarations parse")
report_p, _mesh_p = curv.analyze(
    np.array(cyl_verts), np.array(cyl_faces), cyl_groups,
    partial)
check(all(d["pass"] for d in report_p["intents"]),
      f"mixed part passes by selector "
      f"({[(d['kind'], d['selector'], d['pass']) for d in report_p['intents']]})")
side_m = report_p["intents"][0]["measure"]
cap_m = report_p["intents"][1]["measure"]
check(side_m["faces"] == 2 * seg and cap_m["faces"] == 2 * seg,
      "selector partitions the group faces")
check(abs(cap_m["boundary_max_dihedral_deg"] - 90.0) < 1e-6
      and cap_m["boundary_sharp_edges"] == 2 * seg,
      "cap seam to the side is the declared 90deg crease")
report_w, _mesh_w = curv.analyze(
    np.array(cyl_verts), np.array(cyl_faces), cyl_groups,
    [{"kind": "smooth", "path": "shaft", "selector": None}])
check(report_w["intents"][0]["pass"] is False,
      "whole-path smooth still fails on the cap rims "
      "(the selector is what changed)")


def intent_error(body):
    try:
        curv.parse_intent_notes(
            [(None, "surface.intent", body)])
    except ValueError:
        return True
    return False


check(intent_error("smooth=shaft#rim"),
      "unknown selector rejected")
check(intent_error("smooth=shaft sharp=shaft#cap"),
      "whole-path overlapping selector rejected")
check(intent_error("smooth=shaft#side sharp=shaft#side"),
      "same selector declared both kinds rejected")
check(not intent_error("smooth=shaft#side sharp=shaft#cap"),
      "cap/side pair is allowed")

print(f"test_curvature: {passed} checks passed")
