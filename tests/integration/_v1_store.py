"""A saved v1 files collection (written by base 4324263) for system tests."""

import hashlib
import json
import shutil
from pathlib import Path

FIXTURE = Path(__file__).parents[1] / "fixtures" / "legacy-files-store"


def copy_v1(collection: str, store: Path, source: Path) -> Path:
    directory = store / collection
    shutil.copytree(FIXTURE, directory)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["collectionName"] = collection
    manifest["reader"]["basePath"] = str(source)
    manifest_path.write_text(json.dumps(manifest))
    return directory


def fingerprint(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }
