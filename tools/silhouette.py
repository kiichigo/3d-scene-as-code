#!/usr/bin/env python3
"""Silhouette comparison (v1.36) and depth/normal diagnostic
comparison (v1.37): orthographic outline masks, visible-surface
depth and normal maps, and machine-readable shape-difference
metrics.

The reference-image modelling proposal (ChatGPT, relayed by
the user 2026-12-12, explicitly "for later, reference only")
asks for the observation/measurement work a human modeller
does unconsciously -- compare outlines from several
directions, say where and by how much the shapes differ --
as tooling, so an LLM modeller gets numbers instead of only
pictures. This is the first prototype of that: given two
numeric scene outputs (a reference shape and a candidate),
project both orthographically from declared views, rasterize
the filled outline (silhouette) of each, and report per-view
IoU / Dice / area ratio / centroid and bounding-box deltas.

Design choices, recorded in DESIGN.md v1.36:

- Orthographic, not perspective. A reference photograph has
  perspective and an unknown camera; matching that is a later
  problem (camera estimation). Orthographic views are the
  three-view-drawing convention, need no camera parameters
  beyond direction, and make the mask a pure function of the
  shape and the declared frame.
- The frame (world-space bounds the views are fitted to) is
  declared by the author, shared by reference and candidate.
  Auto-fitting each shape to its own bounds would normalize
  away exactly the size/position error the measurement is
  meant to report. The standalone CLI can derive the frame
  from the reference bounds (expanded) when none is given;
  the search declaration requires it explicitly.
- Rasterization is our own scanline fill at pixel centers
  (numpy), deterministic and dependency-light -- no image
  library fill rules to vary between versions. Resolution is
  the author's cost/accuracy decision, stated in the
  declaration; IoU at 96x96 is a measurement with ~1% steps,
  not an exact area.
- Materials and lighting do not enter: every triangle counts
  (fully transparent ones, opacity <= 0.01, are skipped).
  Splats are not rasterized (no surface); a scene of only
  splats is an error here, not an empty mask.
- Depth/normal (v1.37): the same orthographic frame also
  rasterizes the visible surface (nearest hit toward the
  camera) as a depth map (toward-camera coordinate, world
  units) and a face-normal map (geometric normal flipped to
  face the camera). The outline cannot see interior relief
  -- a bump inside a frame has IoU 1 from every view -- so
  the diagnostic difference is depth MAE/RMSE/max and mean
  normal angle over the pixels both shapes cover, plus
  dimensionless depth_loss (MAE / frame extent) and
  normal_loss (mean 1 - dot). Coverage disagreement stays
  the silhouette's job (IoU); the two compose in search.
- Surface-error breakdown by provenance group (v1.43,
  experiment 15 friction: a front-view mean normal angle of
  14.9 deg could not be attributed to a part from the number
  alone). Candidate triangles carry their group (instance
  name / geometry face path); the visible-surface rasterizer
  records which group owns each pixel, and the depth/normal
  difference is reported per candidate group with its
  contribution (pixel share x group surface_loss; the
  contributions sum to the view's surface_loss up to
  degenerate-normal pixels). Attribution is by the
  candidate's parts, not the reference's -- the author edits
  the candidate, and the two structures need not match.
- The metrics are also exposed to numeric search
  (tools/search.py "silhouette" declaration): the candidate
  evaluation then runs without --values-only, the tool
  rasterizes each candidate, and silhouette_iou /
  silhouette_loss (= 1 - weighted-mean IoU) /
  silhouette_iou_<view> are injected as synthetic named
  outputs, so constraints and the objective read them like
  any scene-published magnitude. Shape difference becomes a
  search objective without new language surface.

View convention: azimuth/elevation in degrees give the
direction from the object toward the camera,
  dir = (sin(az) cos(el), sin(el), cos(az) cos(el))
so azimuth 0 is the camera on +Z looking along -Z (screen
right = +X, up = +Y: the front view), azimuth 90 puts the
camera on +X (screen right = -Z), elevation 90 is top-down
(screen right = +X, up = -Z). This matches the view.camera
note convention (v1.23) for azimuth/elevation.

CLI:
  silhouette.py <reference.scene> <candidate.scene>
      [--target-param name=value ...] [--param name=value ...]
      [--views front,side,top | az,el;az,el...]
      [--resolution N] [--bounds minx,miny,minz,maxx,maxy,maxz]
      [--time T] [--mask-out prefix.png] [--surface]
      [--map-out prefix]
  Prints the comparison as JSON. Exit 0 on success (the
  numbers are the result; a low IoU is not an error),
  2 on tool/scene error. --mask-out writes one overlay PNG
  per view (reference green, candidate magenta, overlap
  grey) for eyeballing -- the JSON stays the measurement.
"""
import json
import math
import os
import subprocess
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import render as render_tool  # noqa: E402  (parse_output, CORNERS)

NAMED_VIEWS = {
    "front": (0.0, 0.0),
    "side": (90.0, 0.0),
    "back": (180.0, 0.0),
    "left": (-90.0, 0.0),
    "top": (0.0, 90.0),
    "bottom": (0.0, -90.0),
}


