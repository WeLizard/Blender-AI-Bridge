from pathlib import Path
import json, uuid, hashlib
root=Path(__file__).parent
out=root/'contracts'; ex=root/'examples'
def dump(dest, data):
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')

def obj(props,required=(),additional=False):
    return {'type':'object','properties':props,'required':list(required),'additionalProperties':additional}
def st(pattern=None,enum=None,min_length=1):
    r={'type':'string','minLength':min_length}
    if pattern: r['pattern']=pattern
    if enum: r['enum']=enum
    return r
UUID={'type':'string','format':'uuid'}
sha=st('^[a-f0-9]{64}$')
scene=obj({'host_id':UUID,'scene_id':UUID,'document_epoch':UUID,'revision':{'type':'integer','minimum':0}},['host_id','scene_id','document_epoch','revision'])
artifact=obj({'uri':st('^baib://artifacts/'),'sha256':sha,'media_type':st()},['uri','sha256'])
common={'$schema':'https://json-schema.org/draft/2020-12/schema'}
command={**common,'$id':'https://example.local/baib/command.v1','title':'BAIB typed request v1',**obj({
  'schema':{'const':'baib.command.v1'},'request_id':UUID,'idempotency_key':UUID,
  'principal_id':st(),'agent_id':st(),'tool':st('^[a-z][a-z0-9_.-]{1,127}$'),
  'mode':st(enum=['read','candidate','commit']),
  'host_id':UUID,'scene_ref':scene,
  'expected_revision':{'type':'integer','minimum':0},
  'lease_id':UUID,'approval_token':st(),
  'args':{'type':'object','maxProperties':64,'additionalProperties':True},
  'deadline_ms':{'type':'integer','minimum':100,'maximum':600000},
  'max_output_bytes':{'type':'integer','minimum':256,'maximum':1048576}
},['schema','request_id','idempotency_key','principal_id','agent_id','tool','mode','host_id','args','deadline_ms']),
'allOf':[
 {'if':{'properties':{'mode':{'enum':['candidate','commit']}},'required':['mode']},'then':{'required':['scene_ref','expected_revision','lease_id']}},
 {'if':{'properties':{'mode':{'const':'commit'}},'required':['mode']},'then':{'required':['approval_token']}}
]}
cap={**common,'$id':'https://example.local/baib/capability.v1','title':'BAIB capability descriptor v1',**obj({
 'schema':{'const':'baib.capability.v1'},'tool':st('^[a-z][a-z0-9_.-]{1,127}$'),
 'provider_id':st(),'provider_version':st(),'addon_fingerprint':sha,
 'status':st(enum=['available','experimental','lab_only','unavailable']),
 'tier':st(enum=['A','B','C','D']),
 'access':{'type':'array','minItems':1,'uniqueItems':True,'items':st(enum=['observe','candidate_write','authoring_write','external_io','lab_exec'])},
 'modes':{'type':'array','minItems':1,'uniqueItems':True,'items':st(enum=['read','candidate','commit'])},
 'input_schema':{'type':'object','required':['type']},
 'effects':{'type':'array','items':st()},
 'requires_context':obj({'mode':st(),'area':st(),'object_types':{'type':'array','items':st()}},()),
 'verified_on':{'type':'array','items':st()},
 'limitation':{'type':'string'},
 'documentation_uri':{'type':'string','format':'uri'}
},['schema','tool','provider_id','provider_version','status','tier','access','modes','input_schema','effects'])}
result={**common,'$id':'https://example.local/baib/result.v1',**obj({
 'schema':{'const':'baib.result.v1'},'request_id':UUID,'status':st(enum=['ok','error','inconclusive','requires_approval','conflict','cancelled','timeout','recovery_required']),
 'host_epoch':UUID,'scene_revision':{'type':'integer','minimum':0},
 'result':{'type':['object','null']},
 'error':obj({'code':st(),'message':st(),'retryable':{'type':'boolean'}},['code','message']),
 'evidence':{'type':'array','items':artifact},
 'verified':{'type':'boolean'},
 'side_effects':{'type':'array','items':st()},
 'task_id':UUID
},['schema','request_id','status','verified','evidence']),
'allOf':[{'if':{'properties':{'status':{'const':'error'}}},'then':{'required':['error']}},
          {'if':{'properties':{'verified':{'const':True}}},'then':{'properties':{'status':{'const':'ok'}}}}]}
