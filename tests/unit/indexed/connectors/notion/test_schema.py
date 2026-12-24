import pytest
from pydantic import ValidationError

from indexed.connectors.notion.schema import NotionConfig, normalize_id

DASHED = "1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d"
PLAIN = DASHED.replace("-", "")
OTHER = "f" * 32


@pytest.mark.parametrize(
    "value",
    [
        DASHED,
        PLAIN,
        PLAIN.upper(),
        f"  {DASHED} ",
        f"https://www.notion.so/acme/My-Page-{PLAIN}",
        f"https://www.notion.so/{PLAIN}?v={OTHER}",
        f"https://acme.notion.site/My-Page-{PLAIN}#{OTHER}",
        f"https://www.notion.so/acme/{OTHER}?v={OTHER}&p={PLAIN}&pm=s",
    ],
)
def test_normalize_id_accepts_url_and_undashed(value):
    assert normalize_id(value) == DASHED


@pytest.mark.parametrize(
    "value", ["", "my page", PLAIN[:-1], PLAIN + "0", "https://www.notion.so/acme"]
)
def test_normalize_id_rejects_other_values(value):
    with pytest.raises(ValueError, match="Notion id"):
        normalize_id(value)


def test_selection_ids_are_normalized():
    config = NotionConfig(
        pages=[PLAIN],
        databases=[PLAIN],
        exclude=[PLAIN],
        database_filters={PLAIN: {"property": "Status"}},
    )

    assert config.pages == config.databases == config.exclude == [DASHED]
    assert config.database_filters == {DASHED: {"property": "Status"}}


def test_defaults():
    config = NotionConfig()

    assert config.pages is config.databases is config.database_filters is None
    assert config.include_attachments and config.include_comments
    assert config.ocr_enabled
    assert (config.max_attachment_size_mb, config.max_chunk_tokens) == (10, 512)
    assert (config.batch_size, config.max_concurrent_requests) == (100, 3)


@pytest.mark.parametrize(
    "field, value",
    [("batch_size", 0), ("batch_size", 101), ("max_concurrent_requests", 11)],
)
def test_limits(field, value):
    with pytest.raises(ValidationError):
        NotionConfig(**{field: value})


def test_token_from_env(monkeypatch):
    monkeypatch.setenv("NOTION_TOKEN", "from-env")
    assert NotionConfig().get_token() == "from-env"
    assert NotionConfig(token="given").get_token() == "given"
    assert "given" not in repr(NotionConfig(token="given"))

    monkeypatch.delenv("NOTION_TOKEN")
    with pytest.raises(ValueError, match="NOTION_TOKEN"):
        NotionConfig().get_token()


@pytest.mark.parametrize(
    "token", ["ntn_se\ncret", "ntn_se cret", "ntn_se\tcret", "ntn_secrét", "ntn\x00se"]
)
def test_malformed_token_is_rejected_without_quoting_it(token):
    with pytest.raises(ValueError, match="NOTION_TOKEN") as error:
        NotionConfig(token=token).get_token()

    assert token not in str(error.value) and "ntn" not in str(error.value)
    assert error.value.__context__ is None


def test_token_is_stripped():
    assert NotionConfig(token=" ntn_abc\n").get_token() == "ntn_abc"
    with pytest.raises(ValueError, match="not set"):
        NotionConfig(token="  \n").get_token()


def test_validation_errors_hide_input():
    with pytest.raises(ValidationError) as error:
        NotionConfig(token=["ntn_secret"])

    assert "ntn_secret" not in str(error.value)
