#!/usr/bin/env python3
"""Curvature / continuity diagnostics (v1.39): dihedral
angles, angle-defect Gaussian curvature, cotangent-Laplacian
mean curvature, and a zebra diagnostic render, reported per
provenance-path group with declared surface intent.

The reference-image modelling proposal (ChatGPT, relayed by
the user 2026-12-12, "for later, reference only") asks for
the surface-quality judgement a human modeller does with
zebra analysis in Alias: is this surface smooth where it is
meant to be smooth, and is that sharp edge deliberate?
Silhouette (v1.36) and depth/normal (v1.37) measure
difference from a reference; this tool measures the shape
itself, no reference needed:

- G0: open / nonmanifold edges after positional welding
  (index seams from lathe/extrude generation are not gaps;
  a positional gap is). Degenerate faces counted.
- G1: dihedral angle between face normals over manifold
  edges -- mean / p50 / p95 / max, sharp-edge count and
  sharp-edge length fraction at a declared threshold.
- Curvature: per-vertex angle defect (integrated Gaussian
  curvature; the total over a closed genus-0 mesh is 4*pi,
  a built-in sanity check) and cotangent-Laplacian mean
  curvature magnitude |H| (1/world-unit; a sphere of radius
  R reads ~1/R), area-weighted.
- G2 proxy: curvature variation -- how much |H| changes
  between neighbouring vertices, area-weighted and
  normalized by mean |H|. A kinked profile or a wavy
  surface reads high even when every dihedral angle is
  small; a fair surface reads low. It is a proxy, not a
  G2 proof: tessellation density moves all of these
  numbers, so they compare shapes at a declared budget.

Intent is the point. A sharp edge is a defect only where
smoothness was intended, so the scene declares it (note
convention, like view.camera / material.shader):

    note "surface.intent"
      "smooth=vase/body/outer sharp=vase/lip/outer,pedestal";

Paths are provenance-path prefixes (segment boundary, as
geometry_filter_path). A smooth group passes when its
internal edges stay under the sharp threshold (p95) with
negligible sharp length; a sharp group passes when a real
crease exists inside it. Edges crossing a group boundary
are reported separately (boundary_max_dihedral_deg) and
never counted against either side: the boundary is exactly
where a deliberate corner between two parts lives.

Partial specification (v1.43, experiment 15 friction: a
lathe shaft is one group whose side is smooth and whose
cap rims are a deliberate 90 deg, so neither declaration
fit): a path may carry a face selector, path#cap or
path#side, partitioning the group by face normal against
world Y -- #cap is |normal.y| >= cos(45 deg) (the end caps
of a Y-axis lathe/cylinder), #side the rest. The pair
declares a mixed part:

    note "surface.intent"
      "smooth=lantern/shaft#side sharp=lantern/shaft#cap";

A smooth selector judges only edges with both faces in the
selected part, so the cap rim does not count against the
side; a sharp selector accepts the crease on the seam to
the rest of its own group (boundary edges scoped to the
group), since that seam is the declared corner. The
selector follows world Y, so a part rotated away from the
Y axis needs its own provenance sub-paths instead. A whole
path declaration overlapping a selector declaration on a
related path is an error (ambiguous intent). CLI
--smooth/--sharp add declarations; --no-intent-notes
ignores the note. Unknown keys, duplicate declarations and
intent paths matching no faces are tool errors (a typo must
not silently measure nothing).

--zebra-out writes the classic diagnostic render:
orthographic, crease-aware smooth normals (averaged only
across edges under the sharp threshold, so a deliberate
crease breaks the stripes instead of bending them),
stripes from the reflected view direction, sharp edges
drawn red. For eyeballing; the JSON is the measurement.

CLI:
  curvature.py <scene.scene> [--param name=value ...]
      [--time T] [--sharp-deg 30] [--weld-eps 1e-6]
      [--smooth path ...] [--sharp path ...]
      [--no-intent-notes]
      [--zebra-out prefix.png] [--zebra-view az,el]
      [--zebra-resolution 384] [--zebra-stripes 14]
      [--time-budget SECONDS]
Prints the report as JSON. Exit 0 on success (a failed
intent verdict is a measurement, not an error), 2 on
tool/scene error. See SPEC.md curvature section.
"""
import json
import math
import os
import re
import subprocess
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import render as render_tool  # noqa: E402
import silhouette as sil_tool  # noqa: E402  (view_basis)
import time_report  # noqa: E402

NOTE_RE = re.compile(r'^note\s+(?:(\S+)\s+)?(\S+)\s+"(.*)"\s*$')


