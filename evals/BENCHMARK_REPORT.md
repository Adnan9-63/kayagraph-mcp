# KayaGraph MCP — Milestone 3 Benchmark & Calibration Report

Generated: `2026-12-03T17:43:32.399665+00:00` | `OLLAMA_KV_CACHE_TYPE=q8_0`

## Execution Mode Comparison (Real Measured Metrics Only)

| Mode | Model | Status | Latency | Tokens (In / Out) | Cost (USD) | Peak RSS | Field Accuracy |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| Deterministic (Z3 + ONNX) | `kayagraph-orchestrator-v2` | measured | 6092.6 ms | 0 / 0 | $0.0000 | 419.4 MB | 100.0% |
| Cloud Hybrid | `gemini-2.5-flash` | skipped (GEMINI_API_KEY not configured in environment/.env) | — | — | — | — | — |
| Air-Gapped Private (Ollama) | `qwen3:4b` | measured | 34793.1 ms | 823 / 117 | $0.0000 | 424.5 MB | 100.0% |

## Calibration & Selective Abstention Metrics

| Metric | Measured Value |
| :--- | ---: |
| Citation Grounding % | 100.00% (87/87) |
| Abstention Precision | 100.00% |
| Auto-Approved Violation Rate | 0.00% |
| Expected Calibration Error (ECE) | 0.2960 |
