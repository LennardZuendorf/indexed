"""Lease the snapshot used to select and attribute a response."""


def search_snapshot(store, workspace, query):
    with store.lease(workspace) as snapshot:
        ranked = snapshot.rank(query)
        return snapshot.build_evidence(ranked)


def open_reference(store, workspace, reference):
    if reference.workspace != workspace:
        raise PermissionError("reference is outside the request workspace")
    return store.open_checked(reference.generation, reference.digest)