def parse_output(text):
    """(verts (n,3), faces (m,3), face_groups [str], notes
    [(target_or_None, key, text)]) from numeric scene output.

    Geometry faces keep their provenance path (face path
    slot, v0.75) as the group; pathless faces group under
    the geometry name. Instance boxes group under the
    element name. Instanced blocks (v0.98) expand through
    render.parse_output and group under the prototype kind
    / element name -- internal provenance paths do not
    survive that expansion (documented limitation)."""
    if any(line.split()[:1] == ["instanced"]
           for line in text.splitlines()):
        instances, geometries = render_tool.parse_output(text)
        verts, faces, groups = [], [], []
        corners = np.array(render_tool.CORNERS, dtype=np.float64)
        box_faces = []
        for f in render_tool.FACES:
            box_faces.append([f[0], f[1], f[2]])
            box_faces.append([f[0], f[2], f[3]])
        for name, m, _mat in instances:
            mat = np.array(m, dtype=np.float64).reshape(
                4, 4, order="F")
            base = len(verts)
            verts.extend((corners @ mat[:3, :3].T
                          + mat[:3, 3]).tolist())
            for f in box_faces:
                faces.append([base + f[0], base + f[1],
                              base + f[2]])
                groups.append(name or "(instance)")
        for geo in geometries:
            base = len(verts)
            verts.extend(np.asarray(geo[1]).tolist())
            for f in geo[2]:
                faces.append([base + int(f[0]), base + int(f[1]),
                              base + int(f[2])])
                groups.append(geo[0] or "(geometry)")
        return (np.array(verts, dtype=np.float64).reshape(-1, 3),
                np.array(faces, dtype=np.int64).reshape(-1, 3),
                groups, parse_notes(text))

    verts, faces, groups = [], [], []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        parts = lines[i].split()
        i += 1
        if not parts:
            continue
        if parts[0] == "instance":
            rest = parts[1:]
            name = None
            try:
                float(rest[0])
            except ValueError:
                name, rest = rest[0], rest[1:]
            mat = np.array([float(x) for x in rest[:16]],
                           dtype=np.float64).reshape(4, 4,
                                                     order="F")
            corners = np.array(render_tool.CORNERS,
                               dtype=np.float64)
            base = len(verts)
            verts.extend((corners @ mat[:3, :3].T
                          + mat[:3, 3]).tolist())
            for f in render_tool.FACES:
                for tri in ((f[0], f[1], f[2]),
                            (f[0], f[2], f[3])):
                    faces.append([base + tri[0], base + tri[1],
                                  base + tri[2]])
                    groups.append(name or "(instance)")
        elif parts[0] == "geometry":
            name = None if parts[1] == "(none)" else parts[1]
            nv, nf = int(parts[2]), int(parts[3])
            while i < len(lines) and \
                    lines[i].split()[:1] == ["geometry_material"]:
                i += 1
            paths = []
            while i < len(lines) and \
                    lines[i].split()[:1] == ["geometry_path"]:
                paths.append(lines[i].split()[1])
                i += 1
            base = len(verts)
            for _ in range(nv):
                p = lines[i].split()
                i += 1
                verts.append([float(p[1]), float(p[2]),
                              float(p[3])])
            for _ in range(nf):
                p = lines[i].split()
                i += 1
                faces.append([base + int(p[1]), base + int(p[2]),
                              base + int(p[3])])
                slot = int(p[5]) if len(p) > 5 else -1
                if 0 <= slot < len(paths):
                    groups.append(paths[slot])
                else:
                    groups.append(name or "(geometry)")
    return (np.array(verts, dtype=np.float64).reshape(-1, 3),
            np.array(faces, dtype=np.int64).reshape(-1, 3),
            groups, parse_notes(text))


def parse_notes(text):
    notes = []
    for line in text.splitlines():
        if line.startswith("summary "):
            continue
        m = NOTE_RE.match(line.strip())
        if m:
            target, key, body = m.groups()
            # one-string form: note key "text" -- the regex
            # puts key in target when only two fields exist;
            # distinguish by checking the raw split count
            fields = line.strip().split(None, 2)
            if len(fields) == 3 and fields[2].startswith('"'):
                notes.append((None, fields[1],
                              fields[2].strip('"')))
            else:
                notes.append((target, key, body))
    return notes


SELECTORS = ("cap", "side")


def split_intent_path(raw):
    """(path, selector|None) from an intent path, where the
    optional selector is path#cap / path#side (v1.43 partial
    specification). Strict: unknown selector is ValueError."""
    if "#" not in raw:
        return raw, None
    path, selector = raw.rsplit("#", 1)
    if not path or selector not in SELECTORS:
        raise ValueError(
            f"surface.intent path {raw!r} has unknown selector; "
            f"known: {[ '#' + s for s in SELECTORS]}")
    return path, selector


def _paths_related(a, b):
    return a == b or a.startswith(b + "/") \
        or b.startswith(a + "/")


