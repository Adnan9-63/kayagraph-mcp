#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

export HF_HUB_DISABLE_XET=1
export OLLAMA_KV_CACHE_TYPE=q8_0

# Ensure a fresh demo ledger DB while preserving .cache/parsed/ for instant warm PDFs
rm -f "$ROOT_DIR/.cache/kayagraph_ledger.db"

STANDALONE_DIR="$ROOT_DIR/ui/.next/standalone"
if [ ! -f "$STANDALONE_DIR/server.js" ]; then
  echo "[KayaGraph] Building Next.js standalone UI..."
  pushd "$ROOT_DIR/ui" >/dev/null
  if [ ! -d "node_modules" ]; then npm ci; fi
  npm run build
  popd >/dev/null
fi

if [ -d "$ROOT_DIR/ui/.next/static" ]; then
  mkdir -p "$STANDALONE_DIR/.next"
  cp -R "$ROOT_DIR/ui/.next/static" "$STANDALONE_DIR/.next/"
fi
if [ -d "$ROOT_DIR/ui/public" ]; then
  cp -R "$ROOT_DIR/ui/public" "$STANDALONE_DIR/"
fi

cleanup() {
  echo "[KayaGraph] Shutting down demo servers..."
  if [ -n "${API_PID:-}" ]; then kill "$API_PID" 2>/dev/null || true; fi
  if [ -n "${UI_PID:-}" ]; then kill "$UI_PID" 2>/dev/null || true; fi
}
trap cleanup EXIT INT TERM

echo "[KayaGraph] Starting MCP + REST API bridge on http://127.0.0.1:8000 ..."
uv run uvicorn src.api_bridge:app --host 127.0.0.1 --port 8000 &
API_PID=$!

echo "[KayaGraph] Starting Next.js standalone HITL UI on http://127.0.0.1:3000 ..."
(
  cd "$STANDALONE_DIR"
  HOSTNAME="127.0.0.1" PORT="3000" exec node server.js
) &
UI_PID=$!

READY=0
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:8000/api/health" >/dev/null 2>&1 && curl -fsS "http://127.0.0.1:3000" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done

if [ "$READY" -ne 1 ]; then
  echo "[KayaGraph] ERROR: Demo servers did not become healthy within 60s." >&2
  exit 1
fi

echo "[KayaGraph] Running Pack A warm-up audit..."
curl -fsS -X POST "http://127.0.0.1:8000/api/audit/run" \
  -H "Content-Type: application/json" \
  -d '{"pack_id":"pack_a","deployment_mode":"cloud"}' >/dev/null

echo "[KayaGraph] Demo ready!"
echo "  UI:   http://127.0.0.1:3000"
echo "  API:  http://127.0.0.1:8000/api/health"
echo "  MCP:  http://127.0.0.1:8000/mcp"
echo "Press Ctrl+C to stop both servers."

wait