def view_basis(azimuth_deg, elevation_deg):
    """(right, up, toward_camera) orthonormal basis for a
    view. Screen coordinates of a point p are (p.right,
    p.up); depth toward the camera is p.toward_camera and
    does not affect the orthographic outline."""
    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)
    toward = np.array([math.sin(az) * math.cos(el),
                       math.sin(el),
                       math.cos(az) * math.cos(el)])
    # up hint: world +Y, except near the poles where the
    # top-view convention (up = -Z) takes over
    hint = np.array([0.0, 1.0, 0.0])
    if abs(toward[1]) > 0.999:
        hint = np.array([0.0, 0.0, -1.0 if toward[1] > 0
                         else 1.0])
    right = np.cross(hint, toward)
    right /= np.linalg.norm(right)
    up = np.cross(toward, right)
    return right, up, toward


def triangles_from_output(text):
    """(m, 3, 3) float64 triangle soup from numeric scene
    output; see triangles_and_groups_from_output."""
    return triangles_and_groups_from_output(text)[0]


def triangles_and_groups_from_output(text):
    """((m, 3, 3) float64 triangle soup, [group per
    triangle]) from numeric scene output: instance boxes
    expanded, geometry faces as-is, instanced blocks
    expanded by render.parse_output. The group is the
    provenance identity (v1.43): instance element name,
    geometry face path (falling back to the geometry name),
    "(instance)" / "(geometry)" when unnamed. Fully
    transparent elements/faces (opacity <= 0.01) are
    skipped; everything else counts toward the outline
    regardless of material. Splats have no surface and are
    ignored (documented limitation)."""
    instances, geometries = render_tool.parse_output(text)
    corners = np.array(render_tool.CORNERS, dtype=np.float64)
    box_faces = []
    for f in render_tool.FACES:
        box_faces.append([f[0], f[1], f[2]])
        box_faces.append([f[0], f[2], f[3]])
    box_faces = np.array(box_faces)
    tris = []
    groups = []
    for inst in instances:
        name, m = inst[0], inst[1]
        material = inst[2] if len(inst) > 2 else None
        if material is not None and material[3] <= 0.01:
            continue
        mat = np.array(m, dtype=np.float64).reshape(4, 4,
                                                    order="F")
        verts = corners @ mat[:3, :3].T + mat[:3, 3]
        tris.append(verts[box_faces])
        groups.extend([name or "(instance)"] * len(box_faces))
    for geo in geometries:
        verts, faces = geo[1], geo[2]
        if not len(faces):
            continue
        materials = geo[3] if len(geo) > 3 else []
        face_mats = geo[4] if len(geo) > 4 else None
        face_paths = geo[7] if len(geo) > 7 else \
            [None] * len(faces)
        keep = np.ones(len(faces), dtype=bool)
        if materials and face_mats is not None:
            for slot, mat in enumerate(materials):
                if mat[3] <= 0.01:
                    keep &= face_mats != slot
            if not keep.any():
                continue
        tris.append(verts[faces[keep]])
        fallback = geo[0] or "(geometry)"
        groups.extend(
            face_paths[k] or fallback
            for k in range(len(faces)) if keep[k])
    if not tris:
        return np.empty((0, 3, 3), dtype=np.float64), []
    return np.concatenate(tris), groups


def frame_extents(bounds, azimuth_deg, elevation_deg):
    """Screen-space (umin, umax, vmin, vmax) of the world
    bounds box under a view: the projection of its 8 corners.
    The mask fits this rectangle into the square resolution
    with square pixels, centered."""
    lo = np.array(bounds[0], dtype=np.float64)
    hi = np.array(bounds[1], dtype=np.float64)
    corners = np.array([[x, y, z]
                        for x in (lo[0], hi[0])
                        for y in (lo[1], hi[1])
                        for z in (lo[2], hi[2])])
    right, up, _toward = view_basis(azimuth_deg, elevation_deg)
    u = corners @ right
    v = corners @ up
    return float(u.min()), float(u.max()), \
        float(v.min()), float(v.max())


