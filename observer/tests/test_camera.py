"""Pure geometry/service/protocol tests. Fixture PNG is NOT a Blender render."""
import base64
import copy
import hashlib
import io
import json
import math
import struct
import unittest
import zlib
from unittest.mock import patch
from baib import camera_math as cm
from baib.camera import CameraService, fingerprint, options, pick
from baib.core import BridgeError, ObserverService, PROTOCOL
from baib.gateway import MCPServer, tools
from test_bridge import TOKEN, FixtureBackend


def surface_scene():
    # Rectangle in XZ, front at -Y; surface coordinates make exact measurements easy.
    return {'environment':{'scene':'scene-1','view_layer':'layer-1','frame':[1,0.], 'unit_scale':1.},
            'surfaces':[{'key':'object-1','name':'Body','type':'MESH',
                         'vertices':[(-1.,0.,-1.),(1.,0.,-1.),(1.,0.,1.),(-1.,0.,1.)],
                         'polygons':[(0,1,2,3)],'triangles':[(0,1,2,0),(0,2,3,0)]}]}


class CameraFixture(FixtureBackend):
    camera_available=True
    def __init__(self):
        super().__init__(); self.geometry=surface_scene(); self.geometry_calls=0; self.render_calls=0
    def camera_geometry(self,names):
        self.geometry_calls+=1
        if names is not None and names!=['Body']: raise BridgeError('OBJECT_NOT_FOUND','Fixture scope unavailable')
        return copy.deepcopy(self.geometry)
    def camera_render(self,geometry,camera):
        self.render_calls+=1
        return cm.encode_png(camera['width'],camera['height'],b'\x22\x33\x44\xff'*(camera['width']*camera['height']))


class CameraMathTests(unittest.TestCase):
    def setUp(self):
        self.points=[(x,y,z) for x in (-1.,1.) for y in (-.5,.5) for z in (-2.,2.)]

    def test_six_axes_and_both_projections_fit_all_corners(self):
        for axis in cm.AXES:
            for projection in ('ORTHO','PERSP'):
                for w,h in ((640,480),(240,640)):
                    with self.subTest(axis=axis,projection=projection,size=(w,h)):
                        camera=cm.frame(self.points,axis=axis,projection=projection,width=w,height=h)
                        for point in self.points:
                            result=cm.project(camera,point)
                            self.assertTrue(result['in_frame'],result)
                            self.assertGreater(result['pixel_xy'][0],0)
                            self.assertLess(result['pixel_xy'][0],w)

    def test_project_ray_roundtrip_no_implicit_half_pixel(self):
        for axis in cm.AXES:
            for projection in ('ORTHO','PERSP'):
                c=cm.frame(self.points,axis=axis,projection=projection,width=640,height=480)
                for p in [(0.,0.,0.),(.3,.2,.7),(-.5,.1,-.8)]:
                    pixel=cm.project(c,p)['pixel_xy']; origin,direction,length=cm.ray(c,pixel)
                    offset=cm.sub(p,origin); cross=cm.cross(offset,direction)
                    self.assertLess(math.sqrt(cm.dot(cross,cross)),1e-10)
                    self.assertGreater(cm.dot(offset,direction),0)
                    self.assertLess(cm.dot(offset,direction),length)

    def test_float_pixels_and_centres_have_distinct_explicit_meaning(self):
        c=cm.frame(self.points,width=640,height=480)
        self.assertEqual(cm.project(c,(0,0,0))['pixel_xy'],[320.,240.])
        o1,d1,_=cm.ray(c,[320.,240.]); o2,d2,_=cm.ray(c,[320.5,240.5])
        self.assertEqual(d1,d2)
        self.assertNotEqual(o1,o2)
        self.assertAlmostEqual(math.dist(o1,o2),c['world_units_per_pixel']*math.sqrt(.5),places=10)

    def test_pixel_bounds_and_nonfinite(self):
        c=cm.frame(self.points)
        for p in ([-1,0],[512,0],[0,512],[math.nan,0],[True,1]):
            with self.subTest(p=p),self.assertRaises(BridgeError): cm.ray(c,p)

    def test_matrix_inverse(self):
        a=[[2.,0.,0.,8.],[0.,3.,0.,-4.],[0.,0.,.5,1.],[0.,0.,0.,1.]]
        product=cm.mul(a,cm.inverse(a))
        for i in range(4):
            for j in range(4): self.assertAlmostEqual(product[i][j],float(i==j))
        with self.assertRaises(BridgeError): cm.inverse([[0.]*4 for _ in range(4)])

    def test_orthographic_scale_exact_and_perspective_has_no_global_scale(self):
        c=cm.frame(self.points,width=640,height=480)
        a=cm.project(c,(0,0,0))['pixel_xy']; b=cm.project(c,(1,0,0))['pixel_xy']
        self.assertAlmostEqual((b[0]-a[0])*c['world_units_per_pixel'],1.)
        self.assertIsNone(cm.frame(self.points,projection='PERSP')['world_units_per_pixel'])

    def test_ray_miss_degenerate_and_double_sided(self):
        a,b,c=(-1,0,-1),(1,0,-1),(0,0,1)
        self.assertIsNotNone(cm.triangle_hit((0,-2,0),(0,1,0),a,b,c,10))
        self.assertIsNotNone(cm.triangle_hit((0,-2,0),(0,1,0),c,b,a,10))
        self.assertIsNone(cm.triangle_hit((9,-2,0),(0,1,0),a,b,c,10))
        self.assertIsNone(cm.triangle_hit((0,-2,0),(0,1,0),a,a,a,10))
        self.assertIsNone(cm.triangle_hit((0,-2,0),(0,1,0),a,b,c,1))

    def test_geometry_small_and_large_scales(self):
        for scale in (1e-5,1.,1e6):
            points=[tuple(x*scale for x in p) for p in self.points]
            c=cm.frame(points,projection='PERSP')
            self.assertTrue(all(cm.project(c,p)['in_frame'] for p in points))

    def test_invalid_framing(self):
        for kwargs in ({'axis':'SIDE'},{'projection':'PANO'},{'width':True},{'height':5000},{'margin':0}):
            with self.subTest(kwargs=kwargs),self.assertRaises(BridgeError): cm.frame(self.points,**kwargs)
        with self.assertRaises(BridgeError): cm.frame([])
        with self.assertRaises(BridgeError): cm.frame([(0,0,0)])

    def test_png_crc_dimensions_and_rows(self):
        rgba=b'\xff\x00\x00\xff'*(64*32)+b'\x00\x00\xff\xff'*(64*32)
        png=cm.encode_png(64,64,rgba); offset=8; blocks={}
        while offset<len(png):
            length=struct.unpack('>I',png[offset:offset+4])[0]; kind=png[offset+4:offset+8]
            data=png[offset+8:offset+8+length]
            crc=struct.unpack('>I',png[offset+8+length:offset+12+length])[0]
            self.assertEqual(crc,zlib.crc32(kind+data)&0xffffffff)
            blocks[kind]=data;offset+=12+length
        self.assertEqual(struct.unpack('>II',blocks[b'IHDR'][:8]),(64,64))
        raw=zlib.decompress(blocks[b'IDAT'])
        self.assertEqual(raw[:5],b'\0\xff\x00\x00\xff')
        self.assertEqual(raw[-4:],b'\x00\x00\xff\xff')
        self.assertIn(b'sRGB',blocks)


