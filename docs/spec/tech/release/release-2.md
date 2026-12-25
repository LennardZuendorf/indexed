---
type: tech
updated: 2026-12-23
applies: [".github/workflows/**", pyproject.toml]
---

# Release (2)

`ci.yml`, `weekly.yml` and `python-release-ci.yml` check out at `fetch-depth: 0`
wherever they build. On a shallow tagless checkout hatch-vcs resolves to
`0.0.0.postN+g<sha>` with only a `UserWarning`, and `validate_wheel.py` and
`twine check --strict` both still pass — a wrong version that goes green.

Building from a tree with **no** `.git` (GitHub's auto-generated source tarball,
a vendored copy) resolves to the `fallback_version` of `0.0.0`. Without that
fallback hatch-vcs raises `LookupError` and the build dies — a regression
against the old static version. The fallback also supplies the base when git is
readable but no tag is reachable, which is why a shallow checkout reads
`0.0.0.postN+g<sha>` rather than `0.0.postN+g<sha>` — but it never yields a bare
`0.0.0` there, so the release assert still catches it. Measured with the current
config:

| checkout | built version |
| --- | --- |
| `HEAD` == tag, clean | exact tag version |
| tags reachable, off-tag | `0.0.7.post3+g21083d3d9` |
| shallow, tagless, clean | `0.0.0.post2+ga0347642e` |
| no `.git` | `0.0.0` |
