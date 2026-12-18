"""Model-free tables for Task 2 requirements R1 and R2."""

import pytest

from indexed.core.v2.exact import classify_passage, extract_query
from indexed.core.v2.lexical import quoted_identifiers


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("(V0.3.2). v0.3.2", [("version", "0.3.2")]),
        (
            "'0.3.20' v0.3.2.1 v0.3.2-rc.1+cpu",
            [
                ("version", "0.3.20"),
                ("version", "0.3.2.1"),
                ("version", "0.3.2-rc.1+cpu"),
            ],
        ),
        ("v0.3.2.abc 429 3.11 latency 2026.12.16 192.168.0.1", []),
        ("Python 3.11 compatibility", [("version", "3.11")]),
        ("What changed in Courier 2.8.4+cpu?", [("version", "2.8.4+cpu")]),
        ("What caused (sync-127)?", [("issue", "SYNC-127")]),
        ("v0.3.2端 éE11000 E11000４ αSYNC-127 FooBarβ", []),
        (
            "(sync-127). Acme/Rivet#127 issue #81 #92",
            [
                ("issue", "SYNC-127"),
                ("issue", "acme/rivet#127"),
                ("issue", "#81"),
            ],
        ),
        (
            "HTTP-429 HTTP 429 SQLSTATE:23505",
            [
                ("error", "HTTP 429"),
                ("error", "SQLSTATE 23505"),
            ],
        ),
        ("ticket HTTP-429", [("issue", "HTTP-429")]),
        ("ticket HTTP-429 error", []),
        ("429 means", []),
        ("ERR_CONNECTION_RESET", [("error", "ERR_CONNECTION_RESET")]),
        ("implement ERR_CONNECTION_RESET()", [("symbol", "ERR_CONNECTION_RESET")]),
        ("socket.ERR_CONNECTION_RESET", [("symbol", "socket.ERR_CONNECTION_RESET")]),
        (
            "Show TokenRing::rotate() and `retryBudget`.",
            [
                ("symbol", "TokenRing::rotate"),
                ("symbol", "retryBudget"),
            ],
        ),
        ("pkg.module.RetryBudget. unrelated", [("symbol", "pkg.module.RetryBudget")]),
    ],
)
def test_extract_maximal_typed_literals(query, expected):
    assert [(term.kind, term.value) for term in extract_query(query).terms] == expected


def test_typed_quotes_leave_legacy_substring_scoring_before_lowercasing():
    query = extract_query("Find `MissingSymbol`, `0.3.2`, and `generic phrase`.")
    assert quoted_identifiers(query.legacy_query) == ("generic phrase",)


