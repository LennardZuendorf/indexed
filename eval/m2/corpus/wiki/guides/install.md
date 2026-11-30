# Install Orbit

Orbit is a Python 3.12+ command-line tool. Install it as an isolated tool so its
dependencies do not leak into a project environment.

## With uv

```bash
uv tool install orbit-cli
orbit --version
```

## Initialize a workspace

Run `orbit init` in the repository root. It writes `orbit.toml`, creates the local
store under `.orbit/`, and downloads the embedding model into the HuggingFace
cache. The download is the only networked step; later searches work offline.

## First index

```bash
orbit index create --name wiki --source files --path docs/wiki
orbit search "how do I rotate the registry token"
```

The model download honors `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY`. Set them
before `orbit init` if the machine has no direct internet access.
