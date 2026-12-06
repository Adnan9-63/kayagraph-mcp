# KayaGraph MCP

**Kaya AI Grand Challenge Edition 2 — Track 03: Vertical Agents (Students Division)**

Deterministic AEC engineering verification server (`mcp==2.3.0`) that audits construction specifications, vendor submittals, commercial bid schedules, delivery schedules, and vendor pre-qualification with formal SMT solving, pure-Python arithmetic, Monte Carlo CPM forecasting, and verified document citations.

---

## Architecture

```
+-----------------------------------------------------------------------------+
|                     Amber / MCP Client / Next.js UI (:3000)                 |
+---------------------------------------+-------------------------------------+
                                        |
              +-------------------------+-------------------------+
              |  stdio (`src.server`)   OR   HTTP :8000           |
              |                              ├─ /mcp  (MCP v2)    |
              |                              └─ /api/* (REST)     |
              +-------------------------+-------------------------+
                                        |
+---------------------------------------v-------------------------------------+
|                    Closed-Loop Orchestrator (`src/specialists/`)             |
|   Strict specialist isolation (zero cross-agent context leakage)            |
|                                                                             |
|  [1] Spec Auditor       [2] Bid Leveler        [3] Delivery Risk            |
|  [4] Product Discovery  [5] Vendor Pre-Qual                                 |
+----+-------------------------+-----------------------+----------------------+
     |                         |                       |
     v                         v                       v
+-----------------------------------------------------------------------------+
|               Deterministic Verification & Extraction Core                  |
|                                                                             |
|  • Two-Stage Parser: pypdfium2 (<0.25s scan) -> Docling (isolated subproc)  |
|  • AEC Normalizer: 100,000 A -> 100.0 kAIC, °F -> °C, bar -> psig, CPT/FWT  |
|  • Z3 SMT Compiler: 5-op IR + IMPLIES via push()/pop() + assert_and_track   |
|  • Triple Grounding: RapidFuzz (>=88%) + ONNX quint8 AVX2 DeBERTa-v3 NLI    |
|  • Bid Math: 3-state PricingState + subtotal audit + tariff escalation      |
|  • Schedule Risk: 10,000-trial vectorized PERT/Beta over NetworkX CPM DAG   |
|  • Dual Calibration: extraction_confidence (ECE) vs auto_approval_trust     |
|  • Unified LLM Router: Prompt-injection firewall + Air-gap socket guard     |
+---------------------------------------+-------------------------------------+
                                        |
                                        v
+-----------------------------------------------------------------------------+
|     PostgreSQL 16 Alpine (`mem_limit: 256m`) / SQLite Fallback Ledger       |
|  parsed_documents | project_graph_runs | action_outbox (uuid5) | audit_ledger |
+-----------------------------------------------------------------------------+
```

---

## 3-Minute Quickstart

### (a) Local Development (`uv` + Next.js)

```bash
# 1. Install Python 3.12 dependencies (CPU-only PyTorch)
UV_TORCH_BACKEND=cpu uv sync --python 3.12

# 2. Fetch public UFGS/OEM corpus PDFs & generate grounded vendor bid fixtures
uv run python scripts/fetch_public_corpus.py
uv run python scripts/generate_grounded_bids.py

# 3. Start MCP v2 + REST Bridge server (:8000)
uv run uvicorn src.api_bridge:app --host 127.0.0.1 --port 8000

# 4. In a second terminal, start the Next.js HITL Inspector UI (:3000)
cd ui && npm install && npm run dev
```

### (b) 1-Command Docker Compose (Cloud Hybrid Default)

```bash
docker compose up --build
```
- Next.js HITL Inspector UI: `http://localhost:3000`
- MCP Streamable HTTP Endpoint: `http://localhost:8000/mcp`
- REST Bridge Health: `http://localhost:8000/api/health`

### (c) Air-Gapped Private Mode (Zero Internet Egress)

```bash
docker compose --profile airgap up --build
```
- Runs `mcp-server-airgap` on the `internal: true` Docker network (`airgap_internal`) with `KAYA_PRIVATE_MODE=true` and `DEPLOYMENT_MODE=private`, communicating solely with `postgres` and `ollama` (`OLLAMA_KV_CACHE_TYPE=q8_0`, `qwen3:4b`, `reasoning_effort="none"`, `think=False`).
- **Host Ollama Override:** To connect to an Ollama daemon running on the host instead of the container service, set `AIRGAP_OLLAMA_BASE_URL=http://host.docker.internal:11434/v1` and add `extra_hosts: ["host.docker.internal:host-gateway"]` to `mcp-server-airgap`.

### (d) Connecting Amber or MCP Inspector

- **Streamable HTTP (`/mcp`):** `http://127.0.0.1:8000/mcp` (Stateless Streamable HTTP, `json_response=True`, `output_schema` + `structured_content` enabled on all tools).
- **`stdio` Transport:**
  ```bash
  HF_HUB_DISABLE_XET=1 uv run python -m src.server --transport stdio
  ```

---


## Local Development & Verification

```bash
uv run pytest tests/ evals/ -v
```