def rasterize(tris, azimuth_deg, elevation_deg, bounds,
              resolution):
    """Filled silhouette mask, bool array (resolution,
    resolution), row 0 = top of the view. Pixel-center rule:
    a pixel is set when its center lies inside some projected
    triangle. Scanline interval fill: per row, each
    triangle's intersection interval with the row's center
    line is accumulated through a difference array, so cost
    is O(resolution x triangles) vectorized work with no
    per-triangle Python loop."""
    res = int(resolution)
    mask = np.zeros((res, res), dtype=bool)
    if len(tris) == 0:
        return mask
    right, up, _toward = view_basis(azimuth_deg, elevation_deg)
    umin, umax, vmin, vmax = frame_extents(
        bounds, azimuth_deg, elevation_deg)
    # one world-per-pixel scale for every view (from the
    # largest bounds dimension), so views sample the shape at
    # the same density and area_px stays comparable across
    # views; a view whose projection is smaller simply sits
    # inside the frame with margin
    extent = max(bounds[1][i] - bounds[0][i] for i in range(3))
    scale = res / max(extent, 1e-12)
    # continuous pixel coordinates: pixel (col, row_from_bottom)
    # has center (col + 0.5, row_from_bottom + 0.5)
    pts = tris.reshape(-1, 3)
    px = (pts @ right - (umin + umax) / 2.0) * scale + res / 2.0
    py = (pts @ up - (vmin + vmax) / 2.0) * scale + res / 2.0
    tri_x = px.reshape(-1, 3)
    tri_y = py.reshape(-1, 3)
    # drop triangles entirely outside the frame vertically
    live = (tri_y.max(axis=1) >= 0.0) & \
        (tri_y.min(axis=1) <= res)
    tri_x, tri_y = tri_x[live], tri_y[live]
    if len(tri_x) == 0:
        return mask
    for row_bottom in range(res):
        yc = row_bottom + 0.5
        xmin = np.full(len(tri_x), np.inf)
        xmax = np.full(len(tri_x), -np.inf)
        for a, b in ((0, 1), (1, 2), (2, 0)):
            x1, y1 = tri_x[:, a], tri_y[:, a]
            x2, y2 = tri_x[:, b], tri_y[:, b]
            # half-open in y so a vertex shared by two edges
            # counts once; horizontal edges on the scanline
            # contribute both endpoints
            crosses = ((y1 <= yc) & (yc < y2)) | \
                ((y2 <= yc) & (yc < y1))
            if crosses.any():
                t = (yc - y1[crosses]) / (y2[crosses]
                                          - y1[crosses])
                xi = x1[crosses] + t * (x2[crosses]
                                        - x1[crosses])
                xmin[crosses] = np.minimum(xmin[crosses], xi)
                xmax[crosses] = np.maximum(xmax[crosses], xi)
            flat = (y1 == yc) & (y2 == yc)
            if flat.any():
                xmin[flat] = np.minimum(
                    xmin[flat], np.minimum(x1[flat], x2[flat]))
                xmax[flat] = np.maximum(
                    xmax[flat], np.maximum(x1[flat], x2[flat]))
        hit = np.isfinite(xmin)
        if not hit.any():
            continue
        col0 = np.ceil(xmin[hit] - 0.5).astype(np.int64)
        col1 = np.floor(xmax[hit] - 0.5).astype(np.int64)
        col0 = np.clip(col0, 0, res - 1)
        col1 = np.clip(col1, 0, res - 1)
        ok = col0 <= col1
        if not ok.any():
            continue
        diff = np.zeros(res + 1, dtype=np.int64)
        np.add.at(diff, col0[ok], 1)
        np.add.at(diff, col1[ok] + 1, -1)
        mask[res - 1 - row_bottom] = \
            np.cumsum(diff[:-1]) > 0
    return mask


