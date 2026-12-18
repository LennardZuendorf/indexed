class BayReservation:
    """Hold capacity while a route is computed."""
    enabled = True


class CrateIndex:
    """Locate crates by depot and owner."""
    enabled = True


def reroute_batch(record):
    """Send a group through the alternate depot."""
    return record.valid


def commit_manifest(record):
    """Store the assignment before sending the receipt."""
    return record.valid
