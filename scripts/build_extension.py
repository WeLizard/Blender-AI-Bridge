"""Build a deterministic standalone Blender extension ZIP (stdlib only)."""
import argparse
from pathlib import Path
import zipfile
import tomllib


def build(outdir=None):
    root = Path(__file__).resolve().parents[1]
    destination = Path(outdir) if outdir else root / ".studio-cache"
    destination.mkdir(parents=True, exist_ok=True)
    version = tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8"))["version"]
    output = destination / f"rig_studio-{version}.zip"
    files = [root / "__init__.py", root / "blender_manifest.toml", root / "README.md", root / "LICENSE"]
    files += sorted((root / "rig_studio").glob("*.py"))
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path.relative_to(root).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir")
    print(build(parser.parse_args().outdir))
