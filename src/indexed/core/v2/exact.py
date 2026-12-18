"""Model-free typed literal discovery and passage evidence for v2 search."""

from __future__ import annotations

import errno
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from indexed.core.result_identity import display_path, is_identity_text
from indexed.core.source_metadata import source_metadata
from indexed.protocols.models import JIRA_DESCRIPTION_MARKER
from indexed.utils.provenance import embedding_text

Kind = Literal["version", "issue", "error", "symbol"]


@dataclass(frozen=True)
class ExactTerm:
    kind: Kind
    value: str
    url: str | None = None


@dataclass(frozen=True)
class ExactQuery:
    terms: tuple[ExactTerm, ...]
    legacy_query: str
    version_packages: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class PassageEvidence:
    matched: frozenset[ExactTerm]
    supported: frozenset[ExactTerm]
    defining: frozenset[ExactTerm]
    eligible: bool
    defining_releases: frozenset[tuple[str, str]] = frozenset()


_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"
_VERSION = r"[vV]?[0-9]+(?:\.[0-9]+)+(?:-[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)?(?:\+[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)?"
_ISSUE = r"[A-Za-z][A-Za-z0-9]*-[0-9]+"
_REPO = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
_GITHUB_PATH = re.compile(rf"/({_REPO})/(issues|pull)/([0-9]+)")
_JIRA_PATH = re.compile(rf"(?:/[^/]+)*/browse/({_ISSUE})")
_DNS_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_JIRA_AUTHORITY = re.compile(
    rf"(?:\[[a-fA-F0-9:.]+\]|{_DNS_LABEL}(?:\.{_DNS_LABEL})*\.?)(?::[0-9]+)?"
)
_JIRA_PATH_CHARS = re.compile(r"(?:[A-Za-z0-9._~/-]|%[0-9A-Fa-f]{2})*")
_JIRA_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._~-]*")
_JIRA_PLACEHOLDER = re.compile(
    r"(?:n/?a|none|nil|tbd|todo|pending|description|no description(?: provided)?|"
    r"to be (?:added|determined|updated)|not applicable)",
    re.I,
)
_JIRA_INCIDENTAL = re.compile(
    r"^\s*(?:[#>]|(?:assert|see|history|previous(?:ly)?|refer(?:ence)?|backlink)\b"
    r"|(?:from\s+[\w.]+\s+import\s+|import\s+[\w.]+(?:\s+as\s+\w+)?\s*$))",
    re.I,
)
_JIRA_INLINE_REFERENCE = re.compile(
    r"!?\[[^\]\n]*\]\([^\n)]*\)|!?\[[^\]\n]*\]\[[^\]\n]*\]|\[\[[^\]\n]*\]\]"
    r"|\[[^\]|\n]+\|[^\]\n]+\]|\[[~^#][^\]\n]+\]"
    r"|(?is:<a\b[^>]*>.*?</a>|<blockquote\b[^>]*>.*?</blockquote>)"
    r"|(?i:https?://)\S+|\x22[^\x22\n]+\x22|“[^”\n]+”|(?<!\w)'[^'\n]+'(?!\w)"
)
_JIRA_REFERENCE_WORDS = re.compile(
    r"\b(?:also|and|for|issues?|keys?|link(?:ed|s)?|mentions?|of|or|references?|related|tickets?)\b",
    re.I,
)
_SYMBOL = re.compile(rf"{_IDENTIFIER}(?:(?:\.|::){_IDENTIFIER})*")
_NAMESPACE = r"(?i:HTTP[ \t:-]+[0-9]{3}|SQLSTATE[ \t:-]+[A-Za-z0-9]{5})"
_LITERAL = re.compile(
    rf"(?<![\w./+#-])(?<!::)(?:"
    rf"(?P<url>(?i:https?)://(?:\[[A-Fa-f0-9:.]+\])?[^\s<>()\[\]{{}}`'\"]+)|"
    rf"(?P<repo>{_REPO}\#[0-9]+)|(?P<short>\#[0-9]+)|"
    rf"(?P<namespace>{_NAMESPACE})|(?P<version>{_VERSION})|"
    rf"(?P<word>{_ISSUE}|{_SYMBOL.pattern}|[0-9]+)"
    rf")(?![\w]|(?:[./+#-]|::)[\w./+#-])"
)
_QUOTE = re.compile(r"`([^`\n]+)`|\"([^\"\n]+)\"|'([^'\n]+)'")
_RELEASE = re.compile(
    r"\b(?:release|released|version|package|build|upgrade|downgrade|changelog|"
    r"python|node(?:\.js)?|compatibility|published|ships?|changed in)\b",
    re.I,
)
_PACKAGE = r"[A-Za-z][A-Za-z0-9._-]*"
_VERSION_OWNER_PREFIX = re.compile(
    rf"(?<![\w./-])({_PACKAGE})(?:[ \t]+(?:version|release|released))?"
    r"(?:[ \t]+|[ \t]*(?::|[<>=~!]=|[<>])[ \t]*)[`'\"]?$",
    re.I,
)
_VERSION_OWNER_SUFFIX = re.compile(
    rf"^[`'\"]?[ \t]+release[ \t]+notes[ \t]+for[ \t]+({_PACKAGE})",
    re.I,
)
_GENERIC_VERSION_WORDS = frozenset(
    "a about against and at build builds by change changed changes changelog compare "
    "display downgrade fetch find for from get in is latest list locate new notes of "
    "on or package patch release released releases runtime search show since supports "
    "support tell the to until update upgrade version versions was what when where "
    "which with".split()
)
_RELEASE_FILENAME = re.compile(rf"({_PACKAGE}?)[-_]({_VERSION})", re.I)
_RELEASE_EXT = re.compile(r"\.(?:md|rst|txt|json|ya?ml|toml|py)$", re.I)


