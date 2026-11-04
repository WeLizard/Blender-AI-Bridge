"""Native extension installation in an isolated, unsaved local repository."""
import argparse
import importlib
import json
from pathlib import Path
import runpy
import sys
import bpy

parser = argparse.ArgumentParser()
parser.add_argument('--zip', type=Path, required=True)
parser.add_argument('--outdir', type=Path, required=True)
parser.add_argument('--smoke', type=Path, required=True)
args = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
outdir = args.outdir.resolve()
outdir.mkdir(parents=True, exist_ok=True)
repo_dir = outdir / 'installed_extensions'
repo_dir.mkdir(exist_ok=True)
repo = bpy.context.preferences.extensions.repos.new(
    name='Rig Studio isolated validation', module='rig_studio_test',
    custom_directory=str(repo_dir), remote_url='', source='USER')
result = bpy.ops.extensions.package_install_files(
    repo=repo.module, filepath=str(args.zip.resolve()), enable_on_install=True)
assert result == {'FINISHED'}, result
module_name = 'bl_ext.' + repo.module + '.rig_studio'
extension = importlib.import_module(module_name)
assert Path(extension.__file__).resolve().is_relative_to(repo_dir)
(outdir / 'installation.json').write_text(json.dumps({
    'host': bpy.app.version_string, 'operator': 'extensions.package_install_files',
    'result': sorted(result), 'module': module_name, 'path': extension.__file__,
    'preferences_saved': False}, indent=2), encoding='utf-8')
sys.argv = [str(args.smoke), '--', '--module', module_name, '--outdir', str(outdir)]
runpy.run_path(str(args.smoke), run_name='__main__')
