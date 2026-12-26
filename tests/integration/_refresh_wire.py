"""A Jira Cloud collection served by the mocked wire to every Python subprocess.

``wire_worker.py`` installs the wire and then runs the real worker. ``control.json`` steers the source; ``requests.log`` records who
asked for what.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from indexed.core import engine
from indexed.eval import connector_suite as suite
from indexed.eval.connector_wire import MockApis
from indexed.eval.runner import RunConfig
from indexed.eval.runtime_config import evaluation_config

CORPUS = Path(__file__).resolve().parents[2] / "eval" / "connectors" / "corpus"
COLLECTION = "payments"
LISTING = "/rest/api/3/search/jql"

_WORKER = """
import json, os, sys, time
from dataclasses import replace

from indexed.eval.connector_wire import MockApis, WireStatus

_CONTROL = os.environ["MOCK_WIRE_CONTROL"]
_apis = MockApis(__import__("pathlib").Path(os.environ["MOCK_WIRE_CORPUS"]))
_records = list(_apis.records["jiraCloud"])
_respond = _apis.respond


def respond(request):
    with open(_CONTROL) as handle:
        control = json.load(handle)
    with open(os.environ["MOCK_WIRE_LOG"], "a") as log:
        log.write(f"{os.getpid()} {request.path}\\n")
    if request.path.endswith("/search/jql"):
        time.sleep(control.get("delay", 0))
    if control.get("revoked"):
        raise WireStatus(401, {"errorMessages": ["Unauthorized"]})
    _apis.records["jiraCloud"] = [
        replace(r, **control.get("edits", {}).get(r.id, {}))
        for r in _records
        if r.id not in control.get("deleted", [])
    ]
    return _respond(request)


_apis.respond = respond
_installed = _apis.installed()
_installed.__enter__()

from indexed.mcp.refresh_worker import main

sys.exit(main())
"""


@dataclass
class WireCollection:
    store: Path
    harness: Path

    @property
    def worker(self) -> Path:
        return self.harness / "wire_worker.py"

    def control(self, **values: object) -> None:
        staged = self.harness / "control.tmp"
        staged.write_text(json.dumps(values))
        os.replace(staged, self.harness / "control.json")

    def fetching_processes(self) -> set[str]:
        log = self.harness / "requests.log"
        lines = log.read_text().splitlines() if log.exists() else []
        return {line.split()[0] for line in lines if line.endswith(LISTING)}

    def manifest(self) -> dict:
        path = self.store / COLLECTION / "manifest.json"
        return json.loads(path.read_text())

    def age(self, hours: float = 2) -> str:
        """Make the collection due by moving its last update back."""
        manifest = self.manifest()
        then = datetime.now(timezone.utc) - timedelta(hours=hours)
        manifest["updatedTime"] = then.isoformat()
        path = self.store / COLLECTION / "manifest.json"
        staged = path.with_suffix(".tmp")
        staged.write_text(json.dumps(manifest))
        os.replace(staged, path)
        return manifest["updatedTime"]

    def env(self) -> dict[str, str]:
        return {
            **os.environ,
            "MOCK_WIRE_CONTROL": str(self.harness / "control.json"),
            "MOCK_WIRE_CORPUS": str(CORPUS),
            "MOCK_WIRE_LOG": str(self.harness / "requests.log"),
            "ATLASSIAN_EMAIL": "eval@harbor.example",
            "ATLASSIAN_TOKEN": "mock-token-value",
        }


def build(home: Path, harness: Path) -> WireCollection:
    """Index the mocked Jira project into the global store under ``home``."""
    harness.mkdir()
    store = home / ".indexed" / "data" / "collections"
    wire = WireCollection(store, harness)
    wire.worker.write_text(_WORKER)
    wire.control()
    (config,) = suite._source_configs(["jiraCloud"])
    config = config.model_copy(update={"name": COLLECTION})
    with evaluation_config(RunConfig(engine="2")), MockApis(CORPUS).installed():
        engine.create(
            [config],
            engine="2",
            use_cache=False,
            collections_path=str(store),
            connector_factory=lambda cfg: suite.build_connector("jiraCloud", CORPUS),
        )
    return wire
