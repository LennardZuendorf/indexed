def resolve_manifest(entry):
    if entry.signature is None:
        raise ManifestError("manifest signature missing")
    return entry.bytes