class FingerprintTests(unittest.TestCase):
    def test_faces_with_same_flat_loop_stream_differ(self):
        g=surface_scene(); before=fingerprint(g)
        # Same coordinates and triangulation, different face partition including IDs.
        s=g['surfaces'][0];s['polygons']=[(0,1,2),(0,2,3)];s['triangles'][1]=(0,2,3,1)
        self.assertNotEqual(before,fingerprint(g))

    def test_polygon_boundaries_alone_participate(self):
        g=surface_scene();s=g['surfaces'][0]
        s['vertices']+=[(2,0,2),(2,0,-1)];s['polygons']=[(0,1,2,3,4,5)]
        before=fingerprint(g);s['polygons']=[(0,1,2),(3,4,5)]
        self.assertNotEqual(before,fingerprint(g))

    def test_curve_surface_and_unit_scale_participate(self):
        g=surface_scene();g['surfaces'][0]['type']='CURVE';before=fingerprint(g)
        g['surfaces'][0]['vertices'][0]=(-2.,0.,-1.)
        self.assertNotEqual(before,fingerprint(g))
        g=surface_scene();before=fingerprint(g);g['environment']['unit_scale']=.01
        self.assertNotEqual(before,fingerprint(g))

    def test_identity_frame_and_layer_participate(self):
        for field,value in (('scene','another'),('view_layer','another'),('frame',[2,0.])):
            g=surface_scene();before=fingerprint(g);g['environment'][field]=value
            self.assertNotEqual(before,fingerprint(g))
        g=surface_scene();before=fingerprint(g);g['surfaces'][0]['key']='replacement'
        self.assertNotEqual(before,fingerprint(g))

    def test_invalid_geometry_and_budgets(self):
        for mutate in (lambda g:g['surfaces'][0]['vertices'].__setitem__(0,(math.inf,0,0)),
                       lambda g:g['surfaces'][0]['triangles'].__setitem__(0,(0,1,99,0)),
                       lambda g:g['surfaces'][0]['triangles'].__setitem__(0,(0,1,2,99)),
                       lambda g:g['environment'].__setitem__('unit_scale',0)):
            g=surface_scene();mutate(g)
            with self.assertRaises(BridgeError): fingerprint(g)
        with patch('baib.camera.MAX_VERTICES',3),self.assertRaises(BridgeError): fingerprint(surface_scene())
        with patch('baib.camera.MAX_TRIANGLES',1),self.assertRaises(BridgeError): fingerprint(surface_scene())


