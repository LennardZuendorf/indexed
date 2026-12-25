#!/usr/bin/env bash
# OSV audit of the synced environment. An advisory with no published fix cannot
# be satisfied by upgrading: scripts/osv_audit_ignores.py keys each exemption to
# the exact installed version and gives it a review date.
set -euo pipefail
cd "$(dirname "$0")/.."
site_packages="$(uv run python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')"
pillow_version="$(uv run python -c 'import PIL; print(PIL.__version__)')"
ignores="$(uv run python scripts/osv_audit_ignores.py "$pillow_version")"
echo "pillow $pillow_version -> ${ignores:-no exemptions}"
# shellcheck disable=SC2086 # one flag per word
uv tool run pip-audit --vulnerability-service osv $ignores --path "$site_packages"