@pytest.mark.parametrize(
    ("query", "passage", "metadata", "detected", "eligible"),
    [
        ("v0.3.2", "# Rivet v0.3.2 release", {}, True, True),
        ("v0.3.2", "version = '0.3.2'", {}, True, True),
        ("v0.3.2", "rivet>=0.3.2", {}, True, True),
        ("v0.3.2", "History: v0.3.2, v0.3.3", {}, True, False),
        ("v0.3.2", '"Release v0.3.2 fixed it."', {}, True, False),
        ("v0.3.2", "The 0.3.2 average latency", {}, False, False),
        ("Python 3.11", "We support Python 3.11.8.", {}, False, False),
        ("v0.3.2", "Release v0.3.20, v0.3.2.1, and v0.3.2-rc.1.", {}, False, False),
        (
            "v0.3.2",
            "# /rivet/release-v0.3.2.md\nDeployment rules",
            {
                "file_path": "/rivet/release-v0.3.2.md",
            },
            True,
            False,
        ),
        ("HTTP-429", "HTTP 429 means quota exhaustion.", {}, True, True),
        ("HTTP-429", "Device error code 429 means quota exhaustion.", {}, False, False),
        ("HTTP-429", "There are 429 errors.", {}, False, False),
        ("SQLSTATE 23505", "HTTP 23505 means failed.", {}, False, False),
        ("E11000", "E110000 means duplicate document key.", {}, False, False),
        ("E11000", "E11000 means duplicate document key.", {}, True, True),
        ("ERR_CONNECTION_RESET", "def ERR_CONNECTION_RESET(): pass", {}, False, False),
        ("RetryBudget", "from orbit.retry import RetryBudget", {}, True, False),
        ("RetryBudget", "client.RetryBudget()", {}, True, False),
        ("RetryBudget", "class RetryBudget:\n    pass", {}, True, True),
        (
            "orbit.retry.RetryBudget",
            "class RetryBudget:\n    pass",
            {
                "file_path": "/checkout/orbit/retry.py",
            },
            False,
            False,
        ),
        (
            "orbit.retry.RetryBudget",
            "class RetryBudget:\n    pass",
            {
                "file_path": "orbit/retry.py",
            },
            True,
            True,
        ),
        (
            "orbit.retry.RetryBudget",
            "def other.orbit.retry.RetryBudget():",
            {},
            False,
            False,
        ),
        ("orbit.retry.RetryBudget", "def orbit.retry.retryBudget():", {}, False, False),
        ("RetryBudget RetryBudget", "class RetryBudget:\n    pass", {}, True, True),
        (
            "Where does `resolve_manifest` raise `ManifestError`?",
            "def resolve_manifest():\n    raise ManifestError('bad input')",
            {},
            True,
            True,
        ),
        (
            "Where does `resolve_manifest` raise `ManifestError`?",
            "def resolve_manifest():\n    pass",
            {},
            True,
            False,
        ),
        (
            "Where does `resolve_manifest` raise `ManifestError`?",
            "def resolve_manifest():\n    pass\n\n# See ManifestError",
            {},
            True,
            False,
        ),
    ],
)
def test_passage_requires_exact_direct_support(
    query, passage, metadata, detected, eligible
):
    evidence = classify_passage(extract_query(query), passage, metadata)
    assert bool(evidence.matched) is detected
    assert evidence.eligible is eligible


