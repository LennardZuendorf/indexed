"""Materialize the pinned developer evidence without a network or working-tree reads."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from typing import Any, Mapping

PROFILES = ("current-source", "augmented")
NEGATIVES = {
    "IX-01": ["ix-test-search.py", "ix-cli-search-render.py"],
    "IX-02": ["ix-v2-retrieval.py", "ix-core-errors.py"],
    "IX-03": ["ix-package.toml", "ix-previous-lock.txt", "indexed-470.md"],
    "SH-01": ["sh-v040-note.md", "sh-current-bulkbar.tsx"],
    "SH-02": ["sh-configuration.md", "sh-envelope.diff.txt"],
    "SH-03": [
        "shards-193.md",
        "shards-204.md",
        "sh-current-note.md",
        "sh-v040-note.md",
    ],
}


def save(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def checksum(root: Path, files: list[Path]) -> str:
    return "".join(
        sorted(f"{digest(p.read_bytes())}  {p.relative_to(root)}\n" for p in files)
    )


def read_source(row: dict, repo: Path, captures: Path) -> bytes:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-C", str(repo), *args])

    if row["kind"] == "tracker":
        return (captures / "tracker" / row["alias"]).read_bytes()
    rev = row["revision"]
    if row["kind"] == "blob":
        data = git("show", f"{rev}:{row['path']}")
        start = row["source_first_line"] - 1
        return b"".join(data.splitlines(keepends=True)[start : start + row["lines"]])
    parent = git("rev-parse", rev + "^").decode().strip()
    if parent != row["parent"]:
        raise ValueError("wrong diff parent")
    diff = git(
        "-c",
        "diff.algorithm=myers",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "--full-index",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--unified=3",
        parent,
        rev,
        "--",
        *row["paths"],
    )
    if digest(diff) != row["diff_sha256"]:
        raise ValueError("diff drift")
    return (
        f"Repository LennardZuendorf/{row['repo']}\nCommit {rev}\nParent {parent}\n\n".encode()
        + diff
    )


def profile(
    root: Path, rows: list[dict], data: dict[str, bytes], questions: dict, claims: dict
) -> None:
    evidence = root / "evidence"
    evidence.mkdir(parents=True)
    names = {}
    origins = []
    files = []
    for row in rows:
        alias = row["alias"]
        if root.name == "current-source" and not row["current"]:
            continue
        name = row["file"]
        names[alias] = name
        (evidence / name).write_bytes(data[alias])
        origins.append(
            {k: v for k, v in row.items() if k not in ("alias", "current", "lines")}
        )
        files.append(
            dict(
                path=name,
                source=row.get("path", row.get("url", name)),
                sha256=row["sha256"],
                bytes=row["bytes"],
            )
        )
    save(root / "origins.json", origins)
    corpus_id = "developer-" + root.name
    tree = checksum(evidence, list(evidence.iterdir()))
    save(
        root / "corpus.json",
        dict(
            schema="indexed.eval.corpus.v1",
            corpus_id=corpus_id,
            tree_sha256=digest(tree.encode()),
            source_repo_rev=next(
                r["revision"] for r in rows if r["alias"] == "ix-cli-search.py"
            ),
            files=files,
        ),
    )
    cases = []
    for key, query in questions.items():
        anchors = [
            a
            for cid, claim in claims.items()
            if cid[:-1] == key
            for bundle in claim["bundles"]
            if all(a.split(":")[0] in names for a in bundle)
            for a in bundle
        ]
        relevant = sorted({names[a.split(":")[0]] for a in anchors})
        cases.append(
            dict(
                id=key,
                query=query,
                relevant=relevant,
                distractors=[
                    names[a]
                    for a in NEGATIVES[key]
                    if a in names and names[a] not in relevant
                ],
                provenance="Developer trial " + key,
                rationale="See frozen claim bundles for " + key,
                answered_by=", ".join(
                    f"{names[a.split(':')[0]]}:{a.split(':')[1]}" for a in anchors
                ),
            )
        )
    save(
        root / "cases.json",
        dict(schema="indexed.eval.cases.v1", corpus_id=corpus_id, cases=cases),
    )


def materialize(output: Path, captures: Path, repositories: Mapping[str, Path]) -> None:
    if output.exists() or not {"indexed", "shards"} <= repositories.keys():
        raise ValueError("Need both repositories and a fresh destination")
    rows = json.loads((captures / "capture.json").read_text())
    questions = json.loads((captures / "questions.json").read_text())
    claims = json.loads((captures / "claims.json").read_text())
    if (
        questions.keys() != NEGATIVES.keys()
        or len(claims) != 17
        or {c[:-1] for c in claims} != questions.keys()
    ):
        raise ValueError("unexpected question or claim set")
    data = {}
    names = {}
    for row in rows:
        alias = row["alias"]
        if Path(alias).name != alias or row["repo"] not in ("indexed", "shards"):
            raise ValueError("unsafe source")
        suffix = ".txt" if alias.endswith(".toml") else Path(alias).suffix
        name = f"{row['repo']}-{digest(alias.encode())[:12]}{suffix}"
        if alias in names or name in names.values():
            raise ValueError("duplicate alias")
        row["file"] = names[alias] = name
        raw = read_source(row, repositories[row["repo"]], captures)
        if digest(raw) != row["sha256"] or len(raw) != row["bytes"]:
            raise ValueError("source drift: " + alias)
        data[alias] = raw
    for claim in claims.values():
        for bundle in claim["bundles"]:
            for anchor in bundle:
                alias, span = anchor.split(":")
                start, end = map(int, span.split("-"))
                if not 1 <= start <= end <= len(data[alias].splitlines()):
                    raise ValueError("invalid span " + anchor)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "fixture"
        for name in PROFILES:
            profile(root / name, rows, data, questions, claims)
        scorer = root / "scorer"
        (scorer / "prompts").mkdir(parents=True)
        for key, question in questions.items():
            (scorer / "prompts" / (key + ".txt")).write_text(
                (captures / "prompt.txt").read_text() + "\n" + question + "\n"
            )
        save(scorer / "questions.json", questions)
        save(scorer / "claims.json", claims)
        save(scorer / "crosswalk.json", names)
        (root / "frozen.sha256").write_text(
            checksum(root, [p for p in root.rglob("*") if p.is_file()])
        )
        root.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("out", "indexed-repo", "shards-repo"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--captures", type=Path, default=Path("eval/developer"))
    args = parser.parse_args()
    materialize(
        args.out,
        args.captures,
        {"indexed": args.indexed_repo, "shards": args.shards_repo},
    )
