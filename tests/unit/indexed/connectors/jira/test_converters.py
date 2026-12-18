"""Tests for Jira document converters."""

import pytest
from unittest.mock import MagicMock
from indexed.connectors.jira.unified_jira_document_converter import (
    UnifiedJiraDocumentConverter,
)

pytestmark = pytest.mark.connectors  # Mark all tests in this file as connector tests


class TestUnifiedJiraDocumentConverter:
    """Test UnifiedJiraDocumentConverter which handles both Cloud and Server formats."""

    def setup_method(self):
        self.converter = UnifiedJiraDocumentConverter()

    def test_simple_issue_conversion(self):
        document = {
            "key": "TEST-123",
            "self": "https://company.atlassian.net/rest/api/2/issue/123456",
            "fields": {
                "summary": "Simple test issue",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [
                                {"type": "text", "text": "This is a simple description"}
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)

        assert len(result) == 1
        doc = result[0]
        assert doc["id"] == "TEST-123"
        assert doc["url"] == "https://company.atlassian.net/browse/TEST-123"
        assert doc["modifiedTime"] == "2024-01-01T12:00:00.000+0000"
        assert "TEST-123 : Simple test issue" in doc["text"]
        assert "This is a simple description" in doc["text"]

        # Verify chunks
        chunks = doc["chunks"]
        assert len(chunks) >= 1
        assert chunks[0]["indexedData"] == "TEST-123 : Simple test issue"

    def test_adf_paragraph_parsing(self):
        """Test ADF paragraph parsing through convert method."""
        document = {
            "key": "TEST-1",
            "self": "https://company.atlassian.net/rest/api/2/issue/1",
            "fields": {
                "summary": "Test",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "First paragraph"}],
                        },
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "Second paragraph"}],
                        },
                    ],
                },
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "First paragraph" in text
        assert "Second paragraph" in text

    def test_adf_heading_parsing(self):
        """Test ADF heading parsing through convert method."""
        document = {
            "key": "TEST-1",
            "self": "https://company.atlassian.net/rest/api/2/issue/1",
            "fields": {
                "summary": "Test",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "heading",
                            "attrs": {"level": 1},
                            "content": [{"type": "text", "text": "Main Heading"}],
                        },
                        {
                            "type": "heading",
                            "attrs": {"level": 3},
                            "content": [{"type": "text", "text": "Sub Heading"}],
                        },
                    ],
                },
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "# Main Heading" in text
        assert "### Sub Heading" in text

    def test_adf_list_parsing(self):
        """Test ADF list parsing through convert method."""
        document = {
            "key": "TEST-1",
            "self": "https://company.atlassian.net/rest/api/2/issue/1",
            "fields": {
                "summary": "Test",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "bulletList",
                            "content": [
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "First item"}
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "Second item"}
                                            ],
                                        }
                                    ],
                                },
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "- First item" in text
        assert "- Second item" in text

    def test_adf_text_marks(self):
        """Test ADF text marks parsing through convert method."""
        document = {
            "key": "TEST-1",
            "self": "https://company.atlassian.net/rest/api/2/issue/1",
            "fields": {
                "summary": "Test",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "Bold text",
                                    "marks": [{"type": "strong"}],
                                },
                                {"type": "text", "text": " and "},
                                {
                                    "type": "text",
                                    "text": "italic text",
                                    "marks": [{"type": "em"}],
                                },
                                {"type": "text", "text": " and "},
                                {
                                    "type": "text",
                                    "text": "code",
                                    "marks": [{"type": "code"}],
                                },
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "**Bold text**" in text
        assert "*italic text*" in text
        assert "`code`" in text

    def test_adf_code_block(self):
        """Test ADF code block parsing through convert method."""
        document = {
            "key": "TEST-1",
            "self": "https://company.atlassian.net/rest/api/2/issue/1",
            "fields": {
                "summary": "Test",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "codeBlock",
                            "content": [
                                {"type": "text", "text": "console.log('Hello World');"}
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "```\nconsole.log('Hello World');\n```" in text

    def test_complex_adf_structure(self):
        """Test complex ADF structure conversion."""
        document = {
            "key": "BUG-1",
            "self": "https://company.atlassian.net/rest/api/2/issue/1",
            "fields": {
                "summary": "Bug Report",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "heading",
                            "attrs": {"level": 2},
                            "content": [{"type": "text", "text": "Bug Report"}],
                        },
                        {
                            "type": "paragraph",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "The following issue occurs when ",
                                },
                                {
                                    "type": "text",
                                    "text": "authentication fails",
                                    "marks": [{"type": "strong"}],
                                },
                                {"type": "text", "text": ":"},
                            ],
                        },
                        {
                            "type": "bulletList",
                            "content": [
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {
                                                    "type": "text",
                                                    "text": "User gets redirected",
                                                }
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {
                                                    "type": "text",
                                                    "text": "Session is cleared",
                                                }
                                            ],
                                        }
                                    ],
                                },
                            ],
                        },
                        {
                            "type": "codeBlock",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "if (auth.failed) {\n  redirect('/login');\n}",
                                }
                            ],
                        },
                    ],
                },
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        text = result[0]["text"]

        # Verify structure is preserved
        assert "## Bug Report" in text
        assert "The following issue occurs when **authentication fails**:" in text
        assert "- User gets redirected" in text
        assert "- Session is cleared" in text
        assert "```\nif (auth.failed) {\n  redirect('/login');\n}\n```" in text

    def test_issue_with_comments(self):
        document = {
            "key": "PROJ-456",
            "self": "https://company.atlassian.net/rest/api/2/issue/456789",
            "fields": {
                "summary": "Issue with comments",
                "updated": "2024-01-02T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "Main description"}],
                        }
                    ],
                },
                "comment": {
                    "comments": [
                        {
                            "body": {
                                "type": "doc",
                                "version": 1,
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [
                                            {"type": "text", "text": "First comment"}
                                        ],
                                    }
                                ],
                            }
                        },
                        {
                            "body": {
                                "type": "doc",
                                "version": 1,
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [
                                            {"type": "text", "text": "Second comment"}
                                        ],
                                    }
                                ],
                            }
                        },
                    ]
                },
            },
        }

        result = self.converter.convert(document)
        doc = result[0]

        # Verify all content is included
        assert "Main description" in doc["text"]
        assert "First comment" in doc["text"]
        assert "Second comment" in doc["text"]

    def test_empty_or_missing_fields(self):
        document = {
            "key": "EMPTY-1",
            "self": "https://company.atlassian.net/rest/api/2/issue/1",
            "fields": {
                "summary": "Empty issue",
                "updated": "2024-01-03T12:00:00.000+0000",
                "description": None,
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        doc = result[0]

        assert doc["id"] == "EMPTY-1"
        assert "Empty issue" in doc["text"]
        # Should not crash on empty/null description

    def test_server_plain_text_description(self):
        """Test Jira Server format with plain text description."""
        document = {
            "key": "SRV-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Server issue",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": "This is a plain text description from Jira Server",
                "comment": {"comments": []},
            },
        }

        result = self.converter.convert(document)
        doc = result[0]

        assert doc["id"] == "SRV-1"
        assert "This is a plain text description from Jira Server" in doc["text"]

    def test_server_plain_text_comments(self):
        """Test Jira Server format with plain text comments."""
        document = {
            "key": "SRV-2",
            "self": "https://jira.example.com/rest/api/2/issue/2",
            "fields": {
                "summary": "Server issue with comments",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": "Description",
                "comment": {
                    "comments": [
                        {"body": "Plain text comment 1"},
                        {"body": "Plain text comment 2"},
                    ]
                },
            },
        }

        result = self.converter.convert(document)
        doc = result[0]

        assert "Plain text comment 1" in doc["text"]
        assert "Plain text comment 2" in doc["text"]

    def test_attachment_parsing_with_mock(self):
        """Test attachment bytes are parsed via ParsingModule."""
        mock_parsed_att = MagicMock()
        mock_chunk = MagicMock()
        mock_chunk.contextualized_text = "Attachment content"
        mock_chunk.metadata = {"page": 1}
        mock_parsed_att.chunks = [mock_chunk]

        mock_parsed_text = MagicMock()
        mock_text_chunk = MagicMock()
        mock_text_chunk.contextualized_text = "Description text"
        mock_text_chunk.metadata = {}
        mock_parsed_text.chunks = [mock_text_chunk]

        converter = UnifiedJiraDocumentConverter(include_attachments=True)
        mock_parser = MagicMock()
        mock_parser.parse_bytes.side_effect = lambda data, filename: (
            mock_parsed_att if filename == "doc.pdf" else mock_parsed_text
        )
        converter._parsing = mock_parser

        document = {
            "key": "ATT-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "With attachment",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": "Some description",
                "comment": {"comments": []},
            },
            "attachments": [
                {
                    "filename": "doc.pdf",
                    "bytes": b"pdf data",
                    "mimeType": "application/pdf",
                },
            ],
        }

        result = converter.convert(document)
        chunks = result[0]["chunks"]
        att_chunks = [c for c in chunks if c.get("metadata", {}).get("attachment")]
        assert len(att_chunks) == 1
        assert att_chunks[0]["indexedData"] == "Attachment content"
        assert att_chunks[0]["metadata"]["attachment"] == "doc.pdf"

    def test_attachment_skipped_when_disabled(self):
        """Attachments ignored when include_attachments=False."""
        converter = UnifiedJiraDocumentConverter(include_attachments=False)
        document = {
            "key": "ATT-2",
            "self": "https://jira.example.com/rest/api/2/issue/2",
            "fields": {
                "summary": "No attachments",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": None,
                "comment": {"comments": []},
            },
            "attachments": [{"filename": "ignored.pdf", "bytes": b"data"}],
        }
        result = converter.convert(document)
        chunks = result[0]["chunks"]
        att_chunks = [c for c in chunks if c.get("metadata", {}).get("attachment")]
        assert len(att_chunks) == 0

    def test_attachment_parse_error_handled(self):
        """Failed attachment parse logs warning and continues."""
        converter = UnifiedJiraDocumentConverter(include_attachments=True)
        mock_parser = MagicMock()
        mock_text = MagicMock()
        mock_text.chunks = []

        def side_effect(data, filename):
            if filename == "bad.bin":
                raise RuntimeError("bad file")
            return mock_text

        mock_parser.parse_bytes.side_effect = side_effect
        converter._parsing = mock_parser

        document = {
            "key": "ATT-3",
            "self": "https://jira.example.com/rest/api/2/issue/3",
            "fields": {
                "summary": "Bad attachment",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": None,
                "comment": {"comments": []},
            },
            "attachments": [{"filename": "bad.bin", "bytes": b"\x00"}],
        }
        result = converter.convert(document)
        assert len(result) == 1

    def test_attachment_without_bytes_skipped(self):
        """Attachments without bytes key are skipped."""
        converter = UnifiedJiraDocumentConverter(include_attachments=True)
        mock_parser = MagicMock()
        mock_parser.parse_bytes.return_value = MagicMock(chunks=[])
        converter._parsing = mock_parser

        document = {
            "key": "ATT-4",
            "self": "https://jira.example.com/rest/api/2/issue/4",
            "fields": {
                "summary": "No bytes",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": None,
                "comment": {"comments": []},
            },
            "attachments": [{"filename": "empty.pdf"}],
        }
        result = converter.convert(document)
        assert len(result) == 1
        # parse_bytes should not be called for body (no description) or attachment (no bytes)

    def test_chunk_metadata_included(self):
        """Chunks with metadata get metadata field in output."""
        converter = UnifiedJiraDocumentConverter()
        mock_parser = MagicMock()
        mock_chunk = MagicMock()
        mock_chunk.contextualized_text = "chunk text"
        mock_chunk.metadata = {"headings": ["Section"]}
        mock_parser.parse_bytes.return_value = MagicMock(chunks=[mock_chunk])
        converter._parsing = mock_parser

        document = {
            "key": "META-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Metadata test",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": "some text",
                "comment": {"comments": []},
            },
        }
        result = converter.convert(document)
        body_chunks = result[0]["chunks"][1:]  # skip title chunk
        assert len(body_chunks) == 1
        assert body_chunks[0]["metadata"] == {"headings": ["Section"]}

    def test_comment_with_empty_body_skipped(self):
        """Comments with empty/None body are skipped."""
        converter = UnifiedJiraDocumentConverter()
        document = {
            "key": "CMT-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Empty comment",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": None,
                "comment": {"comments": [{"body": None}, {"body": ""}]},
            },
        }
        result = converter.convert(document)
        assert result[0]["id"] == "CMT-1"

    def test_hardbreak_in_adf(self):
        """Test hardBreak ADF node."""
        converter = UnifiedJiraDocumentConverter()
        document = {
            "key": "HB-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "HardBreak",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [
                                {"type": "text", "text": "line1"},
                                {"type": "hardBreak"},
                                {"type": "text", "text": "line2"},
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }
        result = converter.convert(document)
        assert "line1" in result[0]["text"]
        assert "line2" in result[0]["text"]

    def test_adf_list_items_separated_by_newline(self):
        """D3: sibling list items must not be run together on one line."""
        document = {
            "key": "LIST-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "List separator",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "bulletList",
                            "content": [
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "Alpha"}
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "Beta"}
                                            ],
                                        }
                                    ],
                                },
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }
        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "- Alpha\n" in text and "- Beta" in text, (
            f"list items must be newline-separated: {text!r}"
        )
        assert "Alpha  - Beta" not in text, (
            f"sibling list items must not run together with no separator: {text!r}"
        )

    def test_adf_ordered_list_uses_ordinals(self):
        """orderedList must render "1.", "2.", … — not "-" bullets."""
        document = {
            "key": "LIST-4",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Ordered list",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "orderedList",
                            "content": [
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "First"}
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "Second"}
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {"type": "text", "text": "Third"}
                                            ],
                                        }
                                    ],
                                },
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }
        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "1. First" in text, f"ordered list must number items: {text!r}"
        assert "2. Second" in text
        assert "3. Third" in text
        assert "- First" not in text, (
            f"orderedList must not fall back to bullet markers: {text!r}"
        )

    def test_adf_nested_list_separated_from_parent_item_text(self):
        """A nested list under a listItem must not run into the parent
        item's own paragraph text with no separator."""
        document = {
            "key": "LIST-5",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Nested list",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "bulletList",
                            "content": [
                                {
                                    "type": "listItem",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [
                                                {
                                                    "type": "text",
                                                    "text": "Parent item",
                                                }
                                            ],
                                        },
                                        {
                                            "type": "bulletList",
                                            "content": [
                                                {
                                                    "type": "listItem",
                                                    "content": [
                                                        {
                                                            "type": "paragraph",
                                                            "content": [
                                                                {
                                                                    "type": "text",
                                                                    "text": "Child item",
                                                                }
                                                            ],
                                                        }
                                                    ],
                                                }
                                            ],
                                        },
                                    ],
                                }
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }
        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "Parent item  -" not in text, (
            f"nested list must not run into parent item text: {text!r}"
        )
        assert "Parent item\n" in text and "- Child item" in text, (
            f"nested list must be newline-separated from parent text: {text!r}"
        )

    def test_adf_mention_and_inline_card_extracted(self):
        """D3: mention display name and inlineCard url must not be dropped."""
        document = {
            "key": "MEN-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Mentions",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [
                                {"type": "text", "text": "Assigned to "},
                                {
                                    "type": "mention",
                                    "attrs": {"id": "557058:abc", "text": "@Alice"},
                                },
                                {"type": "text", "text": " see "},
                                {
                                    "type": "inlineCard",
                                    "attrs": {"url": "https://example.com/card"},
                                },
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }
        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "@Alice" in text
        assert "https://example.com/card" in text

    def test_adf_media_emoji_date_status_extracted(self):
        """D3: media/emoji/date/status leaf attrs contribute to the text."""
        document = {
            "key": "LEAF-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Leaf nodes",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [
                                {
                                    "type": "media",
                                    "attrs": {
                                        "id": "media-1",
                                        "alt": "screenshot.png",
                                    },
                                },
                                {
                                    "type": "emoji",
                                    "attrs": {
                                        "shortName": ":smile:",
                                        "text": "😀",
                                    },
                                },
                                {
                                    "type": "date",
                                    "attrs": {"timestamp": "1700000000000"},
                                },
                                {
                                    "type": "status",
                                    "attrs": {"text": "In Progress"},
                                },
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }
        result = self.converter.convert(document)
        text = result[0]["text"]
        assert "screenshot.png" in text
        assert "\U0001f600" in text
        assert "1700000000000" in text
        assert "In Progress" in text

    def test_unknown_adf_node_with_content(self):
        """Unknown ADF node types with content are parsed recursively."""
        converter = UnifiedJiraDocumentConverter()
        document = {
            "key": "UNK-1",
            "self": "https://jira.example.com/rest/api/2/issue/1",
            "fields": {
                "summary": "Unknown node",
                "updated": "2024-01-01T12:00:00.000+0000",
                "description": {
                    "type": "doc",
                    "version": 1,
                    "content": [
                        {
                            "type": "panel",
                            "content": [
                                {
                                    "type": "paragraph",
                                    "content": [
                                        {"type": "text", "text": "Inside panel"}
                                    ],
                                }
                            ],
                        }
                    ],
                },
                "comment": {"comments": []},
            },
        }
        result = converter.convert(document)
        assert "Inside panel" in result[0]["text"]


@pytest.mark.parametrize("use_adf", [False, True])
def test_v2_jira_separates_primary_description_from_comments_and_attachments(use_adf):
    from types import SimpleNamespace

    def render(text):
        if not use_adf:
            return text
        return {
            "type": "doc",
            "version": 1,
            "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": text}]}
            ],
        }

    marker = "_jira_primary_description"
    issue = {
        "key": "DEPOT-7",
        "self": "https://jira.example.test/rest/api/2/issue/7",
        "fields": {
            "summary": "Adjust loading schedule",
            "updated": "2026-03-01T10:00:00+00:00",
            "description": render("Move bay inspections to dawn."),
            "comment": {
                "comments": [
                    {"body": render("Move bay inspections to dawn.")},
                    {"body": render("Notify the gate supervisor.")},
                ]
            },
        },
        "attachments": [{"filename": "inspections.md", "bytes": b"Attachment text."}],
    }
    parser = MagicMock()
    parser.parse_bytes.side_effect = lambda data, filename: SimpleNamespace(
        chunks=[
            SimpleNamespace(
                contextualized_text=data.decode(),
                metadata={marker: True, "heading": "Schedule"},
            )
        ]
    )
    converter = UnifiedJiraDocumentConverter(include_attachments=True)
    converter._parsing = parser

    [legacy] = converter.convert(issue)
    assert [call.args for call in parser.parse_bytes.call_args_list] == [
        (
            b"Move bay inspections to dawn.\n\nMove bay inspections to dawn.\n\nNotify the gate supervisor.",
            "content.md",
        ),
        (b"Attachment text.", "inspections.md"),
    ]
    assert all(marker not in chunk.get("metadata", {}) for chunk in legacy["chunks"])

    parser.reset_mock()
    [converted] = converter.convert_for_v2(issue)

    assert [call.args for call in parser.parse_bytes.call_args_list] == [
        (b"Move bay inspections to dawn.", "content.md"),
        (
            b"Move bay inspections to dawn.\n\nNotify the gate supervisor.",
            "content.md",
        ),
        (b"Attachment text.", "inspections.md"),
    ]
    assert converted["text"] == legacy["text"]
    assert converted["chunks"] == [
        {"indexedData": "DEPOT-7 : Adjust loading schedule"},
        {
            "indexedData": "Move bay inspections to dawn.",
            "metadata": {"heading": "Schedule", marker: True},
        },
        {
            "indexedData": "Move bay inspections to dawn.\n\nNotify the gate supervisor.",
            "metadata": {"heading": "Schedule"},
        },
        {
            "indexedData": "Attachment text.",
            "metadata": {"heading": "Schedule", "attachment": "inspections.md"},
        },
    ]


