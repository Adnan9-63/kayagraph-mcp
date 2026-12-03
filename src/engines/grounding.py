"""Triple verification & grounding: RapidFuzz quote check + ONNX quint8 AVX2 NLI."""

from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from pydantic import BaseModel
from rapidfuzz import fuzz
from tokenizers import Tokenizer

from src.engines.normalizer import normalize_aec_text
from src.schemas import VerifiedCitation

NLI_REPO_ID = "cross-encoder/nli-deberta-v3-small"
NLI_ONNX_FILENAME = "onnx/model_quint8_avx2.onnx"
NLI_TOKENIZER_FILENAME = "tokenizer.json"
ID2LABEL: dict[int, Literal["contradiction", "entailment", "neutral"]] = {
    0: "contradiction",
    1: "entailment",
    2: "neutral",
}


class NLIResult(BaseModel):
    """Output of ONNX DeBERTa-v3-small NLI inference."""

    label: Literal["contradiction", "entailment", "neutral"]
    scores: dict[str, float]
    normalized_premise: str
    normalized_hypothesis: str
    model_file: str


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def verify_quote_span(
    quote: str,
    pages: list[dict[str, Any]],
    doc_id: str,
    preferred_page: int | None = None,
    threshold: float = 88.0,
) -> VerifiedCitation:
    """Stage 1: Exact/fuzzy verbatim quote check (rapidfuzz.fuzz.partial_ratio >= 88.0)."""
    norm_quote = _collapse_ws(quote)
    if not norm_quote or not pages:
        return VerifiedCitation(
            doc_id=doc_id,
            page=preferred_page or 1,
            bbox=None,
            verbatim_quote="",
            match_score=0.0,
            verified=False,
        )

    best_score = -1.0
    best_page = preferred_page or int(pages[0].get("page", 1))
    best_bbox: list[float] | None = None
    best_verbatim = ""

    # Search preferred page first so tie-breaks favor it
    ordered_pages = list(pages)
    if preferred_page is not None:
        ordered_pages.sort(key=lambda p: (0 if int(p.get("page", 0)) == preferred_page else 1, int(p.get("page", 0))))

    for page_obj in ordered_pages:
        page_num = int(page_obj.get("page", 1))
        raw_page_text = str(page_obj.get("text", ""))
        norm_page_text = _collapse_ws(raw_page_text)
        if not norm_page_text:
            continue

        # Short-circuit exact substring match (case-insensitive)
        low_q = norm_quote.lower()
        low_p = norm_page_text.lower()
        idx = low_p.find(low_q)
        if idx != -1:
            score = 100.0
            verbatim = norm_page_text[idx : idx + len(norm_quote)]
        else:
            if len(norm_quote) < 6:
                score = float(fuzz.ratio(low_q, low_p))
                verbatim = norm_page_text[: len(norm_quote)]
            else:
                align = fuzz.partial_ratio_alignment(low_q, low_p)
                if align is None:
                    score = float(fuzz.partial_ratio(low_q, low_p))
                    verbatim = norm_page_text[: min(len(norm_page_text), len(norm_quote) + 40)]
                else:
                    score = float(align.score)
                    verbatim = norm_page_text[align.dest_start : align.dest_end]

        if score > best_score:
            best_score = score
            best_page = page_num
            best_verbatim = verbatim
            best_bbox = _find_best_block_bbox(verbatim or norm_quote, page_obj.get("blocks", []))

        if best_score >= 99.9:
            break

    best_score = max(0.0, min(100.0, round(best_score, 2)))
    return VerifiedCitation(
        doc_id=doc_id,
        page=best_page,
        bbox=best_bbox,
        verbatim_quote=best_verbatim if best_score >= threshold else "",
        match_score=best_score,
        verified=best_score >= threshold,
    )


def _find_best_block_bbox(
    excerpt: str,
    blocks: list[dict[str, Any]],
) -> list[float] | None:
    if not blocks or not excerpt:
        return None
    low_excerpt = _collapse_ws(excerpt).lower()
    best_block_score = -1.0
    best_bbox: list[float] | None = None
    for blk in blocks:
        blk_text = _collapse_ws(str(blk.get("text", ""))).lower()
        bbox = blk.get("bbox")
        if not blk_text or not bbox:
            continue
        score = float(fuzz.partial_ratio(low_excerpt, blk_text))
        if score > best_block_score:
            best_block_score = score
            best_bbox = [float(x) for x in bbox]
    return best_bbox if best_block_score >= 70.0 else None


