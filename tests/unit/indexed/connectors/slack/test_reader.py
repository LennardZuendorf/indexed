import traceback

import httpx
import pytest
from loguru import logger

from indexed.connectors.slack.slack_reader import SlackReader, SlackReadError
from indexed.protocols.connectors import DocumentReader

from .fake_slack import FakeSlack

TOKEN = "xoxb-very-secret"
API = "https://slack.com/api"
JAN_1 = 1_767_225_600


@pytest.fixture
def fake() -> FakeSlack:
    fake = FakeSlack()
    fake.add_user("Ada", id="U1")
    fake.add_channel("general", id="C1")
    return fake


@pytest.fixture
def warnings():
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m.record["message"]), level="WARNING")
    yield messages
    logger.remove(sink)


def make_reader(fake: FakeSlack, *channels: str, **options) -> SlackReader:
    options.setdefault("sleep", lambda seconds: None)
    options.setdefault("clock", fake.time)
    return SlackReader(
        TOKEN, list(channels or ["general"]), API, transport=fake.transport, **options
    )


def read(fake: FakeSlack, *channels: str, **options) -> list[dict]:
    return list(make_reader(fake, *channels, **options).read_all_documents())


def texts(document: dict) -> list[str]:
    return [message["text"] for message in document["messages"]]


# -- channels ----------------------------------------------------------


def test_names_and_ids_resolve(fake):
    fake.add_channel("secret", id="G2", is_private=True)
    fake.add_channel("dev", id="C3")
    for id in ("C1", "G2", "C3"):
        fake.post(id, id)

    documents = read(fake, "#General", "secret", "C3")

    assert [(d["channelId"], d["channel"]) for d in documents] == [
        ("C1", "general"),
        ("G2", "secret"),
        ("C3", "dev"),
    ]
    listing = fake.calls("conversations.list")[0]
    assert listing["types"] == "public_channel,private_channel"


def test_ids_alone_need_no_listing(fake):
    read(fake, "C1")
    assert fake.calls("conversations.list") == []


def test_same_channel_twice_reads_once(fake):
    fake.post("C1", "hi")

    assert len(read(fake, "general", "C1", "#general")) == 1
    assert len(fake.calls("conversations.history")) == 1


def test_listing_follows_cursors_past_empty_pages(fake):
    fake.page_size = 1
    fake.add_channel("dev", id="C2")
    empty = {"ok": True, "channels": [], "response_metadata": {"next_cursor": "0"}}
    fake.queue("conversations.list", empty)

    reader = make_reader(fake, "dev")

    assert reader.get_reader_details()["channelIds"] == ["C2"]


def test_listing_without_private_scope_falls_back_to_public(fake):
    fake.scopes -= {"groups:read"}
    fake.post("C1", "hi")

    assert len(read(fake)) == 1
    assert [call["types"] for call in fake.calls("conversations.list")] == [
        "public_channel,private_channel",
        "public_channel",
    ]


def test_listing_without_any_scope_names_the_scope(fake):
    fake.scopes.clear()
    with pytest.raises(SlackReadError, match="channels:read") as error:
        read(fake)
    assert error.value.code == "missing_scope"


def test_dm_id_is_refused_before_any_call(fake):
    with pytest.raises(SlackReadError, match="direct message"):
        read(fake, "general", "D123")
    assert fake.requests == []


@pytest.mark.parametrize("kind", ["is_im", "is_mpim"])
def test_dm_channels_are_refused(fake, kind):
    fake.add_channel("mpdm-a--b-1", id="G9", **{kind: True})
    with pytest.raises(SlackReadError, match="direct message"):
        read(fake, "general", "G9")
    assert fake.calls("conversations.history") == []


@pytest.mark.parametrize("channel", ["nope", "C404"])
def test_unknown_channel_raises_before_reading(fake, channel):
    with pytest.raises(SlackReadError, match=channel) as error:
        read(fake, "general", channel)
    assert error.value.code == "channel_not_found"
    assert fake.calls("conversations.history") == []


def test_a_name_shared_by_two_channels_asks_for_the_id(fake):
    fake.add_channel("general", id="C2")
    with pytest.raises(SlackReadError, match="C1, C2"):
        read(fake)


def test_not_in_channel_raises_with_a_hint(fake):
    fake.channels["C1"]["is_member"] = False
    with pytest.raises(SlackReadError, match="/invite") as error:
        read(fake)
    assert error.value.code == "not_in_channel"


