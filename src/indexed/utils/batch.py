from loguru import logger

from .strict_reads import (
    IncompleteReadError,
    describe_failure,
    strict_reads_enabled,
)


def read_items_in_batches(
    read_batch_func,
    fetch_items_from_result_func,
    fetch_total_from_result_func,
    batch_size,
    max_skipped_items_in_row=3,
    itemsName="items",
    cursor_parser=None,
    strict: bool | None = None,
    source: str | None = None,
):
    """Yield every item of a paginated listing.

    Once ``cursor_parser`` has returned a cursor, the cursor alone ends the
    listing, whatever the total says. Otherwise pages are read by offset up to the
    total; when ``fetch_total_from_result_func`` returns ``None``, up to the
    first empty page. A source listing (``indexed.protocols.sync``) uses one of
    these two, because a total that is too low would look like deleted documents.

    An unreadable item is skipped, and an early empty page ends the listing.
    Strict (``None`` follows :func:`strict_reads`) raises for both instead,
    naming ``source``.
    """
    if strict is None:
        strict = strict_reads_enabled()
    where = f"{source}: " if source else ""
    are_there_more_items_to_read = True
    start_at = 0
    number_of_items_to_read_one_by_one = 0
    skipped_items_in_row = 0
    total = None
    cursor = None
    previous_page = None

    while are_there_more_items_to_read:
        current_batch_size = (
            batch_size if number_of_items_to_read_one_by_one == 0 else 1
        )
        try:
            if cursor_parser is not None:
                read_result = read_batch_func(
                    start_at, current_batch_size, cursor=cursor
                )
            else:
                read_result = read_batch_func(start_at, current_batch_size)
        except IncompleteReadError:
            raise
        except Exception as e:
            if current_batch_size == 1:
                if strict:
                    raise IncompleteReadError(
                        f"{where}could not read {itemsName} at position "
                        f"{start_at}: {describe_failure(e)}"
                    ) from None
                if skipped_items_in_row >= max_skipped_items_in_row:
                    logger.error(
                        f"Max number of skipped {itemsName} in row ({max_skipped_items_in_row}) was reached. Stopping reading."
                    )
                    raise e

                logger.warning(
                    f"Skipping one of {itemsName} at position {start_at} because of an error: {e}"
                )
                skipped_items_in_row += 1
                start_at += 1
                are_there_more_items_to_read = (
                    start_at < total if total is not None else True
                )
            number_of_items_to_read_one_by_one = current_batch_size
            continue

        skipped_items_in_row = 0
        if number_of_items_to_read_one_by_one != 0:
            number_of_items_to_read_one_by_one -= 1

        items = fetch_items_from_result_func(read_result)
        total = fetch_total_from_result_func(read_result)
        previous_cursor = cursor
        cursor = cursor_parser(read_result) if cursor_parser is not None else None

        # Without a total only an empty page ends it: catch an ignored offset.
        if cursor_parser is None and total is None:
            if items and items == previous_page:
                message = f"{where}the same page of {itemsName} came back"
                if strict:
                    raise IncompleteReadError(message)
                logger.warning(f"batch pagination stopped: {message}")
                break
            previous_page = list(items)

        logger.debug(
            f"New batch with {len(items)} {itemsName} was read, already read {start_at + len(items)} from {total}"
        )

        for item in items:
            yield item

        start_at = start_at + len(items)

        # A server that never sent a cursor but a total is read by offset.
        if cursor_parser is not None and (
            cursor is not None or previous_cursor is not None or total is None
        ):
            are_there_more_items_to_read = cursor is not None
            if cursor is not None and cursor == previous_cursor:
                message = f"{where}the same cursor came back for {itemsName}"
                if strict:
                    raise IncompleteReadError(message)
                logger.warning(f"batch pagination stopped: {message}")
                break
            continue
        if total is None:
            are_there_more_items_to_read = len(items) > 0
            continue
        are_there_more_items_to_read = start_at < total

        if len(items) == 0 and are_there_more_items_to_read:
            if strict:
                raise IncompleteReadError(
                    f"{where}empty {itemsName} page at position {start_at} of {total}"
                )
            # R12.5: this generator is consumed by production readers
            # (UnifiedJiraDocumentReader, ConfluenceDocumentReader) that do
            # not catch exceptions from it, so raising here would crash the
            # whole indexing job on what may be a benign empty page
            # (permission filtering, eventual consistency, a stale total).
            # Terminate gracefully instead — still ends the loop
            # (start_at would never advance again), but returns the items
            # collected so far rather than blowing up the caller.
            logger.warning(
                f"batch pagination stopped: empty {itemsName} page at "
                f"start_at={start_at} with total={total} > start_at; "
                "returning items collected so far"
            )
            break
