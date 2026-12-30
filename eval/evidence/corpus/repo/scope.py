"""Resolve the requested workspace before loading any project data."""


def resolve_workspace(explicit, roots, configured_default):
    if explicit is not None:
        return explicit
    for root in roots:
        if root.has_project_definition():
            return root
    return configured_default
