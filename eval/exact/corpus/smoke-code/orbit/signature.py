def check(sig):
    if not sig:
        raise ManifestError('signature not valid')
