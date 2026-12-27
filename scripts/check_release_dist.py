#!/usr/bin/env python3
"""Refuse a ``dist/`` that is not exactly the wheel + sdist for the release version.

Why this exists: the PyPI publish job uploads everything it finds in ``dist/``,
so a stray artifact built beside the wheel would be pushed under this release.
The check therefore counts the directory, it does not only assert the two names,
and it runs before the archive validator, ``twine check`` and the upload.

Why it is a script and not six lines of shell in the workflow: the first version
*was* those six lines, and it failed on its own good output. ``uv build`` writes
a one-byte ``dist/.gitignore`` (contents ``*``) beside the artifacts to keep the
directory out of git; ``find dist -mindepth 1 | wc -l`` counted it while
``ls -1 dist`` hid it, so the step reported "artifacts beyond the expected wheel
+ sdist" and then printed exactly the two files it had asked for. Ignore the
entry the build tool itself writes, always list the directory *including*
dotfiles when refusing, and pin both properties in tests.

Usage:
    uv run python scripts/check_release_dist.py --version 0.4.0
    uv run python scripts/check_release_dist.py --version 0.4.0 --dist-dir dist
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

#: Entries `uv build` writes into its own output directory. They are not
#: distributions: `.gitignore` holds `*` so a local build leaves no git noise.
#: Nothing else is exempt — a hidden *artifact* must still be refused.
BUILD_TOOL_ENTRIES = frozenset({".gitignore"})

#: The only layout this project publishes. A platform-specific wheel is a
#: different release decision, not something to discover at upload time.
WHEEL_SUFFIX = "py3-none-any.whl"
SDIST_SUFFIX = "tar.gz"


def distribution_segment(project_name: str) -> str:
    """``indexed-sh`` -> ``indexed_sh``, the name a wheel/sdist filename carries.

    PEP 427 escaping: anything that is not alphanumeric or a dot becomes ``_``.
    """
    return re.sub(r"[^A-Za-z0-9.]+", "_", project_name)


def expected_distributions(project_name: str, version: str) -> tuple[str, str]:
    """The wheel and sdist filenames a correct build of ``version`` produces."""
    segment = distribution_segment(project_name)
    return (
        f"{segment}-{version}-{WHEEL_SUFFIX}",
        f"{segment}-{version}.{SDIST_SUFFIX}",
    )


def entries(dist_dir: Path) -> list[str]:
    """Every entry in ``dist_dir``, dotfiles included, sorted."""
    return sorted(entry.name for entry in dist_dir.iterdir())


def artifacts(dist_dir: Path) -> list[str]:
    """Entries that are expected to be uploaded — everything but build-tool noise."""
    return [name for name in entries(dist_dir) if name not in BUILD_TOOL_ENTRIES]


def problems(dist_dir: Path, project_name: str, version: str) -> list[str]:
    """Every reason ``dist_dir`` must not be published for ``version``."""
    found = entries(dist_dir)
    expected = expected_distributions(project_name, version)
    missing = [name for name in expected if name not in found]
    extra = [name for name in artifacts(dist_dir) if name not in expected]

    reasons: list[str] = []
    if missing:
        reasons.append(
            f"dist/ does not carry version {version}: missing {', '.join(missing)}"
        )
    if extra:
        reasons.append(
            f"dist/ holds artifacts beyond the expected wheel + sdist: {', '.join(extra)}"
        )
    return reasons


def project_name(project_root: Path) -> str:
    """The distribution name declared by ``pyproject.toml``."""
    with (project_root / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["project"]["name"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refuse a dist/ that is not exactly the wheel + sdist for a release."
    )
    parser.add_argument(
        "--version",
        required=True,
        help="release version the dists must carry (the tag without its leading v)",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="directory holding the build",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="tree holding pyproject.toml (default: the repository root)",
    )
    args = parser.parse_args(argv)

    project_root = args.project_root or Path(__file__).resolve().parents[1]
    if not args.dist_dir.is_dir():
        print(f"::error::{args.dist_dir} is not a directory", file=sys.stderr)
        return 1

    reasons = problems(args.dist_dir, project_name(project_root), args.version)
    if reasons:
        for reason in reasons:
            print(f"::error::{reason}", file=sys.stderr)
        # `ls -1` hides the dotfiles that cause most of these failures; the
        # refusal has to show what it saw.
        print(
            f"dist/ holds: {', '.join(entries(args.dist_dir)) or '(nothing)'}",
            file=sys.stderr,
        )
        return 1

    print(f"dist/ holds exactly the wheel + sdist for {args.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