_CONSTRAINT = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*\s*(?:[<>=~!]=|[<>])\s*$")
_ISSUE_CUE = re.compile(
    r"\b(?:issue|ticket|bug|PR|pull request|resolution)(?:\s+(?:key|number|of|for))?\s*$",
    re.I,
)
_ERROR_CUE = re.compile(
    r"\b(?:error|status|fault|diagnostic|exception|failure)(?:\s+code)?\s*[:=]?\s*(?:[`'\"([])?\s*$",
    re.I,
)
_ERROR_AFTER = re.compile(
    r"^\s*[`'\"]?\s*(?:means?|indicates?|occurs?|is (?:an? )?(?:error|failure)|error\b)",
    re.I,
)
_NUMERIC_ERROR_AFTER = re.compile(
    r"^\s*[`'\"]?\s*(?:error|status)\s*(?:[.,!?]|$|\b(?:means?|indicates?|occurs?)\b)",
    re.I,
)
_NAMED_ERROR = re.compile(r"(?i:E[0-9]{3,}|ERR_[A-Z0-9_]+|[A-Z]{2,}-?[0-9]{2,})")
_ERRNO = frozenset(errno.errorcode.values())
_SYMBOL_CUE = re.compile(
    r"\b(?:class|def|function|fn|func|struct|interface|enum|trait|method|symbol|variable|constant)\s*$",
    re.I,
)
_PROSE_AFTER_SYMBOL_CUE = frozenset(
    {"defined", "declared", "implemented", "does", "is", "was"}
)
_DECLARATION = re.compile(
    r"\b(?:def|class|function|fn|func|struct|interface|enum|trait|type)\s+$"
)
_ASSIGNMENT_KEYWORD = re.compile(r"\b(?:const|let|var)\s+$")
_ASSIGNMENT = re.compile(r"\s*(?::\s*[A-Za-z_][\w.\[\]<>| ]*\s*)?=(?!=|>)")
_INCIDENTAL = re.compile(
    r"^\s*(?:[>\"]|'[^']*'$|(?:assert|from|import|using|require|see|history|previous(?:ly)?|"
    r"refer(?:ence)?|backlink)\b|(?:[-*]|[0-9]+\.)\s+)",
    re.I,
)
_DIAGNOSTIC = re.compile(
    r"\b(?:means?|indicates?|occurs?|reject(?:s|ed)?|fails?|failed|returned?|"
    r"raised?|throws?|caused?|exceeded|denied|detected|retry|duplicate|"
    r"too many|unavailable|quota|timeout|fatal)\b",
    re.I,
)
_DIRECT = re.compile(
    r"\b(?:raises?|throws?|except|catch|returns?|uses?|requires?|calls?|handles?)\b"
)
_BLOCKED_METADATA = (
    "attachment",
    "commentAuthor",
    "commentId",
    "commentUrl",
    "comment_id",
    "comment_url",
)


