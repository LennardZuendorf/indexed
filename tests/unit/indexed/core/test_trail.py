"""Every hop, gap and error case of features/knowledge-graph/tech.md § Hops."""

from pathlib import Path

import pytest

from indexed.cli import links_wiring
from tests.conftest import run_git
from tests.unit.indexed.core.trail_fixtures import (
    World,
    codes,
    hops,
    issue,
    item,
    pull,
    ticket,
)


def commit_id(sha: str) -> str:
    return f"commit||{sha}"


def changed(payload: dict) -> list[str]:
    return [hop["to"] for hop in payload["hops"] if hop["relation"] == "last_changed"]


def delivered(world: World, message: str = "add a", **fields) -> str:
    """One squash-merged commit of ``a.py`` delivered by PR 472 closing 470."""
    sha = world.commit(message, {"a.py": "one\ntwo\n"})
    fields.setdefault("closes", (("o/r", 470),))
    world.code()
    world.collection("gh", [pull(472, merge=sha, **fields), issue(470)])
    return sha


# --- hop 1: line to commit ---------------------------------------------------


def test_complete_trail_has_one_proof_per_hop(world: World):
    sha = delivered(world, files=("a.py",))

    result = world.trail("a.py", 1, 2)

    origin = f"file|local|{world.repo.resolve() / 'a.py'}"
    assert result["schema"] == "indexed.trail/1"
    assert result["start"] == {
        "collection": "code",
        "path": "a.py",
        "line_start": 1,
        "line_end": 2,
        "head": sha,
    }
    assert hops(result) == [
        (origin, "last_changed", commit_id(sha)),
        (item(472), "merged_as", commit_id(sha)),
        (item(472), "closes", item(470)),
    ]
    assert all(hop["proofs"] and hop["lines"] == [[1, 2]] for hop in result["hops"])
    blame, merged, _ = result["hops"]
    assert blame["proofs"][0]["locator"] == f"{sha}:a.py#L1-L2"
    assert blame["proofs"][0]["quote"] == "one\ntwo"
    assert [p["field"] for p in merged["proofs"]] == ["mergeCommit", "files"]
    node = result["nodes"][commit_id(sha)]
    assert node["title"] == "add a"
    assert node["url"] == f"https://github.com/o/r/commit/{sha}"
    assert result["nodes"][item(470)]["status"] == "resolved"
    assert result["gaps"] == [] and result["omitted"] == 0


def test_each_line_leads_to_its_last_change(world: World):
    first = world.commit("first", {"a.py": "one\ntwo\n"})
    second = world.commit("second", {"a.py": "one\nTWO\n"})
    reformat = world.commit("reformat", {"a.py": "  one\nTWO\n"})
    world.code()

    assert changed(world.trail(start=1)) == [commit_id(reformat)]
    assert changed(world.trail(start=2)) == [commit_id(second)]
    assert first not in str(world.trail(start=1))


def test_dirty_line_gives_a_gap_and_no_commit(world: World):
    world.commit("add", {"a.py": "one\ntwo\n"})
    (world.repo / "a.py").write_text("one\nedited\n")
    world.code()

    result = world.trail(start=2)

    assert result["hops"] == [] and "uncommitted" in codes(result)


def test_blame_gap_only_covers_lines_without_a_range(world: World):
    sha = world.commit("add", {"a.py": "one\ntwo\n"})
    (world.repo / "a.py").write_text("one\nedited\n")
    world.code()

    result = world.trail(start=1, end=2)

    assert changed(result) == [commit_id(sha)]
    assert result["hops"][0]["lines"] == [[1, 1]]
    (gap,) = [g for g in result["gaps"] if g["code"] == "uncommitted"]
    assert gap["detail"].startswith("lines 2-2")


def test_untracked_file_and_missing_line(world: World):
    world.commit("add", {"a.py": "one\n"})
    (world.repo / "new.py").write_text("new\n")
    world.code()

    assert "uncommitted" in codes(world.trail("new.py"))
    assert "unavailable" in codes(world.trail(start=40))


