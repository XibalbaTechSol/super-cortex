"""Truth-First Neuro-Symbolic Hybrid Retrieval (MRA/MRU/MFU) and pluggable cortex-policy meta-selector."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Callable, Literal, Sequence

from .mongo.bitemporal import MongoBitemporalLedger as BitemporalLedger
from .crypto_v2 import canonical_json_bytes
from .mongo.vector_index import MongoTieredVectorIndex as TieredVectorIndex

HeuristicName = Literal["MRA", "MRU", "MFU"]

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_MRA_HINTS = frozenset({"latest", "recent", "today", "when", "changed", "updated", "history", "newest"})
_MRU_HINTS = frozenset({"continue", "resume", "last", "previous", "current", "session", "working"})
_MFU_HINTS = frozenset({"rule", "policy", "invariant", "always", "standard", "frequently", "canonical"})


@dataclass(frozen=True)
class PolicyDecision:
    heuristic: HeuristicName
    alpha: float
    policy_version: str
    policy_trace_hash: str
    rationale: str


class CortexPolicySelector:
    """Deterministic neuro-symbolic meta-selector (`cortex-policy`) with pluggable GNN/qualifier hook."""

    POLICY_VERSION = "cortex-policy-deterministic-v2.0"

    def __init__(
        self,
        *,
        default_alpha: float = 0.35,
        qualifier_scorer: Callable[[dict[str, Any], dict[str, Any]], float] | None = None,
    ) -> None:
        self.default_alpha = max(0.0, min(1.0, float(default_alpha)))
        self.qualifier_scorer = qualifier_scorer

    def select_heuristic(
        self,
        query_context: dict[str, Any],
        candidate_stats: dict[str, Any],
    ) -> PolicyDecision:
        explicit = query_context.get("heuristic")
        alpha_raw = query_context.get("heuristic_weight", self.default_alpha)
        alpha = max(0.0, min(1.0, float(alpha_raw)))

        if explicit in ("MRA", "MRU", "MFU"):
            chosen: HeuristicName = explicit
            rationale = f"explicit_caller_heuristic:{explicit}"
        else:
            q_tokens = set(_TOKEN_RE.findall(str(query_context.get("query_text") or "").lower()))
            if q_tokens & _MFU_HINTS:
                chosen = "MFU"
                rationale = "rule_or_invariant_lookup"
            elif q_tokens & _MRU_HINTS:
                chosen = "MRU"
                rationale = "active_session_continuation"
            elif q_tokens & _MRA_HINTS:
                chosen = "MRA"
                rationale = "temporal_recency_query"
            else:
                chosen = "MRA"
                rationale = "default_recency_baseline"

        trace_payload = {
            "policy_version": self.POLICY_VERSION,
            "query_context": {
                "query_text": str(query_context.get("query_text") or ""),
                "explicit_heuristic": explicit,
                "alpha": round(alpha, 6),
                "tiers": query_context.get("tiers"),
            },
            "candidate_stats": candidate_stats,
            "chosen_heuristic": chosen,
        }
        trace_hash = hashlib.sha256(canonical_json_bytes(trace_payload)).hexdigest()
        return PolicyDecision(
            heuristic=chosen,
            alpha=alpha,
            policy_version=self.POLICY_VERSION,
            policy_trace_hash=trace_hash,
            rationale=rationale,
        )


def _lexical_similarity(query_text: str, fact: dict[str, Any]) -> float:
    q_tokens = set(_TOKEN_RE.findall(query_text.lower()))
    if not q_tokens:
        return 0.0
    doc_text = " ".join(
        str(fact.get(k) or "")
        for k in ("subject_id", "predicate", "object_id", "claim_json")
    ).lower()
    d_tokens = set(_TOKEN_RE.findall(doc_text))
    if not d_tokens:
        return 0.0
    overlap = len(q_tokens & d_tokens)
    return overlap / float(len(q_tokens))


class SymbolicMemoryEngine:
    """Truth-Before-Popularity hybrid retrieval over BitemporalLedger + TieredVectorIndex."""

    def __init__(
        self,
        ledger: BitemporalLedger,
        vector_index: TieredVectorIndex,
        policy_selector: CortexPolicySelector | None = None,
    ) -> None:
        self.ledger = ledger
        self.vector_index = vector_index
        self.policy_selector = policy_selector or CortexPolicySelector()

    def query_truth(
        self,
        namespace: str,
        *,
        valid_time: int,
        tx_time: int,
        query_vector: Sequence[float] | None = None,
        query_text: str | None = None,
        heuristic: HeuristicName | None = None,
        heuristic_weight: float | None = None,
        top_k: int = 5,
        tiers: list[str] | None = None,
        as_of_replay: bool = False,
        touch_telemetry: bool = True,
    ) -> dict[str, Any]:
        """Execute strict TruthGate first, then blend vector/lexical similarity with MRA/MRU/MFU."""
        # 1. TruthGate: strictly exclude superseded/tombstoned/out-of-window facts BEFORE popularity scoring
        candidates = self.ledger.query_truth_gate(
            namespace,
            valid_time=valid_time,
            tx_time=tx_time,
            tiers=tiers,
            include_superseded_as_of_tx=as_of_replay,
        )
        candidate_stats = {
            "count": len(candidates),
            "tiers_present": sorted({str(c["tier"]) for c in candidates}),
        }
        qctx: dict[str, Any] = {
            "query_text": query_text or "",
            "heuristic": heuristic,
            "tiers": tiers,
        }
        if heuristic_weight is not None:
            qctx["heuristic_weight"] = heuristic_weight

        decision = self.policy_selector.select_heuristic(qctx, candidate_stats)

        if not candidates or top_k <= 0:
            return {
                "namespace": namespace,
                "valid_time": valid_time,
                "tx_time": tx_time,
                "candidate_count": len(candidates),
                "policy": {
                    "heuristic": decision.heuristic,
                    "alpha": decision.alpha,
                    "policy_version": decision.policy_version,
                    "policy_trace_hash": decision.policy_trace_hash,
                    "rationale": decision.rationale,
                },
                "results": [],
            }

        candidate_ids = {str(c["fact_id"]) for c in candidates}

        # 2. Vector or lexical relevance over TruthGate-approved candidates ONLY
        sim_scores: dict[str, float] = {}
        if query_vector is not None:
            vec_hits = self.vector_index.search(
                namespace,
                query_vector,
                candidate_fact_ids=candidate_ids,
                top_k=len(candidate_ids),
            )
            sim_scores = {fid: score for fid, score in vec_hits}
        elif query_text:
            sim_scores = {str(c["fact_id"]): _lexical_similarity(query_text, c) for c in candidates}

        # 3. Normalized heuristic signal h_norm in [0, 1]
        max_time_added = max(1, max(int(c["time_added"]) for c in candidates))
        max_mru_raw = max(
            1,
            max(max(0, (int(c["last_accessed"]) if c["last_accessed"] is not None else -1) + 1) for c in candidates),
        )
        max_recalled = max(1, max(int(c["num_recalled"]) for c in candidates))

        scored_rows: list[tuple[float, str, dict[str, Any]]] = []
        alpha = decision.alpha
        for c in candidates:
            fid = str(c["fact_id"])
            s_cos = sim_scores.get(fid, 0.0)
            if decision.heuristic == "MRA":
                h_norm = int(c["time_added"]) / float(max_time_added)
            elif decision.heuristic == "MRU":
                raw_mru = max(0, (int(c["last_accessed"]) if c["last_accessed"] is not None else -1) + 1)
                h_norm = raw_mru / float(max_mru_raw)
            else:  # MFU
                h_norm = int(c["num_recalled"]) / float(max_recalled)

            if self.policy_selector.qualifier_scorer is not None:
                h_norm = float(self.policy_selector.qualifier_scorer(c, qctx))

            s_hybrid = (1.0 - alpha) * s_cos + alpha * h_norm
            enriched = dict(c)
            enriched["similarity_score"] = round(s_cos, 6)
            enriched["heuristic_score"] = round(h_norm, 6)
            enriched["hybrid_score"] = round(s_hybrid, 6)
            scored_rows.append((s_hybrid, fid, enriched))

        # 4. Deterministic ranking: (-S_hybrid, fact_id ASC)
        scored_rows.sort(key=lambda item: (-item[0], item[1]))
        top_results = [row for _, _, row in scored_rows[:top_k]]

        # 5. Update Operational Telemetry Plane ONLY (never touches crypto roots)
        if touch_telemetry and top_results:
            self.ledger.touch_telemetry([str(r["fact_id"]) for r in top_results], accessed_at=tx_time)

        return {
            "namespace": namespace,
            "valid_time": valid_time,
            "tx_time": tx_time,
            "candidate_count": len(candidates),
            "policy": {
                "heuristic": decision.heuristic,
                "alpha": decision.alpha,
                "policy_version": decision.policy_version,
                "policy_trace_hash": decision.policy_trace_hash,
                "rationale": decision.rationale,
            },
            "results": top_results,
        }
