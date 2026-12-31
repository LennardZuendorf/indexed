"""Tests for parsing.code_chunker — CodeChunker."""

from pathlib import Path

import pytest

from indexed.parsing._model_window import count_tokens
from indexed.parsing.code_chunker import CodeChunker, _is_comment_only

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"


@pytest.fixture
def chunker() -> CodeChunker:
    return CodeChunker(max_tokens=512)


class TestCodeChunkerPython:
    def test_chunks_python_file(self, chunker: CodeChunker):
        chunks = chunker.chunk_file(FIXTURES / "sample.py")
        assert len(chunks) > 0

    def test_python_semantic_boundaries(self, chunker: CodeChunker):
        chunks = chunker.chunk_file(FIXTURES / "sample.py")
        node_types = {ch.metadata.get("node_type") for ch in chunks}
        # Should find class and function definitions
        assert "class_definition" in node_types or "function_definition" in node_types

    def test_python_metadata_populated(self, chunker: CodeChunker):
        chunks = chunker.chunk_file(FIXTURES / "sample.py")
        for ch in chunks:
            assert ch.metadata.get("language") == "python"
            assert "start_line" in ch.metadata
            assert "end_line" in ch.metadata
            assert ch.source_type == "code"

    def test_python_contextualized_text(self, chunker: CodeChunker):
        chunks = chunker.chunk_file(FIXTURES / "sample.py")
        for ch in chunks:
            # Contextualized text should include the file path
            assert str(FIXTURES / "sample.py") in ch.contextualized_text


class TestCodeChunkerTypeScript:
    def test_chunks_typescript_file(self, chunker: CodeChunker):
        chunks = chunker.chunk_file(FIXTURES / "sample.ts")
        assert len(chunks) > 0

    def test_typescript_metadata(self, chunker: CodeChunker):
        chunks = chunker.chunk_file(FIXTURES / "sample.ts")
        for ch in chunks:
            assert ch.metadata.get("language") == "typescript"
            assert ch.source_type == "code"


class TestCodeChunkerEdgeCases:
    def test_empty_file(self, chunker: CodeChunker, tmp_path: Path):
        empty = tmp_path / "empty.py"
        empty.write_text("")
        chunks = chunker.chunk_file(empty)
        assert chunks == []

    def test_unknown_language(self, chunker: CodeChunker, tmp_path: Path):
        f = tmp_path / "file.rb"
        f.write_text("puts 'hello'\ndef greet\n  puts 'hi'\nend\n")
        chunks = chunker.chunk_file(f)
        # Falls back to line-based chunking
        assert len(chunks) > 0
        assert chunks[0].metadata.get("language") == "unknown"

    def test_nonexistent_file(self, chunker: CodeChunker):
        chunks = chunker.chunk_file(Path("/nonexistent/file.py"))
        assert chunks == []


