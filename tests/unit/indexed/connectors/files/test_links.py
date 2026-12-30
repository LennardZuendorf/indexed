"""Link graph data recorded by the files converter."""

import pytest

from indexed.connectors.files.files_document_converter import FilesDocumentConverter
from indexed.core.v2.links_store import LinksStore, write_links

pytestmark = pytest.mark.unit


def _convert(*texts: str, root: str = "/work/a") -> dict:
    return FilesDocumentConverter().convert(
        {
            "fileRelativePath": "docs/Notes.txt",
            "fileFullPath": f"{root}/docs/Notes.txt",
            "modifiedTime": "2026-12-01T00:00:00+00:00",
            "content": [{"text": text, "metadata": {}} for text in texts],
        }
    )[0]


def test_converters_emit_links() -> None:
    document = _convert(
        "Tracked in PAY-7.", "Still PAY-7, see https://example.com/spec"
    )
    links = document["links"]

    assert links["node"] == {
        "id": "file|local|/work/a/docs/Notes.txt",
        "title": "docs/Notes.txt",
        "state": "unknown",
        "url": "file:///work/a/docs/Notes.txt",
        "updated_at": "2026-12-01T00:00:00+00:00",
    }
    assert links["keys"] == [] and links["truncated"] == []
    assert [ref["target"] for ref in links["refs"]] == [
        "ticket||PAY-7",
        "url||https://example.com/spec",
    ]
    assert [chunk["indexedData"] for chunk in document["chunks"]] == [
        "docs/Notes.txt",
        "Tracked in PAY-7.",
        "Still PAY-7, see https://example.com/spec",
    ]


def test_unparsed_file_still_carries_links() -> None:
    links = _convert()["links"]

    assert links["node"]["id"] == "file|local|/work/a/docs/Notes.txt"
    assert links["refs"] == []


def test_files_bare_number_never_resolves(tmp_path) -> None:
    document = _convert("Fixed by #12.")
    write_links(tmp_path, None, [document], [], created=True)

    assert [ref["target"] for ref in document["links"]["refs"]] == ["item||12"]
    store = LinksStore.open(tmp_path)
    assert store is not None
    assert store.node("item||12") is None


def test_same_path_in_two_collections_stays_separate(tmp_path) -> None:
    ids = []
    for name in ("a", "b"):
        document = _convert("text", root=f"/work/{name}")
        write_links(tmp_path / name, None, [document], [], created=True)
        ids.append(document["links"]["node"]["id"])

    assert ids[0] != ids[1]
    first, second = (LinksStore.open(tmp_path / name) for name in ("a", "b"))
    assert first is not None and second is not None
    assert first.node(ids[0]) is not None and first.node(ids[1]) is None
    assert second.node(ids[1]) is not None and second.node(ids[0]) is None


_OTHER = "https://other.atlassian.net/browse/OPS-1"
_TARGET = "ticket|other.atlassian.net|OPS-1"


def _convert_file(path, raw: bytes, part: str = "PAY-9 PAY-6") -> dict:
    path.write_bytes(raw)
    return FilesDocumentConverter().convert(
        {
            "fileRelativePath": path.name,
            "fileFullPath": str(path),
            "modifiedTime": "",
            "content": [{"text": part, "metadata": {}}],
        }
    )[0]


@pytest.mark.parametrize("name", ["a.md", "a.MARKDOWN", "a.mdx"])
def test_markdown_is_read_from_the_raw_file(tmp_path, name: str) -> None:
    raw = f'# T\n\n## [PAY-9]({_OTHER})\n\n<a href="{_OTHER}">PAY-6</a>\n'
    document = _convert_file(tmp_path / name, raw.encode())

    (ref,) = document["links"]["refs"]
    assert ref["target"] == _TARGET
    assert ref["proof"]["quote"] == f"## [PAY-9]({_OTHER})"
    assert document["chunks"][1]["indexedData"] == "PAY-9 PAY-6"


