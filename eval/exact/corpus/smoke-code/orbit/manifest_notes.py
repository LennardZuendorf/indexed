def resolve_manifest(link):
    return link.address


class ManifestError(Exception):
    """The sidecar digest disagreed with the copied file."""