@pytest.mark.parametrize(
    ("query", "url", "source_id", "ordinal", "text", "extra", "reader", "eligible"),
    [
        (
            "SYNC-127",
            "https://jira.example/browse/SYNC-127",
            "SYNC-127",
            0,
            "SYNC-127 : Renew expired leases",
            {},
            {"type": "jiraCloud", "baseUrl": "https://jira.example"},
            True,
        ),
        (
            "SYNC-127",
            "https://other.example/browse/SYNC-127",
            "SYNC-127",
            0,
            "SYNC-127 : Renew expired leases",
            {},
            {"type": "jira", "baseUrl": "https://jira.example"},
            False,
        ),
        (
            "https://jira.example/browse/SYNC-127",
            "https://other.example/browse/SYNC-127",
            "SYNC-127",
            0,
            "SYNC-127 : Renew expired leases",
            {},
            {"type": "jira", "baseUrl": "https://jira.example"},
            False,
        ),
        (
            "SYNC-127",
            "https://jira.example/browse/SYNC-127",
            "SYNC-127",
            0,
            "SYNC-127 : Renew expired leases",
            {},
            {"type": "localFiles"},
            False,
        ),
        (
            "SYNC-127",
            "https://jira.example/browse/SYNC-127",
            "SYNC-127",
            1,
            "SYNC-127 : Renew expired leases",
            {},
            {"type": "jira", "baseUrl": "https://jira.example"},
            False,
        ),
        (
            "SYNC-127",
            "https://jira.example/browse/SYNC-127",
            "SYNC-127",
            0,
            "SYNC-127 : Renew expired leases",
            {"attachment": "summary.md"},
            {"type": "jira", "baseUrl": "https://jira.example"},
            False,
        ),
        (
            "SYNC-127",
            "https://jira.example/browse/SYNC-127",
            "SYNC-127",
            0,
            "SYNC-127 : Renew expired leases",
            {"commentId": "19"},
            {"type": "jira", "baseUrl": "https://jira.example"},
            False,
        ),
        (
            "SYNC-127",
            "https://jira.example/browse/SYNC-127",
            "SYNC-127",
            0,
            "SYNC-127 :",
            {},
            {"type": "jira", "baseUrl": "https://jira.example"},
            False,
        ),
        (
            "org/repo#127",
            "https://github.com/org/repo/issues/127",
            "org/repo#127",
            0,
            "# Renew expired leases\n\nState: CLOSED | Labels: none | Author: bot",
            {},
            {"type": "github"},
            True,
        ),
        (
            "org/repo#127",
            "https://github.com/org/repo/issue/127",
            "org/repo#127",
            1,
            "Renew expired leases",
            {},
            {"type": "github"},
            False,
        ),
        (
            "org/repo#127",
            "https://github.com/org/other/issues/127",
            "org/other#127",
            1,
            "Renew expired leases",
            {},
            {"type": "github"},
            False,
        ),
        (
            "org/repo#127",
            "https://github.com/org/repo/issues/127",
            "org/repo#127",
            1,
            "Renew expired leases",
            {"commentUrl": "https://github.com/comment"},
            {"type": "github"},
            False,
        ),
        (
            "org/repo#127",
            "https://github.com/org/repo/issues/127",
            "org/repo#127",
            0,
            "# \n\nState: CLOSED | Labels: org/repo#127 | Author: bot",
            {},
            {"type": "github"},
            False,
        ),
        (
            "issue #127",
            "https://git.example/org/repo/issues/127",
            "org/repo#127",
            1,
            "Renew expired leases.",
            {},
            {"type": "github", "graphqlUrl": "https://git.example/api/graphql"},
            True,
        ),
        (
            "https://github.com/org/repo/issues/127",
            "https://git.example/org/repo/issues/127",
            "org/repo#127",
            1,
            "Renew expired leases.",
            {},
            {"type": "github", "graphqlUrl": "https://git.example/api/graphql"},
            False,
        ),
    ],
)
def test_issue_proof_uses_canonical_primary_passages(
    query,
    url,
    source_id,
    ordinal,
    text,
    extra,
    reader,
    eligible,
):
    metadata = {**extra, "url": url, "source_id": source_id, "chunk_number": ordinal}
    assert (
        classify_passage(extract_query(query), text, metadata, reader).eligible
        is eligible
    )


def test_legacy_phrase_and_missing_typed_symbol_are_separate():
    query = extract_query("Find `MissingSymbol` and `generic-token`.")
    assert quoted_identifiers(query.legacy_query) == ("generic-token",)
    assert not classify_passage(
        query, "MissingSymbolExtra and generic-token", {}
    ).matched


@pytest.mark.parametrize(
    ("path", "eligible"), [("orbit/retry.py", True), ("vendor/retry.py", False)]
)
def test_python_qualification_uses_file_reader_relative_source_id(path, eligible):
    evidence = classify_passage(
        extract_query("orbit.retry.RetryBudget"),
        f"# /checkout/{path}\nclass RetryBudget:\n    pass",
        {"file_path": f"/checkout/{path}", "source_id": path},
        {"type": "localFiles"},
    )
    assert evidence.eligible is eligible


@pytest.mark.parametrize(
    ("query", "passage"),
    [
        (
            "What does TLS-712 mean?",
            "# Operations diagnostics\n\n## TLS-712\n\nThe gateway rejected the certificate.",
        ),
        (
            "TokenRing::rotate()",
            "void TokenRing::rotate() {\n  rotate_expired_shards();\n}",
        ),
        ("Where is the RetryBudget class defined?", "class RetryBudget:\n    pass"),
    ],
)
def test_defining_passages_in_normal_query_forms(query, passage):
    assert classify_passage(extract_query(query), passage, {}).eligible


