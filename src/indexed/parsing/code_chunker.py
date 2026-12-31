"""AST-aware code chunker using tree-sitter."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from loguru import logger

from indexed.protocols.links import FileDeclaration
from .file_declarations import extract
from ._model_window import count_tokens, effective_max_tokens
from .schema import ParsedChunk

# ---------------------------------------------------------------------------
# Language maps
# ---------------------------------------------------------------------------

LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".rs": "rust",
    ".go": "go",
}

# tree_sitter_typescript exposes two grammars from one package
# (language_typescript / language_tsx). LANGUAGE_MAP keys both extensions to
# the "typescript" bucket (semantic node types, metadata "language" tag) but
# .tsx must actually be parsed with the JSX-aware grammar — otherwise JSX
# syntax confuses the plain typescript grammar and fragments the AST. This
# map overrides which grammar *function* `_get_language` calls, per
# extension, independent of the "typescript" language bucket above.
GRAMMAR_OVERRIDES: dict[str, str] = {
    ".tsx": "tsx",
}

# Line prefixes that start a comment, per language — `#` is a comment in
# python but a preprocessor directive in c/cpp, and typescript uses it for
# private fields. Block-comment continuation lines start with "*", which is
# handled by the block state in `_is_comment_only`, never as a line prefix:
# Python's starred-assignment form (`*rest, last = it`) starts with the same
# character, so a bare "*" marker would fold real code.
COMMENT_MARKERS: dict[str, tuple[str, ...]] = {
    "python": ("#",),
    "typescript": ("//", "/*"),
    "javascript": ("//", "/*"),
    "java": ("//", "/*"),
    "rust": ("//", "/*"),
    "go": ("//", "/*"),
    "c": ("//", "/*"),
    "cpp": ("//", "/*"),
}

SEMANTIC_NODES: dict[str, frozenset[str]] = {
    "python": frozenset(
        {"function_definition", "class_definition", "decorated_definition"}
    ),
    "typescript": frozenset(
        {
            "function_declaration",
            "class_declaration",
            "export_statement",
            "lexical_declaration",
        }
    ),
    "javascript": frozenset(
        {
            "function_declaration",
            "class_declaration",
            "export_statement",
            "lexical_declaration",
        }
    ),
    "java": frozenset(
        {"class_declaration", "method_declaration", "interface_declaration"}
    ),
    "rust": frozenset({"function_item", "impl_item", "struct_item", "enum_item"}),
    "go": frozenset({"function_declaration", "method_declaration", "type_declaration"}),
    "c": frozenset({"function_definition", "struct_specifier", "enum_specifier"}),
    "cpp": frozenset(
        {
            "function_definition",
            "class_specifier",
            "struct_specifier",
            "namespace_definition",
        }
    ),
}


def _is_comment_only(text: str, language: str) -> bool:
    """True when every non-blank line of *text* is part of a comment.

    Used to recognise a section separator or banner: it contributes no
    assertion of its own, only a topic word that made it a strong vector
    when embedded alone. A block comment is tracked line by line, so its
    unprefixed continuation lines (` * ...`, ` */`) count as comment too.
    """
    markers = COMMENT_MARKERS.get(language, ())
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not markers or not lines:
        return False

    in_block = False
    for line in lines:
        if in_block:
            _, closed, rest = line.partition("*/")
            if closed:
                in_block = False
                if rest.strip():
                    return False
            continue
        if not line.startswith(markers):
            return False
        if line.startswith("/*"):
            _, closed, rest = line.partition("*/")
            if closed and rest.strip():
                return False
            in_block = not closed
    return True


def _is_decoration(text: str, language: str) -> bool:
    """True for a comment run that carries no words at all — `# --------`.

    Such a run says nothing even in context, so embedding it only adds a
    vector made of punctuation.
    """
    return _is_comment_only(text, language) and not any(char.isalnum() for char in text)


def _get_language(lang_name: str, grammar_name: str | None = None) -> Any:
    """Return a tree-sitter ``Language`` object for *lang_name*.

    *grammar_name* overrides which language function is called when the
    grammar package exposes multiple languages (e.g. ``tree_sitter_typescript``
    exposes both ``language_typescript`` and ``language_tsx``); defaults to
    *lang_name*.
    """
    import importlib

    import tree_sitter

    grammar_name = grammar_name or lang_name

    # tree-sitter-python → tree_sitter_python, etc.
    module_name = f"tree_sitter_{lang_name}"
    mod = importlib.import_module(module_name)

    # Some packages expose language() directly, others use language_<name>()
    # (e.g., tree_sitter_typescript exposes language_typescript / language_tsx)
    # tree-sitter >=0.26 deprecated the int overload of Language(); the parsers
    # hand us a PyCapsule, so annotate it as object to pick the supported one.
    capsule: object
    if hasattr(mod, "language"):
        capsule = mod.language()
    else:
        fn_name = f"language_{grammar_name}"
        capsule = getattr(mod, fn_name)()

    return tree_sitter.Language(cast(object, capsule))


# ---------------------------------------------------------------------------
# Chunker
# ---------------------------------------------------------------------------


class CodeChunker:
    """Chunk source files at semantic AST boundaries using tree-sitter."""

    def __init__(self, *, max_tokens: int = 512) -> None:
        # Clamp to the embedder's real token window (bug A4) — see the note
        # in `_model_window.py`.
        self._max_tokens = effective_max_tokens(max_tokens)
        # rough chars-per-token estimate for code
        self._max_chars = self._max_tokens * 4

    def chunk_file(
        self,
        path: Path,
        *,
        declarations: list[FileDeclaration] | None = None,
        chunk: bool = True,
    ) -> list[ParsedChunk]:
        """Parse *path* and return chunks split at semantic boundaries."""
        ext = path.suffix.lower()
        lang_name = LANGUAGE_MAP.get(ext)

        if lang_name is None:
            if declarations is not None and path.is_file():
                declarations.extend(extract(path, path.read_bytes()))
            return self._line_fallback(path) if chunk else []

        try:
            import tree_sitter

            grammar_name = GRAMMAR_OVERRIDES.get(ext, lang_name)
            language = _get_language(lang_name, grammar_name)
            parser = tree_sitter.Parser(language)

            source_bytes = path.read_bytes()
            tree = parser.parse(source_bytes)
            if declarations is not None:
                declarations.extend(extract(path, source_bytes, tree.root_node))
            if not chunk:
                return []

            semantic = SEMANTIC_NODES.get(lang_name, frozenset())
            raw = self._walk_nodes(
                tree.root_node, source_bytes, semantic, str(path), lang_name
            )

            if raw:
                return self._fold_separator_runs(raw, str(path), lang_name)
            return self._line_fallback(path) if chunk else []

        except Exception:
            logger.opt(exception=True).debug(
                "tree-sitter failed for {}; falling back to line-based chunking", path
            )
            return self._line_fallback(path) if chunk else []

    # -- recursive walk ---------------------------------------------------

    def _walk_nodes(
        self,
        node: Any,
        source: bytes,
        semantic: frozenset[str],
        file_path: str,
        language: str,
    ) -> list[ParsedChunk]:
        """Walk children of *node* and split at semantic boundaries.

        ``source`` is the raw file **bytes** — tree-sitter's
        ``start_byte``/``end_byte`` offsets are byte positions, so the slice
        must happen on the bytes buffer and be decoded per node (bug A2).
        Slicing a pre-decoded ``str`` with byte offsets misaligns by one
        position per multibyte character, shifting every later slice.
        """
        chunks: list[ParsedChunk] = []
        accumulator: list[str] = []
        acc_start: int | None = None
        acc_end: int | None = None
        acc_tokens = 0

        def _flush_accumulator(end_line: int) -> None:
            nonlocal acc_start, acc_end, acc_tokens
            merged = "\n".join(accumulator)
            chunks.append(
                self._make_chunk(
                    merged,
                    file_path,
                    language,
                    "accumulated",
                    acc_start if acc_start is not None else end_line,
                    end_line,
                )
            )
            accumulator.clear()
            acc_start = None
            acc_end = None
            acc_tokens = 0

        for child in node.children:
            text = source[child.start_byte : child.end_byte].decode(
                "utf-8", errors="replace"
            )

            if child.type in semantic:
                # flush accumulated non-semantic text
                if accumulator:
                    _flush_accumulator(child.start_point[0] - 1)

                if count_tokens(text) > self._max_tokens:
                    # oversized → recurse into children
                    chunks.extend(
                        self._walk_nodes(child, source, semantic, file_path, language)
                    )
                else:
                    chunks.append(
                        self._make_chunk(
                            text,
                            file_path,
                            language,
                            child.type,
                            child.start_point[0],
                            child.end_point[0],
                        )
                    )
            else:
                if text.strip():
                    child_tokens = count_tokens(text)

                    if child_tokens > self._max_tokens:
                        # R12.2 gap: a single non-semantic child whose OWN
                        # token count already exceeds the budget must not be
                        # accumulated whole — flush any pending accumulator
                        # first, then split this child's own text.
                        if accumulator:
                            _flush_accumulator(
                                acc_end
                                if acc_end is not None
                                else child.start_point[0] - 1
                            )
                        chunks.extend(
                            self._split_oversized_text(
                                text, file_path, language, child.start_point[0]
                            )
                        )
                        continue

                    # R12.2: guard the accumulator by the real token bound —
                    # flush before this child would push it over budget.
                    if accumulator and acc_tokens + child_tokens > self._max_tokens:
                        _flush_accumulator(
                            acc_end if acc_end is not None else child.start_point[0] - 1
                        )

                    if acc_start is None:
                        acc_start = child.start_point[0]
                    accumulator.append(text)
                    acc_end = child.end_point[0]
                    acc_tokens += child_tokens

        # flush remaining
        if accumulator:
            _flush_accumulator(node.end_point[0])

        return chunks

    # -- helpers ----------------------------------------------------------

    def _fold_separator_runs(
        self, chunks: list[ParsedChunk], file_path: str, language: str
    ) -> list[ParsedChunk]:
        """Fold interior comment-only runs into the chunk they introduce.

        The walker flushes a comment run as its own ``accumulated`` chunk
        whenever a semantic node starts, so a section rule such as
        ``# --- the floor itself ---`` became a first-class vector. Embedded
        alone it is a near-pure vector for whichever query word it contains
        and outranked every document that explains the concept, because a
        short text is not diluted by the rest of a paragraph.

        A run that sits *between* chunks is a separator: it means nothing
        without the code it labels, so it is prepended to that chunk (the
        span stays truthful — the run is contiguous with what follows). A
        leading run is a file header and keeps its own chunk, as does a
        trailing one; folding is skipped when the merged text would exceed
        the token budget.
        """
        folded: list[ParsedChunk] = []
        pending: list[ParsedChunk] = []

        def flush_standalone() -> None:
            folded.extend(pending)
            pending.clear()

        for chunk in chunks:
            if _is_decoration(chunk.text, language):
                continue
            if not _is_comment_only(chunk.text, language):
                if pending and folded:
                    merged = "\n".join(c.text for c in pending) + "\n" + chunk.text
                    node_type = cast(
                        str, chunk.metadata.get("node_type", "accumulated")
                    )
                    start_line = cast(int, pending[0].metadata.get("start_line", 0))
                    end_line = cast(int, chunk.metadata.get("end_line", start_line))
                    if count_tokens(merged) <= self._max_tokens:
                        chunk = self._make_chunk(
                            merged, file_path, language, node_type, start_line, end_line
                        )
                    else:
                        flush_standalone()
                    pending.clear()
                else:
                    flush_standalone()
                folded.append(chunk)
            else:
                pending.append(chunk)

        flush_standalone()
        return folded

    def _split_oversized_text(
        self,
        text: str,
        file_path: str,
        language: str,
        start_line: int,
    ) -> list[ParsedChunk]:
        """Split a single non-semantic node's text into token-bounded pieces.

        Mirrors ``_line_fallback``'s line-packing loop: a lone non-semantic
        child (e.g. a large module-level list literal) can itself exceed
        ``self._max_tokens`` even though it isn't a semantic node eligible
        for the recursive-split path used for oversized semantic nodes
        (``_walk_nodes``, the ``count_tokens(text) > self._max_tokens``
        branch above). Packing it whole into the accumulator would silently
        blow the token budget (R12.2 gap); line-packing it the same way the
        whole-file fallback does keeps every emitted chunk within budget,
        modulo a single physically-indivisible oversized line — the same
        pre-existing limitation ``_line_fallback`` has.
        """
        lines = text.splitlines(keepends=True)
        chunks: list[ParsedChunk] = []
        buf: list[str] = []
        buf_tokens = 0
        buf_start = start_line

        for i, line in enumerate(lines):
            line_tokens = count_tokens(line)
            if buf_tokens + line_tokens > self._max_tokens and buf:
                chunks.append(
                    self._make_chunk(
                        "".join(buf),
                        file_path,
                        language,
                        "accumulated",
                        buf_start,
                        start_line + i - 1,
                    )
                )
                buf.clear()
                buf_tokens = 0
                buf_start = start_line + i

            buf.append(line)
            buf_tokens += line_tokens

        if buf:
            chunks.append(
                self._make_chunk(
                    "".join(buf),
                    file_path,
                    language,
                    "accumulated",
                    buf_start,
                    start_line + len(lines) - 1,
                )
            )

        return chunks

    def _make_chunk(
        self,
        text: str,
        file_path: str,
        language: str,
        node_type: str,
        start_line: int,
        end_line: int,
    ) -> ParsedChunk:
        ctx = f"# {file_path}\n{text}"
        return ParsedChunk(
            text=text,
            contextualized_text=ctx,
            metadata={
                "language": language,
                "node_type": node_type,
                "start_line": start_line,
                "end_line": end_line,
                "file_path": file_path,
            },
            source_type="code",
        )

    def _line_fallback(self, path: Path) -> list[ParsedChunk]:
        """Simple line-based chunking when AST parsing is not available."""
        try:
            text = path.read_text(errors="replace")
        except Exception:
            logger.opt(exception=True).warning("Cannot read {}", path)
            return []

        if not text.strip():
            return []

        lines = text.splitlines(keepends=True)
        chunks: list[ParsedChunk] = []
        buf: list[str] = []
        buf_tokens = 0
        start_line = 0

        for i, line in enumerate(lines):
            line_tokens = count_tokens(line)
            if buf_tokens + line_tokens > self._max_tokens and buf:
                chunk_text = "".join(buf)
                chunks.append(
                    self._make_chunk(
                        chunk_text,
                        str(path),
                        "unknown",
                        "lines",
                        start_line,
                        i - 1,
                    )
                )
                buf.clear()
                buf_tokens = 0
                start_line = i

            buf.append(line)
            buf_tokens += line_tokens

        if buf:
            chunk_text = "".join(buf)
            chunks.append(
                self._make_chunk(
                    chunk_text,
                    str(path),
                    "unknown",
                    "lines",
                    start_line,
                    len(lines) - 1,
                )
            )

        return chunks
