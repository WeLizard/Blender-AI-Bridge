"""Native synthetic smoke; run ONLY in factory-startup background Blender.

blender --background --factory-startup --python-exit-code 1 --python smoke_blender.py -- --gateway-python /path/to/python
No source .blend is accepted. Does not touch the user's installed legacy bridges.
This script is supplied for host qualification; execution is separately reported.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bpy
from baib import host


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gateway-python', required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    if not bpy.app.background or bpy.data.filepath:
        raise RuntimeError('Requires a new factory-startup background session, not an authoring file')
    mesh=bpy.data.meshes.new('BAIB_SMOKE_MESH')
    mesh.from_pydata([(0,0,0),(1,0,0),(0,1,0)],[],[(0,1,2)])
    obj=bpy.data.objects.new('BAIB_SMOKE_BODY',mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.shape_key_add(name='Basis'); obj.shape_key_add(name='Blink')
    mesh.uv_layers.new(name='UVMap')
    armature=bpy.data.armatures.new('BAIB_SMOKE_ARMATURE')
    rig=bpy.data.objects.new('BAIB_SMOKE_RIG',armature)
    bpy.context.scene.collection.objects.link(rig)
    obj.modifiers.new('Deform','ARMATURE').object=rig

    def fingerprint():
        return {'objects':len(bpy.data.objects),'meshes':len(bpy.data.meshes),
                'cameras':len(bpy.data.cameras),'materials':len(bpy.data.materials),
                'coords':[list(v.co) for v in mesh.vertices],
                'keys':[k.name for k in mesh.shape_keys.key_blocks],
                'camera':bpy.context.scene.camera.name if bpy.context.scene.camera else None}

    original=fingerprint()
    with tempfile.TemporaryDirectory(prefix='baib-smoke-') as directory:
        state=host.start(directory)
        env=dict(os.environ,PYTHONPATH=str(ROOT)+os.pathsep+os.environ.get('PYTHONPATH',''))
        def call(tool,arguments=None):
            proc=subprocess.Popen([args.gateway_python,'-m','baib','--connection',state['connection_file'],
                                   'call',tool,'--arguments',json.dumps(arguments or {})],
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env)
            deadline=time.monotonic()+15
            while proc.poll() is None:
                host.poll()
                if time.monotonic()>deadline:
                    proc.kill(); proc.communicate(); raise RuntimeError('Gateway smoke timeout')
                time.sleep(.005)
            out,err=proc.communicate()
            if proc.returncode: raise RuntimeError(err.decode('utf-8','replace'))
            return json.loads(out)
        try:
            assert call('bridge.health')['backend']=='blender'
            shot=call('scene.snapshot')
            page=call('snapshot.page',{'snapshot_id':shot['snapshot_id']})
            ref=next(r['object_ref'] for r in page['items'] if r['name']==obj.name)
            detail=call('snapshot.object',{'snapshot_id':shot['snapshot_id'],'object_ref':ref})['object']
            assert detail['mesh']['vertices']==3
            assert detail['shape_keys']['total']==2
            assert detail['modifiers']['items'][0]['target_name']==rig.name
            assert fingerprint()==original
        finally:
            host.stop()
        assert fingerprint()==original
        assert not list(Path(directory).iterdir())
    print('BAIB_NATIVE_SMOKE_PASS',bpy.app.version_string)


if __name__=='__main__': main()
