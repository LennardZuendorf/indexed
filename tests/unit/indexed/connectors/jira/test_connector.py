"""Basic tests for Jira connectors."""

import os
from unittest.mock import patch
import pytest
from indexed.connectors.jira.connector import JiraConnector, JiraCloudConnector
from indexed.connectors.jira.schema import JiraConfig, JiraCloudConfig
from indexed.connectors.jira.unified_jira_document_reader import (
    UnifiedJiraDocumentReader,
)
from indexed.connectors.jira.async_jira_cloud_reader import AsyncJiraCloudDocumentReader


pytestmark = pytest.mark.connectors  # Mark all tests in this file as connector tests


def test_jira_connector_init():
    """Test JiraConnector initialization with token auth."""
    connector = JiraConnector(
        url="https://jira.example.com", query="project = TEST", token="test-token"
    )

    assert connector.connector_type == "jira"
    assert isinstance(connector.reader, UnifiedJiraDocumentReader)
    assert (
        str(connector)
        == "JiraConnector(url='https://jira.example.com', query='project = TEST')"
    )


def test_jira_connector_basic_auth():
    """Test JiraConnector initialization with basic auth."""
    connector = JiraConnector(
        url="https://jira.example.com",
        query="project = TEST",
        login="user",
        password="pass",
    )

    assert isinstance(connector.reader, UnifiedJiraDocumentReader)
    assert connector.connector_type == "jira"


def test_jira_connector_missing_auth():
    """Test JiraConnector raises error when no auth provided."""
    with pytest.raises(
        ValueError,
        match="Either 'token' or both 'login' and 'password' must be provided",
    ):
        JiraConnector(url="https://jira.example.com", query="project = TEST")


@patch.dict(os.environ, {"JIRA_TOKEN": "test-token"})
def test_jira_connector_from_config_dto():
    """Test JiraConnector creation from config DTO values."""
    config_dto = JiraConfig(
        url="https://jira.example.com",
        query="project = TEST",
        token="test-token",
    )

    # Use constructor directly (from_config requires full ConfigService)
    connector = JiraConnector(
        url=config_dto.url,
        query=config_dto.query,
        token=config_dto.get_token(),
    )
    assert isinstance(connector, JiraConnector)
    assert isinstance(connector.reader, UnifiedJiraDocumentReader)
    assert connector.connector_type == "jira"


def test_jira_cloud_type_connector_init():
    """Test JiraCloudConnector initialization (jiraCloud type)."""
    connector = JiraCloudConnector(
        url="https://company.atlassian.net",
        query="project = TEST",
        email="test@example.com",
        api_token="test-token",
    )

    assert connector.connector_type == "jiraCloud"
    assert isinstance(connector.reader, AsyncJiraCloudDocumentReader)
    assert (
        str(connector)
        == "JiraCloudConnector(url='https://company.atlassian.net', query='project = TEST')"
    )


def test_jira_cloud_type_connector_from_config_dto():
    """Test JiraCloudConnector creation from config DTO values (jiraCloud type)."""
    config_dto = JiraCloudConfig(
        url="https://company.atlassian.net",
        query="project = TEST",
        email="test@example.com",
        api_token="test-token",
    )

    # Use constructor directly (from_config requires full ConfigService)
    connector = JiraCloudConnector(
        url=config_dto.url,
        query=config_dto.query,
        email=config_dto.get_email(),
        api_token=config_dto.get_api_token(),
    )
    assert isinstance(connector, JiraCloudConnector)
    assert isinstance(connector.reader, AsyncJiraCloudDocumentReader)
    assert connector.connector_type == "jiraCloud"


def test_jira_connector_config_spec():
    """Test JiraConnector.config_spec() returns correct specification."""
    spec = JiraConnector.config_spec()

    assert "url" in spec
    assert spec["url"]["required"] is True
    assert "query" in spec
    assert spec["query"]["required"] is True
    assert "token_env" in spec
    assert spec["token_env"]["secret"] is True


def test_jira_cloud_type_connector_config_spec():
    """Test JiraCloudConnector.config_spec() returns correct specification."""
    spec = JiraCloudConnector.config_spec()

    assert "url" in spec
    assert spec["url"]["required"] is True
    assert "query" in spec
    assert spec["query"]["required"] is True
    assert "email" in spec
    assert spec["email"]["required"] is True
    assert "api_token_env" in spec
    assert spec["api_token_env"]["secret"] is True


@pytest.mark.parametrize(
    ("kwargs", "headers", "auth"),
    [
        # A leftover login and password must not override the token.
        (
            {"token": "t", "login": "u", "password": "p"},
            {"Authorization": "Bearer t"},
            None,
        ),
        ({"login": "u", "password": "p"}, {}, ("u", "p")),
    ],
)
def test_jira_requests_use_the_chosen_auth(kwargs, headers, auth):
    connector = JiraConnector(url="https://jira.example.com", query="", **kwargs)
    assert connector.reader.request_auth() == (headers, auth)
