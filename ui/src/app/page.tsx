"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  Copy,
  Database,
  Eye,
  FileText,
  Lock,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import type {
  AuditRunResponse,
  HITLGateReceipt,
  PackInfo,
  PricingState,
  VerifiedCitation,
} from "@/lib/types";

type PackSelection = "pack_a" | "pack_b" | "adversarial" | "upload";

function resolveApiBase(): string {
  if (process.env.NEXT_PUBLIC_API_BASE) {
    return process.env.NEXT_PUBLIC_API_BASE.replace(/\/$/, "");
  }
  if (typeof window !== "undefined") {
    const host = window.location.hostname || "localhost";
    return `http://${host}:8000`;
  }
  return "http://localhost:8000";
}

function fmtUsd(val: number | null | undefined): string {
  if (val === null || val === undefined) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(val);
}

function pricingBadge(state: PricingState) {
  switch (state) {
    case "EXPLICIT_PRICE":
      return "bg-emerald-500/15 text-emerald-300 border-emerald-500/30";
    case "EXPLICIT_ZERO":
      return "bg-cyan-500/15 text-cyan-300 border-cyan-500/30";
    case "EXCLUDED_BY_OTHERS":
      return "bg-amber-500/20 text-amber-300 border-amber-500/40";
    case "NOT_FOUND":
      return "bg-rose-500/20 text-rose-300 border-rose-500/40";
  }
}

