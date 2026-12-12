#!/usr/bin/env python3
"""Print the ``--ignore-vuln`` arguments the CI OSV audit may pass, for one orjson version.

Usage in ``.github/workflows/python-cov.yml``::

    ignores=$(python scripts/osv_audit_ignores.py "$orjson_version")
    uv tool run pip-audit --vulnerability-service osv ${ignores:+$ignores} --path "$site_packages"

An advisory with no published fix cannot be satisfied by upgrading, so the only
two moves are to stop failing on it or to stop auditing. This script makes the
first move as narrow as the record allows: the exemption is keyed to **the exact
installed version**, never to the package. Any other version — an older one, a
re-published wheel, a later release that still carries the bug — audits clean.

State checked 2026-12-12 against PyPI and api.osv.dev: orjson 3.13.0 is the newest
release, and all four ranges end at ``last_affected 3.13.0`` with no ``fixed``
event. When that changes, bump the orjson floor and delete the entry; the test
that pins this table fails after :data:`REVIEW_BY` so the exemption is re-read
rather than inherited.

Prints nothing (exit 0) when the version has no entry.
"""

from __future__ import annotations

import sys
from datetime import date

#: Advisory IDs exempted for exactly the keyed version, with what each one is.
IGNORES_BY_VERSION: dict[str, tuple[str, ...]] = {
    "3.13.0": (
        "PYSEC-2026-4403",  # loads(): hash collisions
        "PYSEC-2026-4404",  # dumps(): heap buffer overflow
        "PYSEC-2026-4405",  # loads(): use-after-free on a released memoryview
        "PYSEC-2026-4406",  # dumps(): heap buffer overflow, nested arrays
    ),
}

#: Day the exemption must be re-examined. ``tests/unit/test_osv_audit_ignores.py``
#: asserts today is before it, so the gate reds on purpose instead of the
#: exemption quietly becoming permanent.
REVIEW_BY = date(2027, 1, 10)


def ignores_for(version: str) -> tuple[str, ...]:
    """Return the advisory IDs exempted for exactly ``version``; none for anything else."""
    return IGNORES_BY_VERSION.get(version.strip(), ())


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(
            "usage: osv_audit_ignores.py <installed-package-version>", file=sys.stderr
        )
        return 2
    print(" ".join(f"--ignore-vuln={advisory}" for advisory in ignores_for(argv[1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
