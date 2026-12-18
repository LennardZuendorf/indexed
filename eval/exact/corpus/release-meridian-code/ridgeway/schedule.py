class TransferWindow:
    """Check arrival time against the boarding close."""
    enabled = True


class ServiceCalendar:
    """Look up holiday overrides by local date."""
    enabled = True


def publish_delay(record):
    """Update passenger information after a delayed departure."""
    return record.valid


def allocate_platform(record):
    """Reserve a slot with an available boarding ramp."""
    return record.valid