def rasterize_surface(tris, azimuth_deg, elevation_deg,
                      bounds, resolution, groups=None):
    """Visible-surface maps in the silhouette frame (v1.37):
    {"mask", "depth", "normal"} where depth is the
    toward-camera coordinate of the nearest surface at each
    pixel center (world units, larger = closer, -inf where
    empty) and normal is that surface's geometric face
    normal flipped to face the camera (zero where empty or
    degenerate). Same projection, scale and pixel-center
    rule as rasterize(), so mask == isfinite(depth) and the
    two measurements describe the same pixels. Scanline
    intervals as in rasterize(), with depth as a linear
    function of screen position per triangle and a per-row
    argmax over the intervals crossing the row. With groups
    (one provenance name per triangle, v1.43) the result
    also carries "group" (int map, -1 where empty) and
    "group_names", recording which part owns each visible
    pixel for the surface-error breakdown."""
    res = int(resolution)
    mask = np.zeros((res, res), dtype=bool)
    depth = np.full((res, res), -np.inf)
    normal = np.zeros((res, res, 3), dtype=np.float64)
    group_names = []
    group_ids = None
    group_map = None
    if groups is not None:
        if len(groups) != len(tris):
            raise ValueError(
                "groups must have one name per triangle")
        index = {}
        group_ids = np.empty(len(tris), dtype=np.int64)
        for k, name in enumerate(groups):
            if name not in index:
                index[name] = len(group_names)
                group_names.append(name)
            group_ids[k] = index[name]
        group_map = np.full((res, res), -1, dtype=np.int64)
    if len(tris) == 0:
        result = {"mask": mask, "depth": depth,
                  "normal": normal}
        if groups is not None:
            result["group"] = group_map
            result["group_names"] = group_names
        return result
    right, up, toward = view_basis(azimuth_deg,
                                   elevation_deg)
    umin, umax, vmin, vmax = frame_extents(
        bounds, azimuth_deg, elevation_deg)
    extent = max(bounds[1][i] - bounds[0][i] for i in range(3))
    scale = res / max(extent, 1e-12)
    pts = tris.reshape(-1, 3)
    px = (pts @ right - (umin + umax) / 2.0) * scale + res / 2.0
    py = (pts @ up - (vmin + vmax) / 2.0) * scale + res / 2.0
    pd = (pts @ toward).reshape(-1, 3)
    tri_x = px.reshape(-1, 3)
    tri_y = py.reshape(-1, 3)
    # face normals, flipped toward the camera: the diagnostic
    # is visible-surface orientation, independent of winding
    face_n = np.cross(tris[:, 1] - tris[:, 0],
                      tris[:, 2] - tris[:, 0])
    lengths = np.linalg.norm(face_n, axis=1)
    ok_n = lengths > 0
    face_n[ok_n] /= lengths[ok_n, None]
    flip = (face_n @ toward) < 0
    face_n[flip] *= -1.0
    # depth plane d = a*x + b*y + c in screen coordinates
    x0, x1, x2 = tri_x[:, 0], tri_x[:, 1], tri_x[:, 2]
    y0, y1, y2 = tri_y[:, 0], tri_y[:, 1], tri_y[:, 2]
    d0, d1, d2 = pd[:, 0], pd[:, 1], pd[:, 2]
    denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    a = np.zeros(len(tris))
    b = np.zeros(len(tris))
    flat = np.abs(denom) < 1e-300
    nz = ~flat
    a[nz] = ((y1[nz] - y2[nz]) * (d0[nz] - d2[nz])
             + (y2[nz] - y0[nz]) * (d1[nz] - d2[nz])) / denom[nz]
    b[nz] = ((x2[nz] - x1[nz]) * (d0[nz] - d2[nz])
             + (x0[nz] - x2[nz]) * (d1[nz] - d2[nz])) / denom[nz]
    c = d0 - a * x0 - b * y0
    c[flat] = pd[flat].mean(axis=1)
    live = (tri_y.max(axis=1) >= 0.0) & \
        (tri_y.min(axis=1) <= res)
    tri_x, tri_y = tri_x[live], tri_y[live]
    a, b, c = a[live], b[live], c[live]
    face_n = face_n[live]
    if group_ids is not None:
        group_ids = group_ids[live]
    if len(tri_x) == 0:
        result = {"mask": mask, "depth": depth,
                  "normal": normal}
        if groups is not None:
            result["group"] = group_map
            result["group_names"] = group_names
        return result
    cols = np.arange(res, dtype=np.float64) + 0.5
    for row_bottom in range(res):
        yc = row_bottom + 0.5
        xmin = np.full(len(tri_x), np.inf)
        xmax = np.full(len(tri_x), -np.inf)
        for e0, e1 in ((0, 1), (1, 2), (2, 0)):
            ex1, ey1 = tri_x[:, e0], tri_y[:, e0]
            ex2, ey2 = tri_x[:, e1], tri_y[:, e1]
            crosses = ((ey1 <= yc) & (yc < ey2)) | \
                ((ey2 <= yc) & (yc < ey1))
            if crosses.any():
                t = (yc - ey1[crosses]) / (ey2[crosses]
                                           - ey1[crosses])
                xi = ex1[crosses] + t * (ex2[crosses]
                                         - ex1[crosses])
                xmin[crosses] = np.minimum(xmin[crosses], xi)
                xmax[crosses] = np.maximum(xmax[crosses], xi)
            flat_e = (ey1 == yc) & (ey2 == yc)
            if flat_e.any():
                xmin[flat_e] = np.minimum(
                    xmin[flat_e],
                    np.minimum(ex1[flat_e], ex2[flat_e]))
                xmax[flat_e] = np.maximum(
                    xmax[flat_e],
                    np.maximum(ex1[flat_e], ex2[flat_e]))
        hit = np.nonzero(np.isfinite(xmin))[0]
        if len(hit) == 0:
            continue
        col0 = np.clip(np.ceil(xmin[hit] - 0.5).astype(np.int64),
                       0, res - 1)
        col1 = np.clip(np.floor(xmax[hit] - 0.5).astype(np.int64),
                       0, res - 1)
        keep = col0 <= col1
        hit, col0, col1 = hit[keep], col0[keep], col1[keep]
        if len(hit) == 0:
            continue
        best_depth = np.full(res, -np.inf)
        best_tri = np.full(res, -1, dtype=np.int64)
        # chunk intervals so a dense row stays bounded
        for start in range(0, len(hit), 1024):
            h = hit[start:start + 1024]
            inside = (cols[None, :] >= col0[start:start + 1024,
                                            None] + 0.5) & \
                (cols[None, :] <= col1[start:start + 1024,
                                       None] + 0.5)
            dmat = a[h, None] * cols[None, :] \
                + (b[h] * yc + c[h])[:, None]
            dmat = np.where(inside, dmat, -np.inf)
            pick = np.argmax(dmat, axis=0)
            picked = dmat[pick, np.arange(res)]
            better = picked > best_depth
            best_depth[better] = picked[better]
            best_tri[better] = h[pick[better]]
        row = res - 1 - row_bottom
        covered = best_tri >= 0
        mask[row] = covered
        depth[row, covered] = best_depth[covered]
        normal[row, covered] = face_n[best_tri[covered]]
        if group_map is not None:
            group_map[row, covered] = \
                group_ids[best_tri[covered]]
    result = {"mask": mask, "depth": depth, "normal": normal}
    if groups is not None:
        result["group"] = group_map
        result["group_names"] = group_names
    return result


