"""Run inside Blender with -- input.glb output-prefix."""
import os
from pathlib import Path
import sys

import bpy
from mathutils import Vector

source, prefix = map(Path, sys.argv[sys.argv.index("--") + 1:])
prefix.parent.mkdir(parents=True, exist_ok=True)
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=str(source.resolve()))
scene = bpy.context.scene
bpy.context.view_layer.update()
points = [obj.matrix_world @ Vector(corner) for obj in scene.objects
          if obj.type == "MESH" for corner in obj.bound_box]
if not points:
    raise ValueError("No mesh in GLB")
lo = Vector(map(min, zip(*points)))
hi = Vector(map(max, zip(*points)))
center = (lo + hi) / 2
radius = max((hi - lo).length / 2, 0.001)


def aim(obj):
    obj.rotation_euler = (center - obj.location).to_track_quat("-Z", "Y").to_euler()


bpy.ops.object.camera_add(location=center + Vector((2.4, -3.5, 1.9)) * radius)
scene.camera = cam = bpy.context.object
cam.data.lens = 46
cam.data.clip_start = radius * 0.001
cam.data.clip_end = radius * 20
aim(cam)
scene.world = bpy.data.worlds.new("Studio")
scene.world.color = (0.25, 0.28, 0.34)
for xyz, watts, color in [((-2, -2, 3), 230, (1, .84, .68)),
                          ((1, 2, 2), 150, (.72, .83, 1))]:
    bpy.ops.object.light_add(type="AREA", location=center + Vector(xyz) * radius)
    light = bpy.context.object
    light.data.energy = watts * radius**2
    light.data.size = 2 * radius
    light.data.color = color
    aim(light)
scene.render.engine = "CYCLES"
scene.cycles.samples = int(os.getenv("SAMPLES", "48"))
scene.cycles.use_denoising = False
scene.render.resolution_x = 1200
scene.render.resolution_y = 900
scene.render.resolution_percentage = int(os.getenv("SIZE", "100"))
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = str(prefix.resolve()) + ".png"
bpy.ops.wm.save_as_mainfile(filepath=str(prefix.resolve()) + ".blend", compress=True)
bpy.ops.render.render(write_still=True)
