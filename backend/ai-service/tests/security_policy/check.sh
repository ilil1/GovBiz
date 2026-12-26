#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export PROMPTFOO_DISABLE_TELEMETRY=1 PROMPTFOO_DISABLE_UPDATE=1 PROMPTFOO_DISABLE_SHARING=1
export PROMPTFOO_PYTHON="$PWD/.venv/bin/python" PYTHONPATH="$PWD"
export GOVBIZ_SAAS_ENABLED=false GOVBIZ_SAAS_CAPTURE_SECURITY_EXCERPTS=false
export HF_HUB_OFFLINE=1
promptfoo eval -c tests/security_policy/promptfooconfig.yaml --no-cache --no-share --no-write --max-concurrency 1