def merge_intents(intents, extra):
    """Fold declarations into intents, strict (v1.43):
    identical declarations fold; the same path+selector
    declared both kinds is an error; a whole-path
    declaration overlapping a selector declaration on a
    related path is ambiguous and an error; the cap/side
    pair on one path is the mixed-part form and is allowed.
    Returns the merged list."""
    merged = list(intents)
    for decl in extra:
        duplicate = False
        for old in merged:
            same = old["path"] == decl["path"] and \
                old.get("selector") == decl.get("selector")
            if same:
                if old["kind"] != decl["kind"]:
                    spec = decl["path"] + (
                        "#" + decl["selector"]
                        if decl.get("selector") else "")
                    raise ValueError(
                        f"surface.intent path {spec!r} declared "
                        f"both {old['kind']} and {decl['kind']}")
                duplicate = True
                continue
            if _paths_related(old["path"], decl["path"]) and (
                    (old.get("selector") is None)
                    != (decl.get("selector") is None)
                    or (old.get("selector") is not None
                        and decl.get("selector") is not None
                        and old["path"] != decl["path"])):
                raise ValueError(
                    "surface.intent whole-path and selector "
                    f"declarations overlap: {old['path']!r} and "
                    f"{decl['path']!r}; declare the part with "
                    "selectors only, or split its provenance "
                    "paths")
        if not duplicate:
            merged.append(decl)
    return merged


def parse_intent_notes(notes):
    """surface.intent declarations from notes, strict:
    unknown keys / malformed fields / duplicates are
    ValueError. Repeated identical declarations fold.
    Each declaration is {kind, path, selector} with selector
    None, "cap" or "side" (v1.43)."""
    intents = []
    for target, key, body in notes:
        if key != "surface.intent" or target is not None:
            continue
        for field in body.split():
            if "=" not in field:
                raise ValueError(
                    f"surface.intent field must be "
                    f"smooth=path[,path] or sharp=path[,path]: "
                    f"{field!r}")
            kind, raw = field.split("=", 1)
            if kind not in ("smooth", "sharp"):
                raise ValueError(
                    f"surface.intent unknown key {kind!r}; "
                    f"known: smooth, sharp")
            for entry in raw.split(","):
                if not entry:
                    raise ValueError(
                        "surface.intent has an empty path")
                path, selector = split_intent_path(entry)
                intents = merge_intents(intents, [{
                    "kind": kind, "path": path,
                    "selector": selector}])
    return intents


def weld(verts, faces, eps):
    """Merge vertices within eps (spatial hash, 27-cell
    neighbourhood so a seam straddling a grid boundary
    still welds). Returns (verts, faces, merged_count).
    Faces that become degenerate are kept and counted by
    the caller -- dropping them silently would hide a
    modelling error."""
    if eps <= 0:
        raise ValueError("weld eps must be positive")
    grid = {}
    remap = np.empty(len(verts), dtype=np.int64)
    out = []
    for idx, p in enumerate(verts):
        cell = tuple(np.floor(p / eps).astype(np.int64))
        found = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for cand in grid.get(
                            (cell[0] + dx, cell[1] + dy,
                             cell[2] + dz), ()):
                        if np.linalg.norm(
                                out[cand] - p) <= eps:
                            found = cand
                            break
                    if found is not None:
                        break
                if found is not None:
                    break
            if found is not None:
                break
        if found is None:
            found = len(out)
            out.append(p.copy())
            grid.setdefault(cell, []).append(found)
        remap[idx] = found
    return (np.array(out, dtype=np.float64).reshape(-1, 3),
            remap[faces], len(verts) - len(out))


def _stats(values, weights=None):
    values = np.asarray(values, dtype=np.float64)
    if len(values) == 0:
        return {"mean": None, "p50": None, "p95": None,
                "max": None}
    if weights is not None:
        w = np.asarray(weights, dtype=np.float64)
        mean = float(np.sum(values * w) / max(w.sum(), 1e-300))
    else:
        mean = float(values.mean())
    return {"mean": mean,
            "p50": float(np.percentile(values, 50)),
            "p95": float(np.percentile(values, 95)),
            "max": float(values.max())}


