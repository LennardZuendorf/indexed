"""Attest that an isolated interpreter imports the given built Indexed wheel."""

from __future__ import annotations

import argparse
from hashlib import file_digest
from importlib.metadata import distribution
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile


def verify(wheel: Path, entrypoints: list[Path], *, strict_source: bool) -> dict:
    wheel = wheel.resolve(strict=True)
    dist = distribution("indexed-sh")
    found = find_spec("indexed")
    assert found is not None and found.origin is not None
    module = Path(found.origin).resolve(strict=True)
    prefix = Path(sys.prefix).resolve()
    assert sys.prefix != sys.base_prefix and module.is_relative_to(prefix), module
    assert module == Path(dist.locate_file("indexed/__init__.py")).resolve(), module

    with wheel.open("rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    if strict_source:
        source = urlsplit(direct["url"])
        assert (
            source.scheme == "file" and Path(unquote(source.path)).resolve() == wheel
        ), direct
    recorded = direct.get("archive_info", {}).get("hashes", {}).get("sha256")
    if recorded is not None:
        assert recorded == checksum, direct

    with ZipFile(wheel) as archive:
        members = [
            name
            for name in archive.namelist()
            if not name.endswith("/")
            and (
                name.startswith("indexed/")
                or name.endswith(
                    (
                        ".dist-info/METADATA",
                        ".dist-info/WHEEL",
                        ".dist-info/entry_points.txt",
                    )
                )
            )
        ]
        for member in members:
            installed = Path(dist.locate_file(member))
            assert installed.resolve().is_relative_to(prefix), installed
            assert installed.read_bytes() == archive.read(member), member

    for entry in entrypoints:
        assert entry.resolve(strict=True).is_relative_to(prefix), entry
        assert os.access(entry, os.X_OK), entry
        assert any(point.name == entry.name for point in dist.entry_points), entry
    return {
        "version": dist.version,
        "module": str(module),
        "python": sys.executable,
        "python_version": sys.version,
        "wheel_sha256": checksum,
        "entrypoints": list(map(str, entrypoints)),
        "verified_members": len(members),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict-source", action="store_true")
    parser.add_argument("wheel", type=Path)
    parser.add_argument("entrypoints", type=Path, nargs="+")
    args = parser.parse_args()
    print(
        json.dumps(
            verify(args.wheel, args.entrypoints, strict_source=args.strict_source)
        )
    )


if __name__ == "__main__":
    main()