def _version_owner(
    text: str, start: int, end: int, *, issue_keys: set[str] | None = None
) -> str | None:
    before = text[max(0, start - 80) : start]
    prefix = _VERSION_OWNER_PREFIX.search(before)
    if prefix is not None and re.fullmatch(_ISSUE, prefix[1]):
        lead = before[: prefix.start(1)]
        tail = before[prefix.end(1) :].strip(" \t`'\"")
        if _ISSUE_CUE.search(lead) or (
            issue_keys
            and prefix[1].upper() in issue_keys
            and not tail
            and not re.search(r"\bpackage\s*$", lead, re.I)
        ):
            prefix = None
    suffix = _VERSION_OWNER_SUFFIX.match(text[end : end + 80])
    for match in (prefix, suffix):
        if match is not None:
            package = match[1].casefold().rstrip(".")
            if package not in _GENERIC_VERSION_WORDS:
                return package
    return None


def release_filename_identity(path: str) -> tuple[str, str] | None:
    """Identify a package/version filename for comparison between release siblings."""
    stem = _RELEASE_EXT.sub("", PurePosixPath(path).name)
    match = _RELEASE_FILENAME.fullmatch(stem)
    if match is not None and match[1].casefold() not in _GENERIC_VERSION_WORDS:
        return match[1].casefold(), match[2].removeprefix("v").removeprefix("V")
    return None


def _web_url(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
            and "\\" not in parsed.path
            and "%" not in parsed.path
            and not any(part in {".", ".."} for part in parsed.path.split("/"))
        ):
            return f"{parsed.scheme}://{parsed.netloc.lower()}", parsed.path
    except ValueError:
        pass
    return None


def _jira_web_url(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, str) or re.search(r"[\x00-\x20\x7f?#]", value):
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not _JIRA_AUTHORITY.fullmatch(parsed.netloc)
            or not _JIRA_PATH_CHARS.fullmatch(parsed.path)
        ):
            return None
        port = parsed.port
    except ValueError:
        return None
    # Decode unreserved characters only. Encoded separators and repeated decoding are ambiguous.
    segments = [unquote(segment) for segment in parsed.path.split("/")]
    if (
        any(
            not _JIRA_PATH_SEGMENT.fullmatch(part) or part in {".", ".."}
            for part in segments
        )
        or "" in segments[1:-1]
    ):
        return None
    default_port = 443 if parsed.scheme == "https" else 80
    if port == 0:
        return None
    authority = parsed.netloc.rsplit(":", 1)[0] if port is not None else parsed.netloc
    origin = f"{parsed.scheme}://{authority.lower()}"
    if port is not None and port != default_port:
        origin += f":{port}"
    return origin, "/".join(segments)


def _jira_issue_url(web: tuple[str, str] | None) -> ExactTerm | None:
    if web is not None and (jira := _JIRA_PATH.fullmatch(web[1])):
        key = jira[1].upper()
        return ExactTerm("issue", key, f"{web[0]}{web[1].rsplit('/', 1)[0]}/{key}")
    return None


def _github_issue_url(value: Any) -> ExactTerm | None:
    web = _web_url(value)
    if web is None:
        return None
    origin, path = web
    github = _GITHUB_PATH.fullmatch(path)
    if github:
        repo, kind, number = github.groups()
        repo = repo.lower()
        return ExactTerm(
            "issue", f"{repo}#{number}", f"{origin}/{repo}/{kind}/{number}"
        )
    return None


def _quoted(
    text: str, quotes: tuple[re.Match[str], ...], start: int, end: int
) -> re.Match[str] | None:
    for quote in quotes:
        if quote.start() < start and end < quote.end():
            inside = text[quote.start() + 1 : quote.end() - 1]
            if inside.strip(" \t()[]{}.,!?") == text[start:end]:
                return quote
    return None


