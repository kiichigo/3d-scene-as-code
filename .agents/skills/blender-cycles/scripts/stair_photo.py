"""Classic staircase only. Run from the repository root."""
import os,sys,subprocess
if __name__ == '__main__' and '--photo' not in sys.argv:
    sys.path.insert(0, os.path.abspath("tools"))
    os.makedirs("build", exist_ok=True)
    import render,numpy as np
    scene='examples/classic_spiral_stairs.scene'
    t,n,c,*_=render.build_triangles(*render.parse_output(render.run_scene(scene,0)))
    np.savez('build/stairs.npz',tri=t,col=c)
    subprocess.run(['blender','--factory-startup','-b','-t','2','--python-exit-code','1','-P',__file__,'--','--photo'],check=True)
    sys.exit()
import bpy as b, numpy as np
from mathutils import Vector
b.ops.wm.read_factory_settings(use_empty=True)
s=b.context.scene
s.render.engine='CYCLES'
s.cycles.samples=int(os.getenv('SAMPLES',48))
s.cycles.use_denoising=False
s.cycles.max_bounces=4
s.cycles.adaptive_threshold=.065
s.cycles.sample_clamp_indirect=4
s.render.resolution_x=840
s.render.resolution_y=1120
s.render.resolution_percentage=int(os.getenv('SIZE',100))
s.world=b.data.worlds.new('Daylight')
s.world.color=(.32,.43,.63)
s.view_settings.look='AgX - Medium High Contrast'
def material(name,base,rough,metal=0,scale=None):
    m=b.data.materials.new(name)
    m.use_nodes=True
    nt=m.node_tree
    add=nt.nodes.new
    link=nt.links.new
    p=nt.nodes.get('Principled BSDF').inputs
    p['Base Color'].default_value=(*base,1)
    p['Metallic'].default_value=metal
    p['Roughness'].default_value=rough
    if scale:
        v=add('ShaderNodeVectorMath')
        v.operation='MULTIPLY'
        v.inputs[1].default_value=scale
        link(add('ShaderNodeTexCoord').outputs['Object'],v.inputs[0])
        n=add('ShaderNodeTexNoise')
        n.inputs['Scale'].default_value=1
        n.inputs['Detail'].default_value=5
        n.inputs['Distortion'].default_value=.42
        link(v.outputs[0],n.inputs[0])
        r=add('ShaderNodeValToRGB')
        for e,pos,k in zip(r.color_ramp.elements,[.27,.73],[.23,1.8]):
            e.position=pos
            e.color=(*(a*k for a in base),1)
        link(n.outputs[0],r.inputs[0])
        link(r.outputs[0],p['Base Color'])
        bump=add('ShaderNodeBump')
        bump.inputs['Strength'].default_value=.23
        bump.inputs['Distance'].default_value=.001
        link(n.outputs[0],bump.inputs['Height'])
        link(bump.outputs[0],p['Normal'])
    return m
wood=material('Walnut',(.16,.059,.024),.29,0,(4,67,34))
post=material('Turned walnut',(.115,.032,.01),.28,0,(48,54,3))
brass=material('Brass',(.82,.46,.14),.24,1)
iron=material('Bronzed steel',(.055,.04,.029),.32,.73)
stone=[material('Limestone',c,.26,0,(3,5,5)) for c in [(.045,.044,.042),(.68,.59,.47)]]
wall=material('Plaster',(.62,.55,.44),.8)
trim=material('Ivory',(.76,.69,.57),.42)
def cube(loc,d,m):
    b.ops.mesh.primitive_cube_add(size=1,location=loc)
    o=b.context.object
    o.dimensions=d
    o.data.materials.append(m)
    return o
data=np.load('build/stairs.npz')
tri=data['tri'][:,:,[0,2,1]].copy()
tri[:,:,1]*=-1
groups={}
for t,c in zip(tri,data['col']):
    r,g,bl=c
    if t[:,2].max()<.001 and r>0 and abs(r-g)<.1:
        continue
    m=brass if r>.4 else iron if g/r>.72 else post if abs(r-.16)<1e-5 else wood
    groups.setdefault(m,[]).append(t)
for m,ts in groups.items():
    verts,idx=np.unique(np.array(ts).reshape(-1,3).round(6),axis=0,return_inverse=True)
    mesh=b.data.meshes.new(m.name)
    mesh.from_pydata(verts.tolist(),[],idx.reshape(-1,3).tolist())
    mesh.materials.append(m)
    o=b.data.objects.new(m.name,mesh)
    s.collection.objects.link(o)
    b.context.view_layer.objects.active=o
    o.select_set(True)
    b.ops.object.mode_set(mode='EDIT')
    b.ops.mesh.select_all(action='SELECT')
    b.ops.mesh.normals_make_consistent(inside=False)
    b.ops.object.mode_set(mode='OBJECT')
    b.ops.object.shade_smooth_by_angle(angle=.65)
    mod=o.modifiers.new('Edge highlights','BEVEL')
    mod.width=.003
    mod.segments=3
    mod.angle_limit=.75
    mod.harden_normals=True
    o.select_set(False)
# Continue the tiled floor out to the walls.
cube((0,-2,-.06),(14,15,.10),iron)
for i in range(-6,13):
    for j in range(-15,6):
        cube((i*.45,j*.45,-.035),(.448,.448,.07),stone[(i+j)%2])
cube((0,2.55,3),(16,.15,7),wall)
cube((0,2.44,.115),(16,.08,.23),trim)
for z in [.24,.28,1.1,1.15,4.6,4.7]:
    cube((0,2.45,z),(16,.09,.034),trim)
for i in range(-2,6):
    x=i*1.28
    for z,h in [(.69,.59),(2.85,3)]:
        for sign in [-1,1]:
            cube((x+sign*.535,2.46,z),(.032,.04,h),trim)
            cube((x,2.46,z+sign*h/2),(1.1,.04,.032),trim)
for y in [-4,-2,0,2]:
    cube((-2.6,y,2.6),(.24,.32,5.4),wall)
    for k in (1,2,3):
        cube((-2.6,y+.5*k,2.6),(.055,.045,5.4),trim)
for z in [.32,1.65,3.05,4.45]:
    cube((-2.6,0,z),(.12,12,.065),trim)
cube((-2.6,0,.15),(.25,12,.32),wall)
def aim(o,target):
    o.rotation_euler=(Vector(target)-o.location).to_track_quat('-Z','Y').to_euler()
def light(kind,pos,target,power,col,size):
    b.ops.object.light_add(type=kind,location=pos)
    o=b.context.object
    aim(o,target)
    o.data.energy=power
    o.data.color=col
    if kind=='SUN':o.data.angle=size
    else:o.data.size=size
light('SUN',(-6,-3,6),(0,0,1),6,(1,.77,.51),.045)
light('AREA',(-2.25,-1,3),(0,0,1.4),280,(.76,.87,1),4)
light('AREA',(1,1,5),(0,0,1),150,(1,.88,.73),2)
b.ops.object.camera_add(location=(3.8,-6.8,3.37))
s.camera=b.context.object
aim(s.camera,(0,0,2.06))
s.camera.data.lens=50
s.render.filepath=os.path.abspath('build/walnut.png')
b.ops.wm.save_as_mainfile(filepath=os.path.abspath('build/walnut.blend'),compress=True)
b.ops.render.render(write_still=True)