def test_a_matching_issue_url_needs_more_than_identity_text():
    query = extract_query("org/repo#127")
    assert not classify_passage(
        query,
        "# org/repo#127\n\nState: OPEN | Labels: none | Author: bot",
        {
            "url": "https://github.com/org/repo/issues/127",
            "source_id": "org/repo#127",
            "chunk_number": 0,
        },
        {"type": "github"},
    ).eligible


def test_ambiguous_typed_quote_does_not_get_substring_credit():
    query = extract_query("ticket `HTTP-429` error")
    assert not query.terms
    assert not quoted_identifiers(query.legacy_query)


def test_release_heading_and_measurement_have_different_evidence():
    assert classify_passage(extract_query("v0.3.2"), "## v0.3.2", {}).eligible
    assert not classify_passage(
        extract_query("v3.11"), "latency = 3.11 ms", {}
    ).eligible


def test_a_method_declaration_cannot_prove_module_level_qualification():
    query = extract_query("pkg.FooBar")
    assert not classify_passage(
        query, "class A:\n    def FooBar(self): pass", {"file_path": "pkg.py"}
    ).eligible


def test_explicit_code_namespace_matches_a_constant_declaration():
    query = extract_query("ERR_CONNECTION_RESET()")
    assert classify_passage(query, "const ERR_CONNECTION_RESET = 1", {}).eligible


@pytest.mark.parametrize(
    ("query", "passage"),
    [
        ("HTTP 429", 'assert response == "HTTP 429 too many requests"'),
        ("error 429", "There were 429 error events detected"),
    ],
)
def test_incidental_error_occurrences_cannot_establish_diagnosis(query, passage):
    assert not classify_passage(extract_query(query), passage, {}).eligible


def test_trailing_error_cue_can_query_and_define_a_numeric_error():
    query = extract_query("What does the 429 error mean?")
    assert [(term.kind, term.value) for term in query.terms] == [("error", "429")]
    assert classify_passage(query, "429 error means quota exceeded.", {}).eligible


def test_prose_let_does_not_create_a_symbol_term():
    query = extract_query("Let me know what HTTP 429 means")
    assert [(term.kind, term.value) for term in query.terms] == [("error", "HTTP 429")]


@pytest.mark.parametrize("keyword", ["const", "let", "var"])
def test_assignment_keyword_and_syntax_create_a_symbol_term(keyword):
    query = extract_query(f"{keyword} threshold = 1")
    assert [(term.kind, term.value) for term in query.terms] == [
        ("symbol", "threshold")
    ]
    assert classify_passage(query, f"{keyword} threshold = 1", {}).eligible


@pytest.mark.parametrize(
    ("query", "passage", "eligible"),
    [
        ("Rivet v1.7.2 release notes", "# Other v1.7.2 release notes", False),
        ("What changed in Courier 2.8.4+cpu?", "# Rivet 2.8.4+cpu release", False),
        ("Rivet v1.7.2 release notes", "# Rivet 1.7.2 release notes", True),
        ("What changed in Courier 2.8.4+cpu?", "# Courier 2.8.4+cpu release", True),
        ("Rivet v1.7.2 release notes", "# Rivet v1.7.1; Other v1.7.2 release", False),
        ("Rivet v1.7.2 release notes", "# Other v1.7.1; Rivet v1.7.2 release", True),
        ("Rivet v1.7.2 release notes", "# Other v1.7.2 release\n## v1.7.2", False),
        ("Orbit Python 3.11 compatibility", "Supported runtime: Python 3.11.", True),
        ("What changed in v1.7.2?", "## v1.7.2", True),
        ("Upgrade v1.7.2", "## v1.7.2", True),
        ("New in v1.7.2", "## v1.7.2", True),
        (
            "Compare Rivet v1.7.2 with Other v1.7.2",
            "# Rivet v1.7.2 release\n# Other v1.7.2 release",
            True,
        ),
    ],
)
def test_named_versions_require_the_package_in_local_defining_text(
    query, passage, eligible
):
    evidence = classify_passage(
        extract_query(query), passage, {"file_path": "/docs/rivet-v1.7.2.md"}
    )
    assert evidence.matched
    assert evidence.eligible is eligible
    if not eligible:
        assert not evidence.defining