def surface_metrics(reference, candidate, extent,
                    depth_weight=1.0, normal_weight=1.0):
    """Depth/normal difference over the pixels both shapes
    cover (v1.37). Depth differences are candidate minus
    reference in world units (positive = candidate surface
    closer to the camera). depth_loss is MAE normalized by
    the frame extent, normal_loss is mean(1 - dot) of the
    camera-facing normals; surface_loss is their weighted
    sum. No overlap: losses are 1.0 and magnitudes None --
    coverage disagreement itself is the silhouette IoU's
    measurement, not folded in here twice."""
    both = reference["mask"] & candidate["mask"]
    overlap = int(both.sum())
    result = {"overlap_px": overlap}
    if overlap == 0:
        result.update({
            "depth_mae": None, "depth_rmse": None,
            "depth_max_abs": None, "depth_mean_signed": None,
            "normal_angle_mean_deg": None,
            "depth_loss": 1.0, "normal_loss": 1.0,
            "surface_loss": float(depth_weight
                                  + normal_weight),
        })
        return result
    diff = candidate["depth"][both] - reference["depth"][both]
    mae = float(np.abs(diff).mean())
    ref_n = reference["normal"][both]
    cand_n = candidate["normal"][both]
    valid = (np.linalg.norm(ref_n, axis=1) > 0) & \
        (np.linalg.norm(cand_n, axis=1) > 0)
    if valid.any():
        dot = np.clip(np.sum(ref_n[valid] * cand_n[valid],
                             axis=1), -1.0, 1.0)
        normal_loss = float((1.0 - dot).mean())
        angle = float(np.degrees(np.arccos(dot)).mean())
    else:
        normal_loss = 1.0
        angle = None
    depth_loss = mae / max(extent, 1e-12)
    result.update({
        "depth_mae": mae,
        "depth_rmse": float(np.sqrt((diff * diff).mean())),
        "depth_max_abs": float(np.abs(diff).max()),
        "depth_mean_signed": float(diff.mean()),
        "normal_angle_mean_deg": angle,
        "depth_loss": depth_loss,
        "normal_loss": normal_loss,
        "surface_loss": float(depth_weight * depth_loss
                              + normal_weight * normal_loss),
    })
    return result


def surface_group_metrics(reference, candidate, extent,
                          depth_weight=1.0, normal_weight=1.0):
    """Surface-error breakdown by candidate provenance group
    (v1.43): for each group owning visible candidate pixels
    that the reference also covers, the same depth/normal
    magnitudes as surface_metrics restricted to those
    pixels, plus share (fraction of the overlap) and
    contribution = share * group surface_loss. Contributions
    sum to the view's surface_loss (up to pixels whose
    normal is degenerate on either side, which the normal
    mean excludes). Sorted by contribution descending, so
    the first entry is the part to fix first. The candidate
    must have been rasterized with groups; a group fully
    occluded or outside the reference coverage does not
    appear (its error is the silhouette's, not this one's).
    """
    both = reference["mask"] & candidate["mask"]
    overlap = int(both.sum())
    if overlap == 0 or "group" not in candidate:
        return []
    rows = []
    for gid, name in enumerate(candidate["group_names"]):
        sel = both & (candidate["group"] == gid)
        count = int(sel.sum())
        if count == 0:
            continue
        diff = candidate["depth"][sel] \
            - reference["depth"][sel]
        mae = float(np.abs(diff).mean())
        ref_n = reference["normal"][sel]
        cand_n = candidate["normal"][sel]
        valid = (np.linalg.norm(ref_n, axis=1) > 0) & \
            (np.linalg.norm(cand_n, axis=1) > 0)
        if valid.any():
            dot = np.clip(np.sum(ref_n[valid]
                                 * cand_n[valid], axis=1),
                          -1.0, 1.0)
            normal_loss = float((1.0 - dot).mean())
            angle = float(np.degrees(np.arccos(dot)).mean())
        else:
            normal_loss = 1.0
            angle = None
        depth_loss = mae / max(extent, 1e-12)
        loss = float(depth_weight * depth_loss
                     + normal_weight * normal_loss)
        share = count / overlap
        rows.append({
            "group": name,
            "overlap_px": count,
            "share": share,
            "depth_mae": mae,
            "depth_mean_signed": float(diff.mean()),
            "normal_angle_mean_deg": angle,
            "depth_loss": depth_loss,
            "normal_loss": normal_loss,
            "surface_loss": loss,
            "contribution": share * loss,
        })
    rows.sort(key=lambda r: (-r["contribution"], r["group"]))
    return rows