class CameraServiceTests(unittest.TestCase):
    def setUp(self):
        self.backend=CameraFixture();self.now=0.
        self.service=ObserverService(self.backend,TOKEN,clock=lambda:self.now,ttl=5)
    def call(self,name,args=None,**changes):
        request={'protocol':PROTOCOL,'id':'camera-test','token':TOKEN,'host_id':self.service.host_id,
                 'tool':name,'arguments':args or {}}
        request.update(changes);return self.service.handle(request)
    def capture(self,**args):
        reply=self.call('camera.capture',{'width':64,'height':64,**args})
        self.assertTrue(reply['ok'],reply);return reply['result']

    def test_capture_and_image_sha(self):
        before=copy.deepcopy(self.backend.geometry);m=self.capture()
        image=self.call('camera.image',{'capture_id':m['capture_id']})['result']
        self.assertTrue(image['historical']);raw=base64.b64decode(image['data'])
        self.assertEqual(hashlib.sha256(raw).hexdigest(),m['png_sha256'])
        self.assertEqual(self.backend.geometry,before)
        self.assertNotIn('path',m)

    def test_project_pick_measure_end_to_end(self):
        m=self.capture();key=m['capture_id'];pixels=[]
        for xyz in ((-.5,0,0),(.5,0,0)):
            reply=self.call('camera.project',{'capture_id':key,'world_xyz':list(xyz)})
            self.assertTrue(reply['ok']);pixel=reply['result']['pixel_xy'];pixels.append(pixel)
            hit=self.call('camera.pick',{'capture_id':key,'pixel_xy':pixel})['result']
            self.assertTrue(hit['hit']);self.assertEqual(hit['surface']['object_name'],'Body')
            self.assertLess(math.dist(hit['surface']['world_xyz'],xyz),1e-10)
        distance=self.call('camera.measure',{'capture_id':key,'pixels':pixels})['result']
        self.assertAlmostEqual(distance['meters'],1.)
        self.assertAlmostEqual(distance['millimeters'],1000.)

    def test_closest_surface_is_picked(self):
        g=surface_scene();s=copy.deepcopy(g['surfaces'][0]);s['key']='back';s['name']='Back'
        s['vertices']=[(x,1.,z) for x,y,z in s['vertices']];g['surfaces'].append(s)
        c=cm.frame([v for s in g['surfaces'] for v in s['vertices']])
        self.assertEqual(pick(g,c,[256,256])['surface']['object_name'],'Body')

    def test_stale_mesh_curve_units_scope_and_frame_rejected(self):
        for change in (lambda g:g['surfaces'][0]['vertices'].__setitem__(0,(-2.,0.,-1.)),
                       lambda g:g['surfaces'][0].__setitem__('type','CURVE'),
                       lambda g:g['environment'].__setitem__('unit_scale',.01),
                       lambda g:g['surfaces'][0].__setitem__('key','replaced'),
                       lambda g:g['environment'].__setitem__('frame',[2,0.])):
            self.backend.geometry=surface_scene();m=self.capture();change(self.backend.geometry)
            for tool,data in [('camera.project',{'world_xyz':[0,0,0]}),('camera.pick',{'pixel_xy':[32,32]}),
                              ('camera.measure',{'pixels':[[30,32],[34,32]]})]:
                reply=self.call(tool,{'capture_id':m['capture_id'],**data})
                self.assertEqual(reply['error']['code'],'STALE_CAPTURE')
            self.assertTrue(self.call('camera.image',{'capture_id':m['capture_id']})['ok'])

    def test_no_publish_after_render_error_or_state_change(self):
        def fail(*_):raise BridgeError('GPU_ERROR','fixture render failure')
        self.backend.camera_render=fail
        self.assertFalse(self.call('camera.capture')['ok']);self.assertFalse(self.service.camera.records)
        self.backend=CameraFixture();self.service.backend=self.backend;self.service.camera.backend=self.backend
        original=self.backend.camera_render
        def changed(*args):
            png=original(*args);self.backend.geometry['environment']['frame']=[2,0.];return png
        self.backend.camera_render=changed
        self.assertEqual(self.call('camera.capture')['error']['code'],'STALE_CAPTURE')
        self.assertFalse(self.service.camera.records)

    def test_png_limit_and_wrong_dimensions(self):
        self.backend.camera_render=lambda *a:b'bad'
        self.assertFalse(self.call('camera.capture')['ok']);self.assertFalse(self.service.camera.records)
        self.backend.camera_render=lambda *a:cm.encode_png(64,64,b'\0'*(64*64*4))
        self.assertEqual(self.call('camera.capture',{'width':128,'height':64})['error']['code'],'INVALID_IMAGE')
        with patch('baib.camera.MAX_PNG',50):
            self.assertEqual(self.call('camera.capture',{'width':64,'height':64})['error']['code'],'LIMIT')

    def test_expiry_eviction_and_epoch_clear(self):
        a=self.capture();self.capture();self.capture()
        self.assertEqual(self.call('camera.image',{'capture_id':a['capture_id']})['error']['code'],'CAPTURE_EXPIRED')
        m=self.capture();self.now=5
        self.assertEqual(self.call('camera.image',{'capture_id':m['capture_id']})['error']['code'],'CAPTURE_EXPIRED')
        self.capture();self.service.invalidate();self.assertFalse(self.service.camera.records)

    def test_mutated_response_not_mutated_cache(self):
        m=self.capture();key=m['capture_id'];m['camera']['width']=99
        image=self.call('camera.image',{'capture_id':key})['result'];self.assertEqual(image['width'],64)

    def test_invalid_request_before_geometry_access(self):
        for args in ({'path':'/tmp/a.png'},{'width':True},{'objects':['Body','Body']},{'axis':[]},
                     {'projection':'PANO'},{'objects':[]},{'margin':float('nan')}):
            self.assertFalse(self.call('camera.capture',args)['ok'])
        self.assertEqual(self.backend.geometry_calls,0)
        self.assertEqual(self.call('camera.capture',token='wrong')['error']['code'],'UNAUTHORIZED')
        self.assertEqual(self.backend.geometry_calls,0)

    def test_misses_are_not_zero_distance(self):
        m=self.capture();key=m['capture_id']
        miss=self.call('camera.pick',{'capture_id':key,'pixel_xy':[0,0]})['result']
        self.assertFalse(miss['hit'])
        result=self.call('camera.measure',{'capture_id':key,'pixels':[[0,0],[32,32]]})
        self.assertEqual(result['error']['code'],'NO_SURFACE')

    def test_live_shape_change_stale_no_second_render(self):
        m=self.capture();self.backend.geometry['surfaces'][0]['triangles'][1]=(0,2,1,0)
        result=self.call('camera.pick',{'capture_id':m['capture_id'],'pixel_xy':[32,32]})
        self.assertEqual(result['error']['code'],'STALE_CAPTURE');self.assertEqual(self.backend.render_calls,1)

    def test_backend_without_camera_fails_explicitly(self):
        service=ObserverService(FixtureBackend(),TOKEN)
        reply=service.handle({'protocol':PROTOCOL,'id':'test','host_id':service.host_id,'token':TOKEN,
                              'tool':'camera.capture','arguments':{}})
        self.assertEqual(reply['error']['code'],'CAPABILITY_UNAVAILABLE')

    def test_camera_catalog_schemas_and_image_content(self):
        catalog={x['name']:x for x in tools()};self.assertIn('camera_capture',catalog)
        self.assertNotIn('path',catalog['camera_capture']['inputSchema']['properties'])
        outer=self
        class Client:
            def call(self,name,args):
                reply=outer.call(name,args)
                if not reply['ok']:raise BridgeError(**{'code':reply['error']['code'],'message':reply['error']['message']})
                return reply['result']
        server=MCPServer(Client());server.initialized=server.ready=True;m=self.capture()
        reply=server.handle({'jsonrpc':'2.0','id':1,'method':'tools/call',
                             'params':{'name':'camera_image','arguments':{'capture_id':m['capture_id']}}})['result']
        self.assertEqual(reply['content'][1]['type'],'image')
        self.assertEqual(reply['content'][1]['mimeType'],'image/png')
        self.assertNotIn('data',reply['structuredContent'])
        self.assertTrue(reply['structuredContent']['historical'])


if __name__=='__main__':unittest.main()