# -- threads and days --------------------------------------------------


def test_thread_document(fake):
    fake.add_user("Bob", id="U2")
    fake.add_user("Cid", id="U3")
    root = fake.post("C1", "why?", ts=f"{JAN_1}.000100")
    fake.post("C1", "ask <@U3>", ts=f"{JAN_1 + 9}.000200", user="U2", thread_ts=root)

    (document,) = read(fake)

    link = f"https://acme.slack.com/archives/C1/p{JAN_1}000100"
    reply = f"https://acme.slack.com/archives/C1/p{JAN_1 + 9}000200"
    assert document["id"] == f"slack:C1:{root}"
    assert (document["channelId"], document["channel"]) == ("C1", "general")
    assert (document["threadTs"], document["day"]) == (root, None)
    assert document["url"] == link
    assert texts(document) == ["why?", "ask <@U3>"]
    assert [m["permalink"] for m in document["messages"]] == [
        link,
        f"{reply}?thread_ts={root}&cid=C1",
    ]
    assert document["users"] == {"U1": "Ada", "U2": "Bob", "U3": "Cid"}


def test_history_and_replies_are_paged(fake):
    fake.page_size = 2
    root = fake.post("C1", "root")
    for i in range(5):
        fake.post("C1", f"reply {i}", thread_ts=root)
    for i in range(4):
        fake.post("C1", f"single {i}")

    thread, day = read(fake)

    assert texts(thread) == ["root", *(f"reply {i}" for i in range(5))]
    assert texts(day) == [f"single {i}" for i in range(4)]
    assert len(fake.calls("conversations.history")) == 3
    assert len(fake.calls("conversations.replies")) == 3


def test_broadcast_is_not_duplicated(fake):
    root = fake.post("C1", "root")
    fake.post("C1", "loud", thread_ts=root, subtype="thread_broadcast")

    (document,) = read(fake)

    assert texts(document) == ["root", "loud"]
    assert len(fake.calls("conversations.replies")) == 1


def test_deleted_parent_keeps_replies(fake):
    root = fake.post("C1", "root")
    fake.post("C1", "answer", thread_ts=root)
    fake.delete("C1", root)

    (document,) = read(fake)

    assert document["id"] == f"slack:C1:{root}"
    assert document["messages"][0]["subtype"] == "tombstone"
    assert texts(document)[1:] == ["answer"]


def test_broadcast_of_a_missing_thread_is_kept_as_the_thread(fake):
    root = fake.post("C1", "root")
    loud = fake.post("C1", "loud", thread_ts=root, subtype="thread_broadcast")
    fake.expire("C1", root)

    (document,) = read(fake)

    base = "https://acme.slack.com/archives/C1/p"
    assert document["id"] == f"slack:C1:{root}"
    assert document["url"] == base + root.replace(".", "")
    assert texts(document) == ["loud"]
    assert document["messages"][0]["permalink"] == (
        f"{base}{loud.replace('.', '')}?thread_ts={root}&cid=C1"
    )


@pytest.mark.parametrize(
    "answer", [{"ok": False, "error": "thread_not_found"}, {"ok": True, "messages": []}]
)
def test_unreadable_thread_with_replies_raises(fake, answer):
    root = fake.post("C1", "root")
    fake.post("C1", "answer", thread_ts=root)
    fake.queue("conversations.replies", answer)

    with pytest.raises(SlackReadError):
        read(fake)


def test_replies_with_only_the_root_raise(fake):
    root = fake.post("C1", "root")
    fake.post("C1", "answer", thread_ts=root)
    alone = {"ts": root, "text": "root", "thread_ts": root, "reply_count": 1}
    fake.queue("conversations.replies", {"ok": True, "messages": [alone]})

    with pytest.raises(SlackReadError) as error:
        read(fake)
    assert error.value.code == "empty_thread"


def test_root_without_reply_count_is_read_as_a_thread(fake):
    root = fake.post("C1", "root")
    fake.post("C1", "answer", thread_ts=root)
    shown = {"ts": root, "text": "root", "thread_ts": root}
    fake.queue(
        "conversations.history", {"ok": True, "messages": [shown], "has_more": False}
    )

    (document,) = read(fake)

    assert document["threadTs"] == root
    assert texts(document) == ["root", "answer"]