skill={**common,'$id':'https://example.local/baib/skill.v1',**obj({
 'schema':{'const':'baib.skill.v1'},'skill_id':st('^[a-z][a-z0-9_.-]{1,127}$'),
 'version':st('^[0-9]+\\.[0-9]+\\.[0-9]+$'),
 'title':st(),'description':st(),'status':st(enum=['draft','sandbox_tested','benchmark_passed','human_approved','verified','deprecated']),
 'author_agent':st(),'reviewer_id':st(),
 'capabilities':{'type':'array','minItems':1,'items':st()},
 'blender_min':st(),'blender_max':st(),
 'addon_versions':{'type':'object','additionalProperties':st()},
 'preconditions':{'type':'array','items':st()},
 'steps':{'type':'array','minItems':1,'items':obj({'tool':st(),'args':{'type':'object'},'on_failure':st(enum=['stop','retry_once','requires_human'])},['tool','args'])},
 'verification':{'type':'array','minItems':1,'items':st()},
 'run_ids':{'type':'array','items':UUID,'uniqueItems':True},
 'source_licenses':{'type':'array','minItems':1,'items':st()},
 'allowed_uses':{'type':'array','minItems':1,'items':st(enum=['local_execute','share_recipe','train_open_model','export_public'])},
 'limitations':{'type':'array','items':st()},
 'artifact_hash':sha
},['schema','skill_id','version','title','description','status','author_agent','capabilities','steps','verification','source_licenses','allowed_uses']),
'allOf':[{'if':{'properties':{'status':{'const':'verified'}}},'then':{'required':['reviewer_id','run_ids'],'properties':{'run_ids':{'minItems':3}}}}]}
handoff={**common,'$id':'https://example.local/baib/handoff.v1',**obj({
 'schema':{'const':'baib.handoff.v1'},'handoff_id':UUID,'task_id':UUID,'from_agent':st(),'to_agent':st(),'scene_ref':scene,
 'summary':st(),'next_action':st(),
 'state':st(enum=['paused','awaiting_acceptance']),
 'evidence':{'type':'array','items':artifact},
 'dependencies':{'type':'array','items':st()},
 'unresolved_risks':{'type':'array','items':st()},
 'suggested_capabilities':{'type':'array','items':st()},
 'lease_transferred':{'const':False},
 'created_at':{'type':'string','format':'date-time'}
},['schema','handoff_id','task_id','from_agent','to_agent','scene_ref','summary','next_action','state','lease_transferred','created_at'])}
for name,v in [('command.v1.schema.json',command),('capability.v1.schema.json',cap),('result.v1.schema.json',result),('skill.v1.schema.json',skill),('handoff.v1.schema.json',handoff)]:dump(out/name,v)

HOST='67e2a7ac-cbc6-4f99-9c08-7a07ded96b31'; SCENE='a1ce72d4-7f70-4cb2-925e-e652ab14ac0d'; EPOCH='ba79be9c-c43d-4a47-b28a-50740e7b801d'; rid='0e6d84a5-e06e-41d3-b89c-cb5b424db4c8'; idem='aabb15c7-99e1-4ee0-8826-c0c63d173759'; lease='8cbe6673-47f5-4aaa-bb7d-0684eb42530e'
scene_example={'host_id':HOST,'scene_id':SCENE,'document_epoch':EPOCH,'revision':42}
dump(ex/'read.inspect.json',{'schema':'baib.command.v1','request_id':rid,'idempotency_key':idem,'principal_id':'lizard-local','agent_id':'claude-client','tool':'scene.inspect','mode':'read','host_id':HOST,'scene_ref':scene_example,'args':{'limit':30},'deadline_ms':10000})
dump(ex/'candidate.uv.json',{'schema':'baib.command.v1','request_id':rid,'idempotency_key':idem,'principal_id':'lizard-local','agent_id':'deepseek-client','tool':'uv.unwrap.preview','mode':'candidate','host_id':HOST,'scene_ref':scene_example,'expected_revision':42,'lease_id':lease,'args':{'object_ref':'baib://object/neyri-lashes','method':'ANGLE_BASED'},'deadline_ms':30000})
dump(ex/'capability.uv.json',{'schema':'baib.capability.v1','tool':'uv.unwrap.preview','provider_id':'blender.native','provider_version':'0.1.0','addon_fingerprint':'3'*64,'status':'experimental','tier':'A','access':['candidate_write'],'modes':['candidate'],'input_schema':{'type':'object','properties':{'object_ref':{'type':'string'},'method':{'enum':['ANGLE_BASED','CONFORMAL']}},'required':['object_ref','method'],'additionalProperties':False},'effects':['UV_MAP_CANDIDATE_CREATED'],'requires_context':{'mode':'EDIT_MESH','object_types':['MESH']},'verified_on':['Blender 5.2.3 synthetic fixture only'],'limitation':'No authoring scene writes or production readiness claimed','documentation_uri':'https://docs.blender.org/api/5.2/'})
dump(ex/'result.inspect.json',{'schema':'baib.result.v1','request_id':rid,'status':'ok','host_epoch':EPOCH,'scene_revision':42,'result':{'objects_total':31},'evidence':[],'verified':False,'side_effects':[]})
dump(ex/'skill.uv.experimental.json',{'schema':'baib.skill.v1','skill_id':'uv.unwrap.basic','version':'0.1.0','title':'Basic UV preview','description':'Generate a temporary UV preview for one simple mesh','status':'draft','author_agent':'deepseek-client','capabilities':['uv.unwrap.preview'],'blender_min':'5.2.3','addon_versions':{},'preconditions':['MESH with valid topology','No input authoring mesh mutation'],'steps':[{'tool':'uv.unwrap.preview','args':{'method':'ANGLE_BASED'},'on_failure':'stop'}],'verification':['Original mesh vertex positions unchanged','UV coordinates finite','UV saved and reloaded'],'source_licenses':['user-authored'],'allowed_uses':['local_execute'],'limitations':['Requires review and holdout scenes']})
dump(ex/'handoff.claude.deepseek.json',{'schema':'baib.handoff.v1','handoff_id':'4ca8ba2c-0b90-4c26-b949-029c0bb3df1c','task_id':'17d0bf9f-2bd8-49f4-8138-61ea0e99ec0f','from_agent':'claude-client','to_agent':'deepseek-client','scene_ref':scene_example,'summary':'Inspected lashes; no source edits. Need to reduce polycount on candidate.','next_action':'Request fresh scene revision, acquire scoped candidate lease, prepare simplification.','state':'paused','evidence':[],'dependencies':['blender.native.mesh.inspect'],'unresolved_risks':['Silhouette check needs all three orthographic views'],'suggested_capabilities':['scene.inspect','camera.capture','mesh.decimate.preview'],'lease_transferred':False,'created_at':'2026-11-04T00:00:00+01:00'})
print('schemas and examples ready')
