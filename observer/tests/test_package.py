"""Distribution checks, not a Blender install/registration test."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT=Path(__file__).resolve().parents[1]


class PackageTests(unittest.TestCase):
    def test_gateway_import_does_not_load_bpy(self):
        code="import sys; import baib.core, baib.transport, baib.gateway; assert 'bpy' not in sys.modules"
        result=subprocess.run([sys.executable,'-c',code],capture_output=True,timeout=5,cwd=ROOT)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_host_zip_reproducible_and_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            files=[]
            for name in ('one.zip','two.zip'):
                path=Path(tmp)/name
                result=subprocess.run([sys.executable,str(ROOT/'scripts/build_host.py'),'--out',str(path)],
                                      capture_output=True,timeout=5)
                self.assertEqual(result.returncode,0,result.stderr)
                files.append(path.read_bytes())
            self.assertEqual(files[0],files[1])
            with zipfile.ZipFile(Path(tmp)/'one.zip') as archive:
                names=set(archive.namelist())
                self.assertIn('blender_manifest.toml',names)
                self.assertIn('LICENSE',names)
                self.assertIn('baib/host.py',names)
                self.assertNotIn('baib/gateway.py',names)
                self.assertIsNone(archive.testzip())
