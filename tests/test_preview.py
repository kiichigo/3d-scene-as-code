#!/usr/bin/env python3
"""Unit checks for the preview z-buffer (tools/preview_iso.render_raster)
and prototype expansion (v1.14).

A large face whose depth varies across its surface must not paint over
a small face that is in front of it locally, even when the large face
is nearer elsewhere (the bookshelf back-panel artifact). Face-center
painter ordering gets both pixels below wrong depending on list order;
per-pixel depth gets both right.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "tools"))
import preview_iso as iso  # noqa: E402

BLUE = (30, 60, 200)
RED = (200, 40, 40)
# Large quad, depth -10 at left edge rising to +10 at right edge.
big = (0.0, [(0, 0), (100, 0), (100, 100), (0, 100)], BLUE,
       [-10.0, 10.0, 10.0, -10.0])
# Small quad at depth 0 on the left, where big is behind it (depth<0).
small_left = (0.0, [(20, 20), (40, 20), (40, 40), (20, 40)], RED,
              [0.0, 0.0, 0.0, 0.0])
# Small quad at depth 0 on the right, where big is in front (depth>0).
small_right = (0.0, [(70, 20), (90, 20), (90, 40), (70, 40)], RED,
               [0.0, 0.0, 0.0, 0.0])

img = iso.render_raster([small_left, small_right, big], [],
                        lambda p: p, 101, 101, ss=1)
assert img.getpixel((30, 30)) == RED, img.getpixel((30, 30))
assert img.getpixel((80, 30)) == BLUE, img.getpixel((80, 30))
assert img.getpixel((50, 80)) == BLUE, img.getpixel((50, 80))
print("preview z-buffer ok")

# --- prototype expansion (v1.14) ---
# A bound element draws prototype triangles, not the unit box;
# partial paint scopes the element material; an empty prototype
# suppresses; unbound / out-of-block elements stay boxes.
IDENT = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]
# one front-facing triangle in the z=0.5 plane, two materials:
# face 0 under path "cover", face 1 under "pages"
proto = ("book",
         [(-0.5, -0.5, 0.5), (0.5, -0.5, 0.5), (0.0, 0.5, 0.5),
          (-0.5, -0.5, 0.5), (0.0, 0.5, 0.5), (-0.5, 0.5, 0.5)],
         [(0, 1, 2), (3, 4, 5)],
         [(0.7, 0.6, 0.45, 1.0, 0.9, 0.0, 0.0, 0.0)],  # pages cream
         [-1, 0], [], ["cover", "pages"], [0, 1], "cover")
red = (0.5, 0.05, 0.05, 1.0, 0.6, 0.0, 0.0, 0.0)
faces = iso.collect_faces([("shelf/book", IDENT, red, proto)])
assert len(faces) == 2, faces
assert all(len(f[1]) == 3 for f in faces), faces
# cover face takes the element red, pages face keeps cream:
# red-dominant vs cream (r>g>b, all bright) after shading
rgbs = sorted(f[2] for f in faces)
assert rgbs[0][0] > rgbs[0][1] + 40, rgbs          # red cover
assert rgbs[1][0] > 120 and rgbs[1][2] > 60, rgbs  # cream pages
print("preview prototype partial paint ok")

# full override (no paint path): both faces element material
proto_full = proto[:8] + (None,)
faces = iso.collect_faces([("shelf/book", IDENT, red, proto_full)])
assert len(faces) == 2
assert all(f[2][0] > f[2][1] + 40 for f in faces), faces
# no element material: prototype face materials, cover falls
# back to the shape-name color
faces = iso.collect_faces([("shelf/book", IDENT, None, proto)])
assert len(faces) == 2, faces
print("preview prototype material resolution ok")

# empty prototype suppresses; unbound stays a box (3 quads front)
empty = ("ghost", [], [], [], [], [], [], [], None)
assert iso.collect_faces([("ghost", IDENT, None, empty)]) == []
box_faces = iso.collect_faces([("plain", IDENT, None, None)])
assert len(box_faces) == 3
assert all(len(f[1]) == 4 for f in box_faces)
# bounds come from prototype vertices, not the unit box
big = ("big", [(2.0, 0.0, 0.0)], [], [], [], [], [], [], None)
pts = iso.instance_points([("big", IDENT, None, big),
                           ("ghost", IDENT, None, empty)])
assert pts == [(2.0, 0.0, 0.0)], pts
print("preview prototype suppression/bounds ok")

# mirror element: winding flips so the triangle stays front-facing
mirror = [-1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]
faces = iso.collect_faces([("shelf/book", mirror, red, proto)])
assert len(faces) == 2, faces
print("preview prototype mirror ok")

# parser: binding is scoped to its block
text = """instanced 1 2
prototype book 3 1
prototype_vertex -0.5 -0.5 0.5
prototype_vertex 0.5 -0.5 0.5
prototype_vertex 0 0.5 0.5
prototype_face 0 1 2
instance shelf/book 1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1
instance shelf/other 1 0 0 0 0 1 0 0 0 0 1 0 2 0 0 1
instance shelf/book 1 0 0 0 0 1 0 0 0 0 1 0 4 0 0 1
"""
insts = iso.parse_instances_text(text)
assert [i[3] is not None for i in insts] == [True, False, False], insts
print("preview instanced block scoping ok")

# parser: plain geometry output draws as mesh, not dropped
# (experiment 12: preview_gif silently drew only the instances
# of a geometry-subject scene and exited normally)
text = """geometry world 3 1
geometry_material 0.5 0.05 0.05 1 0.6
vertex -0.5 -0.5 0.5
vertex 0.5 -0.5 0.5
vertex 0 0.5 0.5
face 0 1 2 0
instance tatami 1 0 0 0 0 1 0 0 0 0 1 0 0 -1 0 1
"""
insts = iso.parse_instances_text(text)
assert len(insts) == 2, insts
assert insts[0][0] == "world" and insts[0][3] is not None
assert insts[1][3] is None
faces = iso.collect_faces(insts)
assert any(len(f[1]) == 3 for f in faces), faces
assert any(len(f[1]) == 4 for f in faces), faces
print("preview geometry output ok")

# view notes (v1.23): view.sun moves the shading light, view.sky
# sets the flat background; no notes keeps the fixed defaults
from view_notes import parse_view_notes  # noqa: E402
view = parse_view_notes(
    'note view.sun "azimuth=90 elevation=0"\n'
    'note view.sky "top=0.1,0.2,0.3 bottom=0.5,0.25,0.125"\n')
light, bg = iso.view_light_bg(view)
assert abs(light[0] - 1.0) < 1e-9 and abs(light[1]) < 1e-9 \
    and abs(light[2]) < 1e-9, light  # sun toward +X
assert bg == iso.linear_to_srgb255((0.5, 0.25, 0.125)), bg
assert iso.view_light_bg({}) == (None, None)
# a +X-facing box face is brightest with the sun toward +X,
# dimmer with the default light
box = [("plain", IDENT, (0.5, 0.5, 0.5, 1.0, 0.6, 0, 0, 0), None)]
lit = iso.collect_faces(box, light=light)
default = iso.collect_faces(box)
assert max(f[2][0] for f in lit) > max(f[2][0] for f in default), \
    (lit, default)
# background color reaches the rasterizer; default unchanged
img = iso.render_raster([], [], lambda p: p, 4, 4, ss=1, bg=bg)
assert img.getpixel((0, 0)) == bg, img.getpixel((0, 0))
img = iso.render_raster([], [], lambda p: p, 4, 4, ss=1)
assert img.getpixel((0, 0)) == iso.BG, img.getpixel((0, 0))
print("preview view notes ok")
