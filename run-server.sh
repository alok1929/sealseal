#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi
cd server
PORT="${LAB_PORT:-8780}"
if [[ -z "${VIRTUAL_ENV:-}" ]]; then
  echo "Tip: activate a venv with deps first (see web/package.json notes or pip install -r requirements.txt)"
fi
export PYTHONPATH="$(pwd)"
BUNDLE_DIR="$(cd .. && pwd)/server/nltk_data"
VOICERA_BUNDLE="$(cd ../.. && pwd)/VoicEra/apps/runtime/nltk_data"
if [[ -d "$BUNDLE_DIR/tokenizers/punkt_tab/english" ]]; then
  export NLTK_DATA="$BUNDLE_DIR"
elif [[ -d "$VOICERA_BUNDLE/tokenizers/punkt_tab/english" ]]; then
  export NLTK_DATA="$VOICERA_BUNDLE"
fi
exec uvicorn app:app --host 0.0.0.0 --port "$PORT" --reload