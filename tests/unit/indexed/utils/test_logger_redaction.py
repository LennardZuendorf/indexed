import logging

import pytest
from loguru import logger

from indexed.utils.logger import bootstrap_logging

_URL = "https://files.test/a.pdf?X-Amz-Signature=sekret&X-Amz-Expires=3600"


@pytest.fixture
def restore_logging():
    yield
    bootstrap_logging()


@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize("name", ["httpx", "httpcore.http11"])
def test_http_client_records_lose_their_query(restore_logging, name, debug):
    bootstrap_logging("DEBUG" if debug else "INFO", debug=debug)
    lines: list[str] = []
    logger.add(lines.append, level="DEBUG", format="{message}")

    logging.getLogger(name).info('HTTP Request: GET %s "HTTP/1.1 200 OK"', _URL)
    logging.getLogger(name).debug("headers=[(b'location', b'%s')]", _URL)

    assert "sekret" not in "".join(lines)
    assert 'GET https://files.test/a.pdf?[redacted] "HTTP/1.1 200 OK"' in lines[0]


def test_other_records_are_left_alone(restore_logging):
    bootstrap_logging("INFO")
    lines: list[str] = []
    logger.add(lines.append, level="DEBUG", format="{message}")

    logging.getLogger("indexed.test").info("why?because")

    assert "why?because" in lines[0]