@pytest.mark.parametrize(
    ("description", "comment", "expected_primary"),
    [(None, "Pending review.", False), (" \n ", None, None), ("Approved.", None, True)],
)
def test_v2_jira_skips_empty_buffers(description, comment, expected_primary):
    from types import SimpleNamespace

    marker = "_jira_primary_description"
    issue = {
        "key": "DEPOT-7",
        "self": "https://jira.example.test/rest/api/2/issue/7",
        "fields": {
            "summary": "Adjust loading schedule",
            "updated": "2026-03-01T10:00:00+00:00",
            "description": description,
            "comment": {"comments": [{"body": comment}]},
        },
    }
    parser = MagicMock()
    parser.parse_bytes.side_effect = lambda data, filename: SimpleNamespace(
        chunks=[SimpleNamespace(contextualized_text=data.decode(), metadata={})]
    )
    converter = UnifiedJiraDocumentConverter()
    converter._parsing = parser

    [converted] = converter.convert_for_v2(issue)

    if expected_primary is None:
        parser.parse_bytes.assert_not_called()
        assert len(converted["chunks"]) == 1
    else:
        parser.parse_bytes.assert_called_once_with(
            (description or comment).encode(), "content.md"
        )
        [chunk] = converted["chunks"][1:]
        assert chunk.get("metadata", {}).get(marker, False) is expected_primary