@pytest.mark.parametrize("name", ["a.html", "a.HTM"])
def test_html_is_read_from_the_raw_file(tmp_path, name: str) -> None:
    raw = (
        "<html><head><style>.PAY-1{}</style></head>\n<body>\n\n"
        f'    <h2><a href="{_OTHER}">PAY-9</a></h2>\n\n'
        "    <p>See PAY-7 and [x](PAY-8)</p>\n<!-- PAY-2 --><pre>PAY-3</pre>\n"
        "</body></html>\n"
    )
    links = _convert_file(tmp_path / name, raw.encode())["links"]

    assert [(ref["target"], ref["proof"]["quote"]) for ref in links["refs"]] == [
        (_TARGET, f'<h2><a href="{_OTHER}">PAY-9</a></h2>'),
        ("ticket||PAY-7", "<p>See PAY-7 and [x](PAY-8)</p>"),
        ("ticket||PAY-8", "<p>See PAY-7 and [x](PAY-8)</p>"),
    ]


def test_undecodable_file_names_nothing(tmp_path) -> None:
    links = _convert_file(tmp_path / "a.md", b"\xff\xfe PAY-7")["links"]

    assert links["refs"] == []


def test_vanished_file_names_nothing(tmp_path) -> None:
    path = tmp_path / "a.md"
    document = {
        "fileRelativePath": path.name,
        "fileFullPath": str(path),
        "modifiedTime": "",
        "content": [{"text": "PAY-7", "metadata": {}}],
    }

    assert FilesDocumentConverter().convert(document)[0]["links"]["refs"] == []


def test_indented_lines_of_a_non_markdown_file_are_read() -> None:
    links = _convert("notes\n\n    see PAY-7, not `PAY-8`")["links"]

    assert [ref["target"] for ref in links["refs"]] == ["ticket||PAY-7"]


def test_indented_markdown_stays_code(tmp_path) -> None:
    (tmp_path / "a.md").write_text("notes\n\n    see PAY-7\n")
    [document] = FilesDocumentConverter().convert(
        {
            "fileRelativePath": "a.md",
            "fileFullPath": str(tmp_path / "a.md"),
            "modifiedTime": "",
            "content": [],
        }
    )

    assert document["links"]["refs"] == []


def test_local_evidence(tmp_path):
    from indexed.connectors.files.files_document_reader import FilesDocumentReader

    (tmp_path / "docs.md").write_text(
        "See [code](./src/a.py?view#name) and src/a.py.\n"
        "See src/a.py again!\n"
        "[remote](https://other.example/path/to/a.py)\n"
        "```\n[code](src/b.py)\n```\n"
        "<a href='other.md'>other</a>\n"
    )
    (tmp_path / "main.py").write_text("import local\n")
    reader = FilesDocumentReader(str(tmp_path), code_chunking=False)
    docs = {
        d["id"]: d["links"]
        for record in reader.read_all_documents()
        for d in FilesDocumentConverter().convert(record)
    }
    links = docs["docs.md"]
    assert [(d["relation"], d["target"]) for d in links["declarations"]] == [
        ("links", "./src/a.py?view#name"),
        ("references", "src/a.py"),
        ("references", "src/a.py"),
        ("links", "other.md"),
    ]
    assert (
        links["declarations"][2]["proof"]["locator"]
        == (tmp_path / "docs.md").as_uri() + "#L2"
    )
    assert links["refs"][0]["target"] == "url||https://other.example/path/to/a.py"
    assert docs["main.py"]["declarations"][0]["target"] == "local"


def test_legacy_html_local_evidence(tmp_path):
    links = _convert_file(
        tmp_path / "test.html",
        b'<a href="a.md">read</a>\n<pre>src/not.py</pre>\n<p>docs/a.md</p>',
    )["links"]
    assert [d["target"] for d in links["declarations"]] == ["a.md", "docs/a.md"]


def test_reader_to_store_retains_each_proof(tmp_path):
    from indexed.connectors.files.files_document_reader import FilesDocumentReader

    root = tmp_path / "source"
    root.mkdir()
    (root / "app.py").write_text("import local\nimport local\n# /local.py\n")
    (root / "local.py").write_text("value = 1\n")
    reader = FilesDocumentReader(str(root))
    documents = [
        d
        for raw in reader.read_all_documents()
        for d in FilesDocumentConverter().convert(raw)
    ]
    storage = tmp_path / "storage"
    write_links(storage, None, documents, [], created=True)
    store = LinksStore.open(storage)
    assert store is not None
    edges = store.into(f"file|local|{root / 'local.py'}")
    assert {e["relation"]: len(e["proofs"]) for e in edges} == {
        "imports": 2,
        "references": 1,
    }
