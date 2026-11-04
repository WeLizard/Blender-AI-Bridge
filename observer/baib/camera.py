"""Bounded, immutable geometry observations shared by all authenticated clients.

No persistent files or Blender datablocks. The backend extracts evaluated surfaces
and renders exactly those surfaces. Queries revalidate geometry, units and context.
"""
from __future__ import annotations
import base64
from collections import OrderedDict
import hashlib
import json
import struct
import time
import uuid
from .core import BridgeError, fields, integer, json_bytes, require, text
from . import camera_math as cm

MAX_VERTICES = 200_000
MAX_TRIANGLES = 200_000
MAX_LOOPS = 600_000
MAX_PNG = 600_000
CAMERA_ARGS = {
    'camera.capture': (set(), {'axis','projection','width','height','margin','objects'}),
    'camera.image': ({'capture_id'}, set()),
    'camera.project': ({'capture_id','world_xyz'}, set()),
    'camera.pick': ({'capture_id','pixel_xy'}, set()),
    'camera.measure': ({'capture_id','pixels'}, set()),
}


def options(args):
    fields(args,set(),CAMERA_ARGS['camera.capture'][1])
    out={'axis':args.get('axis','FRONT'), 'projection':args.get('projection','ORTHO'),
         'width':integer(args.get('width',512),64,1024),
         'height':integer(args.get('height',512),64,1024),
         'margin':cm.scalar(args.get('margin',1.15),1.01,3.),'objects':args.get('objects')}
    require(type(out['axis']) is str and out['axis'] in cm.AXES,'SCHEMA','Unknown camera axis')
    require(out['projection'] in ('ORTHO','PERSP'),'SCHEMA','Unknown projection')
    names=out['objects']
    require(names is None or (type(names) is list and 0<len(names)<=64 and
            all(type(n) is str and 0<len(n)<=256 for n in names)), 'SCHEMA','Invalid object list')
    if names is not None:
        require(len(set(names))==len(names),'SCHEMA','Duplicate object names')
        out['objects']=sorted(names)
    return out


def fingerprint(geometry):
    """Hash the COMPLETE extracted representation, including face boundaries."""
    fields(geometry, {'environment','surfaces'})
    env=geometry['environment']; fields(env,{'scene','view_layer','frame','unit_scale'}, {'excluded_types'})
    cm.scalar(env['unit_scale'],1e-12,1e12)
    digest=hashlib.sha256(json_bytes(env,16_384))
    surfaces=geometry['surfaces']
    require(type(surfaces) is list and 0<len(surfaces)<=128,'LIMIT','Expected 1..128 surfaces')
    vertices=triangles=loops=0; identities=set()
    for surface in surfaces:
        fields(surface,{'key','name','type','vertices','polygons','triangles'})
        key=text(surface['key'],256); text(surface['name'],256); text(surface['type'],32)
        require(key not in identities,'INVALID_GEOMETRY','Duplicate surface identity'); identities.add(key)
        digest.update(json_bytes([key,surface['name'],surface['type']]))
        vs,ps,ts=surface['vertices'],surface['polygons'],surface['triangles']
        require(all(isinstance(x,(list,tuple)) for x in (vs,ps,ts)), 'INVALID_GEOMETRY','Invalid geometry arrays')
        vertices+=len(vs); triangles+=len(ts)
        require(vertices<=MAX_VERTICES and triangles<=MAX_TRIANGLES and len(ps)<=MAX_TRIANGLES,
                'LIMIT','Geometry camera budget exceeded')
        digest.update(struct.pack('>III',len(vs),len(ps),len(ts)))
        for v in vs: digest.update(struct.pack('>ddd',*cm.vector(v)))
        for face in ps:
            require(isinstance(face,(list,tuple)) and len(face)>=3,'INVALID_GEOMETRY','Invalid polygon')
            loops+=len(face); require(loops<=MAX_LOOPS,'LIMIT','Polygon loop budget exceeded')
            digest.update(struct.pack('>I',len(face)))
            for index in face:
                integer(index,0,len(vs)-1); digest.update(struct.pack('>I',index))
        for triangle in ts:
            require(isinstance(triangle,(list,tuple)) and len(triangle)==4,'INVALID_GEOMETRY','Invalid triangle')
            for index in triangle[:3]: integer(index,0,len(vs)-1)
            integer(triangle[3],0,len(ps)-1)
            digest.update(struct.pack('>IIII',*triangle))
    require(triangles>0,'EMPTY_GEOMETRY','No surface triangles')
    return digest.hexdigest()


def pick(geometry,camera,pixel):
    origin,direction,maximum=cm.ray(camera,pixel)
    nearest=None
    for surface in geometry['surfaces']:
        vs=surface['vertices']
        for i,j,k,face in surface['triangles']:
            hit=cm.triangle_hit(origin,direction,vs[i],vs[j],vs[k],maximum)
            if hit is not None:
                maximum,point,normal=hit
                nearest={'surface_key':surface['key'],'object_name':surface['name'],
                         'world_xyz':list(point),'normal_world':list(normal),
                         'evaluated_polygon_index':face,'face_basis':'evaluated_mesh_not_authoring',
                         'distance_from_near_plane_world':maximum}
    return {'hit':nearest is not None,'surface':nearest}


