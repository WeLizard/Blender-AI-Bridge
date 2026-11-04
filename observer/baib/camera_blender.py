"""Native evaluated-surface capture and offscreen diagnostic rendering.

No Camera/Empty/Image datablocks, operators or artist-view mutations. Temporary
meshes are released in finally. GPU rendering requires interactive Blender.
Instances deliberately fail closed until separately qualified.
"""
from __future__ import annotations
import threading
from .core import require
from .camera import MAX_VERTICES, MAX_TRIANGLES, MAX_LOOPS
from . import camera_math as cm

SUPPORTED = {'MESH','CURVE','SURFACE','FONT','META'}


def _thread():
    require(threading.current_thread() is threading.main_thread(),'THREAD','Camera requires Blender main thread')


def geometry(bpy, names=None):
    _thread()
    ctx=bpy.context; scene=ctx.scene; layer=ctx.view_layer
    require(scene is not None and layer is not None,'CONTEXT','No active scene/view layer')
    require(len(scene.objects)<=1000,'LIMIT','Camera scene object limit exceeded')
    candidates=[]; excluded=set()
    chosen=set(names) if names is not None else None
    for obj in sorted(scene.objects,key=lambda o:o.name_full):
        if chosen is not None and obj.name not in chosen: continue
        if not obj.visible_get(view_layer=layer):
            require(chosen is None,'CONTEXT','Requested surface is not visible in the active view layer')
            continue
        if obj.type not in SUPPORTED:
            require(chosen is None,'CAPABILITY_UNAVAILABLE','Requested object type has no surface adapter')
            excluded.add(obj.type); continue
        require(obj.mode!='EDIT','CONTEXT','Leave Edit Mode before capturing evaluated geometry')
        candidates.append(obj)
    if chosen is not None:
        require({o.name for o in candidates}==chosen,'OBJECT_NOT_FOUND','Requested surface is not available')
    require(0<len(candidates)<=128,'LIMIT','Camera requires 1..128 visible surfaces')
    depsgraph=ctx.evaluated_depsgraph_get()
    # Unknown instancing mappings must never silently disappear from a claimed view.
    for instance in depsgraph.object_instances:
        require(not (instance.is_instance and instance.object.type in SUPPORTED),
                'CAPABILITY_UNAVAILABLE','Instanced surfaces are not supported by this camera slice')
    total_v=total_t=total_l=0; surfaces=[]
    for obj in candidates:
        evaluated=obj.evaluated_get(depsgraph)
        mesh=None
        try:
            mesh=evaluated.to_mesh(preserve_all_data_layers=False,depsgraph=depsgraph)
            require(mesh is not None,'CAPABILITY_UNAVAILABLE','Object cannot be converted to evaluated mesh')
            total_v+=len(mesh.vertices); total_l+=len(mesh.loops)
            require(total_v<=MAX_VERTICES and total_l<=MAX_LOOPS,'LIMIT','Evaluated mesh exceeds camera budget')
            mesh.calc_loop_triangles(); total_t+=len(mesh.loop_triangles)
            require(total_t<=MAX_TRIANGLES,'LIMIT','Evaluated triangles exceed camera budget')
            vs=[tuple(float(x) for x in evaluated.matrix_world @ v.co) for v in mesh.vertices]
            ps=[tuple(int(v) for v in poly.vertices) for poly in mesh.polygons]
            ts=[(*tuple(int(v) for v in tri.vertices),int(tri.polygon_index)) for tri in mesh.loop_triangles]
            surfaces.append({'key':f'{obj.as_pointer():x}:{getattr(obj,"session_uid",0)}',
                             'name':obj.name_full,'type':obj.type,'vertices':vs,'polygons':ps,'triangles':ts})
        finally:
            # to_mesh_clear owns the temporary evaluated mesh, not bpy.data.meshes.remove.
            evaluated.to_mesh_clear()
    return {'environment':{'scene':f'{scene.as_pointer():x}:{scene.name_full}',
                           'view_layer':f'{layer.as_pointer():x}:{layer.name}',
                           'frame':[int(scene.frame_current),float(scene.frame_subframe)],
                           'unit_scale':float(scene.unit_settings.scale_length),
                           'excluded_types':sorted(excluded)},'surfaces':surfaces}


def ready(bpy):
    _thread()
    require(not bpy.app.background,'CAPABILITY_UNAVAILABLE','Geometry PNG requires interactive Blender GPU context')
    require(bpy.context.window is not None,'CONTEXT','No interactive Blender window')


def render(bpy, data, camera):
    ready(bpy)
    import gpu
    from gpu_extras.batch import batch_for_shader
    from mathutils import Matrix
    width,height=camera['width'],camera['height']
    old=(gpu.state.blend_get(),gpu.state.depth_test_get(),gpu.state.depth_mask_get(),gpu.state.viewport_get())
    offscreen=None
    try:
        offscreen=gpu.types.GPUOffScreen(width,height,format='RGBA8')
        with offscreen.bind():
            gpu.state.viewport_set(0,0,width,height)
            gpu.state.blend_set('NONE'); gpu.state.depth_test_set('LESS_EQUAL'); gpu.state.depth_mask_set(True)
            fb=gpu.state.active_framebuffer_get(); fb.clear(color=(.08,.08,.08,1.),depth=1.)
            with gpu.matrix.push_pop(),gpu.matrix.push_pop_projection():
                gpu.matrix.load_matrix(Matrix(camera['view_matrix']))
                gpu.matrix.load_projection_matrix(Matrix(camera['projection_matrix']))
                shader=gpu.shader.from_builtin('FLAT_COLOR'); shader.bind()
                light=cm.norm((.4,-.6,.7))
                for surface in data['surfaces']:
                    coords=[]; colors=[]; vs=surface['vertices']
                    for i,j,k,_ in surface['triangles']:
                        a,b,c=vs[i],vs[j],vs[k]; n=cm.cross(cm.sub(b,a),cm.sub(c,a))
                        size=cm.dot(n,n)**.5
                        brightness=.35+.6*abs(cm.dot(n,light))/size if size>1e-15 else .35
                        # Draw both windings, avoiding changes to unreadable culling state.
                        coords.extend((a,b,c,c,b,a)); colors.extend([(brightness,brightness,brightness,1.)]*6)
                    if coords: batch_for_shader(shader,'TRIS',{'pos':coords,'color':colors}).draw(shader)
            buffer=fb.read_color(0,0,width,height,4,0,'UBYTE'); buffer.dimensions=width*height*4
            raw=bytes(buffer)
        stride=width*4
        top_down=b''.join(raw[y*stride:(y+1)*stride] for y in range(height-1,-1,-1))
        return cm.encode_png(width,height,top_down)
    finally:
        try:
            gpu.state.blend_set(old[0]); gpu.state.depth_test_set(old[1]); gpu.state.depth_mask_set(old[2])
            gpu.state.viewport_set(*old[3])
        finally:
            if offscreen is not None: offscreen.free()