def test_excluded_file(world: World):
    world.commit("add", {"a.py": "one\n", "secret.py": "x\n"})
    world.code(reader={"excludePatterns": ["secret.py"]})

    result = world.trail("secret.py")

    assert result["hops"] == [] and "excluded" in codes(result)


def test_shallow_clone_gives_a_gap_not_a_neighbour(world: World, tmp_path: Path):
    world.commit("first", {"a.py": "one\n"})
    world.commit("second", {"a.py": "one\ntwo\n"})
    clone = tmp_path / "clone"
    run_git(tmp_path, "clone", "-q", "--depth=1", world.repo.as_uri(), str(clone))
    world.code(repo=clone)

    result = world.trail(start=1, repo=clone)

    assert result["hops"] == [] and "shallow" in codes(result)


def test_source_folder_is_stripped_for_blame(world: World):
    sha = world.commit("add", {"src/a.py": "one\n", "top.py": "x\n"})
    world.code(source="src")

    assert changed(world.trail("src/a.py")) == [commit_id(sha)]
    assert "excluded" in codes(world.trail("top.py"))


def test_path_spelling_is_normalised(world: World):
    sha = delivered(world)

    result = world.trail("./a.py")

    assert result["start"]["path"] == "a.py"
    assert changed(result) == [commit_id(sha)]


def test_bad_line_range(world: World):
    with pytest.raises(ValueError):
        world.trail(start=0)


def test_git_failures_are_gaps(world: World, monkeypatch):
    delivered(world)

    def broken(*args):
        raise ValueError("no git")

    monkeypatch.setattr(links_wiring, "_blame", broken)
    result = world.trail()

    assert result["hops"] == [] and "unavailable" in codes(result)


def test_message_failure_keeps_recorded_hops(world: World, monkeypatch):
    delivered(world)
    from indexed.connectors import git_messages

    def broken(*args):
        raise ValueError("no git")

    monkeypatch.setattr(git_messages, "read_messages", broken)
    result = world.trail()

    assert (item(472), "closes", item(470)) in hops(result)
    assert "unavailable" in codes(result)


# --- states of the code collection -------------------------------------------


def test_history_disabled(world: World, monkeypatch):
    delivered(world)
    world.history(False, monkeypatch)

    result = world.trail()

    assert result["hops"] == [] and codes(result) == ["history_disabled"]


def test_unmanaged_and_unknown_collections(world: World):
    delivered(world)

    assert codes(world.trail(collection="gh")) == ["not_managed"]
    missing = world.trail(collection="nope", names=("nope", "gh"))
    assert codes(missing) == ["unavailable"] and missing["start"]["head"] is None
    outside = world.trail(names=("gh",))
    assert codes(outside) == ["unavailable"] and outside["hops"] == []


def test_edit_after_index_reports_behind_checkout(world: World):
    delivered(world)
    (world.repo / "a.py").write_text("changed\n")

    result = world.trail()

    assert codes(result) == ["index_behind_checkout"]
    assert result["start"]["head"] is None
    assert result["hops"] == [] and result["nodes"] == {}


# --- hop 2: commit to PR ------------------------------------------------------


def test_merge_commit_delivers_the_branch_commit(world: World):
    world.commit("base", {"a.py": "one\n"})
    run_git(world.repo, "switch", "-q", "-c", "topic")
    branch = world.commit("topic", {"a.py": "one\ntwo\n"})
    run_git(world.repo, "switch", "-q", "main")
    run_git(world.repo, "merge", "-q", "--no-ff", "-m", "merge", "topic")
    merge = run_git(world.repo, "rev-parse", "HEAD").stdout.strip()
    world.code()
    world.collection("gh", [pull(5, merge=merge, commits=(branch,))])

    result = world.trail(start=2)

    assert (item(5), "contains_commit", commit_id(branch)) in hops(result)
    assert not hops(result, "merged_as")


