"use client";

import React, { useEffect, useState } from "react";
import { ArrowRight, X } from "lucide-react";
import type { VerifiedCitation } from "@/lib/types";

interface CitationDrawerProps {
  apiBase: string;
  activeCitation: {
    citation: VerifiedCitation;
    contextLabel: string;
  } | null;
  docHash: string;
  onClose: () => void;
}

export function CitationDrawer({
  apiBase,
  activeCitation,
  docHash,
  onClose,
}: CitationDrawerProps) {
  const [imgError, setImgError] = useState<string | null>(null);

  useEffect(() => {
    setImgError(null);
  }, [activeCitation]);

  useEffect(() => {
    if (!activeCitation) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [activeCitation, onClose]);

  if (!activeCitation) return null;

  const { citation, contextLabel } = activeCitation;
  const pageUrl = `${apiBase}/api/pdf-page/${encodeURIComponent(docHash)}/${
    citation.page
  }${citation.bbox ? `?bbox=${citation.bbox.join(",")}` : ""}`;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/70 backdrop-blur-[2px]">
      <div className="flex-1" onClick={onClose} aria-hidden="true" />
      <aside className="w-full max-w-xl bg-[#0E0E11] border-l border-white/15 shadow-2xl flex flex-col h-full">
        {/* Header */}
        <div className="px-5 py-4 border-b border-white/10 flex items-center justify-between gap-3 bg-[#09090B]">
          <div className="min-w-0">
            <div className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.16em] text-amber-400">
              <span className="w-1.5 h-1.5 bg-amber-400 inline-block" />
              VERIFIED CITATION • ONNX QUINT8 DEBERTA NLI
            </div>
            <div className="text-sm font-medium text-white truncate mt-1">
              {contextLabel}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close citation drawer"
            className="p-1.5 border border-white/10 rounded-[2px] text-zinc-400 hover:text-white hover:border-white/30 transition cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {/* 4-cell hairline grid */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-[1px] bg-white/10 border border-white/10 font-mono">
            <div className="bg-[#09090B] p-3">
              <div className="text-[10px] uppercase text-zinc-500">DOCUMENT</div>
              <div className="text-xs text-white truncate mt-1">
                {citation.doc_id}
              </div>
            </div>
            <div className="bg-[#09090B] p-3">
              <div className="text-[10px] uppercase text-zinc-500">PAGE</div>
              <div className="text-xs text-amber-400 mt-1 tabular-nums">
                Page {citation.page}
              </div>
            </div>
            <div className="bg-[#09090B] p-3">
              <div className="text-[10px] uppercase text-zinc-500">
                RAPIDFUZZ
              </div>
              <div className="text-xs text-emerald-400 mt-1 tabular-nums">
                {citation.match_score.toFixed(1)}%
              </div>
            </div>
            <div className="bg-[#09090B] p-3">
              <div className="text-[10px] uppercase text-zinc-500">
                NLI VERDICT
              </div>
              <div className="text-xs text-white uppercase mt-1">
                {citation.nli_label || "verified"}
              </div>
            </div>
          </div>

          {/* Quote Box */}
          <div className="border border-white/10 bg-[#09090B] p-4 space-y-2.5 rounded-[2px]">
            <div className="font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-400 flex items-center gap-1.5">
              <ArrowRight className="w-3 h-3 text-amber-400" />
              VERBATIM PDF EXTRACTION
            </div>
            <blockquote className="font-mono text-xs text-zinc-100 leading-relaxed bg-[#121215] p-3 border border-white/10">
              &ldquo;{citation.verbatim_quote}&rdquo;
            </blockquote>
            {citation.nli_scores && (
              <div className="flex flex-wrap gap-4 pt-1 font-mono text-[11px] text-zinc-400">
                {Object.entries(citation.nli_scores).map(([lbl, prob]) => (
                  <span key={lbl} className="uppercase">
                    {lbl}:{" "}
                    <strong className="text-zinc-100 tabular-nums">
                      {(prob * 100).toFixed(1)}%
                    </strong>
                  </span>
                ))}
              </div>
            )}
          </div>

          {/* PDF Image Render */}
          <div className="border border-white/10 bg-[#09090B] p-3 space-y-2 rounded-[2px]">
            <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-wider text-zinc-400">
              <span>PYPDFIUM2 VISUAL PROOF @ 2.0X</span>
              <span>
                {citation.bbox
                  ? `BBOX [${citation.bbox.map((v) => v.toFixed(0)).join(",")}]`
                  : "FULL PAGE"}
              </span>
            </div>
            {imgError ? (
              <div className="border border-rose-500/40 bg-rose-500/10 p-4 font-mono text-xs text-rose-300">
                {imgError}
              </div>
            ) : (
              <img
                src={pageUrl}
                alt={`Page ${citation.page} of ${citation.doc_id}`}
                onError={() =>
                  setImgError(
                    `Unable to render PDF page ${citation.page} for ${citation.doc_id} from ${apiBase}.`
                  )
                }
                className="w-full border border-white/15 bg-white"
              />
            )}
          </div>
        </div>
      </aside>
    </div>
  );
}