def _assignment_cue(before: str, after: str) -> bool:
    return bool(_ASSIGNMENT_KEYWORD.search(before) and _ASSIGNMENT.match(after))


def _interpret_word(
    value: str, before: str, after: str, quoted: bool
) -> ExactTerm | None:
    upper = value.upper()
    issue = re.fullmatch(_ISSUE, value) is not None
    ticket = issue and bool(_ISSUE_CUE.search(before))
    error_cue = bool(_ERROR_CUE.search(before) or _ERROR_AFTER.match(after))
    code = bool(
        _SYMBOL_CUE.search(before)
        or after.lstrip("`'\"").startswith("(")
        or _assignment_cue(before, after)
    )
    named_error = bool(_NAMED_ERROR.fullmatch(value) or upper in _ERRNO)
    if ticket and error_cue or named_error and code and error_cue:
        return None
    if ticket:
        return ExactTerm("issue", upper)
    if value.isascii() and value.isdecimal():
        explicit = _ERROR_CUE.search(before) or _NUMERIC_ERROR_AFTER.match(after)
        return ExactTerm("error", value) if explicit else None
    if (
        named_error
        and not code
        and (
            error_cue
            or upper.startswith("ERR_")
            or upper in _ERRNO
            or re.fullmatch(r"E[0-9]{3,}", upper)
            or not issue
            and value == upper
        )
    ):
        return ExactTerm("error", upper)
    if issue:
        return ExactTerm("issue", upper)
    if _SYMBOL.fullmatch(value) and (
        quoted
        or (code and value not in _PROSE_AFTER_SYMBOL_CUE)
        or "." in value
        or "::" in value
        or "_" in value
        or re.search(r"[a-z0-9][A-Z]", value)
    ):
        return ExactTerm("symbol", value)
    return None


def _interpret(
    value: str,
    group: str,
    before: str,
    after: str,
    quoted: bool,
    *,
    discovery: bool,
) -> ExactTerm | None:
    if group == "url":
        jira = _jira_issue_url(_jira_web_url(value.rstrip(".,;!")))
        if jira is not None or not value.startswith(("http://", "https://")):
            return jira
        if "://[" not in value:
            return _github_issue_url(value.rstrip(".,;!?"))
        return None
    if group == "repo":
        return ExactTerm("issue", value.lower())
    if group == "short":
        return ExactTerm("issue", value) if _ISSUE_CUE.search(before) else None
    if group == "namespace":
        namespace, number = re.split(r"[ \t:-]+", value.upper(), maxsplit=1)
        if re.fullmatch(_ISSUE, value) and _ISSUE_CUE.search(before):
            if _ERROR_AFTER.match(after):
                return None
            return ExactTerm("issue", value.upper())
        return ExactTerm("error", f"{namespace} {number}")
    if group == "version":
        if (
            discovery
            or value[0] in "vV"
            or quoted
            or _RELEASE.search(before + after)
            or _CONSTRAINT.search(before)
        ):
            return ExactTerm("version", value.removeprefix("v").removeprefix("V"))
        return None
    return _interpret_word(value, before, after, quoted)


def _occurrences(
    text: str, *, discovery: bool = False
) -> Iterator[tuple[ExactTerm | None, re.Match[str] | None, int, int]]:
    quotes = tuple(_QUOTE.finditer(text))
    for match in _LITERAL.finditer(text):
        start, end = match.span()
        quote = _quoted(text, quotes, start, end)
        before = text[max(0, start - 100) : start].rstrip("`'\"")
        after = text[end : end + 100]
        term = _interpret(
            match[0],
            match.lastgroup or "",
            before,
            after,
            quote is not None,
            discovery=discovery,
        )
        if term is not None or (
            quote is not None
            and not discovery
            and _interpret(
                match[0], match.lastgroup or "", "", "", True, discovery=False
            )
            is not None
        ):
            yield term, quote, start, end


