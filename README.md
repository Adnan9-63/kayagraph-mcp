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

Or launch both servers together with a single warm-up script (`:8000` + `:3000` standalone):
```bash
# macOS / Linux
./scripts/start_demo.sh

# Windows PowerShell
.\scripts\start_demo.ps1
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

## Models, Cost & Latency (`evals/BENCHMARK_REPORT.md`)

Measured live on Windows (i7-1355U, 16 GB RAM, CPU-only, `OLLAMA_KV_CACHE_TYPE=q8_0`).

| Mode | Model | Status | Latency | Tokens (In / Out) | Cost (USD) | Peak RSS | Field Accuracy |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| Deterministic (Z3 + ONNX) | `kayagraph-orchestrator-v2` | measured | 2,561.4 ms | 0 / 0 | $0.0000 | 420.8 MB | 100.0% |
| Cloud Hybrid | `gemini-3.5-flash-lite` | measured | 7,280.5 ms | 835 / 72 | $0.000431 | 427.6 MB | 100.0% |
| Air-Gapped Private (Ollama) | `qwen3:4b` | measured | 175,666.5 ms | 823 / 117 | $0.0000 | 427.5 MB* | 100.0% |

*\*`427.5 MB` is Python process RSS during the end-to-end suite; inside the air-gapped runner, Ollama loads `qwen3:4b` at `num_ctx=4096`. Both `gemini-3.5-flash-lite` and air-gapped `qwen3:4b` achieved `100.0%` extraction accuracy, `100.0%` anchor-span hit rate, and surfaced all `3/3` Z3 violations.*

---

## Visual Verification & Risk Charts (`docs/assets/`)

![Leveled Bid Waterfall](docs/assets/01_leveled_bid_waterfall.png)

![Monte Carlo Delivery Risk](docs/assets/02_monte_carlo_delivery_risk.png)

![Verification Scorecard](docs/assets/03_verification_scorecard.png)

---

## Evaluation & Anti-Hallucination Scorecard

| Suite / Metric | Measured Result |
| :--- | ---: |
| Full Pytest Suite (`tests/` + `evals/`) | **22 / 22 passed** (zero warnings) |
| Golden Pack A (`Div 26 Switchboards`) | 3/3 Z3 violations caught; `$15,000` subtotal mismatch caught; Rank Flip `#1 -> #3` (`$1,190,000` -> `$1,550,500`); P80 slip & Inverse-Z3 equivalent found |
| Unseen Holdout Pack B (`Div 23 Chillers`, `UFGS 23 64 10`) | Cascade `150 psig` & FWT violations + `$12,000` math mismatch caught zero-shot |
| Unseen Holdout Generator (`Div 26 32 13`, `2500 kW` Upload & MCP) | Cold `POST /api/audit/upload` + `/mcp` catches NFPA 110 deviation, crane rigging exclusion, and `$20,000` math error |
| Adversarial Suite | Fake SKU (`EATON-MDS-999X-FAKE`) rejected; unknown vendor (`Phantom Switchgear LLC`) abstained (`NO_MATCH_FOUND`, confidence `0.15`); fake CSI (`26 99 99`) `0` citations; prompt injection blocked; 25-trial bid math fuzzing `0.00%` error; non-loopback air-gap socket blocked |
| Citation Grounding % | **100.00% (87 / 87)** |
| Abstention Precision | **100.00%** |
| Auto-Approved Violation Rate | **0.00%** |
| Extraction ECE (`extraction_confidence` vs accuracy) | **0.0120** (target `< 0.08`) |
| Mean Auto-Approval Trust (Flagged vs Clean) | **0.3400** (gated `< 0.80`) vs **0.8800** (`>= 0.80`) |

All downloaded UFGS/UH/OEM PDFs, SHA-256 hashes, and synthetic benchmark notes are logged in [data/SOURCES.md](data/SOURCES.md).

---

## Verified Research Foundations

- **Docling** — *Docling Technical Report* ([arXiv:2408.09869](https://arxiv.org/abs/2408.09869))
- **Docling Layout** — *Efficient Layout Analysis for Document Conversion* ([arXiv:2509.11720](https://arxiv.org/abs/2509.11720))
- **VeriCite** — *Verifiable Citation Grounding for Document-Level Claims* ([arXiv:2510.11394](https://arxiv.org/abs/2510.11394))
- **Neurosymbolic Offer Validation** — *Formal Constraint Checking over Commercial Proposals* ([arXiv:2604.05539](https://arxiv.org/abs/2604.05539))
- **VeriFin** — *Deterministic Financial & Tabular Arithmetic Verification* ([arXiv:2608.10213](https://arxiv.org/abs/2608.10213))
- **AgentAbstain** — *Selective Abstention Under Missing or Conflicting Evidence* ([arXiv:2607.10059](https://arxiv.org/abs/2607.10059))
- **Conformity Breaks Conformal Prediction** — *Independent Multi-Agent Isolation for Calibrated Decisions* ([arXiv:2609.04445](https://arxiv.org/abs/2609.04445))
- **MCP Security Bench** — *Prompt-Injection & Tool-Boundary Defenses for MCP Servers* ([arXiv:2510.15994](https://arxiv.org/abs/2510.15994))