class Mesh:
    """Welded mesh with the shared incidence structures the
    per-group measurements read. All angles in degrees in
    reports, radians internally where noted."""

    def __init__(self, verts, faces, groups):
        self.verts = verts
        self.faces = faces
        self.groups = list(groups)
        v0 = verts[faces[:, 0]]
        v1 = verts[faces[:, 1]]
        v2 = verts[faces[:, 2]]
        cross = np.cross(v1 - v0, v2 - v0)
        twice_area = np.linalg.norm(cross, axis=1)
        self.face_area = 0.5 * twice_area
        self.degenerate = twice_area <= 0.0
        self.face_normal = np.zeros_like(cross)
        ok = ~self.degenerate
        self.face_normal[ok] = (cross[ok]
                                / twice_area[ok, None])
        self.centroid = (v0 + v1 + v2) / 3.0
        # edge -> [(face, a, b)] with a,b as wound in the face
        self.edges = {}
        for fi, f in enumerate(faces):
            for a, b in ((f[0], f[1]), (f[1], f[2]),
                         (f[2], f[0])):
                key = (min(a, b), max(a, b))
                self.edges.setdefault(key, []).append((fi, a, b))
        # vertex -> incident faces
        self.vertex_faces = [[] for _ in range(len(verts))]
        for fi, f in enumerate(faces):
            for v in f:
                self.vertex_faces[v].append(fi)
        self._vertex_curvature()

    def _vertex_curvature(self):
        """Angle defect, barycentric mixed area, cotangent
        mean curvature magnitude per vertex (full mesh)."""
        n = len(self.verts)
        angle_sum = np.zeros(n)
        mixed_area = np.zeros(n)
        laplacian = np.zeros((n, 3))
        # cotangent weights per undirected edge
        cot = {}
        for fi, f in enumerate(self.faces):
            if self.degenerate[fi]:
                continue
            for corner in range(3):
                a = f[corner]
                b = f[(corner + 1) % 3]
                c = f[(corner + 2) % 3]
                u = self.verts[b] - self.verts[a]
                w = self.verts[c] - self.verts[a]
                lu = np.linalg.norm(u)
                lw = np.linalg.norm(w)
                if lu == 0 or lw == 0:
                    continue
                cosang = np.clip(np.dot(u, w) / (lu * lw),
                                 -1.0, 1.0)
                angle_sum[a] += math.acos(cosang)
                mixed_area[a] += self.face_area[fi] / 3.0
                # cotangent at a weights the opposite edge b-c
                sinang = math.sqrt(max(0.0, 1.0 - cosang ** 2))
                if sinang > 1e-12:
                    key = (min(b, c), max(b, c))
                    cot[key] = cot.get(key, 0.0) \
                        + cosang / sinang
        for (a, b), wsum in cot.items():
            d = self.verts[b] - self.verts[a]
            laplacian[a] += wsum * d
            laplacian[b] -= wsum * d
        # boundary vertices (an incident open edge) get the
        # pi defect convention; interior 2*pi
        boundary = np.zeros(n, dtype=bool)
        for (a, b), incident in self.edges.items():
            if len(incident) != 2:
                boundary[a] = boundary[b] = True
        self.boundary_vertex = boundary
        full = np.where(boundary, math.pi, 2.0 * math.pi)
        self.angle_defect = full - angle_sum
        self.mixed_area = mixed_area
        with np.errstate(divide="ignore", invalid="ignore"):
            self.gaussian = np.where(
                mixed_area > 0,
                self.angle_defect / np.maximum(mixed_area,
                                               1e-300),
                0.0)
            self.mean_curvature = np.where(
                mixed_area > 0,
                np.linalg.norm(laplacian, axis=1)
                / (4.0 * np.maximum(mixed_area, 1e-300)),
                0.0)

    def dihedral_deg(self, f1, f2):
        dot = np.clip(np.dot(self.face_normal[f1],
                             self.face_normal[f2]), -1.0, 1.0)
        return math.degrees(math.acos(dot))

    def measure(self, face_mask, sharp_deg,
                boundary_scope=None):
        """Continuity/curvature report for a face subset.
        Internal edges (both faces in the subset) carry the
        G1 numbers; boundary edges (one face in, manifold in
        the full mesh) are reported apart; open/nonmanifold
        are read from the full mesh (G0 is a property of the
        solid, not of the selection). Vertex curvature uses
        interior vertices only (all incident faces in the
        subset) so a group boundary does not fake curvature.
        boundary_scope (v1.43, partial intent) restricts
        boundary edges to neighbours inside that mask -- the
        seam to the rest of the same group, not to other
        parts."""
        face_idx = np.nonzero(face_mask)[0]
        in_subset = set(int(f) for f in face_idx)
        in_scope = None if boundary_scope is None else set(
            int(f) for f in np.nonzero(boundary_scope)[0])
        internal_angles = []
        internal_lengths = []
        boundary_angles = []
        open_edges = 0
        nonmanifold_edges = 0
        for (a, b), incident in self.edges.items():
            mine = [fi for fi, _x, _y in incident
                    if fi in in_subset]
            if not mine:
                continue
            if len(incident) == 1:
                open_edges += 1
            elif len(incident) > 2:
                nonmanifold_edges += 1
            if len(mine) == 2 and len(incident) == 2:
                f1, f2 = mine
                if self.degenerate[f1] or self.degenerate[f2]:
                    continue
                internal_angles.append(
                    self.dihedral_deg(f1, f2))
                internal_lengths.append(float(np.linalg.norm(
                    self.verts[a] - self.verts[b])))
            elif len(mine) == 1 and len(incident) == 2:
                other = incident[0][0] \
                    if incident[1][0] == mine[0] \
                    else incident[1][0]
                if in_scope is not None \
                        and other not in in_scope:
                    continue
                if not (self.degenerate[mine[0]]
                        or self.degenerate[other]):
                    boundary_angles.append(
                        self.dihedral_deg(mine[0], other))
        angles = np.array(internal_angles)
        lengths = np.array(internal_lengths)
        sharp = angles > sharp_deg
        total_len = float(lengths.sum())
        sharp_len = float(lengths[sharp].sum()) \
            if len(lengths) else 0.0
        # interior vertices of the subset
        verts_used = set()
        for fi in face_idx:
            verts_used.update(int(v) for v in self.faces[fi])
        interior = [v for v in verts_used
                    if all(fi in in_subset
                           for fi in self.vertex_faces[v])
                    and not self.boundary_vertex[v]
                    and self.mixed_area[v] > 0]
        interior = np.array(sorted(interior), dtype=np.int64)
        if len(interior):
            area_w = self.mixed_area[interior]
            h = self.mean_curvature[interior]
            g = self.gaussian[interior]
            # curvature variation: |H - neighbour mean H|,
            # neighbours through manifold edges, both ends
            # interior
            interior_set = set(int(v) for v in interior)
            h_of = {int(v): float(self.mean_curvature[v])
                    for v in interior}
            neigh = {int(v): [] for v in interior}
            for (a, b), incident in self.edges.items():
                if len(incident) == 2 and a in interior_set \
                        and b in interior_set:
                    neigh[a].append(h_of[b])
                    neigh[b].append(h_of[a])
            variation = np.array([
                abs(h_of[int(v)] - float(np.mean(neigh[int(v)])))
                if neigh[int(v)] else 0.0 for v in interior])
            mean_h = float(np.sum(h * area_w) / area_w.sum())
            mean_var = float(np.sum(variation * area_w)
                             / area_w.sum())
            curvature = {
                "interior_vertices": int(len(interior)),
                "mean_curvature_abs": _stats(h, area_w),
                "gaussian_curvature_abs": _stats(
                    np.abs(g), area_w),
                "angle_defect_total": float(
                    self.angle_defect[interior].sum()),
                "curvature_variation": mean_var,
                "curvature_variation_normalized":
                    mean_var / mean_h if mean_h > 0 else None,
            }
        else:
            curvature = {
                "interior_vertices": 0,
                "mean_curvature_abs": _stats([]),
                "gaussian_curvature_abs": _stats([]),
                "angle_defect_total": None,
                "curvature_variation": None,
                "curvature_variation_normalized": None,
            }
        return {
            "faces": int(len(face_idx)),
            "area": float(self.face_area[face_idx].sum()),
            "degenerate_faces": int(
                self.degenerate[face_idx].sum()),
            "open_edges": open_edges,
            "nonmanifold_edges": nonmanifold_edges,
            "internal_edges": int(len(angles)),
            "dihedral_deg": _stats(angles, lengths)
            if len(angles) else _stats([]),
            "sharp_edges": int(sharp.sum()),
            "sharp_edge_length": sharp_len,
            "sharp_edge_length_fraction":
                sharp_len / total_len if total_len > 0 else None,
            "boundary_edges": int(len(boundary_angles)),
            "boundary_sharp_edges": int(sum(
                1 for a in boundary_angles if a > sharp_deg)),
            "boundary_max_dihedral_deg":
                float(max(boundary_angles))
                if boundary_angles else None,
            "curvature": curvature,
        }


