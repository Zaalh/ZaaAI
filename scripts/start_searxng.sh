#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

export SEARXNG_SETTINGS_PATH="$PWD/.local/searxng-settings/settings.yml"
exec "$PWD/.local/searxng-venv/bin/searxng-run"
