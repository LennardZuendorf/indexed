"""Measure the existing retrieval gate with a verified installed wheel."""

from __future__ import annotations

import argparse
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture_root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("revision")
    parser.add_argument("module", type=Path)
    args = parser.parse_args()
    from indexed import __file__ as origin
    from indexed.eval.runner import run_eval

    if (
        origin is None
        or Path(origin).resolve() != args.module
        or not args.module.is_relative_to(Path(sys.prefix).resolve())
    ):
        parser.exit(2, "Retrieval evaluation did not import the verified wheel\n")
    canonical_path = args.fixture_root / "src/indexed/eval/canonical.py"
    spec = importlib.util.spec_from_file_location(
        "_indexed_release_canonical", canonical_path
    )
    if spec is None or spec.loader is None:
        parser.exit(2, "Existing canonical retrieval fixture adapter unavailable\n")
    canonical = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(canonical)

    fixture = args.fixture_root / "eval"
    report = run_eval(
        cases_path=fixture / "cases.json",
        corpus_dir=fixture / "corpus",
        corpus_manifest=fixture / "corpus.json",
        collections_path=args.out.parent / "collections",
        connector_factory=canonical.CanonicalFactory(fixture / "corpus"),
    )
    if report["environment"]["indexed_git_rev"] != args.revision:
        parser.exit(2, "Retrieval report identifies a different revision\n")
    report["environment"]["common_harness"] = {
        "revision": subprocess.check_output(
            ["git", "-C", args.fixture_root, "rev-parse", "HEAD"], text=True
        ).strip(),
        "policy": canonical.POLICY,
        "files_sha256": {
            "launcher": sha256(Path(__file__).read_bytes()).hexdigest(),
            "canonical_helper": sha256(canonical_path.read_bytes()).hexdigest(),
        },
        "engine_revision": args.revision,
        "import_origins": {"indexed": str(args.module)},
    }
    args.out.write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