def test_rebase_merge_matches_only_the_last_commit(world: World):
    first = world.commit("one", {"a.py": "one\n"})
    last = world.commit("two", {"a.py": "one\ntwo\n"})
    world.code()
    world.collection("gh", [pull(5, merge=last, commits=("a" * 40, "b" * 40))])

    result = world.trail(start=1, end=2)

    assert hops(result, "merged_as") == [(item(5), "merged_as", commit_id(last))]
    assert [(g["at"], g["code"]) for g in result["gaps"]][:1] == [
        (commit_id(first), "no_pr_recorded")
    ]


def test_stacked_commit_returns_both_claims_merge_first(world: World):
    sha = world.commit("stacked", {"a.py": "one\n"})
    world.code()
    open_pull = pull(495, commits=(sha,))
    world.collection("gh", [open_pull, pull(494, merge=sha)])

    result = world.trail()

    assert hops(result)[1:3] == [
        (item(494), "merged_as", commit_id(sha)),
        (item(495), "contains_commit", commit_id(sha)),
    ]


def test_unindexed_pr_is_a_gap(world: World):
    sha = world.commit("direct push", {"a.py": "one\n"})
    world.code()

    result = world.trail()

    assert changed(result) == [commit_id(sha)]
    assert result["nodes"][commit_id(sha)]["url"] is None
    assert "no_pr_recorded" in codes(result)


def test_changes_path_is_matched_on_the_path_at_that_commit(world: World):
    sha = world.commit("add", {"old.py": "one\ntwo\nthree\n"})
    run_git(world.repo, "mv", "old.py", "new.py")
    world.commit("move", {})
    world.code()
    world.collection("gh", [pull(5, merge=sha, files=("old.py",))])

    (merged,) = [
        h for h in world.trail("new.py")["hops"] if h["relation"] == "merged_as"
    ]

    assert "files" in [p["field"] for p in merged["proofs"]]


def test_fork_commit_number_unresolved(world: World):
    run_git(world.repo, "remote", "add", "origin", "https://github.com/me/fork.git")
    sha = world.commit("fix (#12)", {"a.py": "one\n"})
    world.code()
    world.collection("gh", [issue(12, repo="me/fork")])

    result = world.trail()

    assert hops(result)[1:] == [(commit_id(sha), "mentions", "item||12")]
    assert result["nodes"]["item||12"]["status"] == "unresolved"
    assert not hops(result, "merged_as")
    assert "unresolved_target" in codes(result)


def test_message_number_takes_the_claiming_pr_repository(world: World):
    sha = delivered(world, "fix #9 (#472)", closes=())

    result = world.trail()

    # The squash subject repeating PR 472 adds no hop; #9 is read in o/r.
    assert hops(result, "mentions") == [(commit_id(sha), "mentions", item(9))]
    (mention,) = [h for h in result["hops"] if h["relation"] == "mentions"]
    assert mention["proofs"][0]["quote"] == "fix #9 (#472)"
    assert mention["proofs"][0]["locator"] == sha
    assert "no_issue_recorded" not in codes(result)


def test_two_claiming_repositories_leave_the_number_open(world: World):
    sha = world.commit("fix #9", {"a.py": "one\n"})
    world.code()
    world.collection("gh", [pull(1, merge=sha), pull(2, repo="x/y", merge=sha)])

    result = world.trail()

    assert (commit_id(sha), "mentions", "item||9") in hops(result)
    assert result["nodes"][commit_id(sha)]["url"] is None


def test_commit_message_emails_are_redacted(world: World):
    delivered(world, "fix #9, reported by ann@example.com", closes=())

    result = world.trail()

    (mention,) = [h for h in result["hops"] if h["relation"] == "mentions"]
    assert mention["proofs"][0]["quote"] == "fix #9, reported by [redacted]"
    assert "example.com" not in str(result)


