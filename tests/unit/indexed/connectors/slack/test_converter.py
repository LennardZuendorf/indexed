"""Slack converter: rendering, fields and chunking."""

import pytest

from indexed.connectors.slack.slack_document_converter import SlackDocumentConverter

TS = "1767225600.000100"  # 2026-01-01 00:00:00 UTC
USERS = {"U1": "Ada", "U2": "Bo"}


def msg(text="", ts=TS, user="U1", **extra):
    link = f"https://x.slack.com/archives/C1/p{ts.replace('.', '')}"
    return {"ts": ts, "user": user, "text": text, "permalink": link, **extra}


def raw(*messages, thread=True, users=USERS):
    return {
        "id": "slack:C1:1" if thread else "slack:C1:day:2026-01-01",
        "channelId": "C1",
        "channel": "eng",
        "threadTs": TS if thread else None,
        "day": None if thread else "2026-01-01",
        "url": "https://x.slack.com/archives/C1/p1",
        "messages": list(messages),
        "users": users,
    }


def convert(*messages, max_chunk_tokens=512, **kwargs):
    converter = SlackDocumentConverter(max_chunk_tokens=max_chunk_tokens)
    docs = list(converter.convert(raw(*messages, **kwargs)))
    assert len(docs) == 1
    return docs[0]


def meta(doc):
    return doc["chunks"][0]["metadata"]


def body(doc):
    return doc["chunks"][0]["indexedData"]


def test_document_shape_and_metadata():
    doc = convert(msg("hello"), msg("hi", ts="1767225660.000000", user="U2"))

    assert set(doc) == {"id", "url", "modifiedTime", "text", "chunks"}
    assert doc["id"] == "slack:C1:1"
    assert doc["url"] == "https://x.slack.com/archives/C1/p1"
    assert doc["modifiedTime"] == "2026-01-01T00:01:00+00:00"
    assert body(doc).startswith("#eng\n> hello\n")
    assert "Ada [2026-01-01 00:00:00.000100 UTC]: hello" in body(doc)
    assert "Bo [2026-01-01 00:01:00.000000 UTC]: hi" in doc["text"]
    assert meta(doc) == {
        "sourceId": "slack:C1:1",
        "sourceUrl": doc["url"],
        "sourceUpdatedAt": doc["modifiedTime"],
        "channel": "eng",
        "channelId": "C1",
        "threadTs": TS,
        "authors": ["Ada", "Bo"],
        "messages": [
            {"ts": m["ts"], "permalink": m["permalink"]}
            for m in (msg(), msg(ts="1767225660.000000"))
        ],
        "links": [],
        "ticketKeys": [],
    }


def test_day_document_has_no_thread_fields():
    doc = convert(msg("hello"), thread=False)

    assert "threadTs" not in meta(doc)
    assert body(doc).startswith("#eng\nAda [")


def test_url_with_label_renders_both_and_records_the_url_only():
    doc = convert(
        msg(
            "see <https://a.io/x?a=1&amp;b=2|the https://label.io docs> and "
            "<https://b.io> <mailto:a@b.io|a@b.io> <mailto:c@d.io>"
        )
    )

    assert "the https://label.io docs (https://a.io/x?a=1&b=2)" in body(doc)
    assert "and https://b.io" in body(doc)
    assert meta(doc)["links"] == ["https://a.io/x?a=1&b=2", "https://b.io"]
    assert "mailto" not in body(doc)
    assert "c@d.io" in body(doc)


def test_mentions_broadcasts_and_entities_render():
    doc = convert(
        msg(
            "<@U2> <@U9> <#C1|x> <#C2> <!here> <!subteam^S1|@ops> "
            "<!date^1^{date}|Jan 1> a &amp; b &lt;tag&gt; &amp;lt;"
        )
    )

    assert "@Bo @U9 #x #C2 @here @ops Jan 1 a & b <tag> &lt;" in body(doc)


def test_ticket_keys_skip_code_and_link_labels():
    doc = convert(
        msg(
            "ABC-1 `COD-2` ```\nCOD-3\n``` <https://a.io|LAB-4> ABC-1 "
            "<https://j.io/browse/URL-5> abc-6 X-7 (DEF2-8)"
        )
    )

    assert meta(doc)["ticketKeys"] == ["ABC-1", "URL-5", "DEF2-8"]