def test_same_version_requested_for_two_packages_requires_both_bindings():
    query = extract_query("Compare Rivet v1.7.2 with Other v1.7.2")
    evidence = classify_passage(query, "# Rivet v1.7.2 release", {})
    assert evidence.defining_releases == {("rivet", "1.7.2")}
    assert not evidence.eligible


@pytest.mark.parametrize("query", ["Show v1.7.2 release notes", "Find v1.7.2"])
def test_search_verbs_do_not_name_a_package(query):
    assert classify_passage(extract_query(query), "## v1.7.2", {}).eligible


@pytest.mark.parametrize(
    "query",
    [
        "Rivet: v1.7.2 release notes",
        "Rivet released v1.7.2",
        "v1.7.2 release notes for Rivet",
    ],
)
def test_explicit_release_phrase_links_its_package_to_its_version(query):
    exact = extract_query(query)
    assert classify_passage(exact, "# Rivet v1.7.2 release", {}).eligible
    assert not classify_passage(exact, "# Courier v1.7.2 release", {}).eligible
    assert classify_passage(exact, "# Rivet: v1.7.2 release", {}).eligible


def test_postfix_release_phrase_does_not_bind_another_version():
    query = extract_query("v1.7.2 and v2.4.0 release notes for Rivet")
    assert query.version_packages == (("rivet", "2.4.0"),)


@pytest.mark.parametrize(
    ("base", "url", "query", "source_id", "eligible"),
    [
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            True,
        ),
        (
            "https://TRACKER.test:443/%74eam/",
            "https://tracker.test/team/browse/ops-73",
            "https://tracker.test:443/%74eam/browse/OPS-73",
            "OPS-73",
            True,
        ),
        (
            "http://tracker.test:8080/team",
            "http://tracker.test:8080/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            True,
        ),
        (None, "https://tracker.test/team/browse/OPS-73", "OPS-73", "OPS-73", False),
        (42, "https://tracker.test/team/browse/OPS-73", "OPS-73", "OPS-73", False),
        (
            "https://tracker.test:bad/team",
            "https://tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test:/team",
            "https://tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://-tracker.test/team",
            "https://-tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/SS-73",
            "SS-73",
            "ß-73",
            False,
        ),
        (
            "https://@tracker.test/team",
            "https://tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team?",
            "https://tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/OPS-73#",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/OPS-73?x=1",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://wrong.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test:444/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "http://tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team2/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/Team/browse/OPS-73",
            "OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/OPS-73",
            "https://tracker.test/team2/browse/OPS-73",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/OPS-73",
            "https://tracker.test/team/browse/OPS-73?",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/OPS-73",
            "OPS-74",
            "OPS-73",
            False,
        ),
        (
            "https://tracker.test/team",
            "https://tracker.test/team/browse/OPS-73",
            "OPS-73",
            "OPS-74",
            False,
        ),
    ],
)
def test_jira_issue_identity_requires_configured_tracker(
    base, url, query, source_id, eligible
):
    evidence = classify_passage(
        extract_query(query),
        f"{source_id} : Correct sorted junction table",
        {"url": url, "source_id": source_id, "chunk_number": 0},
        {"type": "jira", "baseUrl": base, "host": "https://tracker.test/team"},
    )
    assert evidence.eligible is eligible