@pytest.mark.parametrize(
    ("format_name", "has_primary"),
    [
        ("markdown_quote", False),
        ("markdown_mixed", True),
        ("markdown_lazy_quote", True),
        ("html_quote", False),
        ("adf_quote", False),
        ("adf_nested_mix", True),
    ],
)
def test_v2_jira_real_parser_keeps_quoted_text_out_of_primary_chunks(
    format_name, has_primary
):
    from indexed.protocols.models import JIRA_DESCRIPTION_MARKER

    primary = "Move the test terminal to the service lane."
    quoted = "Worker deadlock when moving a junction."
    diagnostic = "ERR_JUNCTION_LOCKED means the worker cannot acquire its lease."

    def paragraph(text):
        return {"type": "paragraph", "content": [{"type": "text", "text": text}]}

    quote_node = {"type": "blockquote", "content": [paragraph(quoted)]}
    if format_name == "adf_nested_mix":
        quote_node = {
            "type": "bulletList",
            "content": [
                {
                    "type": "listItem",
                    "content": [
                        paragraph("Diagnostic copied from a report"),
                        {
                            "type": "blockquote",
                            "content": [quote_node, paragraph(diagnostic)],
                        },
                    ],
                }
            ],
        }
    descriptions = {
        "markdown_quote": f"> {quoted}",
        "markdown_mixed": f"{primary}\n\n> {quoted}\n> {diagnostic}",
        "markdown_lazy_quote": f"> {quoted}\n{diagnostic}\n\n{primary}",
        "html_quote": f"<blockquote>\n\n{quoted}\n\n</blockquote>",
        "adf_quote": {"type": "doc", "version": 1, "content": [quote_node]},
        "adf_nested_mix": {
            "type": "doc",
            "version": 1,
            "content": [paragraph(primary), quote_node],
        },
    }
    issue = {
        "key": "DEPOT-7",
        "self": "https://jira.example.test/rest/api/2/issue/7",
        "fields": {
            "summary": "Adjust loading schedule",
            "updated": "2026-03-01T10:00:00+00:00",
            "description": descriptions[format_name],
        },
    }
    converter = UnifiedJiraDocumentConverter()
    [legacy] = converter.convert(issue)
    [converted] = converter.convert_for_v2(issue)

    assert converted["text"] == legacy["text"]
    assert converted["chunks"][0] == {
        "indexedData": "DEPOT-7 : Adjust loading schedule"
    }
    chunks = converted["chunks"][1:]
    marked = [
        chunk["indexedData"]
        for chunk in chunks
        if chunk.get("metadata", {}).get(JIRA_DESCRIPTION_MARKER)
    ]
    ordinary = [
        chunk["indexedData"] for chunk in chunks if chunk["indexedData"] not in marked
    ]
    assert any("Worker deadlock" in text for text in ordinary)
    assert all(
        "Worker deadlock" not in text and "ERR_JUNCTION_LOCKED" not in text
        for text in marked
    )
    if format_name in ("markdown_mixed", "markdown_lazy_quote", "adf_nested_mix"):
        assert any("ERR_JUNCTION_LOCKED" in text for text in ordinary)
    assert bool(marked) is has_primary
    if has_primary:
        assert any(primary in text for text in marked)