def mask_metrics(reference, candidate):
    """Shape-difference numbers for one view. IoU/Dice are
    1.0 when both masks are empty (identical emptiness) and
    0.0 when exactly one is. Centroid/bbox deltas are in
    pixels, candidate minus reference, x right / y down
    (image rows); None when either mask is empty."""
    ref_area = int(reference.sum())
    cand_area = int(candidate.sum())
    inter = int((reference & candidate).sum())
    union = ref_area + cand_area - inter
    iou = 1.0 if union == 0 else inter / union
    dice = 1.0 if ref_area + cand_area == 0 else \
        2.0 * inter / (ref_area + cand_area)

    def centroid(mask, area):
        if area == 0:
            return None
        rows, cols = np.nonzero(mask)
        return [float(cols.mean()), float(rows.mean())]

    def bbox(mask, area):
        if area == 0:
            return None
        rows, cols = np.nonzero(mask)
        return [int(cols.min()), int(rows.min()),
                int(cols.max()), int(rows.max())]

    ref_c = centroid(reference, ref_area)
    cand_c = centroid(candidate, cand_area)
    ref_b = bbox(reference, ref_area)
    cand_b = bbox(candidate, cand_area)
    return {
        "iou": iou,
        "dice": dice,
        "reference_area_px": ref_area,
        "candidate_area_px": cand_area,
        "area_ratio": (cand_area / ref_area
                       if ref_area else None),
        "symmetric_difference_px": union - inter,
        "centroid_delta_px": (
            [cand_c[0] - ref_c[0], cand_c[1] - ref_c[1]]
            if ref_c and cand_c else None),
        "bbox_delta_px": (
            [cand_b[i] - ref_b[i] for i in range(4)]
            if ref_b and cand_b else None),
    }


def compare(reference_tris, candidate_tris, views, bounds,
            resolution, surface=False, depth_weight=1.0,
            normal_weight=1.0, candidate_groups=None):
    """views: list of dicts {name, azimuth, elevation,
    weight}. Returns {views: {name: metrics}, iou (weighted
    mean), loss (1 - iou), masks: {name: (ref, cand)}}.
    With surface=True each view's metrics also carry the
    depth/normal diagnostic (surface_metrics) and the result
    gains weighted-mean depth_loss / normal_loss /
    surface_loss plus surfaces: {name: (ref, cand)} maps.
    With candidate_groups (one provenance name per candidate
    triangle, v1.43) each view also carries
    surface_by_group (surface_group_metrics) and the result
    a weighted-mean contribution per group under the same
    key, sorted descending. The masks/surfaces ride along
    for overlay writing; callers that serialize to JSON
    drop them."""
    per_view = {}
    masks = {}
    surfaces = {}
    weighted = 0.0
    weight_sum = 0.0
    depth_w = normal_w = surface_w = 0.0
    group_contrib = {}
    extent = max(bounds[1][i] - bounds[0][i] for i in range(3))
    for view in views:
        if surface:
            ref_s = rasterize_surface(
                reference_tris, view["azimuth"],
                view["elevation"], bounds, resolution)
            cand_s = rasterize_surface(
                candidate_tris, view["azimuth"],
                view["elevation"], bounds, resolution,
                groups=candidate_groups)
            ref_mask, cand_mask = ref_s["mask"], cand_s["mask"]
            surfaces[view["name"]] = (ref_s, cand_s)
        else:
            ref_mask = rasterize(reference_tris,
                                 view["azimuth"],
                                 view["elevation"], bounds,
                                 resolution)
            cand_mask = rasterize(candidate_tris,
                                  view["azimuth"],
                                  view["elevation"], bounds,
                                  resolution)
        metrics = mask_metrics(ref_mask, cand_mask)
        w = view.get("weight", 1.0)
        if surface:
            metrics.update(surface_metrics(
                ref_s, cand_s, extent,
                depth_weight, normal_weight))
            if candidate_groups is not None:
                breakdown = surface_group_metrics(
                    ref_s, cand_s, extent,
                    depth_weight, normal_weight)
                metrics["surface_by_group"] = breakdown
                for row in breakdown:
                    group_contrib[row["group"]] = \
                        group_contrib.get(row["group"], 0.0) \
                        + w * row["contribution"]
        per_view[view["name"]] = metrics
        masks[view["name"]] = (ref_mask, cand_mask)
        weighted += w * metrics["iou"]
        weight_sum += w
        if surface:
            depth_w += w * metrics["depth_loss"]
            normal_w += w * metrics["normal_loss"]
            surface_w += w * metrics["surface_loss"]
    iou = weighted / weight_sum if weight_sum else 0.0
    result = {"views": per_view, "iou": iou,
              "loss": 1.0 - iou, "masks": masks}
    if surface:
        result["depth_loss"] = depth_w / weight_sum
        result["normal_loss"] = normal_w / weight_sum
        result["surface_loss"] = surface_w / weight_sum
        result["surfaces"] = surfaces
        if candidate_groups is not None:
            result["surface_by_group"] = [
                {"group": name,
                 "contribution": total / weight_sum}
                for name, total in sorted(
                    group_contrib.items(),
                    key=lambda kv: (-kv[1], kv[0]))]
    return result