def test_only_a_merge_gives_a_message_its_repository(world: World):
    sha = world.commit("fix #9", {"a.py": "one\n"})
    world.code()
    world.collection("gh", [pull(5, commits=(sha,)), issue(9)])

    result = world.trail()

    assert hops(result, "mentions") == [(commit_id(sha), "mentions", "item||9")]
    # The link to the commit itself still comes from the claiming PR.
    assert result["nodes"][commit_id(sha)]["url"].startswith("https://github.com/o/r/")


def test_a_late_line_of_a_long_message_is_read(world: World):
    message = "subject\n\n" + "filler line\n" * 3000 + "\nFixes #102"
    delivered(world, message, closes=())

    result = world.trail()

    assert item(102) in [to for _, _, to in hops(result, "mentions")]


def test_an_indented_reference_in_a_message_is_a_mention(world: World):
    sha = delivered(world, "subject\n\n    Refs #9", closes=())

    result = world.trail()

    assert hops(result, "mentions") == [(commit_id(sha), "mentions", item(9))]
    assert "no_issue_recorded" not in codes(result)


def test_no_pr_names_the_cut_commit_lists(world: World):
    sha = world.commit("add", {"a.py": "one\n"})
    world.code()
    world.collection("gh", [pull(7, capped=("commits",)), pull(8)])

    result = world.trail()

    (gap,) = [g for g in result["gaps"] if g["code"] == "truncated"]
    assert gap["at"] == commit_id(sha)
    assert item(7) in gap["detail"] and item(8) not in gap["detail"]


# --- hop 3 and 3b: PR to issue ------------------------------------------------


def test_cross_repository_closes_and_unmerged_pull(world: World):
    sha = world.commit("wip", {"a.py": "one\n"})
    world.code()
    world.collection(
        "gh",
        [pull(5, commits=(sha,), closes=(("x/y", 3),)), issue(3, repo="x/y")],
    )

    result = world.trail()

    target = item(3, "github.com/x/y")
    assert (item(5), "closes", target) in hops(result)
    # An open PR would close: the node's state says so, the relation stays.
    assert result["nodes"][item(5)]["state"] == "open"


def test_truncated_lists_are_named(world: World):
    delivered(world, capped=("closingIssuesReferences", "files", "commits"))

    result = world.trail()

    (gap,) = [g for g in result["gaps"] if g["code"] == "truncated"]
    assert gap["at"] == item(472)
    assert gap["detail"] == "cut lists: closingIssuesReferences, files"


def test_mentions_follow_closes_and_are_never_chained(world: World):
    body = "Closes #470, unlike #471.\n\n`#900` <!-- #901 --> see x/y#3"
    sha = world.commit("add", {"a.py": "one\n"})
    world.code()
    world.collection(
        "gh",
        [
            pull(472, merge=sha, body=body, closes=(("o/r", 470),)),
            issue(470),
            issue(471, body="#999"),
        ],
    )

    result = world.trail()

    relations = [h["relation"] for h in result["hops"]]
    assert relations == ["last_changed", "merged_as", "closes"] + ["mentions"] * 3
    targets = {to for _, _, to in hops(result, "mentions")}
    assert targets == {item(470), item(471), item(3, "github.com/x/y")}
    quoted = [p["quote"] for h in result["hops"][3:] for p in h["proofs"] if p["quote"]]
    assert quoted and all(quote in body for quote in quoted)
    assert item(999) not in result["nodes"]


def test_no_issue_recorded_is_not_hidden_by_a_key_shaped_word(world: World):
    delivered(world, body="Uses UTF-8.", closes=())

    result = world.trail()

    assert "no_issue_recorded" in codes(result)
    assert result["nodes"]["ticket||UTF-8"]["status"] == "unresolved"