class TestCodeChunkerTokenBounds:
    """R12.1/R12.2/R12.3 — real token-window bounds, not the char estimate."""

    def test_dense_node_bounded_by_real_tokens(self, tmp_path: Path):
        """R12.1: `len(text) > self._max_chars` alone is insufficient — a
        semantic node whose text is under the (rough) char estimate but
        tokenizes over the real token window must still be split, not
        emitted as one oversized chunk.
        """
        # Symbol-dense text stays well under the char bound but blows through
        # the token bound. Derive the bound from THIS tokenizer so the test is
        # environment-independent (token counts for a given string vary across
        # tokenizer versions/fallbacks): the single dense line sets the budget,
        # so the two-line function node is guaranteed to exceed it (token-over)
        # while each individual line still fits (so it is splittable).
        body = "!@#$%^&*()_+-=~`|\\][{}"
        dense_line = f'    return "{body}"'
        code = f"def f():\n{dense_line}\n"
        chunker = CodeChunker(max_tokens=count_tokens(dense_line) + 1)
        assert len(code) <= chunker._max_chars, "fixture must stay under the char bound"
        assert count_tokens(code) > chunker._max_tokens, (
            "fixture must exceed the token bound to reproduce R12.1"
        )

        f = tmp_path / "dense.py"
        f.write_text(code)
        chunks = chunker.chunk_file(f)

        for ch in chunks:
            tokens = count_tokens(ch.text)
            assert tokens <= chunker._max_tokens, (
                f"chunk of node_type={ch.metadata.get('node_type')!r} has "
                f"{tokens} tokens, exceeding the {chunker._max_tokens}-token budget"
            )

    def test_accumulator_bounded_by_real_tokens(self, tmp_path: Path):
        """R12.2: the between-nodes accumulator has no size guard before
        flush — 400 tiny statements must not collapse into one oversized
        `accumulated` chunk.
        """
        chunker = CodeChunker(max_tokens=50)
        lines = [f"x{i} = {i}" for i in range(400)]
        f = tmp_path / "many_statements.py"
        f.write_text("\n".join(lines) + "\n")

        chunks = chunker.chunk_file(f)

        accumulated = [
            ch for ch in chunks if ch.metadata.get("node_type") == "accumulated"
        ]
        assert accumulated, "expected at least one accumulated chunk"
        for ch in accumulated:
            tokens = count_tokens(ch.text)
            assert tokens <= chunker._max_tokens, (
                f"accumulated chunk has {tokens} tokens, exceeding the "
                f"{chunker._max_tokens}-token budget"
            )

    def test_accumulator_start_line_zero_preserved(self, tmp_path: Path):
        """R12.3: `acc_start or child.start_point[0]` drops a legitimate
        row-0 `acc_start` because 0 is falsy, so a file whose first lines
        are comments reports a bogus (backwards) line range instead of
        start_line == 0.
        """
        chunker = CodeChunker(max_tokens=512)
        code = "# comment line\n# comment line 2\n\ndef f():\n    pass\n"
        f = tmp_path / "leading_comments.py"
        f.write_text(code)

        chunks = chunker.chunk_file(f)

        accumulated = [
            ch for ch in chunks if ch.metadata.get("node_type") == "accumulated"
        ]
        assert accumulated, "expected a leading accumulated chunk for the comments"
        first = accumulated[0]
        assert first.metadata["start_line"] == 0
        end = first.metadata["end_line"]
        assert isinstance(end, int) and end >= 0

    def test_oversized_single_nonsemantic_node_is_split(self, tmp_path: Path):
        """R12.2 gap: the accumulator guard only flushes when it is
        ALREADY non-empty (`if accumulator and acc_tokens + child_tokens >
        self._max_tokens`). It never catches a single non-semantic child
        whose OWN token count already exceeds the budget — that child gets
        appended to the (empty) accumulator whole and emitted as one
        oversized `accumulated` chunk. A top-level list literal is a
        realistic repro: it is not a semantic node (only function/class
        defs are), so it goes straight to the accumulator.
        """
        chunker = CodeChunker(max_tokens=50)
        items = "\n".join(f'    "item_{i}",' for i in range(300))
        code = f"BIG = [\n{items}\n]\n"
        assert count_tokens(code) > chunker._max_tokens * 5, (
            "fixture must be substantially over budget to reproduce the gap"
        )

        f = tmp_path / "big_list.py"
        f.write_text(code)
        chunks = chunker.chunk_file(f)

        assert len(chunks) > 1, (
            "a single oversized non-semantic node must be split into "
            "multiple within-budget chunks, not emitted whole"
        )
        for ch in chunks:
            tokens = count_tokens(ch.text)
            assert tokens <= chunker._max_tokens, (
                f"chunk of node_type={ch.metadata.get('node_type')!r} has "
                f"{tokens} tokens, exceeding the {chunker._max_tokens}-token "
                "budget"
            )


class TestCodeChunkerTsx:
    """.tsx (P3) — must parse with the tsx grammar, not plain typescript."""

    def test_tsx_uses_tsx_grammar(self, tmp_path: Path):
        """`tree_sitter_typescript` lacks a `language` attr so `_get_language`
        falls to `language_typescript()`, which doesn't understand JSX and
        fragments the AST around JSX syntax (the closing tag gets peeled off
        into a separate "accumulated" chunk). With the tsx grammar
        (`language_tsx()`), the whole function parses as one semantic node.
        """
        chunker = CodeChunker(max_tokens=512)
        code = (
            "export function Greet(props) {\n"
            '  return <div className="greeting">Hello {props.name}</div>;\n'
            "}\n"
        )
        f = tmp_path / "widget.tsx"
        f.write_text(code)

        chunks = chunker.chunk_file(f)

        node_types = [ch.metadata.get("node_type") for ch in chunks]
        assert "accumulated" not in node_types, (
            f"JSX fragmented the AST — got chunks {node_types}; .tsx is "
            "likely still parsing with language_typescript() instead of "
            "language_tsx()"
        )