@pytest.mark.parametrize(
    "answer", [{"ok": False, "error": "thread_not_found"}, {"ok": True, "messages": []}]
)
def test_visible_root_of_a_lost_broadcast_thread_is_kept(fake, answer):
    root, loud = f"{JAN_1}.000100", f"{JAN_1 + 9}.000100"
    shown = [
        {"ts": loud, "text": "loud", "thread_ts": root, "subtype": "thread_broadcast"},
        {"ts": root, "text": "root"},
    ]
    fake.queue(
        "conversations.history", {"ok": True, "messages": shown, "has_more": False}
    )
    fake.queue("conversations.replies", answer)

    (document,) = read(fake)

    assert document["threadTs"] == root
    assert texts(document) == ["root", "loud"]


def test_other_errors_raise_for_a_broadcast_too(fake):
    root = fake.post("C1", "root")
    fake.post("C1", "loud", thread_ts=root, subtype="thread_broadcast")
    fake.expire("C1", root)
    fake.queue("conversations.replies", {"ok": False, "error": "invalid_auth"})

    with pytest.raises(SlackReadError, match="invalid_auth"):
        read(fake)


def test_unthreaded_messages_group_by_utc_day(fake):
    fake.post("C1", "late", ts=f"{JAN_1 + 86399}.999999")
    fake.post("C1", "early", ts=f"{JAN_1}.000000")
    fake.post("C1", "next", ts=f"{JAN_1 + 86400}.000000")

    first, second = read(fake)

    assert first["id"] == "slack:C1:day:2026-01-01"
    assert (first["day"], first["threadTs"]) == ("2026-01-01", None)
    assert texts(first) == ["early", "late"]
    assert first["url"] == first["messages"][0]["permalink"]
    assert first["url"] == f"https://acme.slack.com/archives/C1/p{JAN_1}000000"
    assert second["id"] == "slack:C1:day:2026-01-02"


def test_notices_are_skipped(fake):
    for subtype in (
        "channel_join",
        "channel_leave",
        "channel_topic",
        "channel_purpose",
        "channel_name",
        "channel_archive",
        "channel_unarchive",
        "group_join",
        "pinned_item",
    ):
        fake.post("C1", subtype, subtype=subtype)
    assert read(fake) == []

    fake.post("C1", "from a bot", subtype="bot_message", user=None, bot_id="B1")
    (document,) = read(fake)
    assert texts(document) == ["from a bot"]
    assert document["users"] == {}


def test_thread_under_a_notice_is_read(fake):
    root = fake.post("C1", "Ada joined", subtype="channel_join")
    fake.post("C1", "welcome", thread_ts=root)

    (document,) = read(fake)

    assert document["id"] == f"slack:C1:{root}"
    assert texts(document) == ["welcome"]


def test_empty_channel_has_no_documents(fake):
    reader = make_reader(fake)
    assert reader.get_number_of_documents() == 0
    assert list(reader.read_all_documents()) == []


# -- users -------------------------------------------------------------


def test_mentions_in_blocks_and_attachments_are_named(fake):
    fake.add_user("Bob", id="U2")
    fake.add_user("Cid", id="W3")
    rich = {"type": "rich_text", "elements": [{"type": "user", "user_id": "U2"}]}
    fake.post("C1", blocks=[rich], attachments=[{"text": "cc <@W3|cid>"}])

    (document,) = read(fake)

    assert document["users"] == {"U1": "Ada", "U2": "Bob", "W3": "Cid"}


def test_user_names_fall_back_and_are_asked_once(fake):
    fake.users["U1"] = {"id": "U1", "name": "ada", "profile": {"real_name": "Ada L"}}
    fake.users["U2"] = {"id": "U2", "name": "bob"}
    for user in ("U1", "U2", "U404", "U1", "U404"):
        fake.post("C1", "hi", user=user)

    (document,) = read(fake)

    assert document["users"] == {"U1": "Ada L", "U2": "bob", "U404": "U404"}
    assert len(fake.calls("users.info")) == 3


def test_missing_users_read_falls_back_to_ids(fake, warnings):
    fake.scopes -= {"users:read"}
    fake.post("C1", "hi <@U2>")

    (document,) = read(fake)

    assert document["users"] == {"U1": "U1", "U2": "U2"}
    assert len(fake.calls("users.info")) == 1
    assert len([w for w in warnings if "users:read" in w]) == 1