@pytest.mark.parametrize(
    ("body", "targets", "missing"),
    [
        ("after #471", [pull(471)], True),
        ("see x/y#3", [], True),
        ("see x/y#3", [issue(3, repo="x/y")], False),
        ("for #470", [], False),
        ("for #470", [issue(470)], False),
    ],
    ids=["a-pr", "foreign-unindexed", "foreign-issue", "own-unindexed", "issue"],
)
def test_which_mentions_record_an_issue(world: World, body, targets, missing):
    sha = world.commit("add", {"a.py": "one\n"})
    world.code()
    world.collection("gh", [pull(472, merge=sha, body=body), *targets])

    assert ("no_issue_recorded" in codes(world.trail())) is missing


def test_a_pr_linking_its_own_merge_commit_adds_no_gap(world: World):
    sha = world.commit("add", {"a.py": "one\n"})
    world.code()
    body = f"merged as https://github.com/o/r/commit/{sha}"
    world.collection("gh", [pull(472, merge=sha, body=body)])

    result = world.trail()

    assert not hops(result, "mentions")
    assert "unresolved_target" not in codes(result)
    assert result["nodes"][commit_id(sha)]["status"] == "resolved"


@pytest.mark.parametrize("newest", [0, 1], ids=["mentioned-later", "mentioned-first"])
def test_a_mentioned_commit_of_the_trail_is_not_unresolved(world: World, newest: int):
    shas = [world.commit("one", {"a.py": "1\n"})]
    shas.append(world.commit("two", {"a.py": "1\n2\n"}))
    world.code()
    other = shas[1 - newest]
    body = f"see https://github.com/o/r/commit/{other}"
    world.collection(
        "gh",
        [pull(1, merge=shas[newest], body=body), pull(2, merge=other)],
    )

    result = world.trail(start=1, end=2)

    assert result["nodes"][commit_id(other)]["status"] == "resolved"
    assert commit_id(other) not in [
        g["at"] for g in result["gaps"] if g["code"] == "unresolved_target"
    ]


def test_a_link_removed_upstream_is_gone_after_update(world: World):
    sha = delivered(world)
    world.collection("gh", [pull(472, merge=sha)], previous=True)

    result = world.trail()

    assert not hops(result, "closes") and "no_issue_recorded" in codes(result)


# --- recorded references and scope --------------------------------------------


def test_reference_resolves_once_its_target_is_indexed(world: World):
    delivered(world, body="Tracked in PROJ-1", closes=())
    stored = world.store / "gh" / "storage" / "property_graph_store.json"
    before = stored.read_bytes()
    assert world.trail()["nodes"]["ticket||PROJ-1"]["status"] == "unresolved"

    world.collection("jira", [ticket("a.atlassian.net", "PROJ-1")])
    result = world.trail(names=("code", "gh", "jira"))

    target = "ticket|a.atlassian.net|PROJ-1"
    assert (item(472), "mentions", target) in hops(result)
    assert result["nodes"][target]["status"] == "resolved"
    assert "no_issue_recorded" not in codes(result)
    assert stored.read_bytes() == before


@pytest.mark.parametrize("split", [True, False], ids=["two-stores", "one-store"])
def test_key_shared_by_two_trackers_is_ambiguous(world: World, split: bool):
    delivered(world, body="Tracked in PROJ-1", closes=())
    one, two = ticket("a.net", "PROJ-1"), ticket("b.net", "PROJ-1")
    if split:
        world.collection("a", [one])
        world.collection("b", [two])
        names = ("code", "gh", "a", "b")
    else:
        world.collection("jira", [one, two])
        names = ("code", "gh", "jira")

    result = world.trail(names=names)

    assert result["nodes"]["ticket||PROJ-1"]["status"] == "ambiguous"
    assert result["nodes"]["ticket||PROJ-1"]["title"] is None
    assert "ambiguous_target" in codes(result)
    assert not [n for n in result["nodes"] if n.startswith(("ticket|a", "ticket|b"))]


def test_out_of_scope_equals_unindexed(world: World):
    delivered(world, closes=(("x/y", 3),))
    unindexed = world.trail()
    world.collection("other", [issue(3, repo="x/y")])

    assert world.trail() == unindexed
    assert world.trail(names=("code", "gh", "other")) != unindexed