class TestSeparatorRunsAreNotChunks:
    """A comment run between two semantic nodes is context, not content.

    A run like `# --- the floor itself ---` carries no assertion of its own;
    embedded alone it is a near-pure vector for whichever query word it
    happens to contain, so it competes for top-1 against documents that
    explain the thing. It belongs inside the chunk it introduces.
    """

    def test_separator_between_functions_is_folded_into_the_next_chunk(
        self, tmp_path: Path
    ):
        chunker = CodeChunker(max_tokens=512)
        banner = "# --- the floor itself ----------------------------------------------"
        f = tmp_path / "sep.py"
        f.write_text(
            f"def alpha():\n    return 1\n\n{banner}\n\ndef beta():\n    return 2\n"
        )

        chunks = chunker.chunk_file(f)

        assert not [
            ch.text for ch in chunks if ch.metadata.get("node_type") == "accumulated"
        ], (
            "a section separator was emitted as its own chunk: "
            f"{[ch.text for ch in chunks]}"
        )
        beta = next(ch for ch in chunks if "def beta" in ch.text)
        assert banner in beta.text, "the separator text must not be dropped"
        assert beta.text.index(banner) < beta.text.index("def beta"), (
            "the separator must sit before the code it annotates"
        )
        assert beta.metadata["start_line"] == 3, (
            "the merged chunk must report the separator's own line as its start"
        )

    def test_pure_decoration_run_is_dropped(self, tmp_path: Path):
        """A rule with no words says nothing even in context.

        This case cannot be folded (the run is followed by an oversized
        node that is split near the budget), so it must be dropped rather
        than embedded as a vector made of punctuation.
        """
        chunker = CodeChunker(max_tokens=50)
        body = "\n".join(f'    "item_{i}",' for i in range(120))
        f = tmp_path / "rule.py"
        f.write_text(
            "def alpha():\n    return 1\n\n"
            "# ------------------------------------------------------------\n"
            f"BIG = [\n{body}\n]\n"
        )

        chunks = chunker.chunk_file(f)

        assert not [ch.text for ch in chunks if "# ---" in ch.text], (
            f"a punctuation-only rule survived as a chunk: "
            f"{[ch.text for ch in chunks if ch.metadata.get('node_type') == 'accumulated']}"
        )

    def test_starred_assignment_is_not_a_comment(self, tmp_path: Path):
        """`*rest, last = it` is code, not a block-comment continuation.

        Both start with `*`; misreading the assignment as a comment would
        fold real code into the next chunk.
        """
        chunker = CodeChunker(max_tokens=512)
        f = tmp_path / "star.py"
        f.write_text("*rest, last = (1, 2, 3)\n\ndef f():\n    pass\n")

        chunks = chunker.chunk_file(f)

        accumulated = [
            ch for ch in chunks if ch.metadata.get("node_type") == "accumulated"
        ]
        assert accumulated, "the starred assignment must stay its own chunk"
        assert "*rest, last = (1, 2, 3)" in accumulated[0].text
        assert not any("def f" in ch.text for ch in accumulated), (
            "a starred assignment was treated as a comment and folded into the "
            "next chunk"
        )

    def test_leading_comment_block_stays_its_own_chunk(self, tmp_path: Path):
        """A file header describes the module, not the function after it —
        it keeps its own chunk (unchanged behaviour)."""
        chunker = CodeChunker(max_tokens=512)
        f = tmp_path / "head.py"
        f.write_text("# license header\n# do not edit\n\ndef f():\n    pass\n")

        chunks = chunker.chunk_file(f)

        assert chunks[0].metadata.get("node_type") == "accumulated"
        assert chunks[0].metadata["start_line"] == 0
        assert "def f" not in chunks[0].text

    def test_block_comment_is_folded_across_continuation_lines(self, tmp_path: Path):
        """A C block comment's continuation lines start with `*`.

        Recognising only prefixed lines would leave `/*\\n * banner\\n */`
        standalone — the same near-pure vector, one language over.
        """
        chunker = CodeChunker(max_tokens=512)
        f = tmp_path / "block.c"
        f.write_text(
            "int alpha(void) { return 1; }\n\n"
            "/*\n"
            " * the floor itself\n"
            " */\n\n"
            "int beta(void) { return 2; }\n"
        )

        chunks = chunker.chunk_file(f)

        holder = next((ch for ch in chunks if "the floor itself" in ch.text), None)
        assert holder is not None, (
            f"the block comment text was lost: {[ch.text for ch in chunks]}"
        )
        assert holder.metadata.get("node_type") != "accumulated", (
            "a block comment was emitted as its own chunk: "
            f"{[ch.text for ch in chunks if ch.metadata.get('node_type') == 'accumulated']}"
        )
        assert "int beta" in holder.text
        assert holder.text.index("the floor itself") < holder.text.index("int beta")

    def test_preprocessor_directives_are_not_comments(self, tmp_path: Path):
        """`#include` is code in C, not a comment.

        Treating every `#` line as a comment is a Python-only reading; under
        it a preprocessor block would be folded into the function that
        follows and the span would start at the `#include`.
        """
        assert _is_comment_only("# note", "python")
        assert not _is_comment_only("#include <stdio.h>", "c")

        chunker = CodeChunker(max_tokens=512)
        f = tmp_path / "pre.c"
        f.write_text(
            "int alpha(void) { return 1; }\n\n"
            "#include <stdio.h>\n"
            "#include <stdlib.h>\n\n"
            "int beta(void) { return 2; }\n"
        )

        chunks = chunker.chunk_file(f)

        beta = next(ch for ch in chunks if "int beta" in ch.text)
        assert "#include" not in beta.text, (
            "preprocessor directives were folded into the next chunk as if "
            f"they were comments: {beta.text!r}"
        )

    def test_separator_over_budget_is_not_folded(self, tmp_path: Path):
        """Folding must never push a chunk past the token budget."""
        chunker = CodeChunker(max_tokens=50)
        banner = "\n".join(
            f"# separator line {i} padded padded padded" for i in range(8)
        )
        f = tmp_path / "bigsep.py"
        f.write_text(
            f"def alpha():\n    return 1\n\n{banner}\n\ndef beta():\n    return 2\n"
        )

        chunks = chunker.chunk_file(f)

        for ch in chunks:
            tokens = count_tokens(ch.text)
            assert tokens <= chunker._max_tokens, (
                f"chunk has {tokens} tokens, over the {chunker._max_tokens}-token "
                "budget — the separator must stay standalone rather than be folded"
            )