def extract_query(query: str) -> ExactQuery:
    """Parse distinct terms in query order and mask backticks used by typed literals."""
    terms: dict[ExactTerm, None] = {}
    typed_quotes: set[tuple[int, int]] = set()
    version_packages: dict[tuple[str, str], None] = {}
    issue_keys: set[str] = set()
    for term, quote, start, end in _occurrences(query):
        if term is not None:
            terms[term] = None
            if term.kind == "issue":
                issue_keys.add(term.value)
            if term.kind == "version" and (
                package := _version_owner(query, start, end, issue_keys=issue_keys)
            ):
                version_packages[(package, term.value)] = None
        if quote is not None and quote[0].startswith("`"):
            typed_quotes.add(quote.span())
    legacy = query
    for start, end in sorted(typed_quotes, reverse=True):
        legacy = legacy[:start] + " " * (end - start) + legacy[end:]
    return ExactQuery(tuple(terms), legacy, tuple(version_packages))


def _trusted_github_origin(origin: str, reader: Mapping[str, Any]) -> bool:
    configured = source_metadata(reader)["source_url"]
    if configured is None:
        return origin == "https://github.com"
    base = _web_url(configured)
    if base is None:
        return False
    if base[0] == "https://api.github.com":
        return origin == "https://github.com"
    return origin == base[0]


def _issue_identity(
    metadata: dict[str, Any],
    reader: Mapping[str, Any],
) -> ExactTerm | None:
    url = metadata.get("url")
    source_id = metadata.get("source_id")
    if not isinstance(source_id, str):
        return None
    reader_type = reader.get("type")
    if reader_type in ("jira", "jiraCloud"):
        jira_url = _jira_web_url(url)
        base = _jira_web_url(reader.get("baseUrl"))
        identity = _jira_issue_url(jira_url)
        if (
            jira_url is not None
            and base is not None
            and identity is not None
            and jira_url[0] == base[0]
            and jira_url[1].rsplit("/browse/", 1)[0] == base[1].removesuffix("/")
            and re.fullmatch(_ISSUE, source_id)
            and source_id.upper() == identity.value
        ):
            return identity
        return None
    if reader_type != "github":
        return None
    parsed = _web_url(url)
    identity = _github_issue_url(url)
    if parsed is None or identity is None:
        return None
    if (
        source_id.lower() == identity.value
        and _trusted_github_origin(parsed[0], reader)
        and metadata.get("sourceId", source_id) == source_id
        and metadata.get("sourceUrl", url) == url
    ):
        return identity
    return None


def _jira_primary_text(text: str) -> str:
    lines: list[str] = []
    for line in _JIRA_INLINE_REFERENCE.sub(" ", text).splitlines():
        line = re.sub(r"^\s*(?:[-*+]\s+|[0-9]+[.)]\s+)", "", line).strip()
        if _JIRA_INCIDENTAL.match(line):
            continue
        bare = line.strip(" \t.,:;!?`*_-")
        if _JIRA_PLACEHOLDER.fullmatch(bare) or re.fullmatch(r"@[\w.-]+", bare):
            continue
        # A list of issue keys and relationship labels carries identity alone.
        remainder = re.sub(rf"\b{_ISSUE}\b", "", bare)
        if remainder != bare:
            remainder = _JIRA_REFERENCE_WORDS.sub("", remainder)
        if sum(char.isalpha() for char in remainder) >= 2:
            lines.append(line)
    return "\n".join(lines)


def _issue_passage(text: str, identity: ExactTerm, metadata: dict[str, Any]) -> str:
    if any(key in metadata for key in _BLOCKED_METADATA):
        return ""
    ordinal = metadata.get("chunk_number")
    if type(ordinal) is not int or ordinal < 0:
        return ""
    if "#" not in identity.value:
        if ordinal == 0:
            summary = re.fullmatch(
                rf"{re.escape(identity.value)} : ([^\r\n]+)", text.strip(), re.I
            )
            text = summary[1] if summary else ""
        elif metadata.get(JIRA_DESCRIPTION_MARKER) is not True:
            return ""
        return _jira_primary_text(text)
    if ordinal == 0:
        first = text.split("\n", 1)[0]
        return first.removeprefix("# ") if first.startswith("# ") else ""
    return "" if re.match(r"^\s*Comment by\b", text, re.I) else text