def resolve_views(spec_views):
    """Normalize view declarations: each is a named view
    string ("front") or {name?, azimuth, elevation, weight?}.
    Names must be unique (they become output suffixes in
    search). Raises ValueError on malformed declarations."""
    views = []
    seen = set()
    for entry in spec_views:
        if isinstance(entry, str):
            if entry not in NAMED_VIEWS:
                raise ValueError(
                    f"unknown named view {entry!r}; known: "
                    f"{sorted(NAMED_VIEWS)}")
            az, el = NAMED_VIEWS[entry]
            view = {"name": entry, "azimuth": az,
                    "elevation": el, "weight": 1.0}
        elif isinstance(entry, dict):
            unknown = sorted(set(entry) - {"name", "azimuth",
                                           "elevation",
                                           "weight"})
            if unknown:
                raise ValueError(
                    f"view has unknown key(s) {unknown}")
            az = entry.get("azimuth", 0.0)
            el = entry.get("elevation", 0.0)
            weight = entry.get("weight", 1.0)
            for key, value in (("azimuth", az),
                               ("elevation", el),
                               ("weight", weight)):
                if not isinstance(value, (int, float)) \
                        or isinstance(value, bool) \
                        or not math.isfinite(value):
                    raise ValueError(
                        f"view {key} must be a finite number")
            if weight <= 0:
                raise ValueError("view weight must be positive")
            name = entry.get(
                "name", f"az{az:g}_el{el:g}")
            if not isinstance(name, str) or not name \
                    or not all(c.isalnum() or c == "_"
                               for c in name):
                raise ValueError(
                    f"view name must be [A-Za-z0-9_]+: {name!r}")
            view = {"name": name, "azimuth": float(az),
                    "elevation": float(el),
                    "weight": float(weight)}
        else:
            raise ValueError(f"view must be a name or object: "
                             f"{entry!r}")
        if view["name"] in seen:
            raise ValueError(
                f"duplicate view name {view['name']!r}")
        seen.add(view["name"])
        views.append(view)
    if not views:
        raise ValueError("at least one view is required")
    return views


def run_scene_output(scene_path, params, time_t=None):
    """Numeric output text of a scene at given parameters,
    via dcc.py run (the CLI path; search uses its own batch
    evaluator and only borrows the rasterizer)."""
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


def bounds_of(tris, expand=0.1):
    """World AABB of a triangle soup, expanded by a fraction
    of its size on each side (the CLI's default frame when
    the author declares none: derived from the reference,
    never from the candidate)."""
    pts = tris.reshape(-1, 3)
    lo = pts.min(axis=0)
    hi = pts.max(axis=0)
    pad = (hi - lo) * expand + 1e-9
    return [(lo - pad).tolist(), (hi + pad).tolist()]


def write_overlay(path, reference, candidate, scale=4):
    """Overlay PNG: overlap grey, reference-only green,
    candidate-only magenta, background white. For eyeballing;
    the JSON metrics are the measurement."""
    from PIL import Image
    h, w = reference.shape
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    img[reference & candidate] = (150, 150, 150)
    img[reference & ~candidate] = (40, 180, 80)
    img[candidate & ~reference] = (220, 40, 180)
    image = Image.fromarray(img)
    if scale != 1:
        image = image.resize((w * scale, h * scale),
                             Image.NEAREST)
    image.save(path)


def write_surface_maps(prefix, view_name, reference,
                       candidate, extent, scale=4):
    """Diagnostic PNGs for one view (v1.37), for eyeballing;
    the JSON metrics are the measurement. Depth difference:
    white = same depth, red = candidate closer, blue =
    candidate farther, saturated at extent/4, grey =
    covered by only one shape. Normal maps: RGB =
    normal*0.5+0.5 (world axes), white background."""
    from PIL import Image
    both = reference["mask"] & candidate["mask"]
    either = reference["mask"] | candidate["mask"]
    h, w = both.shape
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    img[either & ~both] = (170, 170, 170)
    if both.any():
        t = np.clip((candidate["depth"][both]
                     - reference["depth"][both])
                    / max(extent / 4.0, 1e-12), -1.0, 1.0)
        px = np.full((int(both.sum()), 3), 255.0)
        pos = t >= 0
        px[pos, 1] = 255.0 * (1.0 - t[pos])
        px[pos, 2] = 255.0 * (1.0 - t[pos])
        px[~pos, 0] = 255.0 * (1.0 + t[~pos])
        px[~pos, 1] = 255.0 * (1.0 + t[~pos])
        img[both] = px.astype(np.uint8)
    paths = []
    for suffix, arr in (("depth_diff", img),):
        path = f"{prefix}_{view_name}_{suffix}.png"
        image = Image.fromarray(arr)
        if scale != 1:
            image = image.resize((w * scale, h * scale),
                                 Image.NEAREST)
        image.save(path)
        paths.append(path)
    for suffix, surf in (("normal_reference", reference),
                         ("normal_candidate", candidate)):
        arr = np.full((h, w, 3), 255, dtype=np.uint8)
        m = surf["mask"]
        arr[m] = np.clip(
            (surf["normal"][m] * 0.5 + 0.5) * 255.0,
            0, 255).astype(np.uint8)
        path = f"{prefix}_{view_name}_{suffix}.png"
        image = Image.fromarray(arr)
        if scale != 1:
            image = image.resize((w * scale, h * scale),
                                 Image.NEAREST)
        image.save(path)
        paths.append(path)
    return paths