@pytest.mark.parametrize(
    "path",
    [
        "/team/.",
        "/team/..",
        "/team/%2e",
        "/%2E%2e/team",
        "/team//extra",
        "/team%2fextra",
        "/team%5cextra",
        "/team%252fextra",
        "/team%zz",
        "/te\\am",
    ],
)
def test_jira_rejects_ambiguous_context_even_if_base_and_url_agree(path):
    assert not classify_passage(
        extract_query("OPS-73"),
        "OPS-73 : Correct sorted junction table",
        {
            "url": f"https://tracker.test{path}/browse/OPS-73",
            "source_id": "OPS-73",
            "chunk_number": 0,
        },
        {"type": "jiraCloud", "baseUrl": f"https://tracker.test{path}"},
    ).eligible


@pytest.mark.parametrize(
    ("text", "ordinal", "marker", "extra", "query", "eligible"),
    [
        ("The worker deadlocks while moving a junction.", 2, True, {}, "OPS-73", True),
        (
            "## Junction moves\n\n- Acquire both locks in table order.",
            2,
            True,
            {},
            "OPS-73",
            True,
        ),
        ("再処理すると処理キューが停止する。", 2, True, {}, "OPS-73", True),
        ("The worker deadlocks while moving a junction.", 2, None, {}, "OPS-73", False),
        ("The worker deadlocks while moving a junction.", 2, 1, {}, "OPS-73", False),
        (
            "The worker deadlocks while moving a junction.",
            2,
            "true",
            {},
            "OPS-73",
            False,
        ),
        (
            "The worker deadlocks while moving a junction.",
            2,
            True,
            {"commentId": "7"},
            "OPS-73",
            False,
        ),
        (
            "The worker deadlocks while moving a junction.",
            2,
            True,
            {"attachment": "trace.txt"},
            "OPS-73",
            False,
        ),
        (
            "The worker deadlocks while moving a junction.",
            2,
            True,
            {},
            "OPS-73 and ShiftJunction",
            False,
        ),
        (
            "The worker deadlocks while moving a junction.\n\nclass ShiftJunction: pass",
            2,
            True,
            {},
            "OPS-73 and ShiftJunction",
            True,
        ),
        ("OPS-73 : Correct sorted junction table", 1, None, {}, "OPS-73", False),
        ("OPS-73: Correct sorted junction table", 0, None, {}, "OPS-73", False),
        ("OPS-74 : Correct sorted junction table", 0, None, {}, "OPS-73", False),
        ("OPS-73 : OPS-73", 0, None, {}, "OPS-73", False),
        ("OPS-73", 1, True, {}, "OPS-73", False),
        (
            "Queueing > Retry\nN/A",
            1,
            True,
            {"headings": ["Queueing", "Retry"]},
            "OPS-73",
            False,
        ),
        (
            "Junction moves\nSee ticket OPS-73 for details.",
            1,
            True,
            {"headings": ["Junction moves"]},
            "OPS-73",
            False,
        ),
        ("# Description\n\nN/A", 1, True, {}, "OPS-73", False),
        (
            "[[link]] https://tracker.test/team/browse/OPS-73",
            1,
            True,
            {},
            "OPS-73",
            False,
        ),
        ("## Related\n\nSee ticket OPS-73 for details.", 1, True, {}, "OPS-73", False),
        (
            "> The worker deadlocks while moving a junction.",
            1,
            True,
            {},
            "OPS-73",
            False,
        ),
    ],
)
def test_jira_primary_passage_requires_substantive_authored_content(
    text, ordinal, marker, extra, query, eligible
):
    assert (
        classify_passage(
            extract_query(query),
            text,
            {
                **extra,
                "_jira_primary_description": marker,
                "url": "https://tracker.test/team/browse/OPS-73",
                "source_id": "OPS-73",
                "chunk_number": ordinal,
            },
            {"type": "jiraCloud", "baseUrl": "https://tracker.test/team"},
        ).eligible
        is eligible
    )