def _package_module(path: str | None, reader: Mapping[str, Any]) -> str | None:
    if not path or "\\" in path:
        return None
    file = PurePosixPath(path)
    if file.is_absolute():
        base = source_metadata(reader)["source_path"]
        if not base or not file.is_relative_to(base):
            return None
        file = file.relative_to(base)
    if file.suffix != ".py" or ".." in file.parts:
        return None
    pieces = list(file.with_suffix("").parts)
    if pieces and pieces[0] == "src":
        pieces.pop(0)
    if pieces and pieces[-1] == "__init__":
        pieces.pop()
    return (
        ".".join(pieces)
        if pieces and all(re.fullmatch(_IDENTIFIER, p) for p in pieces)
        else None
    )


def _same(target: ExactTerm, occurrence: ExactTerm, module: str | None = None) -> bool:
    if target.kind != occurrence.kind:
        return False
    if target.url is not None:
        return target.url == occurrence.url
    if target.value == occurrence.value:
        return True
    if target.kind == "issue":
        return target.value.startswith("#") and occurrence.value.endswith(target.value)
    if target.kind == "symbol":
        if "." not in target.value and "::" not in target.value:
            return re.split(r"\.|::", occurrence.value)[-1] == target.value
        return (
            module is not None
            and re.fullmatch(_IDENTIFIER, occurrence.value) is not None
            and target.value == f"{module}.{occurrence.value}"
        )
    return False


def _assertion(line: str, start: int, end: int) -> str:
    # Preserve identifier dots while bounding the evidence to a local sentence.
    before = re.split(r"[.!?;]\s+", line[:start])[-1][-150:]
    after = re.split(r"[.!?;](?:\s+|$)", line[end:], maxsplit=1)[0][:150]
    return before + line[start:end] + after


def _signals(
    term: ExactTerm,
    line: str,
    start: int,
    end: int,
    next_line: str,
    diagnostic_heading: bool,
    *,
    jira_primary: bool,
) -> tuple[bool, bool]:
    if not jira_primary and _INCIDENTAL.match(line):
        return False, False
    assertion = _assertion(line, start, end)
    if term.kind == "version":
        if re.search(
            r"\b(?:history|previous(?:ly)?|older|archive|prior)\b", assertion, re.I
        ):
            return False, False
        version_heading = line[start] in "vV" and bool(
            re.fullmatch(r"\s*#{1,6}\s+[`'\"]?", line[:start])
            and re.fullmatch(r"[`'\"]?\s*#*\s*", line[end:])
        )
        release = bool(
            _RELEASE.search(assertion)
            or _CONSTRAINT.search(line[:start])
            or version_heading
        )
        return release, release
    if term.kind == "error":
        local_heading = (
            line.lstrip().startswith("#") and diagnostic_heading and bool(next_line)
        )
        explained = bool(_DIAGNOSTIC.search(assertion) or local_heading)
        return explained, explained
    if term.kind == "symbol":
        if line.lstrip().startswith(("#", "//")):
            return False, False
        after = line[end:].lstrip()
        defining = _assignment_cue(line[:start], after) or bool(
            _DECLARATION.search(line[:start]) and re.match(r"\(|[:={<]|\s*$", after)
        )
        if not defining and "::" in term.value:
            defining = bool(
                re.fullmatch(
                    r"\s*(?:(?:static|inline|virtual|constexpr)\s+)?[\w:*&<>]+\s+",
                    line[:start],
                )
                and re.match(r"\([^)]*\)\s*(?:const\s*)?\{", after)
            )
        invoked = bool(
            after.startswith("(")
            and not re.search(r"\b(?:test|mock|example)[_ ]", line, re.I)
        )
        return defining or invoked or bool(_DIRECT.search(assertion)), defining
    return False, False


def _filename_terms(path: str | None) -> Iterator[ExactTerm]:
    if path:
        name = PurePosixPath(path).name
        name = _RELEASE_EXT.sub("", name)
        name = re.sub(r"(?<=[A-Za-z])[-_](?=[vV]?[0-9]+\.[0-9])", " ", name)
        for term, _, _, _ in _occurrences(name, discovery=True):
            if term is not None:
                yield term


