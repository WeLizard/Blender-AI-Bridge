"""Native synthetic camera qualification. NEVER run on an authoring file.

GUI: blender --factory-startup --python-exit-code 1 --python smoke_camera_blender.py
Geometry only: add --background, then script args -- --geometry-only.
This creates its own fixture. No .blend is opened/saved. PNG stays in memory.
"""
import argparse
import base64
import hashlib
import math
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import bpy
from baib import camera_blender, camera_math
from baib.camera import fingerprint
from baib.core import ObserverService, PROTOCOL
from baib.host import BlenderBackend


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--geometry-only',action='store_true')
    args=parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    if bpy.data.filepath or '--factory-startup' not in sys.argv:
        raise RuntimeError('Requires explicit factory-startup without a source .blend')
    if bpy.app.background and not args.geometry_only:
        raise RuntimeError('PNG qualification requires interactive Blender; use --geometry-only for headless')
    mesh=bpy.data.meshes.new('BAIB_CAMERA_TEST_MESH')
    mesh.from_pydata([(-1,0,-1),(1,0,-1),(1,0,1),(-1,0,1)],[],[(0,1,2,3)]);mesh.update()
    obj=bpy.data.objects.new('BAIB_CAMERA_TEST',mesh);bpy.context.scene.collection.objects.link(obj)
    bpy.context.scene.unit_settings.scale_length=1.
    bpy.context.view_layer.update()
    names=[obj.name]
    def source():
        return {'counts':[len(bpy.data.objects),len(bpy.data.meshes),len(bpy.data.cameras),len(bpy.data.images)],
                'coords':[list(v.co) for v in mesh.vertices],
                'camera':bpy.context.scene.camera.as_pointer() if bpy.context.scene.camera else None,
                'render':[bpy.context.scene.render.resolution_x,bpy.context.scene.render.resolution_y],
                'selected':[o.name for o in bpy.context.selected_objects],
                'active':bpy.context.view_layer.objects.active.name if bpy.context.view_layer.objects.active else None}
    before=source();g=camera_blender.geometry(bpy,names);digest=fingerprint(g)
    assert source()==before,'Geometry collection changed authoring state'
    bpy.context.scene.unit_settings.scale_length=.01
    assert fingerprint(camera_blender.geometry(bpy,names))!=digest,'Unit change did not invalidate'
    bpy.context.scene.unit_settings.scale_length=1.
    curve=bpy.data.curves.new('BAIB_CAMERA_CURVE','CURVE');curve.dimensions='3D';curve.bevel_depth=.05
    spline=curve.splines.new('POLY');spline.points.add(1)
    spline.points[0].co=(0,0,0,1);spline.points[1].co=(0,0,1,1)
    curve_obj=bpy.data.objects.new('BAIB_CAMERA_CURVE',curve);bpy.context.scene.collection.objects.link(curve_obj)
    bpy.context.view_layer.update();c0=fingerprint(camera_blender.geometry(bpy,[curve_obj.name]))
    spline.points[1].co=(.2,0,1,1);bpy.context.view_layer.update()
    assert fingerprint(camera_blender.geometry(bpy,[curve_obj.name]))!=c0,'Curve edit did not invalidate'
    if args.geometry_only:
        print('BAIB_CAMERA_NATIVE_GEOMETRY_ONLY_PASS',bpy.app.version_string,'PNG NOT TESTED')
        return
    token='synthetic-camera-smoke-token-'+'x'*20
    service=ObserverService(BlenderBackend(),token)
    def call(tool,arguments):
        return service.handle({'protocol':PROTOCOL,'id':'native-camera-test','host_id':service.host_id,
                               'token':token,'tool':tool,'arguments':arguments})
    before=source()
    try:
        for projection in ('ORTHO','PERSP'):
            for axis in camera_math.AXES:
                result=call('camera.capture',{'objects':names,'projection':projection,'axis':axis,'width':128,'height':128})
                assert result['ok'],result
                m=result['result'];image=call('camera.image',{'capture_id':m['capture_id']})['result']
                assert hashlib.sha256(base64.b64decode(image['data'])).hexdigest()==m['png_sha256']
                assert source()==before,'Camera changed source IDs/view/render data'
        m=call('camera.capture',{'objects':names,'width':256,'height':256})['result'];sid=m['capture_id']
        pixels=[call('camera.project',{'capture_id':sid,'world_xyz':xyz})['result']['pixel_xy']
                for xyz in ([-.5,0,0],[.5,0,0])]
        distance=call('camera.measure',{'capture_id':sid,'pixels':pixels})
        assert distance['ok'],distance
        assert math.isclose(distance['result']['meters'],1.,abs_tol=1e-6)
        mesh.vertices[0].co.x-=.1;mesh.update();bpy.context.view_layer.update()
        stale=call('camera.pick',{'capture_id':sid,'pixel_xy':pixels[0]})
        assert stale['error']['code']=='STALE_CAPTURE',stale
        print('BAIB_CAMERA_NATIVE_GUI_SMOKE_PASS',bpy.app.version_string)
    finally: service.invalidate()


if __name__=='__main__':main()