@pytest.mark.parametrize(
    ("text", "query", "eligible"),
    [
        (
            "The importer retries indefinitely.\n"
            "[ERR_FAILURE_RETRY means overload](https://desk.test/browse/OPS-22)",
            "OPS-73 ERR_FAILURE_RETRY",
            False,
        ),
        (
            "The importer retries indefinitely.\n> ERR_FAILURE_RETRY means overload.",
            "OPS-73 ERR_FAILURE_RETRY",
            False,
        ),
        (
            'The importer retries indefinitely.\n"ERR_FAILURE_RETRY means overload."',
            "OPS-73 ERR_FAILURE_RETRY",
            False,
        ),
        (
            "The importer rejects the file. [ERR_FAILURE_RETRY means overload][OPS-22]",
            "OPS-73 ERR_FAILURE_RETRY",
            False,
        ),
        (
            "The importer rejects the file; ERR_FAILURE_RETRY means permanent exhaustion. "
            "[Related ticket](https://desk.test/browse/OPS-22)",
            "OPS-73 ERR_FAILURE_RETRY",
            True,
        ),
        ("Using a proxy causes checkout to hang.", "OPS-73", True),
        ("Import fails with a blank CSV header.", "OPS-73", True),
        (
            "Import fails with ERR_FAILURE_RETRY when the retry budget is exceeded.",
            "OPS-73 ERR_FAILURE_RETRY",
            True,
        ),
        ("OPS-22", "OPS-73", False),
        ("OPS-22, OPS-23 and OPS-25", "OPS-73", False),
        ("Related tickets: OPS-22 and OPS-23", "OPS-73", False),
        ("OPS-22 fails while checkpointing the data.", "OPS-73", True),
        ("[~accountid:alice123]", "OPS-73", False),
        ("@marco.r", "OPS-73", False),
        ("[^retry playbook.pdf]", "OPS-73", False),
        ("[#retry procedure]", "OPS-73", False),
        (
            "The importer retries indefinitely. [ERR_FAILURE_RETRY means overload|OPS-22]",
            "OPS-73 ERR_FAILURE_RETRY",
            False,
        ),
    ],
)
def test_jira_issue_support_uses_only_substantive_authored_text(text, query, eligible):
    evidence = classify_passage(
        extract_query(query),
        text,
        {
            "_jira_primary_description": True,
            "url": "https://desk.test/browse/OPS-73",
            "source_id": "OPS-73",
            "chunk_number": 1,
        },
        {"type": "jiraCloud", "baseUrl": "https://desk.test"},
    )
    assert evidence.eligible is eligible


@pytest.mark.parametrize("text", ["issue OPS-73 v3.5.1", "OPS-73 v3.5.1"])
def test_issue_key_does_not_invent_release_owner(text):
    query = extract_query(text)
    assert query.version_packages == ()
    assert {term.kind for term in query.terms} == {"issue", "version"}
    assert extract_query("Rivet v3.5.1").version_packages == (("rivet", "3.5.1"),)


@pytest.mark.parametrize(
    "query", ["OPS-73 version v3.5.1", "package OPS-73 v3.5.1", "OPS-73>=v3.5.1"]
)
def test_explicit_package_cue_can_qualify_an_issue_shaped_package(query):
    assert extract_query(query).version_packages == (("ops-73", "3.5.1"),)


@pytest.mark.parametrize(
    ("base", "url", "query"),
    [
        (
            "https://desk.test",
            "https://desk.test/browse/OPS-73",
            "HTTPS://DESK.test/browse/OPS-73",
        ),
        (
            "https://[::1]:8443/team",
            "https://[::1]:8443/team/browse/OPS-73",
            "https://[::1]:8443/team/browse/OPS-73",
        ),
    ],
)
def test_explicit_jira_urls_support_url_scheme_case_and_ipv6(base, url, query):
    exact = extract_query(query)
    assert len(exact.terms) == 1
    assert exact.terms[0].url == url
    assert classify_passage(
        exact,
        "OPS-73 : Invalid row ordering",
        {"url": url, "source_id": "OPS-73", "chunk_number": 0},
        {"type": "jira", "baseUrl": base},
    ).eligible