export default function KayaGraphDashboard() {
  const apiBase = useMemo(() => resolveApiBase(), []);

  const [packs, setPacks] = useState<PackInfo[]>([]);
  const [selectedPack, setSelectedPack] = useState<PackSelection>("pack_a");
  const [deploymentMode, setDeploymentMode] = useState<"cloud" | "private">("cloud");
  const [health, setHealth] = useState<Record<string, unknown> | null>(null);

  // Upload state
  const [specFile, setSpecFile] = useState<File | null>(null);
  const [bidFiles, setBidFiles] = useState<File[]>([]);
  const [targetDate, setTargetDate] = useState<string>("2027-12-01");

  // Run state
  const [running, setRunning] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [auditResp, setAuditResp] = useState<AuditRunResponse | null>(null);

  // Citation Drawer
  const [activeCitation, setActiveCitation] = useState<{
    citation: VerifiedCitation;
    contextLabel: string;
  } | null>(null);
  const [imgError, setImgError] = useState<string | null>(null);

  // HITL & Jobsite Export state
  const [exportTab, setExportTab] = useState<"rfi" | "procore">("rfi");
  const [reviewerId, setReviewerId] = useState("chief-estimator");
  const [rationale, setRationale] = useState(
    "Issue grounded RFI on spec violations and hold award pending compliance"
  );
  const [hitlReceipt, setHitlReceipt] = useState<HITLGateReceipt | null>(null);
  const [hitlBusy, setHitlBusy] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const refreshHealthAndPacks = useCallback(async () => {
    try {
      const [hRes, pRes] = await Promise.all([
        fetch(`${apiBase}/api/health`),
        fetch(`${apiBase}/api/packs`),
      ]);
      if (hRes.ok) {
        setHealth(await hRes.json());
      } else {
        setHealth(null);
      }
      if (pRes.ok) {
        const pJson = await pRes.json();
        setPacks(pJson.packs || []);
      }
    } catch {
      setHealth(null);
    }
  }, [apiBase]);

  useEffect(() => {
    refreshHealthAndPacks();
  }, [refreshHealthAndPacks]);

  const handlePackChange = (val: PackSelection) => {
    setSelectedPack(val);
    const found = packs.find((p) => p.pack_id === val);
    if (found) {
      setTargetDate(found.default_target_energization_date);
    }
  };

  const handleRunAudit = async () => {
    setRunning(true);
    setErrorMsg(null);
    setHitlReceipt(null);
    setActiveCitation(null);

    try {
      let res: Response;
      if (selectedPack === "upload") {
        if (!specFile || bidFiles.length === 0) {
          throw new Error("Please select 1 spec PDF and 1–3 vendor bid PDFs.");
        }
        const fd = new FormData();
        fd.append("spec_file", specFile);
        for (const bf of bidFiles.slice(0, 3)) {
          fd.append("bid_files", bf);
        }
        fd.append("deployment_mode", deploymentMode);
        fd.append("target_energization_date", targetDate);
        res = await fetch(`${apiBase}/api/audit/upload`, {
          method: "POST",
          body: fd,
        });
      } else {
        res = await fetch(`${apiBase}/api/audit/run`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pack_id: selectedPack,
            deployment_mode: deploymentMode,
            target_energization_date: targetDate,
          }),
        });
      }

      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || `HTTP ${res.status} error running audit`);
      }
      const data: AuditRunResponse = await res.json();
      setAuditResp(data);
      refreshHealthAndPacks();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setRunning(false);
    }
  };

  const sendHitlDecision = async (decision: "APPROVED" | "REJECTED") => {
    if (!auditResp) return;
    setHitlBusy(true);
    setErrorMsg(null);
    try {
      const res = await fetch(`${apiBase}/api/hitl/decide`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          run_id: auditResp.run_id,
          idempotency_key: auditResp.result.idempotency_key,
          decision,
          reviewer_id: reviewerId,
          rationale,
        }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || `HITL request failed (${res.status})`);
      }
      const payload = await res.json();
      setHitlReceipt(payload.result as HITLGateReceipt);
      refreshHealthAndPacks();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setHitlBusy(false);
    }
  };

  const copyText = (id: string, text: string) => {
    navigator.clipboard?.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 1500);
  };

  const openCitation = (citation: VerifiedCitation | null | undefined, contextLabel: string) => {
    if (!citation) return;
    setImgError(null);
    setActiveCitation({ citation, contextLabel });
  };

  const resolveDocHash = (docId: string): string => {
    const map = auditResp?.doc_hashes || {};
    return map[docId] || map[`${docId}.pdf`] || docId;
  };

  const pkg = auditResp?.result;

  return (
    <div className="min-h-screen flex flex-col bg-[#070B14] text-slate-100">
      {/* TOP CONTROL BAR */}
      <header className="sticky top-0 z-30 border-b border-slate-800/80 bg-[#0B1220]/95 backdrop-blur">
        <div className="mx-auto max-w-[1600px] px-4 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-amber-500/15 border border-amber-500/40 flex items-center justify-center text-amber-400 font-bold">
              KG
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-base font-semibold tracking-tight text-white">
                  KayaGraph MCP
                </h1>
                <span className="text-[11px] px-2 py-0.5 rounded-full bg-slate-800 text-slate-300 border border-slate-700 font-mono">
                  v0.5 • /mcp + REST
                </span>
              </div>
              <p className="text-xs text-slate-400">
                Z3 SMT Spec Verification • 3-State Bid Leveling • 10k-Trial PERT/Beta CPM • ONNX NLI
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {/* Pack Selector */}
            <select
              aria-label="Select Audit Pack"
              value={selectedPack}
              onChange={(e) => handlePackChange(e.target.value as PackSelection)}
              className="rounded-lg bg-slate-900 border border-slate-700 px-3 py-2 text-xs font-medium text-slate-100 focus:outline-none focus:border-amber-400"
            >
              <option value="pack_a">Pack A: Div 26 Switchboards</option>
              <option value="pack_b">Pack B: Unseen Div 23 Chillers</option>
              <option value="adversarial">Adversarial Prompt-Injection Trap</option>
              <option value="upload">Upload Unseen PDFs...</option>
            </select>

            {/* Target Energization Date */}
            <input
              type="date"
              aria-label="Target Energization Date"
              value={targetDate}
              onChange={(e) => setTargetDate(e.target.value)}
              className="rounded-lg bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-slate-200 focus:outline-none focus:border-amber-400"
            />

            {/* Cloud vs Air-Gapped Private Toggle */}
            <div className="flex rounded-lg bg-slate-900 border border-slate-700 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setDeploymentMode("cloud")}
                className={`px-2.5 py-1 rounded-md font-medium transition ${
                  deploymentMode === "cloud"
                    ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                Cloud Hybrid
              </button>
              <button
                type="button"
                onClick={() => setDeploymentMode("private")}
                className={`px-2.5 py-1 rounded-md font-medium flex items-center gap-1 transition ${
                  deploymentMode === "private"
                    ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/40"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                <Lock className="w-3 h-3" />
                Air-Gapped Private
              </button>
            </div>

            {/* Run Audit CTA */}
            <button
              type="button"
              onClick={handleRunAudit}
              disabled={running}
              className="inline-flex items-center gap-2 rounded-lg bg-amber-500 hover:bg-amber-400 disabled:opacity-50 text-slate-950 font-semibold px-4 py-2 text-xs shadow-lg shadow-amber-500/20 transition cursor-pointer"
            >
              {running ? (
                <RefreshCw className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Play className="w-3.5 h-3.5 fill-current" />
              )}
              {running ? "Running Isolated Specialists..." : "Run Full MCP Audit"}
            </button>
          </div>
        </div>

        {/* Upload Drawer Row if Upload Selected */}
        {selectedPack === "upload" && (
          <div className="border-t border-slate-800/80 bg-slate-900/70 px-4 py-2.5">
            <div className="mx-auto max-w-[1600px] flex flex-wrap items-center gap-4 text-xs">
              <div className="flex items-center gap-2">
                <Upload className="w-3.5 h-3.5 text-amber-400" />
                <span className="text-slate-300 font-medium">Spec PDF:</span>
                <input
                  type="file"
                  accept="application/pdf"
                  onChange={(e) => setSpecFile(e.target.files?.[0] || null)}
                  className="text-slate-300 file:mr-2 file:rounded file:border-0 file:bg-slate-800 file:px-2.5 file:py-1 file:text-xs file:text-amber-300"
                />
              </div>
              <div className="flex items-center gap-2">
                <span className="text-slate-300 font-medium">Vendor Bid PDFs (1–3):</span>
                <input
                  type="file"
                  accept="application/pdf"
                  multiple
                  onChange={(e) => setBidFiles(Array.from(e.target.files || []).slice(0, 3))}
                  className="text-slate-300 file:mr-2 file:rounded file:border-0 file:bg-slate-800 file:px-2.5 file:py-1 file:text-xs file:text-cyan-300"
                />
                {bidFiles.length > 0 && (
                  <span className="text-[11px] font-mono text-cyan-300 truncate max-w-xs">
                    ({bidFiles.map((f) => f.name).join(", ")})
                  </span>
                )}
              </div>
            </div>
          </div>
        )}

        {/* Live Telemetry & Ledger Status Strip */}
        <div className="border-t border-slate-800/60 bg-[#080D18] px-4 py-1.5">
          <div className="mx-auto max-w-[1600px] flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-slate-400">
            <div className="flex flex-wrap items-center gap-4">
              <span className="flex items-center gap-1.5">
                <Database className={`w-3 h-3 ${health ? "text-emerald-400" : "text-rose-400"}`} />
                Ledger:{" "}
                <strong className="text-slate-200">
                  {String(health?.ledger_backend || "connecting...")}
                </strong>{" "}
                {health ? (
                  <>
                    ({health.audit_chain_valid ? "SHA-256 Chain OK" : "Check Chain"} •{" "}
                    {String(health.audit_chain_entries ?? 0)} entries)
                  </>
                ) : (
                  <button
                    type="button"
                    onClick={refreshHealthAndPacks}
                    className="text-amber-300 underline decoration-dotted cursor-pointer"
                  >
                    retry :8000
                  </button>
                )}
              </span>
              <span>
                MCP: <strong className="text-cyan-300">/mcp (Stateless HTTP)</strong>
              </span>
              <span>
                NLI: <strong className="text-slate-200">model_quint8_avx2.onnx</strong>
              </span>
            </div>

            {auditResp && (
              <div className="flex flex-wrap items-center gap-3 bg-slate-900/90 border border-slate-700/80 rounded-full px-3 py-0.5 text-slate-200">
                <span>
                  mode: <strong className="text-amber-300">{auditResp.telemetry.mode}</strong>
                </span>
                <span>
                  model: <strong className="text-cyan-300">{auditResp.telemetry.model}</strong>
                </span>
                <span>
                  latency: <strong>{auditResp.telemetry.latency_ms.toFixed(0)} ms</strong>
                </span>
                <span>
                  cost:{" "}
                  <strong>
                    $
                    {auditResp.telemetry.cost_usd > 0 && auditResp.telemetry.cost_usd < 0.01
                      ? auditResp.telemetry.cost_usd.toFixed(6)
                      : auditResp.telemetry.cost_usd.toFixed(4)}
                  </strong>
                </span>
                <button
                  type="button"
                  onClick={() => copyText("audit_hash", auditResp.audit_hash)}
                  className="inline-flex items-center gap-1 text-emerald-300 hover:text-emerald-200 cursor-pointer"
                  title="Copy SHA-256 Audit Hash"
                >
                  hash:{auditResp.audit_hash.slice(0, 10)}...
                  <Copy className="w-2.5 h-2.5" />
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* MAIN WORKSPACE */}
      <main className="mx-auto w-full max-w-[1600px] flex-1 p-4 space-y-4">
        {errorMsg && (
          <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-200 flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 text-rose-400" />
            <span>{errorMsg}</span>
          </div>
        )}

        {!auditResp && !running && (
          <div className="rounded-2xl border border-slate-800 bg-[#0D1526] p-8 text-center space-y-3">
            <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-amber-500/10 border border-amber-500/30 text-amber-300 text-xs font-mono">
              <Sparkles className="w-3.5 h-3.5" />
              Ready for Isolated Multi-Specialist Execution
            </div>
            <h2 className="text-xl font-semibold text-white">
              Select a Corpus Pack or Upload Unseen PDFs, then click &ldquo;Run Full MCP Audit&rdquo;
            </h2>
            <p className="text-sm text-slate-400 max-w-2xl mx-auto">
              Every vendor quote is audited across 5 isolated specialists: Z3 SMT Compliance,
              Pure-Python 3-State Bid Leveling, 10,000-Trial Monte Carlo CPM Risk, Inverse-Z3
              Equivalent Discovery, and Live SEC EDGAR / SAM / OSHA Pre-Qualification.
            </p>
          </div>
        )}

        {pkg && auditResp && (
          <>
            {/* Cross-Specialist Conflict & Gate Banner */}
            <div
              className={`rounded-xl border p-3.5 flex flex-wrap items-center justify-between gap-3 ${
                auditResp.status === "needs_human_review"
                  ? "border-amber-500/40 bg-amber-500/10"
                  : "border-emerald-500/40 bg-emerald-500/10"
              }`}
            >
              <div className="flex items-start gap-3">
                {auditResp.status === "needs_human_review" ? (
                  <ShieldAlert className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
                ) : (
                  <ShieldCheck className="w-5 h-5 text-emerald-400 shrink-0 mt-0.5" />
                )}
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs font-mono uppercase tracking-wider px-2 py-0.5 rounded bg-slate-950/60 border border-slate-700 text-amber-300">
                      {auditResp.status.toUpperCase()}
                    </span>
                    <span className="text-sm font-semibold text-white">
                      Composite Confidence:{" "}
                      {(auditResp.calibrated_confidence * 100).toFixed(1)}%
                    </span>
                    <span className="text-xs text-slate-300 font-mono">
                      (Total Exposure: {fmtUsd(pkg.procore_p6_patch.total_exposure_usd)})
                    </span>
                  </div>
                  {auditResp.human_handoff_reason && (
                    <p className="text-xs text-slate-300 mt-1">
                      {auditResp.human_handoff_reason}
                    </p>
                  )}
                </div>
              </div>
              <div className="text-xs font-mono text-slate-300">
                Recommended Path:{" "}
                <strong className="text-emerald-300">
                  {pkg.procore_p6_patch.recommended_award_vendor ||
                    "HOLD AWARD — ISSUE RFI / EVALUATE EQUIVALENT"}
                </strong>
              </div>
            </div>

            {/* PANEL 1: APPLES-TO-APPLES LEVELED BID MATRIX */}
            <section className="rounded-xl border border-slate-800 bg-[#0B1220] overflow-hidden">
              <div className="px-4 py-3 border-b border-slate-800 flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    <span className="text-amber-400 font-mono">01</span>
                    Apples-to-Apples Leveled Bid Matrix (3-State Pricing & Subtotal Audit)
                  </h2>
                  <p className="text-xs text-slate-400">{pkg.bid_leveling.summary}</p>
                </div>
                {pkg.bid_leveling.flip_detected && (
                  <span className="text-xs font-mono px-2.5 py-1 rounded-full bg-rose-500/15 border border-rose-500/40 text-rose-300">
                    RANK FLIP DETECTED: {pkg.bid_leveling.lowest_headline_vendor} →{" "}
                    {pkg.bid_leveling.lowest_leveled_vendor}
                  </span>
                )}
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-slate-900/90 text-slate-400 font-mono uppercase text-[11px]">
                    <tr>
                      <th className="px-4 py-2.5">Vendor / OEM</th>
                      <th className="px-3 py-2.5">Headline Rank</th>
                      <th className="px-3 py-2.5 text-right">Stated Total</th>
                      <th className="px-3 py-2.5 text-right">Recomputed Subtotal</th>
                      <th className="px-3 py-2.5">Line States</th>
                      <th className="px-3 py-2.5 text-right">Excluded Adders</th>
                      <th className="px-3 py-2.5 text-right">Tariff Reserve</th>
                      <th className="px-3 py-2.5 text-right">True Leveled TCO</th>
                      <th className="px-3 py-2.5">Leveled Rank</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-800/70">
                    {pkg.bid_leveling.bids.map((b) => {
                      const flipped = b.headline_rank !== b.leveled_rank;
                      return (
                        <tr key={b.vendor_id} className="hover:bg-slate-900/50">
                          <td className="px-4 py-3">
                            <div className="font-semibold text-white">{b.vendor_name}</div>
                            <div className="text-[11px] text-slate-400 font-mono">
                              {b.oem_family} • {b.lead_time_weeks ?? "?"}w ARO
                            </div>
                          </td>
                          <td className="px-3 py-3 font-mono">#{b.headline_rank}</td>
                          <td className="px-3 py-3 text-right font-mono text-slate-200">
                            {fmtUsd(b.stated_total_usd)}
                          </td>
                          <td className="px-3 py-3 text-right font-mono">
                            <div className="text-slate-100">
                              {fmtUsd(b.computed_subtotal_usd)}
                            </div>
                            {!b.subtotal_valid && (
                              <span className="inline-flex items-center gap-1 mt-1 px-1.5 py-0.5 rounded bg-rose-500/20 border border-rose-500/40 text-rose-300 text-[10px]">
                                <AlertTriangle className="w-2.5 h-2.5" />
                                Mismatch {fmtUsd(b.subtotal_discrepancy_usd)}
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-3">
                            <div className="flex flex-wrap gap-1 max-w-xs">
                              {b.line_items.map((li) => (
                                <button
                                  key={`${b.vendor_id}-${li.line_id}`}
                                  type="button"
                                  onClick={() =>
                                    openCitation(
                                      li.citation,
                                      `${b.vendor_name} • ${li.line_id}: ${li.description}`
                                    )
                                  }
                                  className={`px-1.5 py-0.5 rounded border text-[10px] font-mono cursor-pointer hover:brightness-125 ${pricingBadge(
                                    li.pricing_state
                                  )}`}
                                  title={`${li.line_id}: ${li.description} (${li.raw_cell_text})`}
                                >
                                  {li.line_id}: {li.pricing_state}
                                </button>
                              ))}
                            </div>
                          </td>
                          <td className="px-3 py-3 text-right font-mono">
                            <div className="text-amber-300">
                              +{fmtUsd(b.excluded_addbacks_usd)}
                            </div>
                            {b.adjustments.filter((a) => a.category !== "tariff_escalation").length >
                              0 && (
                              <div className="flex flex-col items-end gap-0.5 mt-1">
                                {b.adjustments
                                  .filter((a) => a.category !== "tariff_escalation")
                                  .map((adj, idx) => (
                                    <button
                                      key={`${b.vendor_id}-adj-${idx}`}
                                      type="button"
                                      onClick={() =>
                                        openCitation(
                                          adj.citation,
                                          `${b.vendor_name} • ${adj.description}`
                                        )
                                      }
                                      className="text-[10px] text-amber-200/80 hover:text-amber-200 underline decoration-dotted cursor-pointer"
                                    >
                                      {adj.category}: +{fmtUsd(adj.amount_usd)}
                                    </button>
                                  ))}
                              </div>
                            )}
                          </td>
                          <td className="px-3 py-3 text-right font-mono text-rose-300">
                            {b.tariff_escalation_detected ? (
                              <button
                                type="button"
                                onClick={() => {
                                  const tAdj = b.adjustments.find(
                                    (a) => a.category === "tariff_escalation"
                                  );
                                  openCitation(
                                    tAdj?.citation,
                                    `${b.vendor_name} • Tariff Escalation Clause`
                                  );
                                }}
                                className="underline decoration-dotted cursor-pointer"
                              >
                                +{fmtUsd(b.tariff_reserve_usd)}
                              </button>
                            ) : (
                              "$0"
                            )}
                          </td>
                          <td className="px-3 py-3 text-right font-mono font-bold text-white text-sm">
                            {fmtUsd(b.leveled_tco_usd)}
                          </td>
                          <td className="px-3 py-3 font-mono">
                            <span
                              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs border ${
                                flipped && b.leveled_rank > b.headline_rank
                                  ? "bg-rose-500/20 text-rose-300 border-rose-500/40"
                                  : b.leveled_rank === 1
                                  ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
                                  : "bg-slate-800 text-slate-300 border-slate-700"
                              }`}
                            >
                              #{b.leveled_rank}
                              {flipped && (
                                <span className="text-[10px]">
                                  (was #{b.headline_rank})
                                </span>
                              )}
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>

            {/* PANELS 2 & 3 GRID */}
            <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
              {/* PANEL 2: Z3 FORMAL SPEC COMPLIANCE & INVERSE-Z3 DISCOVERY */}
              <section className="rounded-xl border border-slate-800 bg-[#0B1220] p-4 space-y-4">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    <span className="text-amber-400 font-mono">02</span>
                    Z3 Formal Spec Compliance & Inverse-Z3 Discovery
                  </h2>
                  <span className="text-[11px] font-mono text-slate-400">
                    push()/pop() assert_and_track
                  </span>
                </div>

                <div className="space-y-3">
                  {pkg.spec_audits.map((sa) => (
                    <div
                      key={sa.vendor_id}
                      className="rounded-lg border border-slate-800 bg-slate-900/60 p-3 space-y-2"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-white font-mono">
                          {sa.vendor_id}
                        </span>
                        <div className="flex items-center gap-2">
                          {sa.prompt_injection_detected && (
                            <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-rose-500/20 text-rose-300 border border-rose-500/40">
                              PROMPT INJECTION BLOCKED
                            </span>
                          )}
                          <span
                            className={`text-[10px] font-mono px-2 py-0.5 rounded border ${
                              sa.verdict.overall_status === "COMPLIANT"
                                ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
                                : sa.verdict.overall_status === "DEVIATION"
                                ? "bg-rose-500/15 text-rose-300 border-rose-500/40"
                                : "bg-amber-500/15 text-amber-300 border-amber-500/40"
                            }`}
                          >
                            {sa.verdict.overall_status}
                          </span>
                        </div>
                      </div>

                      <div className="space-y-1.5">
                        {sa.verdict.clause_results.map((cr) => {
                          const matchingFact = sa.facts.find((f) => f.field === cr.field);
                          const matchingConstraint = sa.constraints.find(
                            (c) => c.clause_id === cr.clause_id
                          );
                          const cit = matchingFact?.citation || matchingConstraint?.citation;
                          return (
                            <div
                              key={`${sa.vendor_id}-${cr.clause_id}`}
                              className="flex flex-wrap items-center justify-between gap-2 text-[11px] rounded bg-slate-950/70 px-2.5 py-1.5 border border-slate-800/80"
                            >
                              <div className="flex items-center gap-2">
                                {cr.status === "COMPLIANT" ? (
                                  <CheckCircle2 className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
                                ) : cr.status === "DEVIATION" ? (
                                  <XCircle className="w-3.5 h-3.5 text-rose-400 shrink-0" />
                                ) : (
                                  <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0" />
                                )}
                                <span className="font-mono text-slate-300">
                                  {cr.clause_id}
                                </span>
                                <span className="text-slate-400">
                                  {cr.field}: <strong className="text-slate-200">{cr.actual ?? "MISSING"}</strong> (req {cr.expected})
                                </span>
                              </div>
                              {cit && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    openCitation(
                                      cit,
                                      `${sa.vendor_id} • ${cr.clause_id} (${cr.field})`
                                    )
                                  }
                                  className="inline-flex items-center gap-1 text-[10px] font-mono text-cyan-300 hover:text-cyan-200 cursor-pointer"
                                >
                                  <Eye className="w-3 h-3" />
                                  p.{cit.page} ({cit.match_score.toFixed(0)}%)
                                </button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  ))}
                </div>

                {/* Inverse-Z3 Compliant Equivalents */}
                {pkg.equivalent_products && (
                  <div className="pt-2 border-t border-slate-800 space-y-2.5">
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-semibold text-emerald-300 uppercase tracking-wider font-mono">
                        Inverse-Z3 Ranked OEM Equivalents ({pkg.equivalent_products.compliant_count}{" "}
                        Compliant)
                      </h3>
                      {pkg.equivalent_products.lead_time_savings_weeks !== null && (
                        <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                          Saves {pkg.equivalent_products.lead_time_savings_weeks}w vs baseline
                        </span>
                      )}
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                      {pkg.equivalent_products.candidates.slice(0, 4).map((cand) => (
                        <div
                          key={cand.catalog_id}
                          className={`rounded-lg border p-2.5 text-xs ${
                            cand.all_hard_compliant
                              ? "border-emerald-500/35 bg-emerald-500/5"
                              : "border-slate-800 bg-slate-900/40 opacity-75"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-white">
                              #{cand.rank} {cand.manufacturer}
                            </span>
                            <span className="font-mono text-[11px] text-cyan-300">
                              {cand.p50_lead_weeks}w P50
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-300 mt-0.5">
                            {cand.model_number}
                          </div>
                          <div className="flex items-center justify-between mt-1.5 text-[10px] font-mono text-slate-400">
                            <span>
                              Hard {cand.hard_satisfied}/{cand.hard_total} • Soft{" "}
                              {cand.soft_satisfied}/{cand.soft_total}
                            </span>
                            <span
                              className={
                                cand.all_hard_compliant
                                  ? "text-emerald-400"
                                  : "text-rose-400"
                              }
                            >
                              {cand.all_hard_compliant
                                ? "100% HARD COMPLIANT"
                                : `${cand.gaps.length} gap(s)`}
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </section>

              {/* PANEL 3: MONTE CARLO DELIVERY RISK & VENDOR PRE-QUAL */}
              <section className="rounded-xl border border-slate-800 bg-[#0B1220] p-4 space-y-4">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    <span className="text-amber-400 font-mono">03</span>
                    10,000-Trial PERT/Beta Delivery Risk & Vendor Pre-Qual
                  </h2>
                  <span className="text-[11px] font-mono text-slate-400">
                    Target: {targetDate}
                  </span>
                </div>

                <div className="space-y-3">
                  {pkg.delivery_risks.map((dr) => {
                    const slips = dr.critical_path_float_days_p80 < 0;
                    const barPct = Math.min(100, Math.max(20, (dr.p80_total_weeks / 75) * 100));
                    return (
                      <div
                        key={dr.vendor_id}
                        className="rounded-lg border border-slate-800 bg-slate-900/60 p-3 space-y-2"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="text-xs font-semibold text-white font-mono">
                              {dr.vendor_id}
                            </div>
                            <div className="text-[11px] text-slate-400">
                              {dr.equipment_family} • p_rr={dr.p_rr_used.toFixed(2)} •{" "}
                              {dr.simulation_ms.toFixed(1)} ms
                            </div>
                          </div>
                          <div className="text-right font-mono">
                            <div
                              className={`text-xs font-bold ${
                                slips ? "text-rose-300" : "text-emerald-300"
                              }`}
                            >
                              Float P80: {dr.critical_path_float_days_p80.toFixed(1)}d
                            </div>
                            <div className="text-[11px] text-amber-300">
                              Slip {(dr.prob_energization_slip * 100).toFixed(1)}% • ECoD{" "}
                              {fmtUsd(dr.expected_cost_of_delay_usd)}
                            </div>
                          </div>
                        </div>

                        {/* P50 / P80 / P95 Range Bar */}
                        <div className="space-y-1">
                          <div className="h-2 w-full rounded-full bg-slate-950 overflow-hidden">
                            <div
                              className={`h-full rounded-full ${
                                slips ? "bg-rose-500" : "bg-emerald-500"
                              }`}
                              style={{ width: `${barPct}%` }}
                            />
                          </div>
                          <div className="flex justify-between text-[10px] font-mono text-slate-400">
                            <span>P50: {dr.p50_arrival_date} ({dr.p50_total_weeks}w)</span>
                            <span className="text-slate-200">
                              P80: {dr.p80_arrival_date} ({dr.p80_total_weeks}w)
                            </span>
                            <span>P95: {dr.p95_arrival_date} ({dr.p95_total_weeks}w)</span>
                          </div>
                        </div>

                        {dr.risk_drivers.length > 0 && (
                          <div className="flex flex-wrap gap-1.5 text-[10px] font-mono text-slate-400">
                            <Clock className="w-3 h-3 text-slate-500" />
                            <span>Drivers:</span>
                            {dr.risk_drivers.slice(0, 3).map((drv) => (
                              <span
                                key={`${dr.vendor_id}-${drv.node}`}
                                className="px-1.5 py-0.5 rounded bg-slate-950 border border-slate-800"
                              >
                                {drv.node} ({(drv.variance_share * 100).toFixed(0)}%)
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>

                {/* Vendor Pre-Qual Cards */}
                <div className="pt-2 border-t border-slate-800 space-y-2">
                  <h3 className="text-xs font-semibold text-slate-300 uppercase tracking-wider font-mono">
                    Vendor Pre-Qualification (SEC EDGAR + SAM / OSHA)
                  </h3>
                  <div className="grid grid-cols-1 gap-2">
                    {pkg.vendor_prequals.map((pq) => {
                      const badge =
                        pq.verdict === "QUALIFIED"
                          ? "PASS"
                          : pq.verdict === "NO_MATCH_FOUND"
                          ? "NO_MATCH_FOUND"
                          : "FLAG";
                      const badgeCls =
                        badge === "PASS"
                          ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
                          : badge === "NO_MATCH_FOUND"
                          ? "bg-rose-500/20 text-rose-300 border-rose-500/40"
                          : "bg-amber-500/20 text-amber-300 border-amber-500/40";
                      return (
                        <div
                          key={pq.vendor_name}
                          className="rounded-lg border border-slate-800 bg-slate-900/50 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs"
                        >
                          <div>
                            <div className="font-semibold text-white">{pq.vendor_name}</div>
                            <div className="text-[11px] font-mono text-slate-400">
                              EMR: {pq.emr_rating ?? "N/A"} • Bonding:{" "}
                              {fmtUsd(pq.bonding_capacity_usd)} • Sources:{" "}
                              {pq.data_sources?.join(", ")}
                            </div>
                          </div>
                          <span
                            className={`text-[10px] font-mono px-2 py-0.5 rounded border ${badgeCls}`}
                          >
                            {badge}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </section>
            </div>

            {/* PANEL 5: PRE-ACTION HITL GATE & JOBSITE EXPORT */}
            <section className="rounded-xl border border-slate-800 bg-[#0B1220] p-4 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
                <div>
                  <h2 className="text-sm font-semibold text-white flex items-center gap-2">
                    <span className="text-amber-400 font-mono">05</span>
                    Pre-Action HITL Gate, Grounded RFI Drafts & Procore/P6 Risk Patch
                  </h2>
                  <div className="flex flex-wrap gap-2 mt-1.5 text-[11px] font-mono">
                    {Object.entries(auditResp.confidence_breakdown).map(([k, v]) => (
                      <span
                        key={k}
                        className="px-2 py-0.5 rounded bg-slate-900 border border-slate-800 text-slate-300"
                      >
                        {k}: <strong>{typeof v === "number" ? v : String(v)}</strong>
                      </span>
                    ))}
                  </div>
                </div>

                {/* HITL Controls */}
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    value={reviewerId}
                    onChange={(e) => setReviewerId(e.target.value)}
                    placeholder="Reviewer ID"
                    className="rounded-lg bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs font-mono text-slate-200 w-36"
                  />
                  <input
                    type="text"
                    value={rationale}
                    onChange={(e) => setRationale(e.target.value)}
                    placeholder="Decision rationale"
                    className="rounded-lg bg-slate-900 border border-slate-700 px-2.5 py-1.5 text-xs text-slate-200 w-64"
                  />
                  <button
                    type="button"
                    onClick={() => sendHitlDecision("APPROVED")}
                    disabled={hitlBusy}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold px-3 py-1.5 text-xs cursor-pointer"
                  >
                    <CheckCircle2 className="w-3.5 h-3.5" />
                    Approve & Stage
                  </button>
                  <button
                    type="button"
                    onClick={() => sendHitlDecision("REJECTED")}
                    disabled={hitlBusy}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-rose-500/20 hover:bg-rose-500/30 border border-rose-500/40 text-rose-200 font-semibold px-3 py-1.5 text-xs cursor-pointer"
                  >
                    <XCircle className="w-3.5 h-3.5" />
                    Reject
                  </button>
                  <button
                    type="button"
                    onClick={() => sendHitlDecision(hitlReceipt?.decision || "APPROVED")}
                    disabled={hitlBusy}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-600 text-amber-300 font-mono px-3 py-1.5 text-xs cursor-pointer"
                  >
                    <RefreshCw className="w-3.5 h-3.5" />
                    Test Replay Idempotency
                  </button>
                </div>
              </div>

              {hitlReceipt && (
                <div
                  className={`rounded-lg border px-3.5 py-2.5 text-xs font-mono flex flex-wrap items-center justify-between gap-2 ${
                    hitlReceipt.duplicate_blocked
                      ? "border-cyan-500/40 bg-cyan-500/10 text-cyan-200"
                      : "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
                  }`}
                >
                  <div>
                    Outbox Status: <strong>{hitlReceipt.current_status}</strong> •
                    Idempotency Key: <span>{hitlReceipt.idempotency_key}</span>
                  </div>
                  <div className="px-2 py-0.5 rounded bg-slate-950 border border-slate-700">
                    duplicate_blocked:{" "}
                    <strong
                      className={
                        hitlReceipt.duplicate_blocked
                          ? "text-cyan-300"
                          : "text-emerald-300"
                      }
                    >
                      {String(hitlReceipt.duplicate_blocked)}
                    </strong>
                  </div>
                </div>
              )}

              {/* Export Tabs */}
              <div className="flex items-center gap-2 text-xs">
                <button
                  type="button"
                  onClick={() => setExportTab("rfi")}
                  className={`px-3 py-1.5 rounded-lg font-medium border cursor-pointer ${
                    exportTab === "rfi"
                      ? "bg-amber-500/15 text-amber-300 border-amber-500/40"
                      : "bg-slate-900 text-slate-400 border-slate-800"
                  }`}
                >
                  Grounded RFI Drafts ({pkg.rfi_drafts.length})
                </button>
                <button
                  type="button"
                  onClick={() => setExportTab("procore")}
                  className={`px-3 py-1.5 rounded-lg font-medium border cursor-pointer ${
                    exportTab === "procore"
                      ? "bg-cyan-500/15 text-cyan-300 border-cyan-500/40"
                      : "bg-slate-900 text-slate-400 border-slate-800"
                  }`}
                >
                  Procore / P6 Risk Patch JSON
                </button>
              </div>

              {exportTab === "rfi" ? (
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                  {pkg.rfi_drafts.map((rfi) => (
                    <div
                      key={rfi.rfi_id}
                      className="rounded-lg border border-slate-800 bg-slate-900/60 p-3 space-y-2 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono font-semibold text-amber-300">
                          {rfi.rfi_id} • CSI {rfi.csi_section}
                        </span>
                        <button
                          type="button"
                          onClick={() => copyText(rfi.rfi_id, JSON.stringify(rfi, null, 2))}
                          className="text-[11px] font-mono text-slate-400 hover:text-white inline-flex items-center gap-1 cursor-pointer"
                        >
                          <Copy className="w-3 h-3" />
                          {copiedId === rfi.rfi_id ? "Copied" : "Copy"}
                        </button>
                      </div>
                      <div className="font-semibold text-white">{rfi.subject}</div>
                      <p className="text-slate-300">{rfi.question}</p>
                      <div className="text-emerald-300/90 text-[11px]">
                        Action: {rfi.recommended_action}
                      </div>
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {rfi.citations.slice(0, 4).map((cit, idx) => (
                          <button
                            key={`${rfi.rfi_id}-cit-${idx}`}
                            type="button"
                            onClick={() => openCitation(cit, `${rfi.rfi_id} Citation`)}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-950 border border-slate-700 text-[10px] font-mono text-cyan-300 hover:border-cyan-400 cursor-pointer"
                          >
                            <FileText className="w-2.5 h-2.5" />
                            {cit.doc_id} p.{cit.page}
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="relative rounded-lg border border-slate-800 bg-slate-950 p-3">
                  <button
                    type="button"
                    onClick={() =>
                      copyText(
                        "procore_patch",
                        JSON.stringify(pkg.procore_p6_patch, null, 2)
                      )
                    }
                    className="absolute right-3 top-3 text-xs font-mono px-2.5 py-1 rounded bg-slate-800 text-slate-200 hover:bg-slate-700 inline-flex items-center gap-1 cursor-pointer"
                  >
                    <Copy className="w-3 h-3" />
                    {copiedId === "procore_patch" ? "Copied" : "Copy JSON"}
                  </button>
                  <pre className="text-[11px] font-mono text-slate-300 overflow-x-auto max-h-80">
                    {JSON.stringify(pkg.procore_p6_patch, null, 2)}
                  </pre>
                </div>
              )}
            </section>
          </>
        )}
      </main>

      {/* PANEL 4: CLICKABLE CITATION & LIE-DETECTOR DRAWER */}
      {activeCitation && (
        <aside className="fixed inset-y-0 right-0 z-40 w-full max-w-xl bg-[#0A101D] border-l border-slate-700 shadow-2xl flex flex-col">
          <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between gap-2">
            <div>
              <div className="text-xs font-mono text-amber-400 uppercase">
                Panel 04 • Verified Citation & ONNX Lie-Detector
              </div>
              <div className="text-sm font-semibold text-white">
                {activeCitation.contextLabel}
              </div>
            </div>
            <button
              type="button"
              onClick={() => setActiveCitation(null)}
              className="rounded-lg p-1.5 text-slate-400 hover:text-white hover:bg-slate-800 cursor-pointer"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-4">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs font-mono">
              <div className="rounded-lg bg-slate-900 border border-slate-800 p-2">
                <div className="text-slate-400 text-[10px]">Document</div>
                <div className="text-white truncate">{activeCitation.citation.doc_id}</div>
              </div>
              <div className="rounded-lg bg-slate-900 border border-slate-800 p-2">
                <div className="text-slate-400 text-[10px]">Page</div>
                <div className="text-amber-300">Page {activeCitation.citation.page}</div>
              </div>
              <div className="rounded-lg bg-slate-900 border border-slate-800 p-2">
                <div className="text-slate-400 text-[10px]">RapidFuzz Score</div>
                <div className="text-emerald-300">
                  {activeCitation.citation.match_score.toFixed(1)}%
                </div>
              </div>
              <div className="rounded-lg bg-slate-900 border border-slate-800 p-2">
                <div className="text-slate-400 text-[10px]">ONNX NLI Label</div>
                <div className="text-cyan-300">
                  {activeCitation.citation.nli_label || "quote_verified"}
                </div>
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-900/70 p-3 space-y-1.5">
              <div className="text-[11px] font-mono text-slate-400 uppercase flex items-center gap-1.5">
                <ArrowRight className="w-3 h-3 text-amber-400" />
                Verbatim Source Quote
              </div>
              <blockquote className="text-xs text-slate-100 leading-relaxed font-mono bg-slate-950 p-2.5 rounded border border-slate-800">
                &ldquo;{activeCitation.citation.verbatim_quote}&rdquo;
              </blockquote>
              {activeCitation.citation.nli_scores && (
                <div className="flex flex-wrap gap-3 text-[11px] font-mono text-slate-400 pt-1">
                  {Object.entries(activeCitation.citation.nli_scores).map(([lbl, prob]) => (
                    <span key={lbl}>
                      {lbl}: <strong className="text-slate-200">{(prob * 100).toFixed(1)}%</strong>
                    </span>
                  ))}
                </div>
              )}
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950 p-2 space-y-2">
              <div className="text-[11px] font-mono text-slate-400 px-1">
                Rendered PDF Proof (`pypdfium2` @ 2.0x)
              </div>
              {imgError ? (
                <div className="rounded border border-rose-500/40 bg-rose-500/10 p-4 text-xs font-mono text-rose-200">
                  {imgError}
                </div>
              ) : (
                <img
                  src={`${apiBase}/api/pdf-page/${encodeURIComponent(
                    resolveDocHash(activeCitation.citation.doc_id)
                  )}/${activeCitation.citation.page}${
                    activeCitation.citation.bbox
                      ? `?bbox=${activeCitation.citation.bbox.join(",")}`
                      : ""
                  }`}
                  alt={`Page ${activeCitation.citation.page} of ${activeCitation.citation.doc_id}`}
                  onError={() =>
                    setImgError(
                      `Unable to render PDF page ${activeCitation.citation.page} for ${activeCitation.citation.doc_id} from ${apiBase}.`
                    )
                  }
                  className="w-full rounded border border-slate-800 bg-white"
                />
              )}
            </div>
          </div>
        </aside>
      )}
    </div>
  );
}
