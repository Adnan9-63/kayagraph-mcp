# KayaGraph MCP

Deterministic AEC specification compliance, 3-state bid leveling, 10,000-trial PERT/Beta delivery risk forecasting, Inverse-Z3 product discovery, and grounded HITL audit server (`mcp==2.3.0`).

## Architecture

- **MCP v2 + REST Bridge (`src/server.py`, `src/api_bridge.py`)**: Stateless Streamable HTTP at `/mcp` and `stdio` transport alongside thin `/api/*` endpoints and on-demand `pypdfium2` PNG citation rendering (`/api/pdf-page/{sha256}/{page_num}`).
- **Deterministic Engines (`src/engines/`)**:
  - `normalizer.py`: Acronym & unit normalization (`100,000 A` -> `100.0 kAIC`, `°F` -> `°C`, `bar` -> `psig`, `CPT`, `FWT`/`FAT`, `Cu`/`Al`).
  - `z3_compiler.py`: 5-operator Z3 Constraint IR (`GTE`, `LTE`, `RANGE`, `EQ_OR_IN_SET`, `BOOL_OR_PROHIBITED` + `IMPLIES`) using `push()/pop()` + `assert_and_track`, plus Inverse-Z3 OEM ranking.
  - `grounding.py`: Stage 1 RapidFuzz (`partial_ratio >= 88.0`) + Stage 2 CPU ONNX `cross-encoder/nli-deberta-v3-small` (`onnx/model_quint8_avx2.onnx`).
  - `parser.py`: Stage 1 `pypdfium2` fast scan + Stage 2 `Docling` in an isolated subprocess cached by SHA-256.
  - `bid_math.py`, `monte_carlo.py`, `calibration.py`: Pure-Python 3-state `PricingState` math, 10k-trial NetworkX CPM simulation, and deterministic confidence calibration.
- **Next.js Standalone UI (`ui/`)**: Dark-mode AEC Audit & HITL Inspector (`node:24-alpine`, `output: "standalone"`).

## Running with 1-Command Docker Compose

### Cloud Hybrid (Default)
```bash
docker compose up --build
```
- UI: `http://localhost:3000`
- MCP Endpoint: `http://localhost:8000/mcp`
- REST Bridge Health: `http://localhost:8000/api/health`

### Air-Gapped Private Mode
```bash
docker compose --profile airgap up --build
```
- Places `mcp-server-airgap` on the `internal: true` `airgap_internal` network (zero internet egress), enforcing `KAYA_PRIVATE_MODE=true` and `DEPLOYMENT_MODE=private` against the internal `ollama` service (`OLLAMA_KV_CACHE_TYPE=q8_0`).
- **Host Ollama Override:** If using an already-running Ollama daemon on the host instead of the containerized `ollama` service, add `extra_hosts: ["host.docker.internal:host-gateway"]` on `mcp-server-airgap` (or run on the host bridge) and set `AIRGAP_OLLAMA_BASE_URL=http://host.docker.internal:11434/v1`.

## Local Development & Verification

```bash
uv run python scripts/fetch_public_corpus.py
uv run python scripts/generate_grounded_bids.py
uv run pytest tests/ evals/ -v
uv run python evals/run_benchmark.py
```