def group_mask(groups, path):
    """Segment-boundary prefix match, as geometry_filter_path."""
    return np.array([g == path or g.startswith(path + "/")
                     for g in groups], dtype=bool)


def analyze(verts, faces, groups, intents, sharp_deg=30.0,
            weld_eps=1e-6):
    if len(faces) == 0:
        raise ValueError(
            "scene produced no faces (splats have no surface); "
            "nothing to measure")
    welded_verts, welded_faces, merged = weld(verts, faces,
                                              weld_eps)
    mesh = Mesh(welded_verts, welded_faces, groups)
    all_mask = np.ones(len(faces), dtype=bool)
    report = {
        "sharp_deg": sharp_deg,
        "weld_eps": weld_eps,
        "vertices_in": int(len(verts)),
        "vertices_welded": int(len(welded_verts)),
        "vertices_merged": int(merged),
        "overall": mesh.measure(all_mask, sharp_deg),
        "groups": {},
        "intents": [],
    }
    for group in sorted(set(groups)):
        report["groups"][group] = mesh.measure(
            np.array([g == group for g in groups]), sharp_deg)
    for intent in intents:
        mask = group_mask(groups, intent["path"])
        selector = intent.get("selector")
        spec = intent["path"] + (
            "#" + selector if selector else "")
        if not mask.any():
            raise ValueError(
                f"surface intent path {intent['path']!r} "
                f"matches no faces (groups: "
                f"{sorted(set(groups))})")
        boundary_scope = None
        if selector is not None:
            # partial specification (v1.43): partition the
            # group by face normal against world Y; boundary
            # edges are scoped to the rest of the same group
            cap = np.abs(mesh.face_normal[:, 1]) \
                >= math.cos(math.radians(45.0))
            boundary_scope = mask
            mask = mask & (cap if selector == "cap"
                           else ~cap)
            if not mask.any():
                raise ValueError(
                    f"surface intent {spec!r} selects no "
                    f"faces (the group has no {selector} part "
                    "by the world-Y normal rule)")
        m = mesh.measure(mask, sharp_deg,
                         boundary_scope=boundary_scope)
        if intent["kind"] == "smooth":
            p95 = m["dihedral_deg"]["p95"]
            frac = m["sharp_edge_length_fraction"]
            ok = (p95 is not None and p95 <= sharp_deg
                  and (frac is None or frac <= 0.02))
            criterion = (f"p95 dihedral <= {sharp_deg} deg and "
                         f"sharp length fraction <= 0.02")
        elif selector is not None:
            # the declared corner is the seam to the rest of
            # the group, so boundary creases count here
            crease = max(m["dihedral_deg"]["max"] or 0.0,
                         m["boundary_max_dihedral_deg"] or 0.0)
            ok = (m["sharp_edges"]
                  + m["boundary_sharp_edges"] >= 1
                  and crease > sharp_deg)
            criterion = (
                f"a crease exists inside the part or on its "
                f"seam to the rest of the group: max dihedral "
                f"> {sharp_deg} deg")
        else:
            ok = (m["sharp_edges"] >= 1
                  and m["dihedral_deg"]["max"] is not None
                  and m["dihedral_deg"]["max"] > sharp_deg)
            criterion = (f"a crease exists: max dihedral > "
                         f"{sharp_deg} deg")
        report["intents"].append({
            "kind": intent["kind"],
            "path": intent["path"],
            "selector": selector,
            "pass": bool(ok),
            "criterion": criterion,
            "measure": m,
        })
    return report, mesh


