"""Build extension ZIP without modifying the installed Blender or repository."""
import argparse
from pathlib import Path
import zipfile


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    root = Path(__file__).resolve().parents[1]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.out, "x", zipfile.ZIP_DEFLATED) as out:
        def add(source, name):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            out.writestr(info, source.read_bytes())
        add(root / "LICENSE", "LICENSE")
        for name in ("__init__.py", "blender_manifest.toml"):
            add(root / "host_extension" / name, name)
        for source in sorted((root / "baib").glob("*.py")):
            # Gateway is external; the Blender extension does not need it.
            if source.name not in {"gateway.py", "__main__.py"}:
                add(source, "baib/" + source.name)
    print(args.out)


if __name__ == "__main__":
    main()