def test_other_user_errors_raise(fake):
    fake.post("C1", "hi")
    fake.queue("users.info", {"ok": False, "error": "token_revoked"})
    with pytest.raises(SlackReadError, match="SLACK_TOKEN"):
        read(fake)


# -- incomplete reads --------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": True, "messages": [], "has_more": True},
        {"ok": True, "has_more": False},
        {"ok": True, "messages": [{"ts": "1.0", "text": "cut"}]},
        {"ok": True, "messages": [{"ts": "1.0", "text": "cut"}], "has_more": None},
        {"ok": True, "messages": [{"text": "no ts"}], "has_more": False},
        httpx.Response(200, text="<html>proxy</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(302, headers={"Location": "https://evil.test"}),
    ],
)
def test_a_bad_page_raises(fake, answer):
    fake.post("C1", "hi")
    fake.queue("conversations.history", answer)
    with pytest.raises(SlackReadError):
        read(fake)


def test_a_repeated_cursor_raises(fake):
    page = {
        "ok": True,
        "messages": [],
        "has_more": True,
        "response_metadata": {"next_cursor": "same"},
    }
    fake.queue("conversations.history", page, times=3)
    with pytest.raises(SlackReadError, match="cursor"):
        read(fake)


def test_a_failure_in_a_later_channel_yields_nothing(fake):
    fake.add_channel("dev", id="C2", is_member=False)
    fake.post("C1", "hi")
    documents = make_reader(fake, "general", "dev").read_all_documents()
    with pytest.raises(SlackReadError):
        next(documents)


def test_a_missing_workspace_url_raises(fake):
    fake.queue("auth.test", {"ok": True})
    with pytest.raises(SlackReadError, match="auth.test"):
        read(fake)


# -- retries -----------------------------------------------------------


def rate_limited(seconds: str = "30") -> httpx.Response:
    return httpx.Response(429, headers={"Retry-After": seconds})


def test_429_waits_retry_after_then_succeeds(fake):
    waited: list[float] = []
    fake.post("C1", "hi")
    fake.queue("conversations.history", rate_limited())

    assert len(read(fake, sleep=waited.append)) == 1
    assert waited == [30]


def test_a_very_long_retry_after_raises_instead_of_sleeping(fake):
    waited: list[float] = []
    fake.queue("auth.test", rate_limited("3600"), rate_limited("3601"))

    with pytest.raises(SlackReadError, match="3601") as error:
        read(fake, sleep=waited.append)
    assert error.value.code == "http_429"
    assert waited == [3600]


def test_spent_budget_raises(fake):
    waited: list[float] = []
    fake.queue("conversations.history", rate_limited(), times=3)

    with pytest.raises(SlackReadError, match="http_429"):
        read(fake, sleep=waited.append, max_attempts=3)
    assert waited == [30, 30]


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False, "error": "ratelimited"},
        {"ok": False, "error": "internal_error"},
        httpx.Response(503),
        httpx.Response(429, headers={"Retry-After": "soon"}),
        httpx.ConnectError("down"),
        httpx.ReadTimeout("slow"),
    ],
)
def test_transient_failures_back_off_and_retry(fake, answer):
    waited: list[float] = []
    fake.post("C1", "hi")
    fake.queue("conversations.history", answer, times=2)

    assert len(read(fake, sleep=waited.append)) == 1
    assert waited == [1, 2]


def test_backoff_is_capped(fake):
    waited: list[float] = []
    fake.queue("auth.test", httpx.ConnectError("down"), times=10)
    with pytest.raises(SlackReadError, match="ConnectError"):
        read(fake, sleep=waited.append)
    assert len(waited) == 9
    assert max(waited) == 60


@pytest.mark.parametrize(
    "answer", [httpx.Response(401), {"ok": False, "error": "invalid_auth"}]
)
def test_auth_errors_are_not_retried(fake, answer):
    fake.queue("auth.test", answer)
    with pytest.raises(SlackReadError, match="SLACK_TOKEN"):
        read(fake)
    assert len(fake.requests) == 1


# -- the reader contract -----------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        httpx.LocalProtocolError(f"Illegal header value b'Bearer {TOKEN}'"),
        {"ok": False, "error": f"bad {TOKEN}"},
        {"ok": False, "error": "missing_scope", "needed": TOKEN},
    ],
)
def test_token_never_appears_in_an_error(fake, warnings, answer):
    fake.queue("auth.test", answer, times=2)
    with pytest.raises(SlackReadError) as error:
        read(fake, max_attempts=2)

    assert TOKEN not in "".join(traceback.format_exception(error.value))
    assert TOKEN not in error.value.code
    assert TOKEN not in "".join(warnings)