@pytest.mark.parametrize(
    ("format_name", "has_primary"),
    [
        ("adf_mention", False),
        ("adf_link", False),
        ("adf_mixed_paragraph", True),
        ("adf_nested_link", True),
        ("adf_card", True),
        ("wiki_link", False),
        ("wiki_mention", True),
        ("markdown_link", True),
        ("markdown_reference_definition", False),
    ],
)
def test_v2_jira_real_parser_preserves_reference_provenance(format_name, has_primary):
    from indexed.protocols.models import JIRA_DESCRIPTION_MARKER

    primary = "Move the shipping terminal to the service lane."
    secondary = "Follow the maintenance schedule."
    label = "ERR_CAROUSEL_STALL means the belt motor has stalled."
    url = "https://desk.example.test/browse/MACH-28"

    def text(content):
        return {"type": "text", "text": content}

    def paragraph(*content):
        return {"type": "paragraph", "content": list(content)}

    def adf(*content):
        return {"type": "doc", "version": 1, "content": list(content)}

    linked_label = {**text(label), "marks": [{"type": "link", "attrs": {"href": url}}]}
    mention = {"type": "mention", "attrs": {"id": "person-43", "text": label}}
    card = {"type": "inlineCard", "attrs": {"url": url}}
    nested_link = {
        "type": "bulletList",
        "content": [
            {
                "type": "listItem",
                "content": [paragraph(text(secondary), text(" "), linked_label)],
            }
        ],
    }
    descriptions = {
        "adf_mention": adf(paragraph(mention)),
        "adf_link": adf(paragraph(linked_label)),
        "adf_mixed_paragraph": adf(
            paragraph(text(primary)),
            paragraph(text(secondary), text(" "), linked_label),
        ),
        "adf_nested_link": adf(paragraph(text(primary)), nested_link),
        "adf_card": adf(
            paragraph(text(primary)), paragraph(text(secondary), text(" "), card)
        ),
        "wiki_link": f"[{label}|{url}]",
        "wiki_mention": f"{primary}\n\n{secondary} [~accountid:person-43]",
        "markdown_link": f"{primary}\n\n{secondary} [{label}]({url})",
        "markdown_reference_definition": f"[{label}][repair]\n\n[repair]: {url}",
    }
    issue = {
        "key": "DEPOT-7",
        "self": "https://jira.example.test/rest/api/2/issue/7",
        "fields": {
            "summary": "Adjust loading schedule",
            "updated": "2026-03-01T10:00:00+00:00",
            "description": descriptions[format_name],
        },
    }
    converter = UnifiedJiraDocumentConverter()
    [legacy] = converter.convert(issue)
    [converted] = converter.convert_for_v2(issue)

    assert converted["text"] == legacy["text"]
    assert converted["chunks"][0] == legacy["chunks"][0]
    chunks = converted["chunks"][1:]
    marked = [
        chunk["indexedData"]
        for chunk in chunks
        if chunk.get("metadata", {}).get(JIRA_DESCRIPTION_MARKER) is True
    ]
    ordinary = [
        chunk["indexedData"]
        for chunk in chunks
        if chunk.get("metadata", {}).get(JIRA_DESCRIPTION_MARKER) is not True
    ]
    reference = {
        "adf_card": "MACH-28",
        "wiki_mention": "person-43",
    }.get(format_name, "ERR_CAROUSEL_STALL")
    assert any(reference in chunk for chunk in ordinary)
    assert all(reference not in chunk and secondary not in chunk for chunk in marked)
    assert bool(marked) is has_primary
    if has_primary:
        assert any(primary in text for text in marked)
