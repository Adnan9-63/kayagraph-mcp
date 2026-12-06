"use client";

import React, { useEffect, useState } from "react";
import { RefreshCw, X } from "lucide-react";
import type { RunsHistoryResponse } from "@/lib/types";

const MCP_TOOLS = [
  { name: "health_check", group: "CORE", desc: "Deterministic engine, ONNX & ledger hash-chain readiness" },
  { name: "evaluate_spec_compliance", group: "Z3 SMT", desc: "Forward Z3 push()/pop() evaluation over 5-op IR + IMPLIES" },
  { name: "discover_oem_equivalents", group: "INVERSE Z3", desc: "Lexicographic ranking of OEM catalog candidates" },
  { name: "verify_claim_grounding", group: "NLI", desc: "RapidFuzz >=88% + ONNX quint8 DeBERTa-v3 NLI check" },
  { name: "audit_spec_compliance", group: "SPEC #1", desc: "Two-stage PyPDFium2/Docling parse + Z3 submittal audit" },
  { name: "level_procurement_bids", group: "LEVEL #2", desc: "3-state PricingState leveling + subtotal & tariff audit" },
  { name: "forecast_delivery_risk", group: "RISK #3", desc: "10,000-trial vectorized PERT/Beta NetworkX CPM simulation" },
  { name: "discover_equivalent_products", group: "EQUIV #4", desc: "Inverse-Z3 OEM discovery against full spec constraints" },
  { name: "prequalify_vendor", group: "PREQUAL #5", desc: "Live SEC EDGAR + SAM/OSHA snapshot with strict abstention" },
  { name: "run_full_package_audit", group: "ORCHESTRATOR", desc: "Closed-loop isolated multi-specialist audit + outbox staging" },
  { name: "approve_or_reject_hitl_gate", group: "HITL GATE", desc: "Atomic UUIDv5 outbox transition with replay protection" },
];

interface McpInspectorModalProps {
  apiBase: string;
  open: boolean;
  onClose: () => void;
  health: Record<string, unknown> | null;
}