def test_stale_code_does_not_block_others(world: World):
    sha = world.commit("add", {"src/a.py": "one\n", "docs/b.md": "x\n"})
    world.code(source="src")
    world.code("stale", source="docs")
    world.collection("gh", [pull(472, merge=sha, closes=(("o/r", 470),)), issue(470)])
    (world.repo / "docs" / "b.md").write_text("edited\n")

    result = world.trail("src/a.py", names=("stale", "code", "gh"))

    assert (item(472), "closes", item(470)) in hops(result)
    assert [(g["code"], g["collection"]) for g in result["gaps"]] == [
        ("index_behind_checkout", "stale")
    ]


@pytest.mark.parametrize("state", ["not_built", "incomplete"])
def test_links_problems_name_the_rebuild(world: World, state: str):
    delivered(world)
    manifest = world.store / "gh" / "manifest.json"
    manifest.write_text('{"reader": {"type": "github", "repos": ["o/r"]}}')
    meta = world.store / "gh" / "storage" / "links_meta.json"
    if state == "not_built":
        meta.unlink()
    else:
        meta.write_text(meta.read_text().replace("true", "false"))

    result = world.trail()

    (gap,) = [g for g in result["gaps"] if g["code"] == f"links_{state}"]
    assert gap["collection"] == "gh"
    command = "indexed index create github --collection gh --repo o/r"
    assert command in gap["detail"]


def test_at_most_five_commits_ordered_by_lines(world: World):
    lines: list[str] = []
    shas = []
    for index, size in enumerate((1, 3, 1, 1, 1, 2, 1)):
        lines += [f"{index}-{n}" for n in range(size)]
        shas.append(world.commit(f"c{index}", {"a.py": "\n".join(lines) + "\n"}))
    world.code()

    result = world.trail(start=1, end=len(lines))

    expected = [shas[1], shas[5], shas[0], shas[2], shas[3]]
    assert changed(result) == [commit_id(sha) for sha in expected]
    assert result["omitted"] == 2


# --- the wiring's trail_for ---------------------------------------------------


def test_trail_for_maps_a_file_uri(world: World, tmp_path: Path):
    sha = world.commit("add", {"src/a b.py": "one\n", "out.py": "x\n"})
    world.code(source="src")
    world.collection("gh", [])
    plain = tmp_path / "plain"
    plain.mkdir()
    trail_for = links_wiring.make_trail_for(
        ("gh", "missing", "code"), str(world.store), world.repo
    )

    found = trail_for((world.repo / "src" / "a b.py").as_uri(), 1)

    assert found is not None and found["start"]["path"] == "src/a b.py"
    assert changed(found) == [commit_id(sha)]
    assert trail_for((world.repo / "out.py").as_uri(), 1) is None
    assert trail_for((plain / "x.py").as_uri(), 1) is None
    assert trail_for("untitled:Untitled-1", 1) is None
    assert trail_for((world.repo / "src" / "a b.py").as_uri(), 0) is None


def test_trail_for_prefers_the_deepest_source_and_reports_stale(world: World):
    world.commit("add", {"src/a.py": "one\n"})
    world.code("all")
    world.code("src", source="src")
    (world.repo / "src" / "a.py").write_text("changed\n")
    trail_for = links_wiring.make_trail_for(
        ("all", "src"), str(world.store), world.repo
    )

    found = trail_for((world.repo / "src" / "a.py").as_uri(), 1)

    assert found is not None and found["start"]["collection"] == "src"
    assert "index_behind_checkout" in codes(found)


def test_trail_for_is_silent_without_history(world: World, monkeypatch):
    delivered(world)
    world.history(False, monkeypatch)
    trail_for = links_wiring.make_trail_for(("code",), str(world.store), world.repo)

    assert trail_for((world.repo / "a.py").as_uri(), 1) is None
