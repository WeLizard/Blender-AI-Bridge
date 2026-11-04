"""Constructed S2 worker environment is private; no Blender process is launched."""
import importlib
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from test_agent_slots import Lifecycle
_setup=Lifecycle.setUp
del Lifecycle


class ChildEnvironment(unittest.TestCase):
    setUp=_setup
    def test_actual_open_constructs_private_profiles_and_keeps_explicit_shared_roots(self):
        config=self.slots.gpu_config;previous=config._STATE
        config._STATE={'path':self.root/'config'/config.FILENAME,'raw':str(self.root/'common-gpu')}
        self.addCleanup(setattr,config,'_STATE',previous)
        common_discovery=self.root/'common-discovery';common_gpu=self.root/'common-gpu'
        server=sys.modules[self.slots.__package__.rsplit('.',1)[0]+'.server']
        server.DISCOVERY_DIR=common_discovery
        shared={'scheduler':types.SimpleNamespace(root=common_gpu),'owner':types.SimpleNamespace(identity={'family_epoch':'family','worker_epoch':'coordinator'})}
        captured={}
        def no_launch(command,**kwargs):
            captured.update(command=command,**kwargs)
            raise OSError('captured env only; no child launched')
        source=self.root/'owned-input.blend';source.write_bytes(b'owned CPU fixture, never opened by Blender')
        with patch.dict(os.environ,{'APPDATA':r'C:\parent-appdata','LOCALAPPDATA':r'C:\parent-local','USERPROFILE':r'C:\parent-profile',
                                    'BLENDER_AI_BRIDGE_DISCOVERY_DIR':str(common_discovery),'BLENDER_AI_BRIDGE_OPERATIONS_LOG':str(self.root/'parent-operations.jsonl'),config.ENV:str(common_gpu)}),patch.object(config,'require',return_value=shared):
            before=dict(os.environ)
            self.slots.initialize();manager=self.slots.MANAGER;self.addCleanup(manager.shutdown)
            with patch.object(manager,'assert_entry',return_value=None),patch.object(self.slots.slot_config,'available_memory_mb',return_value=65536),patch.object(self.slots.subprocess,'Popen',side_effect=no_launch):
                with self.assertRaisesRegex(OSError,'captured env only'):manager.open(str(source),'isolation',30,'environment-test')
            self.assertEqual(dict(os.environ),before)
        directory=Path(captured['cwd']);environment=captured['env']
        for key,folder in [('BLENDER_USER_CONFIG','config'),('BLENDER_USER_SCRIPTS','scripts'),('BLENDER_USER_DATAFILES','datafiles'),
                           ('BLENDER_USER_EXTENSIONS','extensions'),('APPDATA','appdata'),('LOCALAPPDATA','localappdata'),('USERPROFILE','userprofile')]:
            self.assertEqual(Path(environment[key]),directory/folder,key)
            self.assertTrue((directory/folder).is_dir(),key)
        self.assertEqual(environment['BLENDER_AI_BRIDGE_DISCOVERY_DIR'],str(common_discovery))
        self.assertEqual(environment[config.ENV],str(common_gpu))
        self.assertEqual(environment['BLENDER_AI_BRIDGE_OPERATIONS_LOG'],str(directory/'operations.jsonl'))
        for flag in ('--background','--factory-startup','--disable-autoexec','--python-exit-code'):self.assertIn(flag,captured['command'])
        self.assertEqual(captured['command'][captured['command'].index('--python-exit-code')+1],'1')
        self.assertTrue(source.is_file())


if __name__=='__main__':unittest.main()