class CameraService:
    def __init__(self,backend,*,clock=time.monotonic,ttl=120.,capacity=2):
        self.backend,self.clock,self.ttl,self.capacity=backend,clock,ttl,capacity
        self.records=OrderedDict()

    def clear(self): self.records.clear()

    def _get(self,key):
        text(key)
        item=self.records.get(key)
        require(item is not None,'CAPTURE_EXPIRED','Capture missing; capture again')
        if self.clock()-item[0]>=self.ttl:
            del self.records[key]; raise BridgeError('CAPTURE_EXPIRED','Capture expired; capture again')
        return item

    def _live(self,manifest,opts):
        try:
            geometry=self.backend.camera_geometry(opts['objects'])
            digest=fingerprint(geometry)
        except BridgeError as exc:
            raise BridgeError('STALE_CAPTURE','Captured surface scope is no longer available') from exc
        require(digest==manifest['geometry_sha256'],'STALE_CAPTURE','Geometry, units or context changed; capture again')
        return geometry

    def handle(self,tool,args,host_id,epoch):
        require(hasattr(self.backend,'camera_geometry') and hasattr(self.backend,'camera_render'),
                'CAPABILITY_UNAVAILABLE','This backend has no geometry camera')
        fields(args,*CAMERA_ARGS[tool])
        if tool=='camera.capture':
            opts=options(args)
            ready=getattr(self.backend,'camera_ready',None)
            if ready is not None: ready()
            geometry=self.backend.camera_geometry(opts['objects']); digest=fingerprint(geometry)
            camera=cm.frame([v for s in geometry['surfaces'] for v in s['vertices']],
                            **{k:v for k,v in opts.items() if k!='objects'})
            png=self.backend.camera_render(geometry,camera)
            require(type(png) is bytes and 33<=len(png)<=MAX_PNG,'LIMIT','PNG budget exceeded; reduce resolution')
            require(png[:8]==b'\x89PNG\r\n\x1a\n' and png[12:16]==b'IHDR' and
                    struct.unpack('>II',png[16:24])==(opts['width'],opts['height']),
                    'INVALID_IMAGE','Renderer returned an invalid image')
            require(fingerprint(self.backend.camera_geometry(opts['objects']))==digest,
                    'STALE_CAPTURE','Geometry changed during capture; retry')
            key=uuid.uuid4().hex; scale=geometry['environment']['unit_scale']
            manifest={'capture_id':key,'host_id':host_id,'document_epoch':epoch,
                      'captured_at_unix':time.time(),'ttl_seconds':self.ttl,
                      'geometry_sha256':digest,'png_sha256':hashlib.sha256(png).hexdigest(),
                      'image_bytes':len(png),'camera':camera,'environment':geometry['environment'],
                      'surfaces':[{'key':s['key'],'name':s['name'],'type':s['type'],
                                   'triangles':len(s['triangles'])} for s in geometry['surfaces']],
                      'render_mode':'geometry_solid_v1','materials_evaluated':False,
                      'scope':'isolated_named_surfaces' if opts['objects'] else 'visible_view_layer_surfaces',
                      'meters_per_pixel':camera['world_units_per_pixel']*scale if opts['projection']=='ORTHO' else None,
                      'notes':'Opaque surfaces only; no materials, hair particles, volume, UI overlays or local-view isolation. Picking is geometric, not an authoring-face selector.'}
            payload=json_bytes(manifest)
            self.records[key]=(self.clock(),payload,png,opts)
            while len(self.records)>self.capacity: self.records.popitem(last=False)
            return json.loads(payload)
        _created,payload,png,opts=self._get(args['capture_id'])
        manifest=json.loads(payload)
        require(manifest['host_id']==host_id and manifest['document_epoch']==epoch,
                'STALE_CAPTURE','Document was reloaded; capture again')
        if tool=='camera.image':
            return {'capture_id':manifest['capture_id'],'mimeType':'image/png',
                    'data':base64.b64encode(png).decode('ascii'),'png_sha256':manifest['png_sha256'],
                    'width':opts['width'],'height':opts['height'],'historical':True}
        # Validate input before expensive native extraction; all live queries share one collection.
        if tool=='camera.project': cm.vector(args['world_xyz'])
        if tool=='camera.pick': cm.ray(manifest['camera'],args['pixel_xy'])
        if tool=='camera.measure':
            require(type(args['pixels']) is list and len(args['pixels'])==2,'SCHEMA','Expected two pixels')
            for pixel in args['pixels']: cm.ray(manifest['camera'],pixel)
        geometry=self._live(manifest,opts)
        if tool=='camera.project':
            value=cm.project(manifest['camera'],args['world_xyz'])
            value['occlusion_tested']=False
        elif tool=='camera.pick': value=pick(geometry,manifest['camera'],args['pixel_xy'])
        else:
            hits=[pick(geometry,manifest['camera'],p) for p in args['pixels']]
            require(all(h['hit'] for h in hits),'NO_SURFACE','Both pixels must hit captured surfaces')
            a,b=[h['surface']['world_xyz'] for h in hits]; delta=cm.sub(a,b)
            distance=cm.scalar(cm.dot(delta,delta),0,1e30)**.5
            meters=distance*geometry['environment']['unit_scale']
            value={'points':hits,'distance_world':distance,'meters':meters,'millimeters':meters*1000,
                   'measurement':'euclidean_surface_hit_distance_not_geodesic'}
        return {'capture_id':manifest['capture_id'],'freshness':'revalidated_geometry',**value}
