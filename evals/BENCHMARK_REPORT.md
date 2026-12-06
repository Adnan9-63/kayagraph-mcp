# KayaGraph MCP — Milestone 4 Benchmark & Calibration Report

Generated: `2026-12-03T18:21:24.495633+00:00` | `OLLAMA_KV_CACHE_TYPE=q8_0`

## Execution Mode Comparison (Real Measured Metrics Only)

| Mode | Model | Status | Latency | Tokens (In / Out) | Cost (USD) | Peak RSS | Field Accuracy |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| Deterministic (Z3 + ONNX) | `kayagraph-orchestrator-v2` | measured | 16351.9 ms | 0 / 0 | $0.0000 | 427.7 MB | 100.0% |
| Cloud Hybrid | `gemini-2.5-flash` | skipped (GEMINI_API_KEY not configured in environment/.env) | — | — | — | — | — |
| Air-Gapped Private (Ollama) | `qwen3:4b` | measured | 168082.5 ms | 823 / 117 | $0.0000 | 70.4 MB | 100.0% |

## Calibration & Selective Abstention Metrics

| Metric | Measured Value |
| :--- | ---: |
| Citation Grounding % | 100.00% (87/87) |
| Abstention Precision | 100.00% |
| Auto-Approved Violation Rate | 0.00% |
| Extraction ECE (target < 0.08) | 0.0120 |
| Mean Auto-Approval Trust (Flagged Cases, gated < 0.80) | 0.3400 |
| Mean Auto-Approval Trust (Clean Cases, >= 0.80) | 0.8800 |