def crease_normals(mesh, sharp_deg):
    """Per-face-corner normals averaged across incident
    faces whose dihedral to this face is under the sharp
    threshold: smooth shading that respects deliberate
    creases (the zebra stripes break there)."""
    corner = np.zeros((len(mesh.faces), 3, 3))
    for fi, f in enumerate(mesh.faces):
        for ci, v in enumerate(f):
            acc = np.zeros(3)
            for other in mesh.vertex_faces[v]:
                if mesh.degenerate[other]:
                    continue
                if other == fi or mesh.dihedral_deg(
                        fi, other) <= sharp_deg:
                    acc += mesh.face_normal[other] \
                        * mesh.face_area[other]
            norm = np.linalg.norm(acc)
            corner[fi, ci] = acc / norm if norm > 0 \
                else mesh.face_normal[fi]
    return corner


def zebra_image(mesh, azimuth=28.0, elevation=18.0,
                resolution=384, stripes=14, sharp_deg=30.0):
    """Orthographic zebra diagnostic: stripes of the
    reflected view direction over crease-aware smooth
    normals, sharp edges in red, grey background.
    Returns an (res, res, 3) uint8 array."""
    res = int(resolution)
    right, up, toward = sil_tool.view_basis(azimuth, elevation)
    tris = mesh.verts[mesh.faces]
    pts = tris.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    bounds = [(lo - (hi - lo) * 0.06 - 1e-9).tolist(),
              (hi + (hi - lo) * 0.06 + 1e-9).tolist()]
    extent = max(bounds[1][i] - bounds[0][i] for i in range(3))
    scale = res / max(extent, 1e-12)
    umin, umax, vmin, vmax = sil_tool.frame_extents(
        bounds, azimuth, elevation)
    px = ((pts @ right - (umin + umax) / 2.0) * scale
          + res / 2.0).reshape(-1, 3)
    py = ((pts @ up - (vmin + vmax) / 2.0) * scale
          + res / 2.0).reshape(-1, 3)
    pd = (pts @ toward).reshape(-1, 3)
    corner_n = crease_normals(mesh, sharp_deg)
    img = np.full((res, res, 3), 190, dtype=np.uint8)
    # per-row scanline with depth argmax, as silhouette
    x0, x1, x2 = px[:, 0], px[:, 1], px[:, 2]
    y0, y1, y2 = py[:, 0], py[:, 1], py[:, 2]
    denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    live = np.abs(denom) > 1e-12
    cols = np.arange(res, dtype=np.float64) + 0.5
    for row_bottom in range(res):
        yc = row_bottom + 0.5
        # barycentric weights of the row's pixel centers for
        # every live triangle, vectorized over triangles in
        # chunks; keep the nearest covering triangle
        best_depth = np.full(res, -np.inf)
        best_tri = np.full(res, -1, dtype=np.int64)
        best_w = np.zeros((res, 3))
        cand = np.nonzero(
            live & (py.max(axis=1) >= yc - 0.5)
            & (py.min(axis=1) <= yc + 0.5))[0]
        for start in range(0, len(cand), 512):
            h = cand[start:start + 512]
            # w_i for pixel centers (cols, yc)
            w0 = ((y1[h, None] - y2[h, None])
                  * (cols[None, :] - x2[h, None])
                  + (x2[h, None] - x1[h, None])
                  * (yc - y2[h, None])) / denom[h, None]
            w1 = ((y2[h, None] - y0[h, None])
                  * (cols[None, :] - x2[h, None])
                  + (x0[h, None] - x2[h, None])
                  * (yc - y2[h, None])) / denom[h, None]
            w2 = 1.0 - w0 - w1
            inside = (w0 >= -1e-9) & (w1 >= -1e-9) \
                & (w2 >= -1e-9)
            depth = (w0 * pd[h, 0, None] + w1 * pd[h, 1, None]
                     + w2 * pd[h, 2, None])
            depth = np.where(inside, depth, -np.inf)
            pick = np.argmax(depth, axis=0)
            picked = depth[pick, np.arange(res)]
            better = picked > best_depth
            if not better.any():
                continue
            best_depth[better] = picked[better]
            chosen = h[pick[better]]
            best_tri[better] = chosen
            bw = np.stack([w0[pick, np.arange(res)],
                           w1[pick, np.arange(res)],
                           w2[pick, np.arange(res)]], axis=1)
            best_w[better] = bw[better]
        covered = best_tri >= 0
        if not covered.any():
            continue
        normals = np.einsum(
            "ij,ijk->ik", best_w[covered],
            corner_n[best_tri[covered]])
        norms = np.linalg.norm(normals, axis=1, keepdims=True)
        normals = normals / np.maximum(norms, 1e-12)
        flip = (normals @ toward) < 0
        normals[flip] *= -1.0
        # reflected view direction, stripe on its screen-x
        refl = 2.0 * (normals @ toward)[:, None] * normals \
            - toward[None, :]
        s = refl @ right
        band = np.floor((s + 1.0) * stripes / 2.0).astype(
            np.int64) % 2
        row = res - 1 - row_bottom
        img[row, covered] = np.where(
            band[:, None] == 0, 245, 25).astype(np.uint8)
    # sharp edges in red (sampled line drawing, depth-blind:
    # a diagnostic overlay, occluded creases may show)
    for (a, b), incident in mesh.edges.items():
        if len(incident) != 2:
            continue
        f1, f2 = incident[0][0], incident[1][0]
        if mesh.degenerate[f1] or mesh.degenerate[f2]:
            continue
        if mesh.dihedral_deg(f1, f2) <= sharp_deg:
            continue
        pa, pb = mesh.verts[a], mesh.verts[b]
        steps = max(2, int(np.linalg.norm(pb - pa) * scale * 2))
        for t in np.linspace(0.0, 1.0, steps):
            p = pa * (1.0 - t) + pb * t
            cx = int((p @ right - (umin + umax) / 2.0) * scale
                     + res / 2.0)
            cy = int((p @ up - (vmin + vmax) / 2.0) * scale
                     + res / 2.0)
            if 0 <= cx < res and 0 <= cy < res:
                img[res - 1 - cy, cx] = (220, 30, 30)
    return img


