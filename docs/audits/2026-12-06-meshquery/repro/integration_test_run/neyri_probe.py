import sys,json,time,hashlib
from pathlib import Path
repo=Path('/workspace/scratch/2729fa2f4ef3/meshquery_audit/Blender-AI-Bridge')
sys.path.insert(0,str(repo/'addon'))
import bpy
import blender_ai_bridge
from blender_ai_bridge import principal_auth,server
from blender_ai_bridge.tools import call_tool
asset=Path('/workspace/scratch/2729fa2f4ef3/upload/minimaxtest_32572_autosave.glb')
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=str(asset))
blender_ai_bridge.register();server.start()
reader=principal_auth.AUTHORITY.authenticate(principal_auth.AUTHORITY.grant('reader')['credential'])
rows=[]
try:
    for ob in bpy.context.scene.objects:
        if ob.type!='MESH' or ob.name=='Neiri_Body':continue
        started=time.perf_counter()
        with principal_auth.scope(reader):res=call_tool('mesh_snapshot',{'object_id':ob.name})
        payload=res.get('structuredContent',{});d=payload.get('data',payload)
        rows.append({'name':ob.name,'seconds':round(time.perf_counter()-started,4),'error':bool(res.get('isError')),'counts':d.get('counts'),'parts':d.get('parts'),'bounds_world':d.get('bounds_world'),'errors':payload.get('errors',[])})
    report={'blender':bpy.app.version_string,'source':str(asset),'sha256':hashlib.sha256(asset.read_bytes()).hexdigest(),'annotations_supplied':False,'scene_saved':False,'objects':rows}
    target=Path('/workspace/scratch/2729fa2f4ef3/meshquery_audit/integration_test_run/neyri_snapshot_probe.json');target.write_text(json.dumps(report,indent=2,ensure_ascii=False))
    print(json.dumps(report,ensure_ascii=False))
finally:blender_ai_bridge.unregister()
