import pytest
from pydantic import ValidationError

from indexed.connectors.slack.schema import SlackConfig


def test_defaults():
    config = SlackConfig(channels=[" #general ", "C0123456789"])

    assert config.channels == ["general", "C0123456789"]
    assert config.max_chunk_tokens == 512
    assert (config.max_age_days, config.max_threads) == (365, 500)
    assert config.url == "https://slack.com/api"


@pytest.mark.parametrize("channels", [None, [], [""], ["general", " # "]])
def test_channels_are_required(channels):
    with pytest.raises(ValidationError):
        SlackConfig.model_validate({"channels": channels})


def test_there_is_no_all_channels_default():
    with pytest.raises(ValidationError):
        SlackConfig.model_validate({})


@pytest.mark.parametrize("value", [0, 63, 2049])
def test_chunk_size_limits(value):
    with pytest.raises(ValidationError):
        SlackConfig(channels=["general"], max_chunk_tokens=value)


@pytest.mark.parametrize(
    "url",
    ["https://slack.com/api", "https://slack-gov.com/api", "https://slack.com/api/"],
)
def test_slack_api_urls_are_accepted(url):
    assert SlackConfig(channels=["x"], url=url).url == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://slack.com/api",
        "https://slack.com",
        "https://acme.slack.com/api",
        "https://slack.com.evil.test/api",
        "https://slack.com@evil.test/api",
        "https://evil.test/api",
    ],
)
def test_the_token_goes_to_slack_only(url):
    with pytest.raises(ValidationError, match="slack.com"):
        SlackConfig(channels=["x"], url=url)


def test_token_comes_from_the_environment_only(monkeypatch):
    config = SlackConfig(channels=["x"])
    monkeypatch.setenv("SLACK_TOKEN", " xoxb-1\n")
    assert config.get_token() == "xoxb-1"
    assert "token" not in SlackConfig.model_fields

    monkeypatch.setenv("SLACK_TOKEN", " ")
    with pytest.raises(ValueError, match="SLACK_TOKEN not set"):
        config.get_token()
    monkeypatch.delenv("SLACK_TOKEN")
    with pytest.raises(ValueError, match="SLACK_TOKEN not set"):
        config.get_token()


@pytest.mark.parametrize("token", ["xoxb-se cret", "xoxb-se\ncret", "xoxb-secrét"])
def test_malformed_token_is_rejected_without_quoting_it(monkeypatch, token):
    monkeypatch.setenv("SLACK_TOKEN", token)
    with pytest.raises(ValueError, match="SLACK_TOKEN") as error:
        SlackConfig(channels=["x"]).get_token()

    assert "xoxb" not in str(error.value)


@pytest.mark.parametrize("field", ["max_age_days", "max_threads"])
def test_limits_accept_zero_but_not_less(field):
    assert getattr(SlackConfig(channels=["x"], **{field: 0}), field) == 0
    with pytest.raises(ValidationError):
        SlackConfig(channels=["x"], **{field: -1})