def run_scene_output(scene_path, params, time_t=None):
    cmd = [sys.executable, os.path.join(ROOT, "dcc.py"), "run",
           scene_path]
    if time_t is not None:
        cmd += ["--time", repr(time_t)]
    for name, value in params.items():
        cmd += ["--param", f"{name}={value!r}"]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       cwd=ROOT)
    if r.returncode not in (0, 1):
        raise ValueError(
            f"scene {scene_path} failed (exit {r.returncode}): "
            f"{(r.stderr or r.stdout).strip()[:400]}")
    return r.stdout


USAGE = """usage: curvature.py <scene.scene>
         [--param name=value ...] [--time T]
         [--sharp-deg 30] [--weld-eps 1e-6]
         [--smooth path ...] [--sharp path ...]
         [--no-intent-notes]
         [--zebra-out prefix.png] [--zebra-view az,el]
         [--zebra-resolution 384] [--zebra-stripes 14]
         [--time-budget SECONDS]

Curvature / continuity diagnostics (v1.39): per provenance
group, G0 open/nonmanifold edges (after positional welding),
G1 dihedral-angle distribution and sharp-edge length
fraction, angle-defect Gaussian curvature and cotangent
mean curvature, and a G2-proxy curvature variation. Intent
is declared in the scene (note "surface.intent"
"smooth=path sharp=path,path") or with --smooth/--sharp;
boundary edges between groups are reported apart and never
counted against either side. A mixed part (smooth side,
sharp cap rims) declares partial intent with selectors
(v1.43): smooth=path#side sharp=path#cap partitions the
group by face normal against world Y (|normal.y| >=
cos45deg is cap); the sharp selector accepts the crease on
its seam to the rest of the group. --zebra-out writes a zebra
diagnostic PNG (crease-aware smooth normals, sharp edges
red). Exit: 0 success (a failed intent verdict is a
measurement), 2 tool/scene error. See SPEC.md."""