def _resolve_hf_file(repo_id: str, filename: str) -> str:
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    try:
        return hf_hub_download(repo_id=repo_id, filename=filename, local_files_only=True)
    except Exception:
        return hf_hub_download(repo_id=repo_id, filename=filename, local_files_only=False)


class OnnxNLIVerifier:
    """CPU-only ONNX quint8 AVX2 verifier for cross-encoder/nli-deberta-v3-small."""

    def __init__(
        self,
        repo_id: str = NLI_REPO_ID,
        onnx_filename: str = NLI_ONNX_FILENAME,
        num_threads: int = 2,
    ) -> None:
        if "avx512" in onnx_filename.lower():
            raise ValueError("AVX-512 ONNX model is disallowed; use model_quint8_avx2.onnx")
        if not onnx_filename.endswith("model_quint8_avx2.onnx"):
            raise ValueError(f"Expected model_quint8_avx2.onnx, got {onnx_filename}")

        self.repo_id = repo_id
        self.onnx_filename = onnx_filename
        self.onnx_path = Path(_resolve_hf_file(repo_id, onnx_filename))
        self.tokenizer_path = Path(_resolve_hf_file(repo_id, NLI_TOKENIZER_FILENAME))

        self.tokenizer = Tokenizer.from_file(str(self.tokenizer_path))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")

        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = num_threads
        sess_opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            str(self.onnx_path),
            sess_options=sess_opts,
            providers=["CPUExecutionProvider"],
        )

    def predict(
        self,
        premise: str,
        hypothesis: str,
        normalize: bool = True,
    ) -> NLIResult:
        """Score (premise, hypothesis) after deterministic AEC normalization."""
        norm_premise = normalize_aec_text(premise) if normalize else _collapse_ws(premise)
        norm_hypothesis = (
            normalize_aec_text(hypothesis) if normalize else _collapse_ws(hypothesis)
        )

        encoding = self.tokenizer.encode(norm_premise, norm_hypothesis)
        input_ids = np.array([encoding.ids], dtype=np.int64)
        attention_mask = np.array([encoding.attention_mask], dtype=np.int64)

        logits = self.session.run(
            ["logits"],
            {"input_ids": input_ids, "attention_mask": attention_mask},
        )[0][0]
        shifted = logits - np.max(logits)
        exp_vals = np.exp(shifted)
        probs = exp_vals / np.sum(exp_vals)

        scores = {ID2LABEL[idx]: round(float(probs[idx]), 6) for idx in range(3)}
        label_idx = int(np.argmax(probs))
        return NLIResult(
            label=ID2LABEL[label_idx],
            scores=scores,
            normalized_premise=norm_premise,
            normalized_hypothesis=norm_hypothesis,
            model_file=self.onnx_path.name,
        )


@lru_cache(maxsize=1)
def get_nli_verifier() -> OnnxNLIVerifier:
    """Return cached singleton ONNX quint8 AVX2 NLI verifier."""
    return OnnxNLIVerifier()


def verify_grounded_claim(
    claim_text: str,
    cited_quote: str,
    pages: list[dict[str, Any]],
    doc_id: str,
    preferred_page: int | None = None,
    min_quote_score: float = 88.0,
    min_entailment: float = 0.5,
    verifier: OnnxNLIVerifier | None = None,
) -> VerifiedCitation:
    """Triple verification: Stage 1 RapidFuzz quote check + Stage 2 ONNX NLI entailment."""
    citation = verify_quote_span(
        quote=cited_quote,
        pages=pages,
        doc_id=doc_id,
        preferred_page=preferred_page,
        threshold=min_quote_score,
    )
    if not citation.verified:
        return citation

    nli = (verifier or get_nli_verifier()).predict(
        premise=citation.verbatim_quote,
        hypothesis=claim_text,
        normalize=True,
    )
    entailed = (
        nli.label == "entailment" and nli.scores.get("entailment", 0.0) >= min_entailment
    )
    return citation.model_copy(
        update={
            "nli_label": nli.label,
            "nli_scores": nli.scores,
            "verified": bool(citation.verified and entailed),
        }
    )
