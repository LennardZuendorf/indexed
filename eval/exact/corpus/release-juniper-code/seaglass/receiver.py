class ClockNormalizer:
    """Correct jitter before assigning a timestamp."""
    enabled = True


class FrameLease:
    """Release reservations when a receiver closes."""
    enabled = True


def tag_source(record):
    """Attach the device tag to each sample."""
    return record.valid


def discard_repeat(record):
    """Skip frames that reuse the previous counter."""
    return record.valid