def test_static_imports_without_chunks(tmp_path: Path):
    from indexed.parsing import ParsingModule

    path = tmp_path / "source.py"
    marker = tmp_path / "executed"
    path.write_text(
        f"open({str(marker)!r}, 'w').close()\n"
        "import package.a as a, package.b\n"
        "from . import sibling as s\n"
        "from ..parent import value\n"
        "import package.a\n"
        "x = 'import bogus # docs/ignore.md'\n"
        "load = __import__('dynamic')\n"
        "# See docs/readme.md\n"
    )
    on = ParsingModule().parse(path)
    off = ParsingModule(code_chunking=False).parse(path)
    assert not marker.exists()
    assert off.declarations == on.declarations
    assert [(d.relation, d.target) for d in on.declarations] == [
        ("imports", "package.a"),
        ("imports", "package.b"),
        ("imports", "."),
        ("imports", "..parent"),
        ("imports", "package.a"),
        ("references", "docs/readme.md"),
    ]
    assert on.declarations[4].proof.locator.endswith("#L5")
    assert on.declarations[5].proof.quote == "# See docs/readme.md"


def test_comment_inside_import_preserves_extensionless_paths(tmp_path: Path):
    from indexed.parsing import ParsingModule

    path = tmp_path / "example.py"
    path.write_text(
        "from app import (\n"
        "    thing,  # See docs/guide and docs/path.md\n"
        "    other,  # https://example.com/a/b?doc=docs/not-local.md\n"
        ")\n"
        "# 1/2 is a fraction. Also see //example.org/docs/ignore.\n"
        "# See docs/guide.md?view#section and docs/help.md#notes\n"
    )
    parsed = ParsingModule().parse(path)
    assert [(d.relation, d.target) for d in parsed.declarations] == [
        ("imports", "app"),
        ("references", "docs/guide"),
        ("references", "docs/path.md"),
        ("references", "docs/guide.md"),
        ("references", "docs/help.md"),
    ]