def test_token_is_sent_as_a_bearer_header_only(fake):
    read(fake)
    for request in fake.requests:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in str(request.url)


def test_reader_crawls_once(fake):
    fake.post("C1", "hi")
    reader = make_reader(fake)
    assert fake.requests == []

    assert isinstance(reader, DocumentReader)
    assert reader.get_number_of_documents() == 1
    seen = len(fake.requests)
    assert len(list(reader.read_all_documents())) == 1
    reader.get_reader_details()
    assert len(fake.requests) == seen


def test_reader_details(fake):
    fake.add_channel("dev", id="C2")

    details = make_reader(fake, "dev", "C1", max_chunk_tokens=256).get_reader_details()

    assert details == {
        "type": "slack",
        "baseUrl": "https://acme.slack.com",
        "apiUrl": API,
        "channelIds": ["C2", "C1"],
        "channels": ["dev", "general"],
        "maxChunkTokens": 256,
        "maxAgeDays": 365,
        "maxThreads": 500,
        "includeFiles": True,
    }
    assert fake.calls("conversations.history") == []


def test_edits_and_deletions_show_on_the_next_read(fake):
    root = fake.post("C1", "root")
    reply = fake.post("C1", "old", thread_ts=root)
    gone = fake.post("C1", "gone")
    assert len(read(fake)) == 2

    fake.edit("C1", reply, "new")
    fake.delete("C1", gone)

    (document,) = read(fake)
    assert texts(document) == ["root", "new"]


# -- limits ------------------------------------------------------------

DAY = 86400


def thread(fake: FakeSlack, ts: int, text: str) -> str:
    root = fake.post("C1", text, ts=f"{ts}.000100")
    fake.post("C1", f"re {text}", ts=f"{ts + 1}.000100", thread_ts=root)
    return root


def test_oldest_is_the_start_of_the_utc_day(fake):
    fake.now = JAN_1 + 400 * DAY + 4711

    read(fake)

    (call,) = fake.calls("conversations.history")
    assert call["oldest"] == str(JAN_1 + 35 * DAY)


def test_no_age_limit_sends_no_oldest(fake):
    fake.now = JAN_1 + 4000 * DAY
    fake.post("C1", "ancient")

    assert len(read(fake, max_age_days=0)) == 1
    assert "oldest" not in fake.calls("conversations.history")[0]


def test_a_thread_older_than_the_limit_is_dropped_with_its_broadcast(fake):
    old = thread(fake, JAN_1, "old")
    fake.post(
        "C1",
        "loud",
        ts=f"{JAN_1 + 9 * DAY}.000100",
        thread_ts=old,
        subtype="thread_broadcast",
    )
    fake.post("C1", "fresh", ts=f"{JAN_1 + 9 * DAY}.000200")

    (document,) = read(fake, max_age_days=5)

    assert texts(document) == ["fresh"]
    assert fake.calls("conversations.replies") == []


def test_the_oldest_thread_over_the_limit_is_dropped_and_logged(fake, warnings):
    roots = [thread(fake, JAN_1 + 10 * i, f"t{i}") for i in range(501)]
    fake.post("C1", "loose", ts=f"{JAN_1}.000050")
    fake.post("C1", "loud", thread_ts=roots[0], subtype="thread_broadcast")

    documents = read(fake)

    threads = [d["threadTs"] for d in documents if d["threadTs"]]
    assert threads == roots[1:]
    (day,) = [d for d in documents if d["day"]]
    assert texts(day) == ["loose"]
    assert len(fake.calls("conversations.replies")) == 500
    (warning,) = warnings
    assert "#general" in warning and "1 of 501" in warning


def test_no_thread_limit_keeps_every_thread(fake, warnings):
    for i in range(501):
        thread(fake, JAN_1 + 10 * i, f"t{i}")

    assert len(read(fake, max_threads=0)) == 501
    assert warnings == []


def test_the_thread_limit_is_per_channel(fake, warnings):
    fake.add_channel("dev", id="C2")
    thread(fake, JAN_1, "one")
    root = fake.post("C2", "two")
    fake.post("C2", "answer", thread_ts=root)

    assert len(read(fake, "general", "dev", max_threads=1)) == 2
    assert warnings == []