def classify_passage(
    query: ExactQuery,
    text: str,
    metadata: dict[str, Any],
    reader: Mapping[str, Any] | None = None,
) -> PassageEvidence:
    """Return lookup matches and same-passage support using existing store fields."""
    reader = reader or {}
    path = display_path(
        metadata.get("file_path") or metadata.get("path"), metadata.get("url")
    )
    matched: set[ExactTerm] = set()
    supported: set[ExactTerm] = set()
    defining: set[ExactTerm] = set()
    named_versions: dict[str, set[str]] = {}
    for package, version in query.version_packages:
        named_versions.setdefault(version, set()).add(package)
    defining_releases: set[tuple[str, str]] = set()
    jira_passage = ""
    text = embedding_text(text, metadata)
    if is_identity_text(
        text, document_id=metadata.get("source_id"), path=path, url=metadata.get("url")
    ):
        text = ""
    if identity := _issue_identity(metadata, reader):
        if "#" not in identity.value and metadata.get(JIRA_DESCRIPTION_MARKER) is True:
            headings = metadata.get("headings")
            first, _, body = text.partition("\n")
            if (
                isinstance(headings, (list, tuple))
                and all(isinstance(heading, str) for heading in headings)
                and first == " > ".join(headings)
            ):
                text = body
        for target in query.terms:
            if _same(target, identity):
                matched.add(target)
                primary = _issue_passage(text, identity, metadata)
                if primary and (
                    "#" not in identity.value
                    or re.search(r"[A-Za-z]{2,}", primary)
                    and not _INCIDENTAL.match(primary)
                    and not is_identity_text(
                        primary, document_id=identity.value, url=identity.url
                    )
                ):
                    supported.add(target)
                    defining.add(target)
                    if "#" not in identity.value:
                        jira_passage = primary
        if jira_passage:
            text = jira_passage
        # GitHub's generated state line is metadata rather than passage evidence.
        if "#" in identity.value and metadata.get("chunk_number") == 0:
            text = _issue_passage(text, identity, metadata)

    for occurrence in _filename_terms(path):
        matched.update(target for target in query.terms if _same(target, occurrence))
    source_id = metadata.get("source_id")
    module_path = (
        source_id
        if reader.get("type") == "localFiles" and isinstance(source_id, str)
        else path
    )
    module = _package_module(module_path, reader)
    lines = text.splitlines()
    diagnostic_heading = False
    for index, line in enumerate(lines):
        if re.match(r"^# ", line):
            diagnostic_heading = bool(
                re.search(r"\b(?:diagnostics?|errors?|faults?)\b", line, re.I)
            )
        next_line = next(
            (
                candidate.strip()
                for candidate in lines[index + 1 : index + 3]
                if candidate.strip()
            ),
            "",
        )
        for occurrence, _, start, end in _occurrences(line, discovery=True):
            if occurrence is None:
                continue
            if (
                occurrence.kind == "issue"
                and diagnostic_heading
                and _NAMED_ERROR.fullmatch(occurrence.value)
                and line.lstrip().startswith("##")
            ):
                occurrence = ExactTerm("error", occurrence.value)
            direct, defines = _signals(
                occurrence,
                line,
                start,
                end,
                next_line,
                diagnostic_heading,
                jira_primary=bool(jira_passage),
            )
            for target in query.terms:
                if not _same(
                    target,
                    occurrence,
                    module if defines and line == line.lstrip() else None,
                ):
                    continue
                if (
                    occurrence.kind == "version"
                    and not direct
                    and line[start] not in "vV"
                ):
                    continue
                matched.add(target)
                if occurrence.kind == "version":
                    package = _version_owner(line, start, end)
                    expected_packages = named_versions.get(target.value)
                    if (
                        expected_packages is not None
                        and package not in expected_packages
                    ):
                        continue
                    if defines and package is not None:
                        defining_releases.add((package, target.value))
                if direct:
                    supported.add(target)
                if defines:
                    defining.add(target)
    return PassageEvidence(
        frozenset(matched),
        frozenset(supported),
        frozenset(defining),
        bool(defining)
        and supported.issuperset(query.terms)
        and defining_releases.issuperset(query.version_packages),
        frozenset(defining_releases),
    )
