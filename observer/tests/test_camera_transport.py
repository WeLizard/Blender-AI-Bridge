"""Real TCP and two real MCP processes; backend/render are labelled test fixtures."""
import base64
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch
import test_bridge
from test_camera import CameraFixture
from baib.transport import Client


class CameraTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        with patch.object(test_bridge,'FixtureBackend',CameraFixture):
            self.host=test_bridge.RunningHost(self.tmp.name)
        self.client=Client.from_file(self.host.path,timeout=5)
    def tearDown(self):
        self.host.close();self.tmp.cleanup()

    def test_tcp_capture_measure_and_stale_after_units_change(self):
        m=self.client.call('camera.capture',{'width':64,'height':64})
        key=m['capture_id'];pixels=[]
        for p in ([-.5,0,0],[.5,0,0]):
            pixels.append(self.client.call('camera.project',{'capture_id':key,'world_xyz':p})['pixel_xy'])
        self.assertAlmostEqual(self.client.call('camera.measure',{'capture_id':key,'pixels':pixels})['meters'],1.)
        self.host.service.backend.geometry['environment']['unit_scale']=.01
        with self.assertRaises(test_bridge.BridgeError) as e:
            self.client.call('camera.pick',{'capture_id':key,'pixel_xy':[32,32]})
        self.assertEqual(e.exception.code,'STALE_CAPTURE')

    def test_two_mcp_clients_share_png_and_measurement_without_paths(self):
        clients=[test_bridge.NetworkTests._mcp_process(self) for _ in range(2)]
        for client in clients:
            r=client({'jsonrpc':'2.0','id':1,'method':'initialize',
                      'params':{'protocolVersion':'2025-11-25','capabilities':{},
                                'clientInfo':{'name':'camera-fixture-client','version':'1'}}})
            self.assertNotIn('error',r)
            client({'jsonrpc':'2.0','method':'notifications/initialized'},False)
        result=clients[0]({'jsonrpc':'2.0','id':2,'method':'tools/call',
                           'params':{'name':'camera_capture','arguments':{'width':64,'height':64}}})['result']
        self.assertFalse(result['isError']);m=result['structuredContent'];images=[]
        for client in clients:
            r=client({'jsonrpc':'2.0','id':3,'method':'tools/call',
                      'params':{'name':'camera_image','arguments':{'capture_id':m['capture_id']}}})['result']
            raw=base64.b64decode(r['content'][1]['data']);images.append(raw)
            self.assertEqual(hashlib.sha256(raw).hexdigest(),m['png_sha256'])
            self.assertNotIn('path',r['structuredContent'])
            self.assertTrue(r['structuredContent']['historical'])
        self.assertEqual(images[0],images[1])
        rejected=clients[1]({'jsonrpc':'2.0','id':4,'method':'tools/call',
                            'params':{'name':'camera_capture','arguments':{'path':'/tmp/forbidden.png'}}})['result']
        self.assertTrue(rejected['isError'])
        self.assertEqual(self.host.service.backend.render_calls,1)