@pytest.mark.parametrize(
    "text",
    ["word " * 500, "x" * 3000, "line\n" * 400 + "y" * 900 + "  \n\n  end"],
)
def test_long_message_splits_without_losing_characters(text):
    text = text.strip()
    doc = convert(msg(text), max_chunk_tokens=64)
    header = f"#eng\n> {' '.join(text.split())[:80]}"
    header = header[: 64 * 4 // 2] + "\n"
    pieces = [c["indexedData"] for c in doc["chunks"]]

    assert len(pieces) > 1
    assert all(len(p) <= 64 * 4 and p.startswith(header) for p in pieces)
    joined = "".join(p[len(header) :] for p in pieces)
    assert joined == f"Ada [2026-01-01 00:00:00.000100 UTC]: {text}"
    assert all(c["metadata"]["messages"][0]["ts"] == TS for c in doc["chunks"])


@pytest.mark.parametrize("tokens", [1, 4, 16, 50])
def test_every_chunk_is_within_budget(tokens):
    messages = [
        msg(f"ABC-{i} " + "z" * i * 7, ts=f"{1767225600 + i}.0") for i in range(1, 20)
    ]
    doc = convert(*messages, max_chunk_tokens=tokens)

    assert all(len(c["indexedData"]) <= tokens * 4 for c in doc["chunks"])


def test_chunks_pack_consecutive_messages_with_their_own_fields():
    messages = [
        msg(f"ABC-{i} <https://a.io/{i}> " + "w " * 30, ts=f"{1767225600 + i}.0")
        for i in range(1, 5)
    ]
    doc = convert(*messages, max_chunk_tokens=90)

    assert [c["metadata"]["ticketKeys"] for c in doc["chunks"]] == [
        ["ABC-1", "ABC-2"],
        ["ABC-3", "ABC-4"],
    ]
    assert doc["chunks"][1]["metadata"]["links"] == [
        "https://a.io/3",
        "https://a.io/4",
    ]


def test_reply_only_answer_is_in_the_thread_document():
    doc = convert(msg("how?"), msg("use uv", ts="1767225660.0", user="U2"))

    assert "use uv" in body(doc)


def test_bot_attachment_message():
    attachment = {
        "pretext": "Build",
        "title": "Run <1>",
        "title_link": "https://ci.io/1",
        "text": "failed for <@U2> ABC-9",
        "fields": [{"title": "Branch", "value": "main"}],
        "fallback": "unused fallback",
    }
    bot = msg(user=None, bot_id="B1", username="ci-bot", attachments=[attachment])
    doc = convert(bot)

    for part in ("ci-bot [", "Build", "Run <1> (https://ci.io/1)", "Branch: main"):
        assert part in body(doc)
    assert "failed for @Bo" in body(doc)
    assert "unused fallback" not in body(doc)
    assert meta(doc)["links"] == ["https://ci.io/1"]
    assert meta(doc)["ticketKeys"] == ["ABC-9"]


def test_attachments_follow_the_text():
    attachment = {"title": "Run", "title_link": "https://ci.io/1", "text": "ABC-9"}
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "block copy"}}]
    doc = convert(msg("deploy <https://a.io>", attachments=[attachment], blocks=blocks))

    assert ": deploy https://a.io\nRun (https://ci.io/1)\nABC-9" in body(doc)
    assert "block copy" not in body(doc)
    assert meta(doc)["links"] == ["https://a.io", "https://ci.io/1"]
    assert meta(doc)["ticketKeys"] == ["ABC-9"]


@pytest.mark.parametrize(
    "unfurl", [{"from_url": "https://a.io"}, {"is_msg_unfurl": True}]
)
def test_link_unfurls_are_not_appended_to_text(unfurl):
    attachment = {"text": "preview ABC-9", "title_link": "https://p.io", **unfurl}
    doc = convert(msg("see <https://a.io>", attachments=[attachment]))

    assert "preview" not in body(doc)
    assert meta(doc)["links"] == ["https://a.io"]
    assert meta(doc)["ticketKeys"] == []