USAGE = """usage: silhouette.py <reference.scene> <candidate.scene>
         [--target-param name=value ...]
         [--param name=value ...]
         [--views front,side,top]
         [--resolution N]
         [--bounds minx,miny,minz,maxx,maxy,maxz]
         [--time T] [--mask-out prefix] [--surface]
         [--map-out prefix]

Orthographic silhouette comparison (v1.36): rasterize both
scenes' outlines from the declared views into a shared
frame and report per-view IoU / Dice / area ratio / centroid
and bbox deltas as JSON. Named views: front side back left
top bottom. Without --bounds the frame is the reference
bounds expanded by 10%. --mask-out writes <prefix>_<view>.png
overlays (reference green, candidate magenta, overlap grey).
--surface (v1.37) also rasterizes the visible surface per
view and reports depth MAE/RMSE/max, mean normal angle and
depth_loss / normal_loss / surface_loss (the interior
difference the outline cannot see), plus surface_by_group
(v1.43): the same magnitudes per candidate provenance
group with contribution (share x group loss, summing to
surface_loss), sorted worst-first, per view and aggregated;
--map-out writes
<prefix>_<view>_depth_diff.png and normal-map PNGs.
Exit: 0 success (a low IoU is a measurement, not an error),
2 tool/scene error. See SPEC.md silhouette section."""


def _parse_params(pairs, flag):
    params = {}
    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"{flag} expects name=value: {pair!r}")
        name, raw = pair.split("=", 1)
        try:
            params[name] = float(raw)
        except ValueError:
            raise ValueError(
                f"{flag} value must be a number: {pair!r}")
    return params


def main(argv):
    args = argv[1:]
    if len(args) == 1 and args[0] in ("-h", "--help"):
        print(USAGE)
        return 0
    positional = []
    target_param_pairs, param_pairs = [], []
    views_arg = "front,side,top"
    resolution = 96
    bounds = None
    time_t = None
    mask_out = None
    surface = False
    map_out = None
    i = 0
    try:
        while i < len(args):
            arg = args[i]
            if arg == "--target-param":
                i += 1
                target_param_pairs.append(args[i])
            elif arg == "--param":
                i += 1
                param_pairs.append(args[i])
            elif arg == "--views":
                i += 1
                views_arg = args[i]
            elif arg == "--resolution":
                i += 1
                resolution = int(args[i])
            elif arg == "--bounds":
                i += 1
                vals = [float(x) for x in args[i].split(",")]
                if len(vals) != 6:
                    raise ValueError(
                        "--bounds expects 6 comma numbers")
                bounds = [vals[:3], vals[3:]]
            elif arg == "--time":
                i += 1
                time_t = float(args[i])
            elif arg == "--mask-out":
                i += 1
                mask_out = args[i]
            elif arg == "--surface":
                surface = True
            elif arg == "--map-out":
                i += 1
                map_out = args[i]
                surface = True
            elif arg.startswith("--"):
                raise ValueError(f"unknown flag {arg}")
            else:
                positional.append(arg)
            i += 1
        if len(positional) != 2:
            print(USAGE, file=sys.stderr)
            return 2
        if resolution < 8 or resolution > 1024:
            raise ValueError(
                "resolution must be in [8, 1024]")
        views = resolve_views(
            [v.strip() for v in views_arg.split(",") if v.strip()])
        ref_scene, cand_scene = positional
        ref_text = run_scene_output(
            ref_scene, _parse_params(target_param_pairs,
                                     "--target-param"), time_t)
        cand_text = run_scene_output(
            cand_scene, _parse_params(param_pairs, "--param"),
            time_t)
        ref_tris = triangles_from_output(ref_text)
        cand_tris, cand_groups = \
            triangles_and_groups_from_output(cand_text)
        if len(ref_tris) == 0 or len(cand_tris) == 0:
            raise ValueError(
                "a scene produced no triangles (splats are not "
                "rasterized); nothing to compare")
        if bounds is None:
            bounds = bounds_of(ref_tris)
        result = compare(ref_tris, cand_tris, views, bounds,
                         resolution, surface=surface,
                         candidate_groups=cand_groups
                         if surface else None)
        masks = result.pop("masks")
        surfaces = result.pop("surfaces", {})
        if mask_out:
            for name, (ref_mask, cand_mask) in masks.items():
                write_overlay(f"{mask_out}_{name}.png",
                              ref_mask, cand_mask)
        if map_out:
            extent = max(bounds[1][k] - bounds[0][k]
                         for k in range(3))
            for name, (ref_s, cand_s) in surfaces.items():
                write_surface_maps(map_out, name, ref_s,
                                   cand_s, extent)
        result["reference"] = ref_scene
        result["candidate"] = cand_scene
        result["resolution"] = resolution
        result["bounds"] = bounds
        result["reference_triangles"] = int(len(ref_tris))
        result["candidate_triangles"] = int(len(cand_tris))
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (ValueError, IndexError) as e:
        print(json.dumps({"status": "error", "error": str(e)}))
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
