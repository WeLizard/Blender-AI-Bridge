"""Characterize architecture v2 gaps, NOT a security certification or Blender test.

Usage: python audit_probes.py --docs <docs/blender-ai-bridge> --camera <agent_camera.py>
Requires jsonschema. Does not import bpy, execute addons, or modify the input files.
"""
from __future__ import annotations
import argparse
import ast
from array import array
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace as NS
from jsonschema import Draft202012Validator, FormatChecker

EXPECTED = {
 'contracts/command.v1.schema.json': 'dfca39f752ebbf2c25f58f2fe5590f332becc3df',
 'contracts/capability.v1.schema.json': '8ed9a8790ed66f74a93bb47a192bec1db30368b4',
 'contracts/skill.v1.schema.json': '94cc7e576ee80b2deccffff85c93c61a7da1828a',
 'contracts/result.v1.schema.json': '7c1e86dfc4a57e8cd3470406d4cbb5ca62b1d744',
 'contracts/handoff.v1.schema.json': '9d8b4574221bc39df73f6e817e452135dd432cdd',
}
CAMERA_BLOB = 'd337bb12abb05fed27b95a867a15c5820a76d8ca'

def blob_hash(path):
    data = Path(path).read_bytes()
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--docs', type=Path, required=True)
    p.add_argument('--camera', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args()
    hashes = {name: blob_hash(args.docs/name) for name in EXPECTED}
    hashes['camera'] = blob_hash(args.camera)
    if any(hashes[k] != v for k,v in EXPECTED.items()) or hashes['camera'] != CAMERA_BLOB:
        raise SystemExit('Pinned source mismatch; do not misattribute these probes to another revision.')
    def read(name): return json.loads((args.docs/name).read_text(encoding='utf-8'))
    validators = {key: Draft202012Validator(read(f'contracts/{key}.v1.schema.json'),
                    format_checker=FormatChecker()) for key in ('command','result','skill')}
    rows=[]
    def schema_case(identifier, schema, obj, explanation):
        errors = list(validators[schema].iter_errors(obj))
        rows.append({'id':identifier, 'kind':'schema_characterization',
                     'schema_accepts':not errors, 'observation':explanation,
                     'errors':[e.message for e in errors], 'input':obj})
    command = read('examples/candidate.uv.json')
    x=copy.deepcopy(command); x['mode']='read'
    for k in ('scene_ref','expected_revision','lease_id'): x.pop(k)
    schema_case('C01', 'command', x, 'A UV mutation capability can be labelled read. Dispatcher must derive effects from trusted registry.')
    x=copy.deepcopy(command); x['scene_ref']['host_id']='00000000-0000-4000-8000-000000000001'
    schema_case('C02','command',x,'Nested target host differs from outer host. Resolver must check consistency.')
    x=copy.deepcopy(command); x['expected_revision']=41
    schema_case('C03','command',x,'Expected revision differs from scene_ref.revision. Host must check current target state.')
    x=copy.deepcopy(command); x['principal_id']='owner'; x['mode']='commit'; x['approval_token']='made-up'
    schema_case('C04','command',x,'Untrusted principal and opaque approval strings satisfy shape only; server must authenticate and bind approval to exact proposal.')
    skill=read('examples/skill.uv.experimental.json')
    x=copy.deepcopy(skill); x['status']='verified'; x['reviewer_id']=x['author_agent']; x['run_ids']=[f'00000000-0000-4000-8000-{n:012d}' for n in (1,2,3)]
    schema_case('C05','skill',x,'Self-review plus invented run UUIDs satisfy schema, but not trusted certification.')
    x=copy.deepcopy(skill); x['steps'][0]['tool']='mesh.delete'
    schema_case('C06','skill',x,'Step can reference a capability absent from the declared set.')
    result=read('examples/result.inspect.json')
    x=copy.deepcopy(result); x['verified']=True
    schema_case('C07','result',x,'verified=true with an empty evidence list is structurally valid.')
    x=copy.deepcopy(result); x['error']={'code':'FAILED','message':'Operation did not complete'}
    schema_case('C08','result',x,'status=ok and an error object can coexist; consumers need one canonical result policy.')
    # Extract only the exact pure fingerprint function; no module side effects.
    tree=ast.parse(args.camera.read_text(encoding='utf-8'))
    fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_geometry_digest')
    namespace={'hashlib':hashlib, 'array':array}
    exec(compile(ast.Module(body=[fn],type_ignores=[]),str(args.camera),'exec'),namespace)
    digest=namespace['_geometry_digest']
    class Seq:
        def __init__(self, rows, field): self.rows, self.field=rows,field
        def __len__(self): return len(self.rows)
        def foreach_get(self, name, target):
            assert name==self.field
            flat=[v for row in self.rows for v in row] if self.field=='co' else self.rows
            target[:]=array(target.typecode,flat)
    class Obj:
        def __init__(self, typ='MESH'):
            self.name='Subject'; self.type=typ; self.hide_render=False
            self.matrix_world=((1.,0.,0.,0.),(0.,1.,0.,0.),(0.,0.,1.,0.),(0.,0.,0.,1.))
            self.data=NS(vertices=Seq([(1.,0.,0.),(.5,.866,0.),(-.5,.866,0.),(-1.,0.,0.),(-.5,-.866,0.),(.5,-.866,0.)],'co'),
                         loops=Seq([0,1,2,3,4,5],'vertex_index'),
                         polygons=[(0,6)], curve_points=[(0.,0.,0.)])
        def visible_get(self): return True
        def evaluated_get(self, depsgraph): return self
    obj=Obj(); scene=NS(objects=[obj],frame_current_final=1.,unit_settings=NS(scale_length=1.))
    ctx=NS(scene=scene,evaluated_depsgraph_get=lambda:None)
    def collision(identifier, mutation, description):
        before=digest(ctx); mutation(); after=digest(ctx)
        rows.append({'id':identifier,'kind':'mock_fingerprint_characterization',
                     'same_digest':before==after,'before':before,'after':after,
                     'observation':description})
    collision('G01',lambda:setattr(obj.data,'polygons',[(0,3),(3,3)]),
              'Changed polygon boundaries, identical flattened loop array: digest unchanged. Mock valid API inputs, not an actual Blender mesh render.')
    obj.type='CURVE'
    collision('G02',lambda:setattr(obj.data,'curve_points',[(5.,4.,3.)]),
              'Non-mesh surface changed without changing matrix: digest unchanged.')
    collision('G03',lambda:setattr(scene.unit_settings,'scale_length',0.01),
              'Units changed: digest unchanged. Snapshot unit validity requires a separate guard.')
    projection_fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_project')
    import math
    projection_ns={'math':math}
    exec(compile(ast.Module(body=[projection_fn],type_ignores=[]),str(args.camera),'exec'),projection_ns)
    identity=[[1.,0.,0.,0.],[0.,1.,0.,0.],[0.,0.,1.,0.],[0.,0.,0.,1.]]
    pixel=projection_ns['_project']((0.,0.,0.),identity,identity,640,480)['pixel_xy']
    inverted_xy=[2*(pixel[0]+.5)/640-1,1-2*(pixel[1]+.5)/480]
    rows.append({'id':'G04','kind':'pixel_convention_characterization','same_digest':any(abs(v)>1e-12 for v in inverted_xy),
                 'projected_pixel':pixel,'pick_ndc_xy':inverted_xy,
                 'observation':'project returns continuous pixel-edge coordinates; pick adds a half-pixel. Direct project-to-pick roundtrip is displaced; define one coordinate convention.'})
    findings=sum(bool(r.get('schema_accepts',r.get('same_digest'))) for r in rows)
    output={'source_docs_commit':'d4a580b44bd4052d9d439701b20fa495c6de1636',
            'camera_commit':'f26e71cb4f37fb1a9c0a3f56f5f072ae4892b4b5',
            'source_git_blob_sha1':hashes,'probes':rows,'observed_cases':findings,'case_count':len(rows),
            'scope':'8 JSON Schema characterization cases, 3 fingerprint mocks, and 1 projection arithmetic case against exact extracted camera digest. No authenticated Gateway or Blender execution tested.'}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'{findings}/{len(rows)} documented characterization cases observed; NOT {findings} security tests passed.')
    for r in rows: print(r['id'],r.get('schema_accepts',r.get('same_digest')),r['observation'])
    if findings!=len(rows): raise SystemExit(2)
if __name__=='__main__': main()
