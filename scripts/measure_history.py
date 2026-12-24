"""Measure scalar and grouped lookup on one leased installed-wheel generation."""

import argparse
from hashlib import sha256
from importlib.metadata import distribution
import json
from math import ceil
from pathlib import Path
from statistics import median
import time
from typing import Any
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

from indexed.config.checkout_generations import lease_checkout
from indexed.core import engine


def _scalar(context, directory, hits):
    return [engine.links_for_hits(context, directory, [hit])[0] for hit in hits]


def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def measure(context, directory, hits, repeats):
    expected = _scalar(context, directory, hits)
    if not any(expected):
        raise ValueError("No attributed code in benchmark input")
    runs: list[dict[str, Any]] = []
    for run in range(3):
        timers = {"scalar": [], "batch": []}
        methods = [("scalar", _scalar), ("batch", engine.links_for_hits)]
        if run % 2:
            methods.reverse()
        for sample in range(repeats):
            for name, method in methods:
                start = time.perf_counter_ns()
                observed = method(context, directory, hits)
                timers[name].append(time.perf_counter_ns() - start)
                if observed != expected:
                    raise ValueError("Evidence changed during benchmark")
            methods.reverse()
        ratios = {}
        for key, reducer in [
            ("median", median),
            ("p95", lambda xs: sorted(xs)[ceil(0.95 * len(xs)) - 1]),
        ]:
            ratios[key] = reducer(timers["batch"]) / reducer(timers["scalar"])
        runs.append(
            {
                "first": "batch" if run % 2 else "scalar",
                "alternate": True,
                "samples_ns": timers,
                "ratios": ratios,
            }
        )
    qualifies = (
        repeats >= 30
        and sum(r["ratios"]["median"] <= 0.85 for r in runs) >= 2
        and all(r["ratios"]["p95"] <= 1.05 for r in runs)
    )
    return {
        "runs": runs,
        "hits": hits,
        "evidence_sha256": _digest(expected),
        "meets_budget": qualifies,
    }


def verify_install(wheel: Path) -> str:
    digest = sha256(wheel.read_bytes()).hexdigest()
    dist = distribution("indexed-sh")
    source = json.loads(dist.read_text("direct_url.json") or "{}")
    url = urlsplit(source.get("url", ""))
    expected = source.get("archive_info", {}).get("hashes", {}).get("sha256")
    root = Path(str(dist.locate_file("indexed"))).resolve()
    if (
        url.scheme != "file"
        or url.netloc
        or url.query
        or url.fragment
        or unquote(url.path) != str(wheel.resolve())
        or Path(engine.__file__).resolve() != root / "core/engine.py"
        or expected is not None
        and expected != digest
    ):
        raise ValueError(
            "Install the measured candidate from the specified local wheel"
        )
    # uv can omit the archive hash for local file URLs.
    with ZipFile(wheel) as archive:
        files = {
            str(p.relative_to(root.parent)): p
            for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }
        names = {
            n
            for n in archive.namelist()
            if n.startswith("indexed/") and not n.endswith("/")
        }
        if names != files.keys() or any(
            files[n].read_bytes() != archive.read(n) for n in names
        ):
            raise ValueError("Installed package differs from the measured wheel")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("collection", "workspace", "wheel", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=30)
    args = parser.parse_args()
    digest = verify_install(args.wheel)
    if args.repeats < 1:
        raise ValueError("Expected positive repeats")
    with lease_checkout(args.workspace, args.collection) as (directory, context):
        if context is None:
            raise ValueError("Managed collection required")
        records = json.loads((directory / "history.json").read_bytes())
        paths = [
            row["new_path"]
            for commit in records["commits"]
            for row in commit["changes"]
            if row["new_path"] and not row["omission"]
        ]
        candidates = [(path, 1, 100) for path in dict.fromkeys(paths)]
        results = engine.links_for_hits(context, directory, candidates)
        seed = [hit for hit, links in zip(candidates, results, strict=True) if links][
            :5
        ]
        if not seed:
            raise ValueError("No usable history")
        rows = [
            measure(context, directory, (seed * count)[:count], args.repeats)
            for count in (1, 10, 100)
        ]
        with args.out.open("x") as stream:
            json.dump(
                dict(generation=context.generation, wheel_sha256=digest, rows=rows),
                stream,
                indent=2,
            )


if __name__ == "__main__":
    main()
