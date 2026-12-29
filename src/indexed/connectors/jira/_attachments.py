"""Which attachment failures leave a document to be fetched again."""


def may_succeed_later(status: int | None) -> bool:
    """The rule of ``fail_if_transient``; a lasting refusal (403, 404) is final."""
    return status is None or status >= 500 or status in (401, 408, 429)
