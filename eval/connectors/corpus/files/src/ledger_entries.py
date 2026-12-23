"""Append-only ledger entries and balance snapshots."""

SNAPSHOT_EVERY = 500


class UnbalancedTransaction(Exception):
    """Debits and credits of a transaction do not add up to zero."""


def post_transaction(store, entries: list) -> None:
    """Write all entries of one transaction, or none of them."""
    if sum(entry.amount_minor for entry in entries) != 0:
        raise UnbalancedTransaction([entry.account for entry in entries])
    with store.atomic():
        for entry in entries:
            store.append(entry)


def balance(store, account: str) -> int:
    """Start from the newest snapshot and add the entries written after it."""
    snapshot = store.latest_snapshot(account)
    later = store.entries_after(account, snapshot.position)
    return snapshot.amount_minor + sum(entry.amount_minor for entry in later)