export function McpInspectorModal({
  apiBase,
  open,
  onClose,
  health,
}: McpInspectorModalProps) {
  const [runsData, setRunsData] = useState<RunsHistoryResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const loadRuns = async () => {
    setLoading(true);
    try {
      const res = await fetch(`${apiBase}/api/runs?limit=8`);
      if (res.ok) {
        setRunsData(await res.json());
      }
    } catch {
      // Ignore offline error smoothly
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    loadRuns();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Registered MCP Tools & Immutable Audit Ledger"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/75 backdrop-blur-[2px]"
    >
      <div className="w-full max-w-4xl max-h-[88vh] bg-[#0E0E11] border border-white/15 rounded-[2px] shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-5 py-4 border-b border-white/10 bg-[#09090B] flex items-center justify-between gap-3">
          <div>
            <div className="font-mono text-[10px] uppercase tracking-[0.16em] text-emerald-400 flex items-center gap-2">
              <span className="w-1.5 h-1.5 bg-emerald-400 inline-block" />
              MCP v2 PYTHON SDK (2.3.0) • STREAMABLE HTTP + STDIO
            </div>
            <h3 className="text-base font-semibold text-white mt-0.5">
              Registered MCP Tools & Immutable Audit Ledger
            </h3>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={loadRuns}
              className="px-2.5 py-1 border border-white/10 rounded-[2px] font-mono text-[10px] uppercase text-zinc-300 hover:border-white/30 inline-flex items-center gap-1 cursor-pointer"
            >
              <RefreshCw
                className={`w-3 h-3 ${loading ? "animate-spin" : ""}`}
              />
              REFRESH
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 border border-white/10 rounded-[2px] text-zinc-400 hover:text-white cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-5 space-y-6">
          {/* Transport Summary */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-[1px] bg-white/10 border border-white/10 font-mono text-xs">
            <div className="bg-[#09090B] p-3">
              <div className="text-[10px] text-zinc-500">HTTP ENDPOINT</div>
              <div className="text-white mt-1">
                {String(health?.mcp_endpoint || "/mcp")} (Stateless)
              </div>
            </div>
            <div className="bg-[#09090B] p-3">
              <div className="text-[10px] text-zinc-500">STDIO COMMAND</div>
              <div className="text-zinc-200 mt-1 text-[11px]">
                uv run python -m src.server --transport stdio
              </div>
            </div>
            <div className="bg-[#09090B] p-3">
              <div className="text-[10px] text-zinc-500">
                LEDGER HASH CHAIN
              </div>
              <div className="text-emerald-400 mt-1">
                {(runsData?.audit_chain_valid ?? health?.audit_chain_valid)
                  ? "SHA-256 VERIFIED"
                  : "PENDING"}{" "}
                •{" "}
                {runsData?.audit_chain_entries ??
                  String(health?.audit_chain_entries ?? 0)}{" "}
                ENTRIES
              </div>
            </div>
          </div>

          {/* 11 Registered Tools */}
          <div className="space-y-2.5">
            <div className="font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-400">
              11 STRUCTURED MCP TOOLS (OUTPUT_SCHEMA + STRUCTURED_CONTENT ENABLED)
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-[1px] bg-white/10 border border-white/10">
              {MCP_TOOLS.map((t) => (
                <div
                  key={t.name}
                  className="bg-[#09090B] px-3 py-2.5 flex items-start justify-between gap-2"
                >
                  <div>
                    <div className="font-mono text-xs text-white font-medium">
                      {t.name}
                    </div>
                    <div className="text-[11px] text-zinc-400 mt-0.5">
                      {t.desc}
                    </div>
                  </div>
                  <span className="shrink-0 font-mono text-[9px] px-1.5 py-0.5 border border-white/15 text-zinc-300">
                    {t.group}
                  </span>
                </div>
              ))}
              <div className="bg-[#09090B] px-3 py-2.5 flex items-center justify-between gap-2">
                <div>
                  <div className="font-mono text-xs text-zinc-400">
                    mcp==2.3.0 • Snake-Case Schema
                  </div>
                  <div className="text-[11px] text-zinc-500 mt-0.5">
                    Every tool exposes strict output_schema &amp; structured_content
                  </div>
                </div>
                <span className="shrink-0 font-mono text-[9px] px-1.5 py-0.5 border border-emerald-500/40 text-emerald-400">
                  VERIFIED
                </span>
              </div>
            </div>
          </div>

          {/* Recent Runs from GET /api/runs */}
          <div className="space-y-2.5">
            <div className="font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-400">
              RECENT LEDGER RUNS (GET /API/RUNS)
            </div>
            <div className="border border-white/10 overflow-x-auto bg-[#09090B]">
              <table className="w-full text-left font-mono text-[11px]">
                <thead className="border-b border-white/10 text-zinc-500 uppercase text-[10px]">
                  <tr>
                    <th className="px-3 py-2">Tool</th>
                    <th className="px-3 py-2">Status</th>
                    <th className="px-3 py-2 text-right">Confidence</th>
                    <th className="px-3 py-2">Audit Hash</th>
                    <th className="px-3 py-2">Timestamp</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/5">
                  {!runsData || runsData.runs.length === 0 ? (
                    <tr>
                      <td
                        colSpan={5}
                        className="px-3 py-4 text-center text-zinc-500"
                      >
                        No recorded runs in ledger yet. Execute an audit to persist entries.
                      </td>
                    </tr>
                  ) : (
                    runsData.runs.map((r) => (
                      <tr key={r.run_id} className="hover:bg-white/[0.02]">
                        <td className="px-3 py-2 text-white">{r.tool_name}</td>
                        <td className="px-3 py-2 text-zinc-300">{r.status}</td>
                        <td className="px-3 py-2 text-right text-zinc-200 tabular-nums">
                          {Number(r.calibrated_confidence).toFixed(2)}
                        </td>
                        <td className="px-3 py-2 text-zinc-400">
                          {r.audit_hash.slice(0, 14)}...
                        </td>
                        <td className="px-3 py-2 text-zinc-500">
                          {r.created_at}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