def test_fallback_only_attachment():
    doc = convert(msg(attachments=[{"fallback": "disk full"}]))

    assert "disk full" in body(doc)


def test_block_only_message():
    rich = {
        "type": "rich_text",
        "elements": [
            {
                "type": "rich_text_section",
                "elements": [
                    {"type": "text", "text": "ping "},
                    {"type": "user", "user_id": "U2"},
                    {"type": "text", "text": " "},
                    {"type": "link", "url": "https://r.io", "text": "LAB-1"},
                    {"type": "text", "text": " "},
                    {"type": "text", "text": "COD-2", "style": {"code": True}},
                    {"type": "channel", "channel_id": "C1"},
                    {"type": "broadcast", "range": "here"},
                    {"type": "emoji", "name": "tada"},
                ],
            },
            {
                "type": "rich_text_preformatted",
                "elements": [{"type": "text", "text": "COD-3"}],
            },
        ],
    }
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "Release"}},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*done* ABC-4"},
            "fields": [{"type": "mrkdwn", "text": "<https://f.io|f>"}],
            "accessory": {
                "type": "button",
                "text": {"type": "plain_text", "text": "Open"},
                "url": "https://btn.io",
            },
        },
        rich,
        {"type": "divider"},
    ]
    doc = convert(msg(blocks=blocks))

    assert "Release" in body(doc)
    assert "ping @Bo LAB-1 (https://r.io) `COD-2`#eng@here:tada:" in body(doc)
    assert "```\nCOD-3\n```" in body(doc)
    assert "Open (https://btn.io)" in body(doc)
    assert meta(doc)["links"] == ["https://f.io", "https://btn.io", "https://r.io"]
    assert meta(doc)["ticketKeys"] == ["ABC-4"]


def test_file_only_and_empty_messages():
    files = [{"name": "plan.pdf"}, {"title": "shot"}, {"id": "F3"}]
    doc = convert(msg(files=files), msg(ts="1767225660.0"))

    assert "Files: plan.pdf, shot" in body(doc)
    assert "(no content)" in body(doc)


def test_tombstone_root_keeps_replies():
    root = msg("This message was deleted.", user="USLACKBOT", subtype="tombstone")
    doc = convert(root, msg("still here", ts="1767225660.0"))

    assert body(doc).startswith("#eng\n> (deleted message)\n")
    assert "unknown [2026-01-01 00:00:00.000100 UTC]: (deleted message)" in body(doc)
    assert "still here" in body(doc)
    assert meta(doc)["authors"] == ["Ada"]


def test_edit_drives_modified_time_and_shows_in_text():
    edited = msg("v2", edited={"ts": "1767312000.000000"})
    doc = convert(edited, msg("later", ts="1767225660.0"))

    assert doc["modifiedTime"] == "2026-01-02T00:00:00+00:00"
    assert "(edited 2026-01-02 00:00:00.000000 UTC): v2" in body(doc)


def test_unknown_user_falls_back_to_the_id():
    doc = convert(msg("x"), users={})

    assert meta(doc)["authors"] == ["U1"]


def test_reposts_within_a_minute_differ_in_text():
    first = convert(msg("same", ts="1767225600.000100"), thread=False)
    second = convert(msg("same", ts="1767225600.000200"), thread=False)

    assert body(first) != body(second)


def test_malformed_payloads_are_treated_as_empty():
    styled = {"type": "text", "text": "styled", "style": "bold"}
    messages = [
        msg(blocks=[{"type": "rich_text_section", "elements": [styled]}]),
        msg(attachments=["a", None, {"fields": ["a", None], "text": "kept"}]),
        msg(files=[None, "a", {"name": "f.txt"}]),
        msg("odd", edited="yes", user=None, bot_profile="bot"),
        msg(attachments=5, files=5, blocks=[{"type": "section", "elements": 5}]),
        msg("odd too", edited={"ts": None}),
    ]
    doc = convert(*messages)

    for part in ("styled", "kept", "Files: f.txt", ": odd", "(no content)"):
        assert part in doc["text"]
    assert doc["modifiedTime"] == "2026-01-01T00:00:00.000100+00:00"
