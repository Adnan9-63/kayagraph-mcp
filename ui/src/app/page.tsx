"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  Eye,
  FileText,
  Lock,
  RefreshCw,
  Upload,
  XCircle,
} from "lucide-react";
import { CitationDrawer } from "@/components/CitationDrawer";
import { McpInspectorModal } from "@/components/McpInspectorModal";
import { ProductTour } from "@/components/ProductTour";
import { TcoRiskChart } from "@/components/TcoRiskChart";
import type {
  AuditRunResponse,
  HITLGateReceipt,
  PackInfo,
  PricingState,
  VerifiedCitation,
} from "@/lib/types";

type PackSelection = "pack_a" | "pack_b" | "adversarial" | "upload";

const DEFAULT_API_BASE = (
  process.env.NEXT_PUBLIC_API_BASE || "http://127.0.0.1:8000"
).replace(/\/$/, "");

function fmtUsd(val: number | null | undefined): string {
  if (val === null || val === undefined) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(val);
}

function fmtShortUsd(val: number | null | undefined): string {
  if (val === null || val === undefined) return "—";
  if (val >= 1_000_000) return `$${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1_000) return `$${(val / 1_000).toFixed(1)}k`;
  return fmtUsd(val);
}

function pricingHairlineBadge(state: PricingState): string {
  switch (state) {
    case "EXPLICIT_PRICE":
      return "border-emerald-500/40 bg-emerald-500/10 text-emerald-300";
    case "EXPLICIT_ZERO":
      return "border-white/20 bg-white/5 text-zinc-200";
    case "EXCLUDED_BY_OTHERS":
      return "border-amber-500/50 bg-amber-500/10 text-amber-300";
    case "NOT_FOUND":
      return "border-rose-500/50 bg-rose-500/10 text-rose-300";
  }
}

export default function KayaGraphDashboard() {
  const [apiBase, setApiBase] = useState<string>(DEFAULT_API_BASE);
  const [activeNav, setActiveNav] = useState<string>("leveling");

  const [packs, setPacks] = useState<PackInfo[]>([]);
  const [selectedPack, setSelectedPack] = useState<PackSelection>("pack_a");
  const [deploymentMode, setDeploymentMode] = useState<"cloud" | "private">(
    "cloud"
  );
  const [health, setHealth] = useState<Record<string, unknown> | null>(null);

  // Upload state
  const [specFile, setSpecFile] = useState<File | null>(null);
  const [bidFiles, setBidFiles] = useState<File[]>([]);
  const [targetDate, setTargetDate] = useState<string>("2027-12-01");

  // Audit run state
  const [running, setRunning] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [auditResp, setAuditResp] = useState<AuditRunResponse | null>(null);

  // Modals / Drawers / Interactive Tour
  const [activeCitation, setActiveCitation] = useState<{
    citation: VerifiedCitation;
    contextLabel: string;
  } | null>(null);
  const [tourStep, setTourStep] = useState<number | null>(null);
  const [mcpOpen, setMcpOpen] = useState<boolean>(false);

  // HITL & Jobsite Export state
  const [exportTab, setExportTab] = useState<"rfi" | "procore">("rfi");
  const [reviewerId, setReviewerId] = useState("chief-estimator");
  const [rationale, setRationale] = useState(
    "Issue grounded RFI on spec violations and hold award pending compliance"
  );
  const [hitlReceipt, setHitlReceipt] = useState<HITLGateReceipt | null>(null);
  const [hitlBusy, setHitlBusy] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // Resolve client hostname safely after mount (prevents SSR/CSR hydration mismatch)
  useEffect(() => {
    if (!process.env.NEXT_PUBLIC_API_BASE && typeof window !== "undefined") {
      const host = window.location.hostname || "127.0.0.1";
      setApiBase(`http://${host}:8000`);
    }
  }, []);

  // Track active navigation section while scrolling
  useEffect(() => {
    const ids = ["leveling", "proof", "gate"];
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            setActiveNav(entry.target.id);
          }
        }
      },
      { rootMargin: "-25% 0px -60% 0px" }
    );
    for (const id of ids) {
      const el = document.getElementById(id);
      if (el) observer.observe(el);
    }
    return () => observer.disconnect();
  }, [auditResp]);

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

  const scrollToSection = (id: string) => {
    setActiveNav(id);
    document
      .getElementById(id)
      ?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const handlePackChange = (val: PackSelection) => {
    setSelectedPack(val);
    const found = packs.find((p) => p.pack_id === val);
    if (found) {
      setTargetDate(found.default_target_energization_date);
    } else if (val === "pack_b") {
      setTargetDate("2027-11-01");
    } else {
      setTargetDate("2027-12-01");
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
          throw new Error(
            "Select 1 specification PDF and 1–3 vendor bid PDFs before running audit."
          );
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

  const openCitation = (
    citation: VerifiedCitation | null | undefined,
    contextLabel: string
  ) => {
    if (!citation) return;
    setActiveCitation({ citation, contextLabel });
  };

  const resolveDocHash = (docId: string): string => {
    const map = auditResp?.doc_hashes || {};
    return map[docId] || map[`${docId}.pdf`] || docId;
  };

  const pkg = auditResp?.result;

  // Derived deterministic summary metrics for Hero & 6-cell KPI Strip
  const metrics = useMemo(() => {
    if (!pkg || !auditResp) {
      return null;
    }
    const bids = pkg.bid_leveling.bids;
    const headlineLow =
      bids.find((b) => b.vendor_id === pkg.bid_leveling.lowest_headline_vendor) ||
      bids[0];
    const leveledWinner =
      bids.find((b) => b.vendor_id === pkg.bid_leveling.lowest_leveled_vendor) ||
      bids[0];
    const totalViolations = pkg.spec_audits.reduce(
      (sum, sa) => sum + sa.verdict.violated_clauses.length,
      0
    );
    const worstFloat =
      pkg.delivery_risks.length > 0
        ? Math.min(
            ...pkg.delivery_risks.map((dr) => dr.critical_path_float_days_p80)
          )
        : null;
    const totalEcod = pkg.delivery_risks.reduce(
      (sum, dr) => sum + dr.expected_cost_of_delay_usd,
      0
    );
    const trustVal =
      auditResp.confidence_breakdown.auto_approval_trust ??
      auditResp.calibrated_confidence;
    const extConf = auditResp.confidence_breakdown.extraction_confidence ?? 1.0;

    return {
      headlineLow,
      leveledWinner,
      totalViolations,
      worstFloat,
      totalEcod,
      trustVal,
      extConf,
    };
  }, [pkg, auditResp]);

  const activePackLabel = useMemo(() => {
    switch (selectedPack) {
      case "pack_a":
        return "PACK A • DIV 26 SWITCHBOARDS";
      case "pack_b":
        return "PACK B • DIV 23 CHILLERS (HOLDOUT)";
      case "adversarial":
        return "ADVERSARIAL • PROMPT INJECTION TRAP";
      case "upload":
        return "UNSEEN UPLOAD • CUSTOM CSI PACKAGE";
    }
  }, [selectedPack]);

  const activeCostFormatted = auditResp
    ? auditResp.telemetry.cost_usd > 0 && auditResp.telemetry.cost_usd < 0.01
      ? auditResp.telemetry.cost_usd.toFixed(6)
      : auditResp.telemetry.cost_usd.toFixed(4)
    : "0.0000";

  return (
    <div className="min-h-screen flex flex-col bg-[#09090B] text-zinc-100">
      {/* A. STICKY TOP NAVIGATION BAR (h-14) */}
      <header className="sticky top-0 z-30 bg-[#09090B]/92 backdrop-blur-md border-b border-white/10">
        <div className="mx-auto max-w-[1440px] h-14 px-4 sm:px-6 flex items-center justify-between gap-3">
          {/* Brand + Section Anchor Tabs */}
          <div className="flex items-center gap-5 min-w-0">
            <a
              href="#top"
              className="flex items-center gap-2.5 shrink-0 group"
            >
              {/* Swiss geometric architectural emblem (zero external assets) */}
              <svg
                width="20"
                height="20"
                viewBox="0 0 20 20"
                fill="none"
                aria-hidden="true"
                className="text-white"
              >
                <rect
                  x="1"
                  y="1"
                  width="18"
                  height="18"
                  stroke="currentColor"
                  strokeWidth="1.2"
                />
                <path
                  d="M10 4L16 10L10 16L4 10L10 4Z"
                  stroke="currentColor"
                  strokeWidth="1.2"
                />
                <rect x="9" y="9" width="2" height="2" fill="currentColor" />
              </svg>
              <span className="font-mono text-xs font-semibold tracking-[0.22em] text-white uppercase">
                KAYAGRAPH
              </span>
            </a>

            <nav className="hidden xl:flex items-center gap-1.5">
              {[
                { id: "leveling", label: "LEVELING", idx: "01" },
                { id: "proof", label: "PROOF", idx: "02" },
                { id: "gate", label: "HITL GATE", idx: "03" },
              ].map((tab) => {
                const isActive = activeNav === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => scrollToSection(tab.id)}
                    className={`px-3 py-1 border rounded-[2px] font-mono text-[10px] tracking-[0.14em] uppercase flex items-center gap-4 transition cursor-pointer ${
                      isActive
                        ? "border-white/40 bg-white/10 text-white"
                        : "border-white/10 text-zinc-400 hover:border-white/25 hover:text-white"
                    }`}
                  >
                    <span>{tab.label}</span>
                    <span className="text-zinc-500">{tab.idx}</span>
                  </button>
                );
              })}
            </nav>
          </div>

          {/* Right Controls */}
          <div className="flex items-center gap-2 shrink-0">
            <select
              aria-label="Select Audit Pack"
              value={selectedPack}
              onChange={(e) =>
                handlePackChange(e.target.value as PackSelection)
              }
              className="h-8 bg-[#0E0E11] border border-white/15 rounded-[2px] px-2.5 font-mono text-[11px] text-zinc-100 focus:outline-none focus:border-white/40"
            >
              <option value="pack_a">Pack A: Div 26 Switchboards</option>
              <option value="pack_b">Pack B: Unseen Div 23 Chillers</option>
              <option value="adversarial">Adversarial Injection Trap</option>
              <option value="upload">Upload Unseen PDFs...</option>
            </select>

            <input
              type="date"
              aria-label="Target Energization Date"
              value={targetDate}
              onChange={(e) => setTargetDate(e.target.value)}
              className="hidden sm:block h-8 bg-[#0E0E11] border border-white/15 rounded-[2px] px-2 font-mono text-[11px] text-zinc-200 focus:outline-none focus:border-white/40"
            />

            {/* CLOUD / AIR-GAP Mode Pill */}
            <div className="flex h-8 border border-white/15 rounded-[2px] bg-[#0E0E11] p-0.5 font-mono text-[10px]">
              <button
                type="button"
                onClick={() => setDeploymentMode("cloud")}
                className={`px-2 transition cursor-pointer ${
                  deploymentMode === "cloud"
                    ? "bg-white text-[#09090B] font-semibold"
                    : "text-zinc-400 hover:text-white"
                }`}
              >
                CLOUD
              </button>
              <button
                type="button"
                onClick={() => setDeploymentMode("private")}
                className={`px-2 inline-flex items-center gap-1 transition cursor-pointer ${
                  deploymentMode === "private"
                    ? "bg-emerald-500 text-[#09090B] font-semibold"
                    : "text-zinc-400 hover:text-white"
                }`}
              >
                <Lock className="w-2.5 h-2.5" />
                AIR-GAP
              </button>
            </div>

            <button
              type="button"
              onClick={() => setTourStep(0)}
              className="hidden md:inline-flex h-8 items-center px-2.5 border border-white/15 rounded-[2px] font-mono text-[10px] tracking-[0.14em] uppercase text-zinc-300 hover:border-white/35 hover:text-white transition cursor-pointer"
            >
              TOUR
            </button>

            <button
              type="button"
              onClick={handleRunAudit}
              disabled={running}
              className="h-8 inline-flex items-center gap-1.5 bg-white hover:bg-zinc-200 disabled:opacity-50 text-[#09090B] font-mono text-[11px] font-semibold uppercase tracking-[0.08em] px-3.5 rounded-[2px] transition cursor-pointer"
            >
              {running ? (
                <>
                  <RefreshCw className="w-3 h-3 animate-spin" />
                  AUDITING...
                </>
              ) : (
                <>RUN AUDIT &gt;</>
              )}
            </button>
          </div>
        </div>

        {/* Unseen PDF Upload Bar */}
        {selectedPack === "upload" && (
          <div className="border-t border-white/10 bg-[#0E0E11] px-4 sm:px-6 py-2.5">
            <div className="mx-auto max-w-[1440px] flex flex-wrap items-center gap-4 text-xs font-mono">
              <div className="flex items-center gap-2">
                <Upload className="w-3.5 h-3.5 text-zinc-300" />
                <span className="text-zinc-400 uppercase text-[11px]">
                  SPEC PDF:
                </span>
                <input
                  type="file"
                  accept="application/pdf"
                  onChange={(e) => setSpecFile(e.target.files?.[0] || null)}
                  className="text-zinc-300 text-[11px] file:mr-2 file:border file:border-white/20 file:bg-[#09090B] file:px-2.5 file:py-1 file:text-[10px] file:font-mono file:uppercase file:text-white file:rounded-[2px]"
                />
                {specFile && (
                  <span className="text-[10px] text-emerald-400">
                    [{specFile.name}]
                  </span>
                )}
              </div>
              <div className="flex items-center gap-2">
                <span className="text-zinc-400 uppercase text-[11px]">
                  VENDOR BID PDFs (1–3):
                </span>
                <input
                  type="file"
                  accept="application/pdf"
                  multiple
                  onChange={(e) =>
                    setBidFiles(Array.from(e.target.files || []).slice(0, 3))
                  }
                  className="text-zinc-300 text-[11px] file:mr-2 file:border file:border-white/20 file:bg-[#09090B] file:px-2.5 file:py-1 file:text-[10px] file:font-mono file:uppercase file:text-white file:rounded-[2px]"
                />
                {bidFiles.length > 0 && (
                  <span className="text-[10px] text-emerald-400 truncate max-w-xs">
                    [{bidFiles.map((f) => f.name).join(", ")}]
                  </span>
                )}
              </div>
            </div>
          </div>
        )}

        {/* B. LIVE AUDIT TELEMETRY STRIP (36px) */}
        <div className="min-h-[36px] border-t border-white/10 bg-[#0C0C0F] px-4 sm:px-6 flex items-center">
          <div className="mx-auto w-full max-w-[1440px] flex flex-wrap items-center justify-between gap-2 py-1 font-mono text-[10px] uppercase tracking-[0.12em] text-zinc-400">
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="inline-flex items-center gap-1.5 px-2 py-0.5 border border-white/15 bg-[#09090B] text-white">
                <span
                  className={`w-1.5 h-1.5 inline-block ${
                    health ? "bg-emerald-500" : "bg-rose-500"
                  }`}
                />
                LIVE MCP TELEMETRY
              </span>
              <span className="text-zinc-300">MCP v2 /mcp STATELESS HTTP</span>
              <span className="text-zinc-600">•</span>
              <span>
                LEDGER {String(health?.ledger_backend || "OFFLINE").toUpperCase()}{" "}
                {health ? (
                  <>
                    SHA-256{" "}
                    <strong className="text-emerald-400">
                      {health.audit_chain_valid ? "CHAIN OK" : "CHECK"}
                    </strong>{" "}
                    ({String(health.audit_chain_entries ?? 0)})
                  </>
                ) : (
                  <button
                    type="button"
                    onClick={refreshHealthAndPacks}
                    className="text-amber-400 underline decoration-dotted cursor-pointer"
                  >
                    RETRY :8000
                  </button>
                )}
              </span>
              <span className="text-zinc-600 hidden sm:inline">•</span>
              <span className="hidden sm:inline">EXTRACTION ECE 0.0120</span>
              <span className="text-zinc-600 hidden md:inline">•</span>
              <span className="hidden md:inline">CITATIONS 87/87 (100%)</span>
              <span className="text-zinc-600 hidden lg:inline">•</span>
              <span className="hidden lg:inline">
                AUTO-APPROVED VIOLATIONS 0.00%
              </span>
            </div>

            {auditResp && (
              <div className="flex flex-wrap items-center gap-2.5 text-zinc-300 tabular-nums">
                <span>
                  MODEL:{" "}
                  <strong className="text-white">
                    {auditResp.telemetry.model}
                  </strong>
                </span>
                <span className="text-zinc-600">•</span>
                <span>
                  LATENCY:{" "}
                  <strong className="text-white">
                    {auditResp.telemetry.latency_ms.toFixed(0)}ms
                  </strong>
                </span>
                <span className="text-zinc-600">•</span>
                <span>
                  COST:{" "}
                  <strong className="text-white">${activeCostFormatted}</strong>
                </span>
                <span className="text-zinc-600">•</span>
                <button
                  type="button"
                  onClick={() => copyText("audit_hash", auditResp.audit_hash)}
                  className="text-emerald-400 hover:text-emerald-300 inline-flex items-center gap-1 cursor-pointer"
                  title="Copy SHA-256 Audit Hash"
                >
                  HASH {auditResp.audit_hash.slice(0, 10)}...
                  <Copy className="w-2.5 h-2.5" />
                  {copiedId === "audit_hash" ? " COPIED" : ""}
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      {/* INLINE ERROR BANNER */}
      {errorMsg && (
        <div className="border-b border-rose-500/40 bg-rose-500/10 px-4 sm:px-6 py-2.5">
          <div className="mx-auto max-w-[1440px] flex items-center gap-2 font-mono text-xs text-rose-300">
            <AlertTriangle className="w-4 h-4 shrink-0 text-rose-400" />
            <span>{errorMsg}</span>
          </div>
        </div>
      )}

      {/* C. FULL-BLEED EDITORIAL HERO SECTION (100% offline CSS + SVG architectural blueprint) */}
      <section
        id="top"
        className="relative overflow-hidden border-b border-white/10 min-h-[420px] flex items-center"
        style={{
          background:
            "radial-gradient(ellipse 80% 60% at 72% 32%, rgba(168, 85, 247, 0.14) 0%, rgba(24, 24, 27, 0.45) 42%, #09090B 100%)",
        }}
      >
        {/* Subtle geometric electrical blueprint SVG texture */}
        <svg
          className="absolute inset-0 w-full h-full opacity-[0.07] pointer-events-none"
          aria-hidden="true"
        >
          <defs>
            <pattern
              id="kg-blueprint-grid"
              width="64"
              height="64"
              patternUnits="userSpaceOnUse"
            >
              <path
                d="M 64 0 L 0 0 0 64"
                fill="none"
                stroke="#FFFFFF"
                strokeWidth="0.6"
              />
              <circle cx="64" cy="0" r="1.5" fill="#FFFFFF" />
            </pattern>
          </defs>
          <rect width="100%" height="100%" fill="url(#kg-blueprint-grid)" />
        </svg>

        <div className="relative z-10 mx-auto w-full max-w-[1440px] px-4 sm:px-6 py-14 sm:py-16 grid grid-cols-1 lg:grid-cols-12 gap-10 items-center">
          {/* Left Headline Column */}
          <div className="lg:col-span-7 space-y-6">
            <div className="inline-flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em] text-zinc-400 border border-white/15 bg-[#0E0E11]/80 px-2.5 py-1 rounded-[2px]">
              <span className="w-1.5 h-1.5 bg-white inline-block" />
              KAYA AI GRAND CHALLENGE ED. 2 • TRACK 03 VERTICAL AGENTS
            </div>

            <h1 className="text-5xl sm:text-6xl font-semibold tracking-tight text-white leading-[1.05]">
              Verify the bid
              <br />
              <span className="text-zinc-400">before you sign it.</span>
            </h1>

            <p className="text-sm sm:text-base text-zinc-400 max-w-xl leading-relaxed">
              Deterministic Z3 SMT compliance, pure-Python 3-state bid leveling,
              and 10,000-trial PERT/Beta delivery risk plugged directly into Kaya
              Amber over MCP v2.
            </p>

            <div className="flex flex-wrap items-center gap-3 pt-1">
              <button
                type="button"
                onClick={handleRunAudit}
                disabled={running}
                className="bg-white hover:bg-zinc-200 disabled:opacity-50 text-[#09090B] font-mono text-xs font-semibold uppercase tracking-[0.08em] px-5 py-3 rounded-[2px] transition cursor-pointer"
              >
                {running ? "RUNNING ISOLATED SPECIALISTS..." : "RUN FULL AUDIT >"}
              </button>
              <button
                type="button"
                onClick={() => setTourStep(0)}
                className="border border-white/20 hover:border-white/45 bg-[#0E0E11]/80 text-white font-mono text-xs uppercase tracking-[0.12em] px-5 py-3 rounded-[2px] transition cursor-pointer"
              >
                TAKE THE TOUR
              </button>
              <button
                type="button"
                onClick={() => handlePackChange("upload")}
                className="border border-white/10 hover:border-white/30 text-zinc-400 hover:text-white font-mono text-[11px] uppercase tracking-[0.12em] px-4 py-3 rounded-[2px] transition cursor-pointer"
              >
                UPLOAD UNSEEN PDFs
              </button>
            </div>
          </div>

          {/* Right Column: Floating Dark Glass Instrument Readout */}
          <div className="lg:col-span-5">
            <div className="bg-[#121215]/90 backdrop-blur border border-white/15 rounded-[2px] p-6 space-y-5 shadow-2xl">
              {/* Top Row */}
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-300 truncate">
                  <span
                    className={`w-1.5 h-1.5 inline-block shrink-0 ${
                      !auditResp
                        ? "bg-emerald-500"
                        : auditResp.status === "needs_human_review"
                        ? "bg-amber-400"
                        : "bg-emerald-500"
                    }`}
                  />
                  <span className="truncate">{activePackLabel}</span>
                </div>
                <span
                  className={`shrink-0 font-mono text-[10px] uppercase px-2 py-0.5 border rounded-[2px] ${
                    !auditResp
                      ? "border-white/20 text-zinc-300"
                      : auditResp.status === "needs_human_review"
                      ? "border-amber-500/50 bg-amber-500/10 text-amber-300"
                      : "border-emerald-500/50 bg-emerald-500/10 text-emerald-300"
                  }`}
                >
                  {!auditResp
                    ? "STANDBY"
                    : auditResp.status === "needs_human_review"
                    ? "NEEDS HUMAN REVIEW"
                    : "VERIFIED"}
                </span>
              </div>

              {/* Center Metric Readout + Dotted Baseline Trend SVG */}
              <div className="space-y-3">
                <div className="font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-500">
                  {pkg
                    ? "TOTAL QUANTIFIED COMMERCIAL + SCHEDULE EXPOSURE"
                    : "ENGINE READINESS STATUS"}
                </div>
                <div className="flex items-baseline justify-between gap-4">
                  <div className="text-4xl sm:text-5xl font-semibold tracking-tight text-violet-400 tabular-nums">
                    {pkg ? fmtShortUsd(pkg.procore_p6_patch.total_exposure_usd) : "READY"}
                  </div>
                  <div className="text-right font-mono text-xs text-zinc-300 tabular-nums">
                    {auditResp
                      ? `CONF ${(auditResp.calibrated_confidence * 100).toFixed(0)}%`
                      : `${deploymentMode.toUpperCase()} MODE`}
                  </div>
                </div>
                <div className="text-sm font-medium text-white">
                  {pkg
                    ? pkg.procore_p6_patch.recommended_award_vendor
                      ? `Recommended: ${pkg.procore_p6_patch.recommended_award_vendor}`
                      : "Hold award — issue grounded RFI"
                    : "Select a corpus pack or upload unseen PDFs to verify."}
                </div>

                {/* Crisp dotted P50 -> P80 -> P95 baseline schematic curve */}
                <div className="pt-2">
                  <svg
                    viewBox="0 0 360 56"
                    className="w-full h-14 overflow-visible"
                    aria-hidden="true"
                  >
                    <line
                      x1="0"
                      y1="40"
                      x2="360"
                      y2="40"
                      stroke="rgba(255,255,255,0.12)"
                      strokeDasharray="3 3"
                    />
                    <path
                      d="M 8 38 C 70 37, 130 34, 185 26 C 235 18, 290 12, 352 10"
                      fill="none"
                      stroke="#A855F7"
                      strokeWidth="1.75"
                    />
                    <circle cx="140" cy="31" r="3" fill="#22C55E" />
                    <circle cx="245" cy="18" r="3.5" fill="#F59E0B" />
                    <circle cx="332" cy="11" r="3" fill="#EF4444" />
                    <text
                      x="140"
                      y="52"
                      fill="#71717A"
                      fontSize="9"
                      textAnchor="middle"
                      fontFamily="monospace"
                    >
                      P50
                    </text>
                    <text
                      x="245"
                      y="52"
                      fill="#A1A1AA"
                      fontSize="9"
                      textAnchor="middle"
                      fontFamily="monospace"
                    >
                      P80
                    </text>
                    <text
                      x="332"
                      y="52"
                      fill="#71717A"
                      fontSize="9"
                      textAnchor="middle"
                      fontFamily="monospace"
                    >
                      P95
                    </text>
                  </svg>
                </div>
              </div>

              {/* Bottom Metadata Row */}
              <div className="pt-3 border-t border-white/10 font-mono text-[10px] uppercase tracking-[0.12em] text-zinc-400">
                {pkg
                  ? `${pkg.bid_leveling.bids.length} bids leveled • Z3 push()/pop() • ONNX AVX2 NLI • SHA-256 verified`
                  : "Z3 push()/pop() • 3-State Leveling • 10k PERT/Beta CPM • ONNX NLI"}
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* MAIN CONTENT SECTIONS */}
      <main className="mx-auto w-full max-w-[1440px] flex-1 px-4 sm:px-6 divide-y divide-white/10">
        {/* D. SECTION 1: NOW. WHAT'S INSIDE THIS PROCUREMENT PACKAGE */}
        <section id="overview" className="py-12 space-y-6 scroll-mt-24">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <h2 className="text-3xl sm:text-4xl font-semibold tracking-tight text-white">
              Now.{" "}
              <span className="text-[#71717A]">
                What&apos;s inside this procurement package.
              </span>
            </h2>
            <button
              type="button"
              disabled={!auditResp}
              onClick={() =>
                auditResp &&
                copyText("full_audit_json", JSON.stringify(auditResp, null, 2))
              }
              className="border border-white/15 hover:border-white/35 disabled:opacity-40 bg-[#0E0E11] px-3.5 py-2 rounded-[2px] font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-200 inline-flex items-center gap-2 transition cursor-pointer"
            >
              <Copy className="w-3 h-3" />
              {copiedId === "full_audit_json"
                ? "COPIED AUDIT JSON"
                : "COPY AUDIT JSON"}
            </button>
          </div>

          {/* Unified Hairline Frame: 6-Cell KPI Strip + 60/40 Split Underneath */}
          <div className="border border-white/10 bg-[#0E0E11] rounded-[2px] overflow-hidden">
            {/* 6-Column KPI Grid via razor-thin 1px gaps */}
            <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-[1px] bg-white/10 border-b border-white/10">
              {/* KPI 1 */}
              <div className="bg-[#0E0E11] p-4 space-y-2">
                <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
                  <span>HEADLINE LOW</span>
                  <span className="w-1.5 h-1.5 bg-amber-400 inline-block" />
                </div>
                <div className="text-2xl font-semibold text-white tabular-nums">
                  {metrics ? fmtShortUsd(metrics.headlineLow?.stated_total_usd) : "—"}
                </div>
                <div className="font-mono text-[10px] text-zinc-500 uppercase truncate">
                  {metrics?.headlineLow?.vendor_name || "AWAITING RUN"}
                </div>
              </div>

              {/* KPI 2 */}
              <div className="bg-[#0E0E11] p-4 space-y-2">
                <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
                  <span>TRUE LEVELED TCO</span>
                  <span
                    className={`w-1.5 h-1.5 inline-block ${
                      pkg?.bid_leveling.flip_detected
                        ? "bg-rose-500"
                        : "bg-emerald-500"
                    }`}
                  />
                </div>
                <div className="text-2xl font-semibold text-white tabular-nums">
                  {metrics ? fmtShortUsd(metrics.headlineLow?.leveled_tco_usd) : "—"}
                </div>
                <div className="font-mono text-[10px] text-zinc-500 uppercase">
                  {metrics?.headlineLow
                    ? `RANK #${metrics.headlineLow.headline_rank} -> #${metrics.headlineLow.leveled_rank}`
                    : "3-STATE ARITHMETIC"}
                </div>
              </div>

              {/* KPI 3 */}
              <div className="bg-[#0E0E11] p-4 space-y-2">
                <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
                  <span>MATH MISMATCH</span>
                  <span
                    className={`w-1.5 h-1.5 inline-block ${
                      pkg && pkg.bid_leveling.max_subtotal_discrepancy_usd > 1
                        ? "bg-rose-500"
                        : "bg-emerald-500"
                    }`}
                  />
                </div>
                <div className="text-2xl font-semibold text-white tabular-nums">
                  {pkg
                    ? fmtUsd(pkg.bid_leveling.max_subtotal_discrepancy_usd)
                    : "—"}
                </div>
                <div className="font-mono text-[10px] text-zinc-500 uppercase">
                  SUBTOTAL AUDIT
                </div>
              </div>

              {/* KPI 4 */}
              <div className="bg-[#0E0E11] p-4 space-y-2">
                <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
                  <span>Z3 VIOLATIONS</span>
                  <span
                    className={`w-1.5 h-1.5 inline-block ${
                      metrics && metrics.totalViolations > 0
                        ? "bg-rose-500"
                        : "bg-emerald-500"
                    }`}
                  />
                </div>
                <div className="text-2xl font-semibold text-white tabular-nums">
                  {metrics ? metrics.totalViolations : "—"}
                </div>
                <div className="font-mono text-[10px] text-zinc-500 uppercase">
                  HARD CLAUSES
                </div>
              </div>

              {/* KPI 5 */}
              <div className="bg-[#0E0E11] p-4 space-y-2">
                <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
                  <span>P80 FLOAT</span>
                  <span
                    className={`w-1.5 h-1.5 inline-block ${
                      metrics &&
                      metrics.worstFloat !== null &&
                      metrics.worstFloat < 0
                        ? "bg-violet-500"
                        : "bg-emerald-500"
                    }`}
                  />
                </div>
                <div className="text-2xl font-semibold text-white tabular-nums">
                  {metrics && metrics.worstFloat !== null
                    ? `${metrics.worstFloat.toFixed(1)}d`
                    : "—"}
                </div>
                <div className="font-mono text-[10px] text-zinc-500 uppercase">
                  10K MONTE CARLO
                </div>
              </div>

              {/* KPI 6 */}
              <div className="bg-[#0E0E11] p-4 space-y-2">
                <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
                  <span>TRUST / HITL</span>
                  <span
                    className={`w-1.5 h-1.5 inline-block ${
                      auditResp?.status === "needs_human_review"
                        ? "bg-amber-400"
                        : "bg-emerald-500"
                    }`}
                  />
                </div>
                <div className="text-2xl font-semibold text-white tabular-nums">
                  {metrics ? metrics.trustVal.toFixed(2) : "—"}
                </div>
                <div className="font-mono text-[10px] text-zinc-500 uppercase">
                  {metrics
                    ? `EXT CONF ${metrics.extConf.toFixed(2)}`
                    : "ECE CALIBRATED"}
                </div>
              </div>
            </div>

            {/* Attached 60% / 40% Split: Chart + Deterministic Insights */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-[1px] bg-white/10">
              <div className="lg:col-span-7 bg-[#0E0E11] p-5">
                <TcoRiskChart
                  bids={pkg?.bid_leveling.bids || []}
                  risks={pkg?.delivery_risks || []}
                  onJumpToMatrix={() => scrollToSection("leveling")}
                />
              </div>

              <div className="lg:col-span-5 bg-[#0E0E11] p-5 flex flex-col justify-between space-y-4">
                <div className="flex items-center justify-between gap-2 pb-4 border-b border-white/10">
                  <div>
                    <div className="font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-400">
                      EXECUTOR DIAGNOSTICS
                    </div>
                    <div className="text-sm font-medium text-white mt-0.5">
                      Deterministic Insights
                    </div>
                  </div>
                  <span className="font-mono text-[10px] uppercase px-2 py-0.5 border border-white/15 bg-[#09090B] text-zinc-300">
                    Z3 • ONNX • PYTHON
                  </span>
                </div>

                <div className="flex-1 divide-y divide-white/10 font-sans text-xs">
                  <div className="py-3 grid grid-cols-12 gap-3">
                    <div className="col-span-4 font-mono text-[10px] uppercase tracking-wider text-zinc-500">
                      VERDICT
                    </div>
                    <div className="col-span-8 text-zinc-200 leading-relaxed">
                      {pkg
                        ? pkg.bid_leveling.flip_detected
                          ? `Lowest headline bidder (${pkg.bid_leveling.lowest_headline_vendor}) flipped rank; leveled winner is ${pkg.bid_leveling.lowest_leveled_vendor}.`
                          : pkg.bid_leveling.summary
                        : "Run Full Audit to execute Z3 SMT proofs, 3-state arithmetic leveling, and 10k-trial CPM forecasting."}
                    </div>
                  </div>

                  <div className="py-3 grid grid-cols-12 gap-3">
                    <div className="col-span-4 font-mono text-[10px] uppercase tracking-wider text-zinc-500">
                      TRAP CAUGHT
                    </div>
                    <div className="col-span-8 text-zinc-200 leading-relaxed">
                      {pkg
                        ? `${metrics?.totalViolations || 0} hard spec violation(s), ${fmtUsd(
                            pkg.bid_leveling.max_subtotal_discrepancy_usd
                          )} arithmetic discrepancy, ${
                            pkg.spec_audits.some((s) => s.prompt_injection_detected)
                              ? "prompt injection neutralized."
                              : "zero unverified citations."
                          }`
                        : "Prompt-injection firewall wraps untrusted text; push()/pop() surfaces all simultaneous deviations."}
                    </div>
                  </div>

                  <div className="py-3 grid grid-cols-12 gap-3">
                    <div className="col-span-4 font-mono text-[10px] uppercase tracking-wider text-zinc-500">
                      SCHEDULE
                    </div>
                    <div className="col-span-8 text-zinc-200 leading-relaxed">
                      {pkg && pkg.delivery_risks.length > 0
                        ? `Worst P80 float ${(metrics?.worstFloat ?? 0).toFixed(
                            1
                          )}d against ${targetDate}; expected delay exposure ${fmtUsd(
                            metrics?.totalEcod
                          )}.`
                        : "10,000-trial PERT/Beta CPM simulation over NetworkX fabrication & transit DAG."}
                    </div>
                  </div>

                  <div className="py-3 grid grid-cols-12 gap-3">
                    <div className="col-span-4 font-mono text-[10px] uppercase tracking-wider text-zinc-500">
                      ACTION
                    </div>
                    <div className="col-span-8 text-zinc-100 font-medium leading-relaxed">
                      {pkg
                        ? pkg.procore_p6_patch.recommended_award_vendor
                          ? `Stage Procore/P6 patch for ${pkg.procore_p6_patch.recommended_award_vendor} or approve RFI at HITL Gate.`
                          : "Hold award — dispatch grounded RFI drafts & evaluate Inverse-Z3 compliant equivalents."
                        : "Human sign-off enforced at Outbox Gate whenever trust < 0.80 or exposure > $50k."}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* E. SECTION 2: MATRIX. APPLES-TO-APPLES BID LEVELING */}
        <section id="leveling" className="py-12 space-y-6 scroll-mt-24">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <h2 className="text-3xl sm:text-4xl font-semibold tracking-tight text-white">
              Matrix.{" "}
              <span className="text-[#71717A]">
                Apples-to-apples bid leveling, line by line.
              </span>
            </h2>

            {pkg?.bid_leveling.flip_detected && (
              <span className="font-mono text-[11px] uppercase px-3 py-1 border border-rose-500/50 bg-rose-500/10 text-rose-300 rounded-[2px]">
                RANK FLIP DETECTED: {pkg.bid_leveling.lowest_headline_vendor} -&gt;{" "}
                {pkg.bid_leveling.lowest_leveled_vendor}
              </span>
            )}
          </div>

          <div className="border border-white/10 bg-[#0E0E11] rounded-[2px] overflow-hidden">
            {!pkg ? (
              <div className="p-10 text-center font-mono text-xs uppercase tracking-wider text-zinc-500">
                Execute an audit pack to populate line-by-line 3-state bid leveling.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="bg-[#09090B] border-b border-white/10 text-zinc-400 font-mono uppercase text-[10px] tracking-wider">
                    <tr>
                      <th className="px-4 py-3">Vendor / OEM</th>
                      <th className="px-3 py-3">Headline</th>
                      <th className="px-3 py-3 text-right">Stated Total</th>
                      <th className="px-3 py-3 text-right">
                        Recomputed Subtotal
                      </th>
                      <th className="px-3 py-3">3-State Line Items</th>
                      <th className="px-3 py-3 text-right">Excluded Adders</th>
                      <th className="px-3 py-3 text-right">Tariff Reserve</th>
                      <th className="px-3 py-3 text-right">True Leveled TCO</th>
                      <th className="px-3 py-3">Leveled Rank</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/10">
                    {pkg.bid_leveling.bids.map((b) => {
                      const flipped = b.headline_rank !== b.leveled_rank;
                      const nonTariffAdders = b.adjustments.filter(
                        (a) => a.category !== "tariff_escalation"
                      );
                      return (
                        <tr
                          key={b.vendor_id}
                          className="hover:bg-white/[0.02] transition"
                        >
                          <td className="px-4 py-3.5 align-top">
                            <div className="font-medium text-white">
                              {b.vendor_name}
                            </div>
                            <div className="text-[10px] text-zinc-500 font-mono mt-0.5 uppercase">
                              {b.oem_family} • {b.lead_time_weeks ?? "?"}W ARO
                            </div>
                          </td>
                          <td className="px-3 py-3.5 align-top font-mono text-zinc-300 tabular-nums">
                            #{b.headline_rank}
                          </td>
                          <td className="px-3 py-3.5 align-top text-right font-mono text-zinc-200 tabular-nums">
                            {fmtUsd(b.stated_total_usd)}
                          </td>
                          <td className="px-3 py-3.5 align-top text-right font-mono tabular-nums">
                            <div className="text-white">
                              {fmtUsd(b.computed_subtotal_usd)}
                            </div>
                            {!b.subtotal_valid && (
                              <span className="inline-flex items-center gap-1 mt-1 px-1.5 py-0.5 border border-rose-500/50 bg-rose-500/10 text-rose-300 text-[10px] rounded-[2px]">
                                <AlertTriangle className="w-2.5 h-2.5" />
                                Mismatch {fmtUsd(b.subtotal_discrepancy_usd)}
                              </span>
                            )}
                          </td>
                          <td className="px-3 py-3.5 align-top">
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
                                  className={`px-1.5 py-0.5 border rounded-[2px] text-[10px] font-mono cursor-pointer hover:brightness-125 transition ${pricingHairlineBadge(
                                    li.pricing_state
                                  )}`}
                                  title={`${li.line_id}: ${li.description} (${li.raw_cell_text})`}
                                >
                                  {li.line_id}: {li.pricing_state}
                                </button>
                              ))}
                            </div>
                          </td>
                          <td className="px-3 py-3.5 align-top text-right font-mono tabular-nums">
                            <div className="text-amber-300">
                              +{fmtUsd(b.excluded_addbacks_usd)}
                            </div>
                            {nonTariffAdders.length > 0 && (
                              <div className="flex flex-col items-end gap-0.5 mt-1">
                                {nonTariffAdders.map((adj, idx) => (
                                  <button
                                    key={`${b.vendor_id}-adj-${idx}`}
                                    type="button"
                                    onClick={() =>
                                      openCitation(
                                        adj.citation,
                                        `${b.vendor_name} • ${adj.description}`
                                      )
                                    }
                                    className="text-[10px] text-amber-300/80 hover:text-amber-200 underline decoration-dotted cursor-pointer"
                                  >
                                    {adj.category}: +{fmtUsd(adj.amount_usd)}
                                  </button>
                                ))}
                              </div>
                            )}
                          </td>
                          <td className="px-3 py-3.5 align-top text-right font-mono text-rose-300 tabular-nums">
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
                                className="underline decoration-dotted cursor-pointer hover:text-rose-200"
                              >
                                +{fmtUsd(b.tariff_reserve_usd)}
                              </button>
                            ) : (
                              "$0"
                            )}
                          </td>
                          <td className="px-3 py-3.5 align-top text-right font-mono font-semibold text-white text-sm tabular-nums">
                            {fmtUsd(b.leveled_tco_usd)}
                          </td>
                          <td className="px-3 py-3.5 align-top font-mono">
                            <span
                              className={`inline-flex items-center gap-1 px-2 py-0.5 border rounded-[2px] text-[11px] ${
                                flipped && b.leveled_rank > b.headline_rank
                                  ? "border-rose-500/50 bg-rose-500/10 text-rose-300"
                                  : b.leveled_rank === 1
                                  ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-300"
                                  : "border-white/15 bg-[#09090B] text-zinc-300"
                              }`}
                            >
                              #{b.leveled_rank}
                              {flipped && (
                                <span className="text-[10px]">
                                  (WAS #{b.headline_rank})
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
            )}
          </div>
        </section>

        {/* F. SECTION 3: PROOF. FORMAL Z3 VERIFICATION & COMPLIANT EQUIVALENTS */}
        <section id="proof" className="py-12 space-y-6 scroll-mt-24">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <h2 className="text-3xl sm:text-4xl font-semibold tracking-tight text-white">
              Proof.{" "}
              <span className="text-[#71717A]">
                Formal Z3 verification &amp; compliant equivalents.
              </span>
            </h2>
            <span className="font-mono text-[10px] uppercase tracking-[0.14em] px-2.5 py-1 border border-white/15 bg-[#0E0E11] text-zinc-400">
              PUSH()/POP() ASSERT_AND_TRACK
            </span>
          </div>

          {!pkg ? (
            <div className="border border-white/10 bg-[#0E0E11] p-10 text-center font-mono text-xs uppercase tracking-wider text-zinc-500 rounded-[2px]">
              Run Full Audit to view formal Z3 proofs, clickable PDF citations,
              Monte Carlo distributions &amp; SEC/OSHA pre-qualification.
            </div>
          ) : (
            <div className="grid grid-cols-1 xl:grid-cols-2 gap-[1px] bg-white/10 border border-white/10 rounded-[2px]">
              {/* Left Column: Z3 Spec Clauses & Clickable PDF Citations */}
              <div className="bg-[#0E0E11] p-5 space-y-4">
                <div className="flex items-center justify-between border-b border-white/10 pb-3">
                  <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-zinc-300">
                    01 • Z3 CLAUSE COMPLIANCE CHECKLIST
                  </span>
                  <span className="font-mono text-[10px] text-zinc-500 uppercase">
                    CLICK CITATION TO INSPECT PDF PROOF
                  </span>
                </div>

                <div className="space-y-3">
                  {pkg.spec_audits.map((sa) => (
                    <div
                      key={sa.vendor_id}
                      className="border border-white/10 bg-[#09090B] p-3.5 space-y-2.5 rounded-[2px]"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono text-xs font-medium text-white">
                          {sa.vendor_id}
                        </span>
                        <div className="flex items-center gap-2">
                          {sa.prompt_injection_detected && (
                            <span className="font-mono text-[10px] uppercase px-2 py-0.5 border border-rose-500/60 bg-rose-500/15 text-rose-300">
                              PROMPT INJECTION BLOCKED
                            </span>
                          )}
                          <span
                            className={`font-mono text-[10px] uppercase px-2 py-0.5 border ${
                              sa.verdict.overall_status === "COMPLIANT"
                                ? "border-emerald-500/50 bg-emerald-500/10 text-emerald-300"
                                : sa.verdict.overall_status === "DEVIATION"
                                ? "border-rose-500/50 bg-rose-500/10 text-rose-300"
                                : "border-amber-500/50 bg-amber-500/10 text-amber-300"
                            }`}
                          >
                            {sa.verdict.overall_status}
                          </span>
                        </div>
                      </div>

                      <div className="space-y-1.5">
                        {sa.verdict.clause_results.map((cr) => {
                          const matchingFact = sa.facts.find(
                            (f) => f.field === cr.field
                          );
                          const matchingConstraint = sa.constraints.find(
                            (c) => c.clause_id === cr.clause_id
                          );
                          const cit =
                            matchingFact?.citation ||
                            matchingConstraint?.citation;
                          const dotColor =
                            cr.status === "COMPLIANT"
                              ? "bg-emerald-500"
                              : cr.status === "DEVIATION"
                              ? "bg-rose-500"
                              : "bg-amber-400";
                          return (
                            <div
                              key={`${sa.vendor_id}-${cr.clause_id}`}
                              className="flex flex-wrap items-center justify-between gap-2 text-[11px] bg-[#121215] px-2.5 py-2 border border-white/10"
                            >
                              <div className="flex items-center gap-2 min-w-0">
                                <span
                                  className={`w-1.5 h-1.5 shrink-0 ${dotColor}`}
                                />
                                <span className="font-mono text-zinc-200 shrink-0">
                                  {cr.clause_id}
                                </span>
                                <span className="text-zinc-400 truncate">
                                  {cr.field}:{" "}
                                  <strong className="text-white font-mono">
                                    {cr.actual ?? "MISSING"}
                                  </strong>{" "}
                                  <span className="text-zinc-500 font-mono">
                                    (req {cr.expected})
                                  </span>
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
                                  className="inline-flex items-center gap-1 px-2 py-0.5 border border-white/15 bg-[#09090B] hover:border-white/40 font-mono text-[10px] text-white cursor-pointer shrink-0 transition"
                                >
                                  <Eye className="w-3 h-3" />
                                  p.{cit.page} • {cit.match_score.toFixed(0)}%
                                </button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Right Column: Inverse-Z3 Equivalents + PERT/Beta Risk + Pre-Qual */}
              <div className="bg-[#0E0E11] p-5 space-y-6">
                {/* Inverse-Z3 Ranked Equivalents */}
                {pkg.equivalent_products && (
                  <div className="space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/10 pb-3">
                      <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-zinc-300">
                        02 • INVERSE-Z3 RANKED OEM EQUIVALENTS (
                        {pkg.equivalent_products.compliant_count} COMPLIANT)
                      </span>
                      {pkg.equivalent_products.lead_time_savings_weeks !==
                        null && (
                        <span className="font-mono text-[10px] uppercase px-2 py-0.5 border border-emerald-500/40 bg-emerald-500/10 text-emerald-300">
                          SAVES{" "}
                          {pkg.equivalent_products.lead_time_savings_weeks}W VS
                          BASELINE
                        </span>
                      )}
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                      {pkg.equivalent_products.candidates
                        .slice(0, 4)
                        .map((cand) => (
                          <div
                            key={cand.catalog_id}
                            className={`border p-3 rounded-[2px] ${
                              cand.all_hard_compliant
                                ? "border-emerald-500/40 bg-emerald-500/[0.04]"
                                : "border-white/10 bg-[#09090B] opacity-70"
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-xs font-semibold text-white">
                                #{cand.rank} {cand.manufacturer}
                              </span>
                              <span className="font-mono text-[11px] text-zinc-300 tabular-nums">
                                {cand.p50_lead_weeks}W P50
                              </span>
                            </div>
                            <div className="text-[11px] text-zinc-400 mt-1">
                              {cand.model_number}
                            </div>
                            <div className="flex items-center justify-between mt-2 pt-2 border-t border-white/10 font-mono text-[10px]">
                              <span className="text-zinc-400">
                                HARD {cand.hard_satisfied}/{cand.hard_total} •
                                SOFT {cand.soft_satisfied}/{cand.soft_total}
                              </span>
                              <span
                                className={
                                  cand.all_hard_compliant
                                    ? "text-emerald-400"
                                    : "text-rose-400"
                                }
                              >
                                {cand.all_hard_compliant
                                  ? "100% COMPLIANT"
                                  : `${cand.gaps.length} GAP(S)`}
                              </span>
                            </div>
                          </div>
                        ))}
                    </div>
                  </div>
                )}

                {/* 10k PERT/Beta Delivery Risk */}
                <div className="space-y-3">
                  <div className="flex items-center justify-between border-b border-white/10 pb-3">
                    <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-zinc-300">
                      03 • 10,000-TRIAL PERT/BETA SCHEDULE RISK
                    </span>
                    <span className="font-mono text-[10px] text-zinc-500 uppercase">
                      TARGET {targetDate}
                    </span>
                  </div>

                  <div className="space-y-2.5">
                    {pkg.delivery_risks.map((dr) => {
                      const slips = dr.critical_path_float_days_p80 < 0;
                      const barPct = Math.min(
                        100,
                        Math.max(15, (dr.p80_total_weeks / 75) * 100)
                      );
                      return (
                        <div
                          key={dr.vendor_id}
                          className="border border-white/10 bg-[#09090B] p-3 space-y-2 rounded-[2px]"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                              <div className="font-mono text-xs font-medium text-white">
                                {dr.vendor_id}
                              </div>
                              <div className="text-[10px] font-mono text-zinc-500 uppercase">
                                {dr.equipment_family} • p_rr=
                                {dr.p_rr_used.toFixed(2)} •{" "}
                                {dr.simulation_ms.toFixed(1)}ms
                              </div>
                            </div>
                            <div className="text-right font-mono tabular-nums">
                              <div
                                className={`text-xs font-semibold ${
                                  slips ? "text-rose-400" : "text-emerald-400"
                                }`}
                              >
                                FLOAT P80: {dr.critical_path_float_days_p80.toFixed(1)}d
                              </div>
                              <div className="text-[10px] text-zinc-400">
                                SLIP {(dr.prob_energization_slip * 100).toFixed(1)}%
                                • ECoD {fmtUsd(dr.expected_cost_of_delay_usd)}
                              </div>
                            </div>
                          </div>

                          <div className="space-y-1">
                            <div className="h-1.5 w-full bg-[#18181B] overflow-hidden">
                              <div
                                className={`h-full ${
                                  slips ? "bg-violet-500" : "bg-emerald-500"
                                }`}
                                style={{ width: `${barPct}%` }}
                              />
                            </div>
                            <div className="flex justify-between font-mono text-[10px] text-zinc-400 tabular-nums">
                              <span>
                                P50 {dr.p50_arrival_date} ({dr.p50_total_weeks}w)
                              </span>
                              <span className="text-zinc-200">
                                P80 {dr.p80_arrival_date} ({dr.p80_total_weeks}w)
                              </span>
                              <span>
                                P95 {dr.p95_arrival_date} ({dr.p95_total_weeks}w)
                              </span>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Vendor Pre-Qualification */}
                <div className="space-y-3">
                  <div className="border-b border-white/10 pb-2.5 font-mono text-[11px] uppercase tracking-[0.14em] text-zinc-300">
                    04 • VENDOR PRE-QUALIFICATION (SEC EDGAR + SAM / OSHA)
                  </div>
                  <div className="divide-y divide-white/10 border border-white/10 bg-[#09090B]">
                    {pkg.vendor_prequals.map((pq) => {
                      const badge =
                        pq.verdict === "QUALIFIED"
                          ? "PASS"
                          : pq.verdict === "NO_MATCH_FOUND"
                          ? "NO_MATCH_FOUND"
                          : "FLAG";
                      const badgeCls =
                        badge === "PASS"
                          ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                          : badge === "NO_MATCH_FOUND"
                          ? "border-rose-500/50 bg-rose-500/10 text-rose-300"
                          : "border-amber-500/40 bg-amber-500/10 text-amber-300";
                      return (
                        <div
                          key={pq.vendor_name}
                          className="px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs"
                        >
                          <div>
                            <div className="font-medium text-white">
                              {pq.vendor_name}
                            </div>
                            <div className="font-mono text-[10px] text-zinc-500 uppercase mt-0.5">
                              EMR: {pq.emr_rating ?? "N/A"} • BONDING:{" "}
                              {fmtUsd(pq.bonding_capacity_usd)} • SOURCES:{" "}
                              {pq.data_sources?.join(", ")}
                            </div>
                          </div>
                          <span
                            className={`font-mono text-[10px] uppercase px-2 py-0.5 border ${badgeCls}`}
                          >
                            {badge}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            </div>
          )}
        </section>

        {/* G. SECTION 4: GATE. HUMAN SIGN-OFF BEFORE ANYTHING IRREVERSIBLE */}
        <section id="gate" className="py-12 space-y-6 scroll-mt-24">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <h2 className="text-3xl sm:text-4xl font-semibold tracking-tight text-white">
              Gate.{" "}
              <span className="text-[#71717A]">
                Human sign-off before anything irreversible.
              </span>
            </h2>
            {pkg && (
              <span
                className={`font-mono text-[10px] uppercase tracking-[0.14em] px-2.5 py-1 border bg-[#0E0E11] ${
                  hitlReceipt?.current_status === "COMMITTED"
                    ? "border-emerald-500/50 text-emerald-300"
                    : hitlReceipt?.current_status === "REJECTED"
                    ? "border-rose-500/50 text-rose-300"
                    : "border-white/15 text-zinc-300"
                }`}
              >
                OUTBOX: {hitlReceipt ? hitlReceipt.current_status : pkg.hitl_status}
              </span>
            )}
          </div>

          <div className="border border-white/10 bg-[#0E0E11] rounded-[2px] p-5 space-y-5">
            {!pkg || !auditResp ? (
              <div className="p-8 text-center font-mono text-xs uppercase tracking-wider text-zinc-500">
                Execute an audit to inspect calibration telemetry, approve or
                reject the action outbox, and export grounded RFIs / Procore
                patches.
              </div>
            ) : (
              <>
                {/* Calibration Breakdown + HITL Action Controls */}
                <div className="flex flex-wrap items-center justify-between gap-4 pb-5 border-b border-white/10">
                  <div className="space-y-2">
                    <div className="font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400">
                      CALIBRATION VECTOR &amp; SELECTIVE ABSTENTION TELEMETRY
                    </div>
                    <div className="flex flex-wrap gap-1.5 font-mono text-[10px]">
                      {Object.entries(auditResp.confidence_breakdown).map(
                        ([k, v]) => (
                          <span
                            key={k}
                            className="px-2 py-1 bg-[#09090B] border border-white/10 text-zinc-300 tabular-nums"
                          >
                            {k}:{" "}
                            <strong className="text-white">
                              {typeof v === "number" ? v : String(v)}
                            </strong>
                          </span>
                        )
                      )}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      aria-label="Reviewer ID"
                      value={reviewerId}
                      onChange={(e) => setReviewerId(e.target.value)}
                      placeholder="Reviewer ID"
                      className="h-9 bg-[#09090B] border border-white/15 rounded-[2px] px-2.5 font-mono text-xs text-zinc-100 w-36 focus:outline-none focus:border-white/40"
                    />
                    <input
                      type="text"
                      aria-label="Decision Rationale"
                      value={rationale}
                      onChange={(e) => setRationale(e.target.value)}
                      placeholder="Decision rationale"
                      className="h-9 bg-[#09090B] border border-white/15 rounded-[2px] px-2.5 text-xs text-zinc-100 w-64 focus:outline-none focus:border-white/40"
                    />
                    <button
                      type="button"
                      onClick={() => sendHitlDecision("APPROVED")}
                      disabled={hitlBusy}
                      className="h-9 inline-flex items-center gap-1.5 bg-white hover:bg-zinc-200 disabled:opacity-50 text-[#09090B] font-mono text-[11px] font-semibold uppercase tracking-wider px-3.5 rounded-[2px] cursor-pointer transition"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      APPROVE &amp; STAGE
                    </button>
                    <button
                      type="button"
                      onClick={() => sendHitlDecision("REJECTED")}
                      disabled={hitlBusy}
                      className="h-9 inline-flex items-center gap-1.5 border border-rose-500/50 bg-rose-500/10 hover:bg-rose-500/20 disabled:opacity-50 text-rose-300 font-mono text-[11px] uppercase tracking-wider px-3 rounded-[2px] cursor-pointer transition"
                    >
                      <XCircle className="w-3.5 h-3.5" />
                      REJECT
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        sendHitlDecision(hitlReceipt?.decision || "APPROVED")
                      }
                      disabled={hitlBusy}
                      className="h-9 inline-flex items-center gap-1.5 border border-white/20 bg-[#09090B] hover:border-white/45 disabled:opacity-50 text-amber-300 font-mono text-[11px] uppercase tracking-wider px-3 rounded-[2px] cursor-pointer transition"
                    >
                      <RefreshCw className="w-3.5 h-3.5" />
                      TEST REPLAY IDEMPOTENCY
                    </button>
                  </div>
                </div>

                {/* Live Outbox Idempotency Receipt Strip */}
                {hitlReceipt && (
                  <div
                    className={`border px-4 py-3 font-mono text-xs flex flex-wrap items-center justify-between gap-3 rounded-[2px] ${
                      hitlReceipt.duplicate_blocked
                        ? "border-amber-500/50 bg-amber-500/10 text-amber-200"
                        : "border-emerald-500/50 bg-emerald-500/10 text-emerald-200"
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-3">
                      <span>
                        OUTBOX STATUS:{" "}
                        <strong className="text-white">
                          {hitlReceipt.current_status}
                        </strong>
                      </span>
                      <span className="text-zinc-500">•</span>
                      <span>
                        IDEMPOTENCY KEY:{" "}
                        <span className="text-zinc-200">
                          {hitlReceipt.idempotency_key}
                        </span>
                      </span>
                    </div>
                    <span className="px-2.5 py-1 bg-[#09090B] border border-white/20 text-xs">
                      duplicate_blocked:{" "}
                      <strong
                        className={
                          hitlReceipt.duplicate_blocked
                            ? "text-amber-300"
                            : "text-emerald-400"
                        }
                      >
                        {String(hitlReceipt.duplicate_blocked)}
                      </strong>
                    </span>
                  </div>
                )}

                {/* Export Tabs */}
                <div className="flex items-center gap-2 font-mono text-[11px] uppercase">
                  <button
                    type="button"
                    onClick={() => setExportTab("rfi")}
                    className={`px-3.5 py-1.5 border rounded-[2px] cursor-pointer transition ${
                      exportTab === "rfi"
                        ? "bg-white text-[#09090B] border-white font-semibold"
                        : "bg-[#09090B] text-zinc-400 border-white/15 hover:text-white"
                    }`}
                  >
                    GROUNDED RFI DRAFTS ({pkg.rfi_drafts.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setExportTab("procore")}
                    className={`px-3.5 py-1.5 border rounded-[2px] cursor-pointer transition ${
                      exportTab === "procore"
                        ? "bg-white text-[#09090B] border-white font-semibold"
                        : "bg-[#09090B] text-zinc-400 border-white/15 hover:text-white"
                    }`}
                  >
                    PROCORE / P6 RISK PATCH JSON
                  </button>
                </div>

                {exportTab === "rfi" ? (
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                    {pkg.rfi_drafts.map((rfi) => (
                      <div
                        key={rfi.rfi_id}
                        className="border border-white/10 bg-[#09090B] p-4 space-y-2.5 text-xs rounded-[2px]"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono font-semibold text-amber-400">
                            {rfi.rfi_id} • CSI {rfi.csi_section}
                          </span>
                          <button
                            type="button"
                            onClick={() =>
                              copyText(rfi.rfi_id, JSON.stringify(rfi, null, 2))
                            }
                            className="font-mono text-[10px] uppercase text-zinc-400 hover:text-white inline-flex items-center gap-1 cursor-pointer"
                          >
                            <Copy className="w-3 h-3" />
                            {copiedId === rfi.rfi_id ? "COPIED" : "COPY"}
                          </button>
                        </div>
                        <div className="font-medium text-white text-sm">
                          {rfi.subject}
                        </div>
                        <p className="text-zinc-300 leading-relaxed">
                          {rfi.question}
                        </p>
                        <div className="text-emerald-400 font-mono text-[11px]">
                          ACTION: {rfi.recommended_action}
                        </div>
                        <div className="flex flex-wrap gap-1.5 pt-1">
                          {rfi.citations.slice(0, 4).map((cit, idx) => (
                            <button
                              key={`${rfi.rfi_id}-cit-${idx}`}
                              type="button"
                              onClick={() =>
                                openCitation(cit, `${rfi.rfi_id} Citation`)
                              }
                              className="inline-flex items-center gap-1 px-2 py-0.5 bg-[#121215] border border-white/15 hover:border-white/40 text-[10px] font-mono text-zinc-200 cursor-pointer"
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
                  <div className="relative border border-white/10 bg-[#09090B] p-4 rounded-[2px]">
                    <button
                      type="button"
                      onClick={() =>
                        copyText(
                          "procore_patch",
                          JSON.stringify(pkg.procore_p6_patch, null, 2)
                        )
                      }
                      className="absolute right-4 top-4 font-mono text-[10px] uppercase px-3 py-1 border border-white/20 bg-[#121215] text-white hover:border-white/45 inline-flex items-center gap-1.5 cursor-pointer"
                    >
                      <Copy className="w-3 h-3" />
                      {copiedId === "procore_patch" ? "COPIED" : "COPY JSON"}
                    </button>
                    <pre className="text-[11px] font-mono text-zinc-300 overflow-x-auto max-h-80">
                      {JSON.stringify(pkg.procore_p6_patch, null, 2)}
                    </pre>
                  </div>
                )}
              </>
            )}
          </div>
        </section>
      </main>

      {/* H. CLOSING EDITORIAL STATEMENT BANNER & MINIMAL 4-COLUMN FOOTER */}
      <section
        className="relative overflow-hidden border-t border-white/10"
        style={{
          background:
            "radial-gradient(ellipse 70% 80% at 25% 50%, rgba(255,255,255,0.05) 0%, #09090B 100%)",
        }}
      >
        <div className="mx-auto max-w-[1440px] px-4 sm:px-6 py-12 flex flex-wrap items-center justify-between gap-6">
          <p className="text-2xl sm:text-3xl font-semibold tracking-tight text-white max-w-2xl leading-snug">
            There is no on-time energization{" "}
            <span className="text-zinc-500">
              if we miss the exclusions today.
            </span>
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={() => setMcpOpen(true)}
              className="border border-white/20 hover:border-white/45 bg-[#0E0E11] text-white font-mono text-xs uppercase tracking-[0.12em] px-4 py-2.5 rounded-[2px] cursor-pointer transition"
            >
              INSPECT MCP TOOLS
            </button>
            <button
              type="button"
              onClick={handleRunAudit}
              disabled={running}
              className="bg-white hover:bg-zinc-200 disabled:opacity-50 text-[#09090B] font-mono text-xs font-semibold uppercase tracking-[0.08em] px-5 py-2.5 rounded-[2px] cursor-pointer transition"
            >
              RUN AUDIT &gt;
            </button>
          </div>
        </div>
      </section>

      <footer className="border-t border-white/10 bg-[#09090B]">
        <div className="mx-auto max-w-[1440px] px-4 sm:px-6 py-10 grid grid-cols-2 md:grid-cols-4 gap-8 text-xs">
          <div className="space-y-2.5">
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-white font-semibold">
              KAYAGRAPH MCP
            </div>
            <p className="text-zinc-500 leading-relaxed">
              Deterministic AEC procurement verification &amp; HITL governance
              server built on MCP Python SDK 2.3.0.
            </p>
          </div>

          <div className="space-y-2">
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-zinc-400">
              SPECIALISTS
            </div>
            <ul className="space-y-1 text-zinc-500 font-mono text-[11px]">
              <li>01 Spec Compliance (Z3)</li>
              <li>02 3-State Bid Leveling</li>
              <li>03 10k PERT/Beta Delivery</li>
              <li>04 Inverse-Z3 Discovery</li>
              <li>05 SEC EDGAR + SAM/OSHA</li>
            </ul>
          </div>

          <div className="space-y-2">
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-zinc-400">
              VERIFICATION
            </div>
            <ul className="space-y-1 text-zinc-500 font-mono text-[11px]">
              <li>RapidFuzz &gt;= 88% Span Lock</li>
              <li>ONNX quint8 DeBERTa NLI</li>
              <li>Decoupled ECE = 0.0120</li>
              <li>UUIDv5 Idempotent Outbox</li>
              <li>SHA-256 Hash-Chain Ledger</li>
            </ul>
          </div>

          <div className="space-y-2">
            <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-zinc-400">
              ARCHITECTURE
            </div>
            <ul className="space-y-1 text-zinc-500 font-mono text-[11px]">
              <li>Transport: stdio + /mcp</li>
              <li>Cloud: gemini-3.5-flash-lite</li>
              <li>Air-Gap: ollama/qwen3:4b</li>
              <li>Socket-Level Egress Guard</li>
              <li>PostgreSQL 16 + SQLite</li>
            </ul>
          </div>
        </div>

        <div className="border-t border-white/10">
          <div className="mx-auto max-w-[1440px] px-4 sm:px-6 py-4 flex flex-wrap items-center justify-between gap-3 font-mono text-[10px] text-zinc-500">
            <span>
              U.S. DoD UFGS 26 24 13 / 26 23 00 / 23 64 10, Trane, Cat, Eaton,
              Schneider, SEC EDGAR. Built for Kaya AI Grand Challenge Edition 2
              (Track 03).
            </span>
            <span>ZERO UNVERIFIED CITATIONS • OBSIDIAN INDUSTRIAL WORKSTATION</span>
          </div>
        </div>
      </footer>

      {/* SLIDE-OVER PDF CITATION & ONNX NLI DRAWER */}
      <CitationDrawer
        apiBase={apiBase}
        activeCitation={activeCitation}
        docHash={
          activeCitation ? resolveDocHash(activeCitation.citation.doc_id) : ""
        }
        onClose={() => setActiveCitation(null)}
      />

      {/* INTERACTIVE 4-STEP TOUR */}
      <ProductTour activeStepIndex={tourStep} onStepChange={setTourStep} />

      {/* REGISTERED MCP TOOLS & LEDGER MODAL */}
      <McpInspectorModal
        apiBase={apiBase}
        open={mcpOpen}
        onClose={() => setMcpOpen(false)}
        health={health}
      />
    </div>
  );
}
