"use client";

import React, { useMemo, useState } from "react";
import type { DeliveryRiskReport, LeveledBidSummary } from "@/lib/types";

interface TcoRiskChartProps {
  bids: LeveledBidSummary[];
  risks: DeliveryRiskReport[];
  onJumpToMatrix: () => void;
}

function fmtCompactUsd(val: number): string {
  if (val >= 1_000_000) return `$${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1_000) return `$${(val / 1_000).toFixed(0)}k`;
  return `$${val.toFixed(0)}`;
}

export function TcoRiskChart({
  bids,
  risks,
  onJumpToMatrix,
}: TcoRiskChartProps) {
  const [viewMode, setViewMode] = useState<"tco" | "schedule">("tco");
  const [hoveredId, setHoveredId] = useState<string | null>(null);

  const riskMap = useMemo(() => {
    const m = new Map<string, DeliveryRiskReport>();
    for (const r of risks) m.set(r.vendor_id, r);
    return m;
  }, [risks]);

  const maxTco = useMemo(() => {
    if (bids.length === 0) return 1_800_000;
    const peak = Math.max(
      ...bids.map((b) => Math.max(b.leveled_tco_usd, b.stated_total_usd))
    );
    return Math.max(peak * 1.15, 100_000);
  }, [bids]);

  const maxWeeks = useMemo(() => {
    if (risks.length === 0) return 75;
    const peak = Math.max(...risks.map((r) => r.p95_total_weeks), 60);
    return Math.ceil(peak / 10) * 10 + 5;
  }, [risks]);

  const activeBid =
    bids.find((b) => b.vendor_id === hoveredId) || bids[0] || null;
  const activeRisk = activeBid ? riskMap.get(activeBid.vendor_id) : undefined;

  return (
    <div className="flex flex-col justify-between h-full">
      {/* Header & Mode Switch */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-4 border-b border-white/10">
        <div>
          <div className="font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-400">
            {viewMode === "tco"
              ? "COMMERCIAL EXPOSURE BREAKDOWN"
              : "10,000-TRIAL PERT/BETA LEAD HORIZON"}
          </div>
          <div className="text-sm font-medium text-white mt-0.5">
            {viewMode === "tco"
              ? "Headline Bid vs. True Leveled TCO Segments"
              : "P50 / P80 / P95 Delivery Weeks"}
          </div>
        </div>

        <div className="flex border border-white/10 rounded-[2px] bg-[#09090B] p-0.5 font-mono text-[10px] uppercase">
          <button
            type="button"
            onClick={() => setViewMode("tco")}
            className={`px-2.5 py-1 transition cursor-pointer ${
              viewMode === "tco"
                ? "bg-white text-[#09090B] font-semibold"
                : "text-zinc-400 hover:text-white"
            }`}
          >
            TCO WATERFALL
          </button>
          <button
            type="button"
            onClick={() => setViewMode("schedule")}
            className={`px-2.5 py-1 transition cursor-pointer ${
              viewMode === "schedule"
                ? "bg-white text-[#09090B] font-semibold"
                : "text-zinc-400 hover:text-white"
            }`}
          >
            SCHEDULE RISK
          </button>
        </div>
      </div>

      {/* Chart Body */}
      <div className="py-5">
        {bids.length === 0 ? (
          <div className="h-52 flex flex-col justify-between border border-dashed border-white/10 p-4 bg-[#09090B]/60">
            <div className="flex items-end justify-around h-36 gap-6 px-4 opacity-25">
              {[58, 72, 66, 84, 52].map((h, i) => (
                <div key={i} className="flex-1 flex flex-col justify-end h-full">
                  <div
                    className="w-full border border-white/30 bg-white/5"
                    style={{ height: `${h}%` }}
                  />
                </div>
              ))}
            </div>
            <div className="text-center font-mono text-[11px] uppercase tracking-wider text-zinc-500">
              RUN FULL AUDIT TO POPULATE DETERMINISTIC CHART
            </div>
          </div>
        ) : viewMode === "tco" ? (
          <div className="space-y-4">
            {/* Segmented Vertical Bar Columns */}
            <div className="relative h-56 pl-14 pr-2 pt-4 pb-2 border-b border-white/10 flex items-end gap-4 sm:gap-8">
              {/* Y-Axis Hairlines */}
              {[0, 0.25, 0.5, 0.75, 1.0].map((frac) => (
                <div
                  key={frac}
                  className="absolute left-0 right-0 border-t border-white/5 pointer-events-none flex items-center"
                  style={{ bottom: `${frac * 86 + 6}%` }}
                >
                  <span className="font-mono text-[9px] text-zinc-500 -translate-y-2 w-12 text-right pr-2">
                    {fmtCompactUsd(maxTco * frac)}
                  </span>
                </div>
              ))}

              {bids.map((b) => {
                const headlineH = Math.max(
                  4,
                  (b.stated_total_usd / maxTco) * 100
                );
                const subtotalH = Math.max(
                  2,
                  (b.computed_subtotal_usd / maxTco) * 100
                );
                const exclH = (b.excluded_addbacks_usd / maxTco) * 100;
                const tariffH = (b.tariff_reserve_usd / maxTco) * 100;
                const isSelected = activeBid?.vendor_id === b.vendor_id;

                return (
                  <div
                    key={b.vendor_id}
                    onMouseEnter={() => setHoveredId(b.vendor_id)}
                    onClick={() => setHoveredId(b.vendor_id)}
                    className={`flex-1 h-full flex flex-col justify-end group cursor-pointer px-1 transition ${
                      isSelected ? "opacity-100" : "opacity-85 hover:opacity-100"
                    }`}
                  >
                    <div className="flex items-end justify-center gap-1.5 h-[88%]">
                      {/* Headline Bid Bar */}
                      <div className="w-5 sm:w-7 h-full flex flex-col justify-end">
                        <div
                          className="w-full bg-zinc-700/80 border border-white/15 transition-all"
                          style={{ height: `${Math.min(100, headlineH)}%` }}
                          title={`Headline: ${fmtCompactUsd(b.stated_total_usd)}`}
                        />
                      </div>

                      {/* True Leveled TCO Stacked Column */}
                      <div className="w-6 sm:w-8 h-full flex flex-col justify-end gap-[1px]">
                        {tariffH > 0 && (
                          <div
                            className="w-full bg-rose-500 transition-all"
                            style={{ height: `${Math.min(100, tariffH)}%` }}
                            title={`Tariff Reserve: +${fmtCompactUsd(
                              b.tariff_reserve_usd
                            )}`}
                          />
                        )}
                        {exclH > 0 && (
                          <div
                            className="w-full bg-amber-500 transition-all"
                            style={{ height: `${Math.min(100, exclH)}%` }}
                            title={`Excluded Scope Adders: +${fmtCompactUsd(
                              b.excluded_addbacks_usd
                            )}`}
                          />
                        )}
                        <div
                          className={`w-full transition-all ${
                            b.leveled_rank === 1
                              ? "bg-emerald-500"
                              : b.subtotal_valid
                              ? "bg-zinc-200"
                              : "bg-violet-500"
                          }`}
                          style={{ height: `${Math.min(100, subtotalH)}%` }}
                          title={`Computed Subtotal: ${fmtCompactUsd(
                            b.computed_subtotal_usd
                          )}`}
                        />
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>

            {/* X-Axis Vendor Readout Strip */}
            <div className="pl-14 pr-2 grid grid-cols-1 sm:grid-cols-3 gap-2">
              {bids.map((b) => {
                const flipped = b.headline_rank !== b.leveled_rank;
                return (
                  <button
                    key={`${b.vendor_id}-lbl`}
                    type="button"
                    onClick={() => setHoveredId(b.vendor_id)}
                    className={`text-left p-2 border rounded-[2px] transition cursor-pointer ${
                      activeBid?.vendor_id === b.vendor_id
                        ? "border-white/25 bg-[#121215]"
                        : "border-white/5 bg-[#09090B] hover:border-white/15"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1 font-mono text-[10px]">
                      <span className="text-white truncate font-medium">
                        {b.vendor_name.split(" ")[0].toUpperCase()}
                      </span>
                      <span
                        className={
                          b.leveled_rank > b.headline_rank
                            ? "text-rose-400"
                            : b.leveled_rank === 1
                            ? "text-emerald-400"
                            : "text-zinc-400"
                        }
                      >
                        #{b.leveled_rank}
                        {flipped ? ` (WAS #${b.headline_rank})` : ""}
                      </span>
                    </div>
                    <div className="font-mono text-xs text-zinc-200 mt-0.5 tabular-nums">
                      {fmtCompactUsd(b.leveled_tco_usd)}{" "}
                      <span className="text-[10px] text-zinc-500">
                        vs {fmtCompactUsd(b.stated_total_usd)}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>

            {/* Legend & Active Readout */}
            <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono text-zinc-400 pt-1">
              <div className="flex flex-wrap items-center gap-3">
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-1.5 h-1.5 bg-zinc-700 border border-white/20" />
                  HEADLINE BID
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-1.5 h-1.5 bg-emerald-500" />
                  LEVELED #1
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-1.5 h-1.5 bg-amber-500" />
                  EXCLUDED ADDERS
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="w-1.5 h-1.5 bg-rose-500" />
                  TARIFF RESERVE
                </span>
              </div>
              {activeBid && (
                <div className="text-zinc-300 tabular-nums">
                  ACTIVE:{" "}
                  <strong className="text-white">
                    {activeBid.vendor_name.split(" ")[0].toUpperCase()}
                  </strong>{" "}
                  TCO {fmtCompactUsd(activeBid.leveled_tco_usd)}
                  {activeRisk
                    ? ` • P80 FLOAT ${activeRisk.critical_path_float_days_p80.toFixed(
                        1
                      )}d`
                    : ""}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="relative h-56 pl-14 pr-2 pt-4 pb-2 border-b border-white/10 flex items-end gap-4 sm:gap-8">
              {[0, 0.33, 0.66, 1.0].map((frac) => (
                <div
                  key={frac}
                  className="absolute left-0 right-0 border-t border-white/5 pointer-events-none flex items-center"
                  style={{ bottom: `${frac * 86 + 6}%` }}
                >
                  <span className="font-mono text-[9px] text-zinc-500 -translate-y-2 w-12 text-right pr-2">
                    {Math.round(maxWeeks * frac)}w
                  </span>
                </div>
              ))}

              {risks.map((r) => {
                const h50 = Math.min(100, (r.p50_total_weeks / maxWeeks) * 100);
                const h80 = Math.min(100, (r.p80_total_weeks / maxWeeks) * 100);
                const h95 = Math.min(100, (r.p95_total_weeks / maxWeeks) * 100);
                const slips = r.critical_path_float_days_p80 < 0;

                return (
                  <div
                    key={r.vendor_id}
                    className="flex-1 h-full flex flex-col justify-end px-1"
                  >
                    <div className="flex items-end justify-center gap-1.5 h-[88%]">
                      <div className="w-4 sm:w-5 h-full flex flex-col justify-end">
                        <div
                          className="w-full bg-zinc-400"
                          style={{ height: `${h50}%` }}
                          title={`P50: ${r.p50_total_weeks}w (${r.p50_arrival_date})`}
                        />
                      </div>
                      <div className="w-4 sm:w-5 h-full flex flex-col justify-end">
                        <div
                          className={`w-full ${
                            slips ? "bg-rose-500" : "bg-emerald-500"
                          }`}
                          style={{ height: `${h80}%` }}
                          title={`P80: ${r.p80_total_weeks}w (${r.p80_arrival_date})`}
                        />
                      </div>
                      <div className="w-4 sm:w-5 h-full flex flex-col justify-end">
                        <div
                          className="w-full bg-violet-500"
                          style={{ height: `${h95}%` }}
                          title={`P95: ${r.p95_total_weeks}w (${r.p95_arrival_date})`}
                        />
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="pl-14 pr-2 grid grid-cols-1 sm:grid-cols-3 gap-2">
              {risks.map((r) => (
                <div
                  key={`${r.vendor_id}-sch`}
                  className="p-2 border border-white/10 bg-[#09090B] rounded-[2px] font-mono text-[10px]"
                >
                  <div className="flex justify-between text-white">
                    <span className="truncate">
                      {r.vendor_id.replace(/^bid_[a-z]_/i, "").toUpperCase()}
                    </span>
                    <span
                      className={
                        r.critical_path_float_days_p80 < 0
                          ? "text-rose-400"
                          : "text-emerald-400"
                      }
                    >
                      {r.critical_path_float_days_p80.toFixed(1)}d
                    </span>
                  </div>
                  <div className="text-zinc-400 mt-0.5 tabular-nums">
                    P50 {r.p50_total_weeks}w • P80 {r.p80_total_weeks}w • Slip{" "}
                    {(r.prob_energization_slip * 100).toFixed(0)}%
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Footer Jump CTA */}
      <div className="pt-3 border-t border-white/10 flex items-center justify-between">
        <span className="font-mono text-[10px] text-zinc-500 uppercase tracking-wider">
          {bids.length} BIDS INDEXED • PURE-PYTHON ARITHMETIC
        </span>
        <button
          type="button"
          onClick={onJumpToMatrix}
          className="font-mono text-[11px] uppercase tracking-wider text-white hover:text-zinc-300 transition cursor-pointer"
        >
          Jump to full bid matrix &gt;
        </button>
      </div>
    </div>
  );
}
