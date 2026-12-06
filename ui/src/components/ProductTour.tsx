"use client";

import React, { useEffect } from "react";
import { X } from "lucide-react";

export interface TourStep {
  index: string;
  sectionId: string;
  title: string;
  description: string;
}

export const TOUR_STEPS: TourStep[] = [
  {
    index: "01 / 04",
    sectionId: "leveling",
    title: "Leveled Bid Matrix",
    description:
      "Audits itemized arithmetic in pure Python, enforces 3-state pricing (EXPLICIT_PRICE, EXCLUDED_BY_OTHERS, NOT_FOUND), and adds deterministic scope & tariff reserves to surface headline-vs-leveled rank flips.",
  },
  {
    index: "02 / 04",
    sectionId: "proof",
    title: "Z3 Formal Proofs & Citations",
    description:
      "Compiles UFGS/CSI clauses into Z3 push()/pop() assert_and_track obligations so 100% of deviations surface simultaneously—even under prompt injection—with clickable ONNX NLI & PyPDFium2 page proofs.",
  },
  {
    index: "03 / 04",
    sectionId: "proof",
    title: "Monte Carlo Risk & Equivalents",
    description:
      "Runs a 10,000-trial vectorized PERT/Beta simulation over a NetworkX CPM DAG to quantify energization slip probability & delay exposure, then discovers faster 100%-compliant OEMs via Inverse Z3.",
  },
  {
    index: "04 / 04",
    sectionId: "gate",
    title: "Idempotent HITL Gate",
    description:
      "Separates extraction calibration (ECE) from auto-approval trust. Stages Grounded RFIs and Procore/P6 patches into an outbox keyed by deterministic UUIDv5 so duplicate approvals are blocked cleanly.",
  },
];

interface ProductTourProps {
  activeStepIndex: number | null;
  onStepChange: (idx: number | null) => void;
}

export function ProductTour({
  activeStepIndex,
  onStepChange,
}: ProductTourProps) {
  useEffect(() => {
    if (activeStepIndex === null) return;
    const step = TOUR_STEPS[activeStepIndex];
    if (step) {
      const el = document.getElementById(step.sectionId);
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onStepChange(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [activeStepIndex, onStepChange]);

  if (activeStepIndex === null) return null;

  const step = TOUR_STEPS[activeStepIndex];
  const isFirst = activeStepIndex === 0;
  const isLast = activeStepIndex === TOUR_STEPS.length - 1;

  return (
    <div
      role="dialog"
      aria-label="KayaGraph Interactive Product Tour"
      className="fixed bottom-5 left-5 z-40 w-[340px] max-w-[calc(100vw-2.5rem)] bg-[#121215]/95 backdrop-blur border border-white/20 rounded-[2px] shadow-2xl p-4 space-y-3"
    >
      <div className="flex items-center justify-between gap-2 border-b border-white/10 pb-2.5">
        <div className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.16em] text-zinc-400">
          <span className="w-1.5 h-1.5 bg-white inline-block" />
          WORKSTATION TOUR • {step.index}
        </div>
        <button
          type="button"
          onClick={() => onStepChange(null)}
          aria-label="Close walkthrough tour"
          className="text-zinc-400 hover:text-white cursor-pointer"
        >
          <X className="w-3.5 h-3.5" />
        </button>
      </div>

      <div>
        <h3 className="text-sm font-semibold text-white tracking-tight">
          {step.title}
        </h3>
        <p className="text-xs text-zinc-400 mt-1.5 leading-relaxed">
          {step.description}
        </p>
      </div>

      <div className="flex items-center justify-between pt-2 border-t border-white/10">
        <button
          type="button"
          onClick={() => onStepChange(null)}
          className="font-mono text-[10px] uppercase tracking-wider text-zinc-500 hover:text-white cursor-pointer"
        >
          END TOUR
        </button>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={isFirst}
            onClick={() => onStepChange(Math.max(0, activeStepIndex - 1))}
            className="px-2.5 py-1 border border-white/15 rounded-[2px] font-mono text-[10px] uppercase text-zinc-300 hover:border-white/30 disabled:opacity-30 cursor-pointer"
          >
            PREV
          </button>
          <button
            type="button"
            onClick={() =>
              isLast
                ? onStepChange(null)
                : onStepChange(activeStepIndex + 1)
            }
            className="px-3 py-1 bg-white text-[#09090B] hover:bg-zinc-200 rounded-[2px] font-mono text-[10px] font-semibold uppercase cursor-pointer"
          >
            {isLast ? "DONE" : "NEXT >"}
          </button>
        </div>
      </div>
    </div>
  );
}