def main(argv):
    started = time.perf_counter()
    try:
        budget, args = time_report.extract_budget(argv[1:])
    except ValueError as e:
        print(json.dumps({"status": "error", "error": str(e)}))
        return 2
    if len(args) == 1 and args[0] in ("-h", "--help"):
        print(USAGE)
        return 0
    positional = []
    param_pairs = []
    time_t = None
    sharp_deg = 30.0
    weld_eps = 1e-6
    cli_intents = []
    no_intent_notes = False
    zebra_out = None
    zebra_view = (28.0, 18.0)
    zebra_resolution = 384
    zebra_stripes = 14
    i = 0
    try:
        while i < len(args):
            arg = args[i]
            if arg == "--param":
                i += 1
                param_pairs.append(args[i])
            elif arg == "--time":
                i += 1
                time_t = float(args[i])
            elif arg == "--sharp-deg":
                i += 1
                sharp_deg = float(args[i])
            elif arg == "--weld-eps":
                i += 1
                weld_eps = float(args[i])
            elif arg == "--smooth":
                i += 1
                path, selector = split_intent_path(args[i])
                cli_intents.append({"kind": "smooth",
                                    "path": path,
                                    "selector": selector})
            elif arg == "--sharp":
                i += 1
                path, selector = split_intent_path(args[i])
                cli_intents.append({"kind": "sharp",
                                    "path": path,
                                    "selector": selector})
            elif arg == "--no-intent-notes":
                no_intent_notes = True
            elif arg == "--zebra-out":
                i += 1
                zebra_out = args[i]
            elif arg == "--zebra-view":
                i += 1
                vals = [float(x) for x in args[i].split(",")]
                if len(vals) != 2:
                    raise ValueError(
                        "--zebra-view expects az,el")
                zebra_view = (vals[0], vals[1])
            elif arg == "--zebra-resolution":
                i += 1
                zebra_resolution = int(args[i])
            elif arg == "--zebra-stripes":
                i += 1
                zebra_stripes = int(args[i])
            elif arg.startswith("--"):
                raise ValueError(f"unknown flag {arg}")
            else:
                positional.append(arg)
            i += 1
        if len(positional) != 1:
            print(USAGE, file=sys.stderr)
            return 2
        if not (0.0 < sharp_deg < 180.0):
            raise ValueError("sharp-deg must be in (0, 180)")
        if zebra_resolution < 32 or zebra_resolution > 2048:
            raise ValueError(
                "zebra-resolution must be in [32, 2048]")
        if zebra_stripes < 1:
            raise ValueError("zebra-stripes must be >= 1")
        params = {}
        for pair in param_pairs:
            if "=" not in pair:
                raise ValueError(
                    f"--param expects name=value: {pair!r}")
            name, raw = pair.split("=", 1)
            params[name] = float(raw)
        scene = positional[0]
        t0 = time.perf_counter()
        text = run_scene_output(scene, params, time_t)
        eval_s = time.perf_counter() - t0
        verts, faces, groups, notes = parse_output(text)
        intents = [] if no_intent_notes else \
            parse_intent_notes(notes)
        intents = merge_intents(intents, cli_intents)
        t0 = time.perf_counter()
        report, mesh = analyze(verts, faces, groups, intents,
                               sharp_deg, weld_eps)
        measure_s = time.perf_counter() - t0
        report["scene"] = scene
        if zebra_out:
            t0 = time.perf_counter()
            img = zebra_image(mesh, zebra_view[0], zebra_view[1],
                              zebra_resolution, zebra_stripes,
                              sharp_deg)
            from PIL import Image
            Image.fromarray(img).save(zebra_out)
            report["zebra_out"] = zebra_out
            zebra_s = time.perf_counter() - t0
        else:
            zebra_s = 0.0
        print(json.dumps(report, indent=2, ensure_ascii=False))
        time_report.emit(
            "curvature",
            {"scene_eval": eval_s, "measure": measure_s,
             "zebra": zebra_s,
             "other": max(0.0, time.perf_counter() - started
                          - eval_s - measure_s - zebra_s)},
            budget)
        return 0
    except (ValueError, IndexError) as e:
        print(json.dumps({"status": "error", "error": str(e)}))
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
