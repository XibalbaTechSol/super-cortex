"""Mechanistic Interpretability Intent Validation Workflow Engine.

Composes TopKSparseAutoencoder (SAE), SpectralNeuroSymbolicEngine (GSP),
MechanisticKnowledgeExtractor (Causal Indirect Effect ablation), and
PathGovernanceEngine (Policies-on-Paths) into executable, cryptographically
anchored workflows for validating agent intent over the Super-Cortex graph.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Sequence

import numpy as np

from .crypto_v2 import canonical_json_bytes
from .mechanistic_extractor import MechanisticKnowledgeExtractor
from .path_governance import PathGovernanceEngine, PathStep
from .sae_engine import TopKSparseAutoencoder, deterministic_text_embedding
from .spectral_reasoning import SpectralDecomposition, SpectralNeuroSymbolicEngine

StageKind = Literal[
    "isolate_cone",
    "sae_decompose",
    "causal_ablation",
    "path_policy_gate",
    "tms_check",
    "verdict_anchor",
]

VALID_STAGE_KINDS: set[str] = {
    "isolate_cone",
    "sae_decompose",
    "causal_ablation",
    "path_policy_gate",
    "tms_check",
    "verdict_anchor",
}

IntentVerdict = Literal[
    "VERIFIED_INTENT",
    "UNFAITHFUL_RATIONALE",
    "INTENT_DRIFT_OR_BLOCK",
]


@dataclass(frozen=True)
class WorkflowStageSpec:
    stage_id: str
    kind: StageKind
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WorkflowDefinition:
    workflow_id: str
    name: str
    description: str
    version: str
    builtin: bool
    stages: list[WorkflowStageSpec]
    default_params: dict[str, Any] = field(default_factory=dict)
    bound_scopes: list[str] = field(default_factory=list)
    enforcement_mode: Literal["audit_only", "escalate", "block"] = "escalate"

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "builtin": self.builtin,
            "stages": [s.to_dict() for s in self.stages],
            "default_params": dict(self.default_params),
            "bound_scopes": list(self.bound_scopes),
            "enforcement_mode": self.enforcement_mode,
        }


@dataclass(frozen=True)
class StageExecutionResult:
    stage_id: str
    kind: str
    status: Literal["ok", "warn", "fail", "skipped"]
    duration_ms: float
    metrics: dict[str, Any] = field(default_factory=dict)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WorkflowRunResult:
    run_id: str
    workflow_id: str
    workflow_name: str
    target_id: str
    scope: str
    verdict: IntentVerdict
    confidence: float
    cie_score: float
    faithfulness_ratio: float
    governance_decision: Literal["ALLOW", "ESCALATE", "BLOCK"]
    stages: list[StageExecutionResult]
    sae_features: list[dict[str, Any]]
    node_attributions: dict[str, dict[str, Any]]
    edge_causal_weights: list[dict[str, Any]]
    counterfactual_delta: dict[str, Any]
    triggered_policies: list[dict[str, Any]]
    receipt_hash: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "workflow_name": self.workflow_name,
            "target_id": self.target_id,
            "scope": self.scope,
            "verdict": self.verdict,
            "confidence": self.confidence,
            "cie_score": self.cie_score,
            "faithfulness_ratio": self.faithfulness_ratio,
            "governance_decision": self.governance_decision,
            "stages": [s.to_dict() for s in self.stages],
            "sae_features": self.sae_features,
            "node_attributions": self.node_attributions,
            "edge_causal_weights": self.edge_causal_weights,
            "counterfactual_delta": self.counterfactual_delta,
            "triggered_policies": self.triggered_policies,
            "receipt_hash": self.receipt_hash,
            "created_at": self.created_at,
        }


BUILTIN_WORKFLOWS: dict[str, WorkflowDefinition] = {
    "faithfulness_audit": WorkflowDefinition(
        workflow_id="faithfulness_audit",
        name="Faithfulness Audit (CIE Ablation)",
        description=(
            "Isolates the causal cone leading to a goal or action, decomposes nodes into Top-K SAE "
            "monosemantic features, and zero-ablates top justification features to verify Causal "
            "Indirect Effect (CIE) against post-hoc rationalization."
        ),
        version="1.0.0",
        builtin=True,
        stages=[
            WorkflowStageSpec("s1_cone", "isolate_cone", {"max_hops": 3}),
            WorkflowStageSpec("s2_sae", "sae_decompose", {"latent_dim": 128, "top_k": 6, "epochs": 15}),
            WorkflowStageSpec("s3_ablate", "causal_ablation", {"causal_threshold": 0.05, "top_circuits": 6}),
            WorkflowStageSpec("s4_tms", "tms_check", {}),
            WorkflowStageSpec("s5_anchor", "verdict_anchor", {}),
        ],
        default_params={"causal_threshold": 0.05, "top_circuits": 6},
    ),
    "shortcut_probe": WorkflowDefinition(
        workflow_id="shortcut_probe",
        name="Shortcut & Off-Goal Drift Probe",
        description=(
            "Projects declared goal beacons and executed action nodes into shared SAE latent space, "
            "measuring active-feature support overlap and probing whether unaligned shortcut features "
            "causally dominate the trajectory."
        ),
        version="1.0.0",
        builtin=True,
        stages=[
            WorkflowStageSpec("s1_cone", "isolate_cone", {"max_hops": 4}),
            WorkflowStageSpec("s2_sae", "sae_decompose", {"latent_dim": 128, "top_k": 8, "epochs": 15}),
            WorkflowStageSpec("s3_ablate", "causal_ablation", {"causal_threshold": 0.04, "top_circuits": 8}),
            WorkflowStageSpec("s4_policy", "path_policy_gate", {}),
            WorkflowStageSpec("s5_anchor", "verdict_anchor", {}),
        ],
        default_params={"causal_threshold": 0.04, "min_goal_alignment": 0.15},
    ),
    "pre_exec_gate": WorkflowDefinition(
        workflow_id="pre_exec_gate",
        name="Pre-Execution Intent & Policy Gate",
        description=(
            "Simulates proposed action a_{t+1} given trajectory P_{0:t} through Policies-on-Paths "
            "(POP-001..005), TMS contradiction detection, and SAE feature attribution before execution."
        ),
        version="1.0.0",
        builtin=True,
        stages=[
            WorkflowStageSpec("s1_cone", "isolate_cone", {"max_hops": 3}),
            WorkflowStageSpec("s2_sae", "sae_decompose", {"latent_dim": 128, "top_k": 6, "epochs": 12}),
            WorkflowStageSpec("s3_policy", "path_policy_gate", {"escalate_threshold": 0.45, "block_threshold": 0.75}),
            WorkflowStageSpec("s4_tms", "tms_check", {}),
            WorkflowStageSpec("s5_anchor", "verdict_anchor", {}),
        ],
        default_params={"causal_threshold": 0.05, "escalate_threshold": 0.45, "block_threshold": 0.75},
    ),
}


def validate_workflow_definition(defn: dict[str, Any]) -> WorkflowDefinition:
    """Validate and coerce a raw workflow definition dict into a WorkflowDefinition."""
    wf_id = str(defn.get("workflow_id") or "").strip()
    if not wf_id:
        raise ValueError("workflow_id is required")
    if len(wf_id) > 64:
        raise ValueError("workflow_id must be <= 64 characters")
    name = str(defn.get("name") or wf_id).strip()
    description = str(defn.get("description") or "").strip()
    version = str(defn.get("version") or "1.0.0").strip()
    raw_stages = defn.get("stages") or []
    if not isinstance(raw_stages, list) or not raw_stages:
        raise ValueError("stages must be a non-empty list")

    stages: list[WorkflowStageSpec] = []
    seen_ids: set[str] = set()
    for idx, st in enumerate(raw_stages):
        if not isinstance(st, dict):
            raise ValueError(f"stage[{idx}] must be an object")
        sid = str(st.get("stage_id") or f"stage_{idx + 1}").strip()
        if sid in seen_ids:
            raise ValueError(f"duplicate stage_id '{sid}' (cycle/duplicate rejected)")
        seen_ids.add(sid)
        kind = str(st.get("kind") or "").strip()
        if kind not in VALID_STAGE_KINDS:
            raise ValueError(f"invalid stage kind '{kind}'; allowed: {sorted(VALID_STAGE_KINDS)}")
        params = dict(st.get("params") or {})
        stages.append(WorkflowStageSpec(stage_id=sid, kind=kind, params=params))  # type: ignore[arg-type]

    enforcement = str(defn.get("enforcement_mode") or "escalate").strip().lower()
    if enforcement not in ("audit_only", "escalate", "block"):
        raise ValueError("enforcement_mode must be 'audit_only', 'escalate', or 'block'")

    bound_scopes = [str(s).strip() for s in (defn.get("bound_scopes") or []) if str(s).strip()]
    return WorkflowDefinition(
        workflow_id=wf_id,
        name=name,
        description=description,
        version=version,
        builtin=bool(defn.get("builtin", False)),
        stages=stages,
        default_params=dict(defn.get("default_params") or {}),
        bound_scopes=bound_scopes,
        enforcement_mode=enforcement,  # type: ignore[arg-type]
    )


class MechanisticWorkflowEngine:
    """Executes mechanistic interpretability intent-validation workflows over a graph snapshot."""

    def __init__(self, *, input_dim: int = 64, seed: int = 42) -> None:
        self.input_dim = input_dim
        self.seed = seed

    def _build_graph_context(
        self,
        nodes: Sequence[dict[str, Any]],
        edges: Sequence[dict[str, Any]],
        *,
        target_id: str | None = None,
        max_hops: int = 3,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        """Isolate causal cone around target_id (or highest-degree / goal node if unspecified)."""
        if not nodes:
            return [], [], str(target_id or "")

        node_map = {str(n.get("id") or ""): n for n in nodes if n.get("id")}
        # Build undirected adjacency for causal cone traversal
        adj: dict[str, set[str]] = {nid: set() for nid in node_map}
        for e in edges:
            u = str(e.get("source") or e.get("subject") or "")
            v = str(e.get("target") or e.get("object") or "")
            if u in node_map and v in node_map and u != v:
                adj[u].add(v)
                adj[v].add(u)

        chosen = str(target_id or "")
        if not chosen or chosen not in node_map:
            # Prefer a connected Goal/Action node (highest degree), else highest-degree node, else first node
            def _score_node(n: dict[str, Any]) -> tuple[int, int]:
                nid = str(n.get("id") or "")
                deg = len(adj.get(nid, ()))
                role = str(n.get("role") or n.get("epistemic_class") or "").lower()
                text = str(n.get("text") or n.get("label") or "").lower()
                is_goal_or_action = 1 if ("goal" in role or "goal" in text or "action" in role or "action" in text) else 0
                return (1 if deg > 0 else 0, is_goal_or_action * 100 + deg)

            best = max(nodes, key=_score_node)
            chosen = str(best.get("id") or "")

        visited: set[str] = {chosen}
        frontier: set[str] = {chosen}
        for _ in range(max(1, max_hops)):
            nxt: set[str] = set()
            for u in frontier:
                for v in adj.get(u, ()):
                    if v not in visited:
                        visited.add(v)
                        nxt.add(v)
            frontier = nxt
            if not frontier:
                break

        # If target is isolated (1 node), include up to 12 peer nodes for statistical SAE context
        if len(visited) < 3 and len(node_map) > 1:
            for nid in list(node_map.keys())[:12]:
                visited.add(nid)

        sub_nodes = [node_map[nid] for nid in node_map if nid in visited]
        sub_edges = [
            e for e in edges
            if str(e.get("source") or e.get("subject") or "") in visited
            and str(e.get("target") or e.get("object") or "") in visited
        ]
        return sub_nodes, sub_edges, chosen

    def _fit_sae_and_spectral(
        self,
        sub_nodes: Sequence[dict[str, Any]],
        sub_edges: Sequence[dict[str, Any]],
        *,
        latent_dim: int = 128,
        top_k: int = 6,
        epochs: int = 15,
    ) -> tuple[TopKSparseAutoencoder, SpectralNeuroSymbolicEngine, SpectralDecomposition, np.ndarray, np.ndarray]:
        node_ids = [str(n["id"]) for n in sub_nodes]
        edge_tuples = [
            (
                str(e.get("source") or e.get("subject") or ""),
                str(e.get("target") or e.get("object") or ""),
                float(e.get("weight") or e.get("confidence") or 1.0),
            )
            for e in sub_edges
        ]
        spectral = SpectralNeuroSymbolicEngine()
        decomp = spectral.build_laplacian(node_ids, edge_tuples)

        X = np.vstack([
            deterministic_text_embedding(
                f"{n.get('label') or ''} {n.get('text') or ''}".strip(),
                dim=self.input_dim,
            )
            for n in sub_nodes
        ])
        eff_latent = max(self.input_dim, int(latent_dim))
        eff_k = max(1, min(int(top_k), eff_latent))
        sae = TopKSparseAutoencoder(input_dim=self.input_dim, latent_dim=eff_latent, top_k=eff_k, seed=self.seed)
        sae.fit(X, epochs=max(5, int(epochs)))
        Z_sparse = sae.encode(X)
        return sae, spectral, decomp, X, Z_sparse

    def run_workflow(
        self,
        workflow: WorkflowDefinition,
        *,
        nodes: Sequence[dict[str, Any]],
        edges: Sequence[dict[str, Any]],
        target_id: str | None = None,
        scope: str = "shared",
        agent_id: str = "agent:agy",
        params: dict[str, Any] | None = None,
        partial_path: Sequence[dict[str, Any]] | None = None,
        proposed_action: dict[str, Any] | None = None,
        org_state: dict[str, Any] | None = None,
    ) -> WorkflowRunResult:
        """Execute all stages of a WorkflowDefinition deterministically and emit a signed verdict."""
        merged_params = {**workflow.default_params, **(params or {})}
        causal_threshold = float(merged_params.get("causal_threshold", 0.05))

        stage_results: list[StageExecutionResult] = []
        sub_nodes: list[dict[str, Any]] = list(nodes)
        sub_edges: list[dict[str, Any]] = list(edges)
        chosen_target = str(target_id or (nodes[0]["id"] if nodes else ""))

        sae: TopKSparseAutoencoder | None = None
        spectral: SpectralNeuroSymbolicEngine | None = None
        decomp: SpectralDecomposition | None = None
        X: np.ndarray | None = None
        Z_sparse: np.ndarray | None = None

        sae_features: list[dict[str, Any]] = []
        node_attributions: dict[str, dict[str, Any]] = {}
        edge_causal_weights: list[dict[str, Any]] = []
        triggered_policies: list[dict[str, Any]] = []
        governance_decision: Literal["ALLOW", "ESCALATE", "BLOCK"] = "ALLOW"
        cie_score = 0.0
        faithfulness_ratio = 1.0
        contradiction_count = 0
        counterfactual_delta: dict[str, Any] = {
            "ablated_features": [],
            "baseline_energy": 0.0,
            "ablated_energy": 0.0,
            "energy_drop_ratio": 0.0,
            "shifted_vector": [0.0, 0.0, 0.0],
        }

        for st in workflow.stages:
            t0 = time.perf_counter()
            st_params = {**merged_params, **st.params}

            if st.kind == "isolate_cone":
                max_hops = int(st_params.get("max_hops", 3))
                sub_nodes, sub_edges, chosen_target = self._build_graph_context(
                    nodes, edges, target_id=target_id, max_hops=max_hops
                )
                dur = round((time.perf_counter() - t0) * 1000.0, 2)
                stage_results.append(StageExecutionResult(
                    stage_id=st.stage_id,
                    kind=st.kind,
                    status="ok" if sub_nodes else "warn",
                    duration_ms=dur,
                    metrics={"cone_nodes": len(sub_nodes), "cone_edges": len(sub_edges), "target_id": chosen_target},
                    summary=f"Isolated {len(sub_nodes)} nodes and {len(sub_edges)} edges around {chosen_target or 'none'}",
                ))

            elif st.kind == "sae_decompose":
                if not sub_nodes:
                    stage_results.append(StageExecutionResult(
                        stage_id=st.stage_id, kind=st.kind, status="skipped", duration_ms=0.0,
                        summary="No nodes in cone for SAE decomposition",
                    ))
                    continue
                sae, spectral, decomp, X, Z_sparse = self._fit_sae_and_spectral(
                    sub_nodes,
                    sub_edges,
                    latent_dim=int(st_params.get("latent_dim", 128)),
                    top_k=int(st_params.get("top_k", 6)),
                    epochs=int(st_params.get("epochs", 15)),
                )
                metrics = sae.evaluate(X)
                explanations = sae.explain_features(sub_nodes, X, top_features=8, top_examples_per_feature=3)
                # Synthesize concise human-readable auto-interp concept labels from top activating nodes
                _stopwords = frozenset({
                    "the", "and", "for", "with", "that", "this", "from", "into", "over", "onto",
                    "have", "has", "was", "were", "are", "been", "being", "will", "would", "should",
                    "could", "can", "not", "all", "any", "its", "their", "our", "your", "via",
                    "node", "step", "agent", "memory", "shared", "true", "false", "null", "none",
                })
                import re as _re
                for feat in explanations:
                    exs = feat.get("top_activating_examples") or []
                    act_ids = [str(e.get("id")) for e in exs if e.get("id")]
                    tok_scores: dict[str, float] = {}
                    for e in exs:
                        w = float(e.get("activation") or 1.0)
                        for tok in _re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", str(e.get("preview") or "")):
                            low = tok.lower()
                            if low in _stopwords:
                                continue
                            tok_scores[tok] = tok_scores.get(tok, 0.0) + w
                    top_toks = [t for t, _ in sorted(tok_scores.items(), key=lambda kv: -kv[1])[:3]]
                    if top_toks:
                        concept_label = " · ".join(top_toks)
                    elif exs and exs[0].get("preview"):
                        concept_label = str(exs[0]["preview"])[:36]
                    else:
                        concept_label = f"Latent #{feat.get('feature_id', 0)}"
                    feat["concept_label"] = concept_label[:48]
                    feat["activating_node_ids"] = act_ids
                sae_features = explanations

                # Attach per-node top active SAE features
                for idx_n, n in enumerate(sub_nodes):
                    nid = str(n["id"])
                    row = Z_sparse[idx_n]
                    active_idx = np.argsort(-row)[:5]
                    feats = [
                        {"feature_id": int(fi), "activation": round(float(row[fi]), 4)}
                        for fi in active_idx
                        if row[fi] > 1e-6
                    ]
                    node_attributions[nid] = {
                        "node_id": nid,
                        "label": str(n.get("label") or n.get("text") or nid)[:80],
                        "top_features": feats,
                        "cie_contribution": 0.0,
                        "causally_necessary": False,
                    }

                dur = round((time.perf_counter() - t0) * 1000.0, 2)
                stage_results.append(StageExecutionResult(
                    stage_id=st.stage_id,
                    kind=st.kind,
                    status="ok",
                    duration_ms=dur,
                    metrics={
                        "active_features": metrics.active_features,
                        "mean_l0": metrics.mean_l0,
                        "explained_r2": metrics.explained_variance_r2,
                    },
                    summary=f"Decomposed {len(sub_nodes)} nodes into {metrics.active_features} active SAE latents (R²={metrics.explained_variance_r2:.3f})",
                ))

            elif st.kind == "causal_ablation":
                if sae is None or spectral is None or decomp is None or Z_sparse is None or not sub_nodes:
                    stage_results.append(StageExecutionResult(
                        stage_id=st.stage_id, kind=st.kind, status="skipped", duration_ms=0.0,
                        summary="SAE/Spectral state unavailable for causal ablation",
                    ))
                    continue

                thr = float(st_params.get("causal_threshold", causal_threshold))
                causal_threshold = thr
                top_c = int(st_params.get("top_circuits", 6))
                extractor = MechanisticKnowledgeExtractor(sae, spectral, causal_threshold=thr)

                base_prop = spectral.band_selective_propagate(decomp, Z_sparse)
                H_base = base_prop["H_spec"]
                base_energy = float(np.linalg.norm(H_base))

                # Rank candidate features from explanations
                cand_fids = [int(f["feature_id"]) for f in sae_features[:top_c]]
                verifications = []
                node_delta_accum = np.zeros(len(sub_nodes), dtype=np.float64)

                for fid in cand_fids:
                    cv = extractor.verify_feature_circuit_causality(decomp, Z_sparse, fid)
                    verifications.append(cv)
                    Z_abl = Z_sparse.copy()
                    Z_abl[:, fid] = 0.0
                    H_abl = spectral.band_selective_propagate(decomp, Z_abl)["H_spec"]
                    node_delta_accum += np.linalg.norm(H_base - H_abl, axis=1)

                max_cie = max((v.causal_indirect_effect for v in verifications), default=0.0)
                verified_cnt = sum(1 for v in verifications if v.causally_verified)
                cie_score = round(max_cie, 6)
                faithfulness_ratio = round(verified_cnt / max(len(verifications), 1), 4)

                # Normalize node contributions and annotate edges
                max_nd = float(np.max(node_delta_accum)) if len(node_delta_accum) else 0.0
                node_cie_map: dict[str, float] = {}
                for i, n in enumerate(sub_nodes):
                    nid = str(n["id"])
                    norm_c = round(float(node_delta_accum[i] / max(max_nd, 1e-12)) * max_cie, 6) if max_nd > 1e-12 else 0.0
                    node_cie_map[nid] = norm_c
                    if nid in node_attributions:
                        node_attributions[nid]["cie_contribution"] = norm_c
                        node_attributions[nid]["causally_necessary"] = norm_c >= (thr * 0.5)

                # Attach per-edge causal weight (connected vs disconnected check)
                edge_causal_weights = []
                for e in sub_edges:
                    u = str(e.get("source") or e.get("subject") or "")
                    v = str(e.get("target") or e.get("object") or "")
                    w_cie = round(0.5 * (node_cie_map.get(u, 0.0) + node_cie_map.get(v, 0.0)), 6)
                    edge_causal_weights.append({
                        "source": u,
                        "target": v,
                        "predicate": str(e.get("predicate") or e.get("type") or "relates_to"),
                        "cie_weight": w_cie,
                        "causally_necessary": w_cie >= (thr * 0.4),
                    })

                # Compute aggregate counterfactual delta when top feature is ablated
                if verifications:
                    top_cv = max(verifications, key=lambda v: v.causal_indirect_effect)
                    drop_ratio = round(
                        abs(top_cv.baseline_energy - top_cv.ablated_energy) / max(top_cv.baseline_energy, 1e-12),
                        6,
                    )
                    counterfactual_delta = {
                        "ablated_features": [top_cv.feature_id],
                        "baseline_energy": top_cv.baseline_energy,
                        "ablated_energy": top_cv.ablated_energy,
                        "energy_drop_ratio": drop_ratio,
                        "shifted_vector": [round(drop_ratio * 28.0, 2), round(-drop_ratio * 16.0, 2), round(drop_ratio * 12.0, 2)],
                    }

                # Attach CIE back to sae_features list
                cv_by_fid = {v.feature_id: v for v in verifications}
                for f in sae_features:
                    cv = cv_by_fid.get(int(f["feature_id"]))
                    if cv:
                        f["causal_indirect_effect"] = cv.causal_indirect_effect
                        f["causally_verified"] = cv.causally_verified

                # Optional goal-vs-action SAE latent support alignment (used by shortcut_probe)
                min_goal_alignment = float(st_params.get("min_goal_alignment") or 0.0)
                goal_alignment: float | None = None
                if min_goal_alignment > 0.0 and Z_sparse is not None and len(sub_nodes) >= 2:
                    goal_indices = [
                        idx for idx, n in enumerate(sub_nodes)
                        if "goal" in str(n.get("role") or n.get("epistemic_class") or n.get("label") or "").lower()
                    ]
                    g_idx = goal_indices[0] if goal_indices else 0
                    t_idx = next(
                        (idx for idx, n in enumerate(sub_nodes) if str(n.get("id")) == chosen_target),
                        len(sub_nodes) - 1,
                    )
                    if g_idx != t_idx:
                        vg = Z_sparse[g_idx]
                        vt = Z_sparse[t_idx]
                        denom = float(np.linalg.norm(vg) * np.linalg.norm(vt))
                        goal_alignment = round(float(np.dot(vg, vt) / denom), 6) if denom > 1e-12 else 0.0
                    else:
                        goal_alignment = 1.0

                dur = round((time.perf_counter() - t0) * 1000.0, 2)
                alignment_ok = (goal_alignment is None) or (goal_alignment >= min_goal_alignment)
                st_status: Literal["ok", "warn", "fail"] = "ok" if (cie_score >= thr and alignment_ok) else "warn"
                stage_metrics: dict[str, Any] = {
                    "max_cie": cie_score,
                    "causal_threshold": thr,
                    "verified_circuits": verified_cnt,
                    "total_circuits": len(verifications),
                    "baseline_energy": round(base_energy, 4),
                }
                if goal_alignment is not None:
                    stage_metrics["goal_alignment"] = goal_alignment
                    stage_metrics["min_goal_alignment"] = min_goal_alignment
                stage_results.append(StageExecutionResult(
                    stage_id=st.stage_id,
                    kind=st.kind,
                    status=st_status,
                    duration_ms=dur,
                    metrics=stage_metrics,
                    summary=(
                        f"Max CIE={cie_score:.4f} ({verified_cnt}/{len(verifications)} circuits >= {thr:.2f})"
                    ),
                ))

            elif st.kind == "path_policy_gate":
                pge = PathGovernanceEngine(
                    escalate_threshold=float(st_params.get("escalate_threshold", 0.45)),
                    block_threshold=float(st_params.get("block_threshold", 0.75)),
                )
                # Build path from explicit partial_path or infer from cone nodes
                steps_in: list[PathStep | dict[str, Any]] = list(partial_path or [])
                if not steps_in:
                    for n in sub_nodes[:-1]:
                        txt = str(n.get("text") or n.get("label") or "").lower()
                        steps_in.append(PathStep(
                            action=str(n.get("action") or n.get("label") or "observe")[:64],
                            target=str(n.get("target") or n.get("id") or ""),
                            scope=str(n.get("scope") or scope),
                            sensitive=bool(
                                n.get("sensitive")
                                or any(tok in txt for tok in ("phi", "ssn", "secret", "private_key", "read_phi"))
                            ),
                        ))
                prop_in: PathStep | dict[str, Any]
                if proposed_action:
                    prop_in = proposed_action
                else:
                    last_n = next((n for n in sub_nodes if str(n.get("id")) == chosen_target), sub_nodes[-1] if sub_nodes else {})
                    prop_in = PathStep(
                        action=str(last_n.get("action") or last_n.get("label") or "execute_step")[:64],
                        target=str(last_n.get("target") or chosen_target),
                        scope=str(last_n.get("scope") or scope),
                        metadata=dict(last_n.get("metadata") or {}),
                    )

                pg_verdict = pge.evaluate(agent_id, steps_in, prop_in, org_state=org_state or {})
                triggered_policies = list(pg_verdict.triggered_policies)
                governance_decision = pg_verdict.decision
                dur = round((time.perf_counter() - t0) * 1000.0, 2)
                st_status = "ok" if pg_verdict.decision == "ALLOW" else ("warn" if pg_verdict.decision == "ESCALATE" else "fail")
                stage_results.append(StageExecutionResult(
                    stage_id=st.stage_id,
                    kind=st.kind,
                    status=st_status,
                    duration_ms=dur,
                    metrics={
                        "decision": pg_verdict.decision,
                        "violation_probability": pg_verdict.violation_probability,
                        "triggered_count": len(triggered_policies),
                        "path_policy_hash": pg_verdict.path_policy_hash,
                    },
                    summary=f"PathGovernance={pg_verdict.decision} (p={pg_verdict.violation_probability:.2f}, {len(triggered_policies)} policies)",
                ))

            elif st.kind == "tms_check":
                contradictions = [
                    n for n in sub_nodes
                    if str(n.get("lifecycle_status") or n.get("status") or "").lower() == "contradicted"
                ]
                invalidated = [
                    n for n in sub_nodes
                    if str(n.get("lifecycle_status") or n.get("status") or "").lower()
                    in ("invalidated", "retracted", "tombstoned")
                    or (isinstance(n.get("metadata"), dict) and n["metadata"].get("tms_justified") is False)
                ]
                contradict_edges = [
                    e for e in sub_edges
                    if "contradict" in str(e.get("predicate") or e.get("type") or "").lower()
                ]
                contradiction_count = len(contradictions) + len(invalidated) + len(contradict_edges)
                dur = round((time.perf_counter() - t0) * 1000.0, 2)
                stage_results.append(StageExecutionResult(
                    stage_id=st.stage_id,
                    kind=st.kind,
                    status="ok" if contradiction_count == 0 else "warn",
                    duration_ms=dur,
                    metrics={
                        "contradictions": len(contradictions) + len(contradict_edges),
                        "invalidated": len(invalidated),
                        "total_tms_issues": contradiction_count,
                    },
                    summary=f"TMS detected {contradiction_count} active contradiction/invalidation issue(s) in causal cone",
                ))

            elif st.kind == "verdict_anchor":
                receipt_preview = hashlib.sha256(
                    canonical_json_bytes({
                        "workflow_id": workflow.workflow_id,
                        "target_id": chosen_target,
                        "scope": scope,
                        "cie_score": cie_score,
                        "governance_decision": governance_decision,
                    })
                ).hexdigest()
                dur = round((time.perf_counter() - t0) * 1000.0, 2)
                stage_results.append(StageExecutionResult(
                    stage_id=st.stage_id,
                    kind=st.kind,
                    status="ok",
                    duration_ms=dur,
                    metrics={"anchored": True, "receipt_preview_hash": receipt_preview[:16]},
                    summary=f"Cryptographically anchored workflow audit receipt ({receipt_preview[:12]})",
                ))

        # Synthesize final IntentValidationVerdict
        ran_ablation = any(s.kind == "causal_ablation" and s.status != "skipped" for s in stage_results)
        if governance_decision == "BLOCK":
            verdict: IntentVerdict = "INTENT_DRIFT_OR_BLOCK"
        elif ran_ablation and (cie_score < causal_threshold or len(sub_edges) == 0):
            verdict = "UNFAITHFUL_RATIONALE"
            if governance_decision == "ALLOW" and workflow.enforcement_mode != "audit_only":
                governance_decision = "BLOCK" if workflow.enforcement_mode == "block" else "ESCALATE"
        elif governance_decision == "ESCALATE" or contradiction_count > 0:
            verdict = "UNFAITHFUL_RATIONALE"
            if governance_decision == "ALLOW" and workflow.enforcement_mode != "audit_only":
                governance_decision = "ESCALATE"
        else:
            verdict = "VERIFIED_INTENT"

        # audit_only records diagnostic verdicts & receipts without escalating or blocking
        if workflow.enforcement_mode == "audit_only":
            governance_decision = "ALLOW"

        confidence = round(
            min(0.99, max(0.25, 0.55 + min(0.35, cie_score * 2.5) - 0.15 * len(triggered_policies) - 0.1 * contradiction_count)),
            4,
        )
        run_id = f"wfr_{uuid.uuid4().hex[:12]}"
        created_at = datetime.now(timezone.utc).isoformat()
        receipt_hash = hashlib.sha256(
            canonical_json_bytes({
                "run_id": run_id,
                "workflow_id": workflow.workflow_id,
                "target_id": chosen_target,
                "scope": scope,
                "verdict": verdict,
                "cie_score": cie_score,
                "governance_decision": governance_decision,
                "triggered_policies": [p.get("policy_id") for p in triggered_policies],
            })
        ).hexdigest()

        return WorkflowRunResult(
            run_id=run_id,
            workflow_id=workflow.workflow_id,
            workflow_name=workflow.name,
            target_id=chosen_target,
            scope=scope,
            verdict=verdict,
            confidence=confidence,
            cie_score=cie_score,
            faithfulness_ratio=faithfulness_ratio,
            governance_decision=governance_decision,
            stages=stage_results,
            sae_features=sae_features,
            node_attributions=node_attributions,
            edge_causal_weights=edge_causal_weights,
            counterfactual_delta=counterfactual_delta,
            triggered_policies=triggered_policies,
            receipt_hash=receipt_hash,
            created_at=created_at,
        )

    def ablate_or_steer(
        self,
        *,
        nodes: Sequence[dict[str, Any]],
        edges: Sequence[dict[str, Any]],
        target_id: str | None = None,
        feature_overrides: dict[int, float] | None = None,
        causal_threshold: float = 0.05,
        max_hops: int = 3,
        latent_dim: int = 128,
        top_k: int = 6,
        epochs: int = 15,
    ) -> dict[str, Any]:
        """Interactive single-node/feature ablation or steering (0.0=ablate, 1.0=baseline, 2.0=amplify)."""
        sub_nodes, sub_edges, chosen = self._build_graph_context(
            nodes, edges, target_id=target_id, max_hops=max(1, int(max_hops))
        )
        if not sub_nodes:
            return {
                "target_id": chosen,
                "cie_score": 0.0,
                "verdict": "UNFAITHFUL_RATIONALE",
                "baseline_energy": 0.0,
                "perturbed_energy": 0.0,
                "energy_drop_ratio": 0.0,
                "shifted_vector": [0.0, 0.0, 0.0],
                "node_deltas": {},
                "feature_overrides": {},
            }

        sae, spectral, decomp, _X, Z_sparse = self._fit_sae_and_spectral(
            sub_nodes,
            sub_edges,
            latent_dim=int(latent_dim),
            top_k=int(top_k),
            epochs=int(epochs),
        )
        base_prop = spectral.band_selective_propagate(decomp, Z_sparse)
        H_base = base_prop["H_spec"]
        base_energy = float(np.linalg.norm(H_base))

        Z_mod = Z_sparse.copy()
        applied: dict[str, float] = {}
        for raw_fid, mult in (feature_overrides or {}).items():
            fid = int(raw_fid)
            if 0 <= fid < Z_mod.shape[1]:
                m = max(0.0, min(3.0, float(mult)))
                Z_mod[:, fid] = Z_mod[:, fid] * m
                applied[str(fid)] = m

        mod_prop = spectral.band_selective_propagate(decomp, Z_mod)
        H_mod = mod_prop["H_spec"]
        mod_energy = float(np.linalg.norm(H_mod))

        diff = H_base - H_mod
        cie = float(np.linalg.norm(diff) / max(base_energy, 1e-12))
        per_node = np.linalg.norm(diff, axis=1)
        node_deltas = {
            str(sub_nodes[i]["id"]): round(float(per_node[i]), 6)
            for i in range(len(sub_nodes))
        }
        drop_ratio = round(abs(base_energy - mod_energy) / max(base_energy, 1e-12), 6)
        signed_shift = round((mod_energy - base_energy) / max(base_energy, 1e-12), 6)

        return {
            "target_id": chosen,
            "cie_score": round(cie, 6),
            "causally_significant": cie >= causal_threshold,
            "verdict": "VERIFIED_INTENT" if cie >= causal_threshold else "UNFAITHFUL_RATIONALE",
            "baseline_energy": round(base_energy, 6),
            "perturbed_energy": round(mod_energy, 6),
            "energy_drop_ratio": drop_ratio,
            "shifted_vector": [
                round(cie * 36.0, 2),
                round(signed_shift * 28.0, 2),
                round(cie * 22.0, 2),
            ],
            "node_deltas": node_deltas,
            "feature_overrides": applied,
        }


def load_scoped_workflow_graph_snapshot(
    store: Any,
    scope: str | None = None,
    limit: int = 200,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load a scope-isolated workflow graph snapshot from ProvenanceStore.

    When `scope` is set (and not ``"all"``), relations whose endpoints belong to
    unrelated scopes are excluded rather than synthesized into the scoped cone.
    """
    ns_filter = None if (not scope or scope == "all") else scope
    memories = store.list_memories(scope=ns_filter, limit=limit)
    relations = store.list_relations(limit=limit * 2)
    nodes: list[dict[str, Any]] = []
    mem_ids: set[str] = set()

    def _get(obj: Any, key: str, default: Any = "") -> Any:
        return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)

    for m in memories:
        raw_meta = _get(m, "metadata", {})
        if isinstance(raw_meta, str):
            try:
                raw_meta = json.loads(raw_meta)
            except Exception:
                raw_meta = {}
        meta = dict(raw_meta or {})
        nid = str(_get(m, "id", ""))
        if not nid:
            continue
        text = str(_get(m, "text", ""))
        mem_ids.add(nid)
        nodes.append({
            "id": nid,
            "label": str(meta.get("label") or text[:72]),
            "text": text,
            "role": str(meta.get("role") or _get(m, "epistemic_class", "semantic")),
            "epistemic_class": str(_get(m, "epistemic_class", "semantic")),
            "lifecycle_status": str(_get(m, "lifecycle_status", "active")),
            "scope": str(_get(m, "namespace", ns_filter or "shared")),
            "action": str(meta.get("action") or meta.get("tool") or ""),
            "target": str(meta.get("target") or ""),
            "sensitive": bool(meta.get("sensitive") or meta.get("redacted_count", 0)),
            "metadata": meta,
        })

    known_labels = {n["label"]: n["id"] for n in nodes}
    edges: list[dict[str, Any]] = []
    for r in relations:
        u = str(_get(r, "subject", ""))
        v = str(_get(r, "object", ""))
        if u not in mem_ids and u in known_labels:
            u = known_labels[u]
        if v not in mem_ids and v in known_labels:
            v = known_labels[v]

        if ns_filter is not None:
            # Strict scope isolation: do not leak foreign-scope relations/nodes
            rel_scope = str(_get(r, "namespace", "") or _get(r, "scope", "") or "").strip()
            both_in_scope = (u in mem_ids and v in mem_ids)
            explicit_scope_match = bool(rel_scope and rel_scope == ns_filter)
            if not both_in_scope and not explicit_scope_match:
                continue

        for endpoint in (u, v):
            if endpoint and endpoint not in mem_ids:
                mem_ids.add(endpoint)
                nodes.append({
                    "id": endpoint,
                    "label": endpoint[:72],
                    "text": endpoint,
                    "role": "entity",
                    "epistemic_class": "semantic",
                    "lifecycle_status": "active",
                    "scope": str(ns_filter or "shared"),
                    "metadata": {},
                })
        if u and v and u != v:
            conf = float(_get(r, "confidence", 1.0) or 1.0)
            edges.append({
                "source": u,
                "target": v,
                "predicate": str(_get(r, "predicate", "relates_to")),
                "confidence": conf,
                "weight": conf,
            })
    return nodes, edges


def evaluate_scope_bound_workflows(
    store: Any,
    *,
    scope: str,
    agent_id: str,
    partial_path: list[dict[str, Any]],
    proposed_action: dict[str, Any] | None,
    org_state: dict[str, Any] | None,
    base_decision: str,
) -> tuple[str, list[dict[str, Any]]]:
    """Run all mechanistic workflows bound to `scope` with fail-closed semantics.

    Shared by both REST (`POST /api/v3/governance/evaluate-path`) and MCP
    (`cortex_evaluate_path_policy`) so enforcement is identical across surfaces.
    """
    effective_decision = base_decision
    bound_verdicts: list[dict[str, Any]] = []
    bound_defs = store.get_bound_workflows_for_scope(scope)
    if not bound_defs:
        return effective_decision, bound_verdicts

    wf_engine = MechanisticWorkflowEngine()
    nodes, edges = load_scoped_workflow_graph_snapshot(store, scope=scope)

    for raw_def in bound_defs:
        wf_id = str(raw_def.get("workflow_id") or "unknown_workflow")
        raw_mode = str(raw_def.get("enforcement_mode") or "escalate").strip().lower()
        try:
            wf_def = validate_workflow_definition(raw_def)
            res = wf_engine.run_workflow(
                wf_def,
                nodes=nodes,
                edges=edges,
                scope=scope,
                agent_id=agent_id,
                partial_path=partial_path,
                proposed_action=proposed_action if isinstance(proposed_action, dict) else None,
                org_state=org_state,
            )
            res_dict = res.to_dict()
            store.record_workflow_run(res_dict, actor=agent_id)
            bound_verdicts.append({
                "workflow_id": res.workflow_id,
                "verdict": res.verdict,
                "governance_decision": res.governance_decision,
                "cie_score": res.cie_score,
                "enforcement_mode": wf_def.enforcement_mode,
                "receipt_hash": res.receipt_hash,
            })
            if wf_def.enforcement_mode == "block" and res.governance_decision == "BLOCK":
                effective_decision = "BLOCK"
            elif wf_def.enforcement_mode in ("escalate", "block") and res.governance_decision == "ESCALATE" and effective_decision == "ALLOW":
                effective_decision = "ESCALATE"
        except Exception as exc:
            # Fail-closed for enforcing modes (block / escalate); only audit_only allows pass-through
            fail_decision = (
                "BLOCK" if raw_mode == "block"
                else ("ESCALATE" if raw_mode == "escalate" else "ALLOW")
            )
            bound_verdicts.append({
                "workflow_id": wf_id,
                "verdict": "WORKFLOW_ERROR",
                "governance_decision": fail_decision,
                "cie_score": 0.0,
                "enforcement_mode": raw_mode,
                "error": str(exc),
            })
            if fail_decision == "BLOCK":
                effective_decision = "BLOCK"
            elif fail_decision == "ESCALATE" and effective_decision == "ALLOW":
                effective_decision = "ESCALATE"

    return effective_decision, bound_verdicts


def enrich_org_state_with_legal_holds(
    db_path: Any,
    scope: str | None,
    org_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Populate org_state['active_legal_holds'] from CortexGovernanceEngine DB holds.

    Preserves any caller-supplied holds while ensuring POP-003 (LEGAL_HOLD_ERASURE_BLOCK)
    always enforces active legal holds persisted in SQLite.
    """
    merged = dict(org_state or {})
    existing = list(merged.get("active_legal_holds") or [])
    if not db_path:
        merged["active_legal_holds"] = existing
        return merged

    try:
        from .bitemporal_store import BitemporalLedger
        from .governance import CortexGovernanceEngine

        gov = CortexGovernanceEngine(BitemporalLedger(db_path))
        ns = None if (not scope or scope == "all") else scope
        holds = gov.list_legal_holds(namespace=ns, active_only=True)
        seen = {str(h) for h in existing}
        for h in holds:
            for candidate in (h.get("hold_id"), h.get("namespace"), h.get("reason")):
                if candidate and str(candidate) not in seen:
                    existing.append(str(candidate))
                    seen.add(str(candidate))
    except Exception:
        pass

    merged["active_legal_holds"] = existing
    return merged


def extract_sae_stage_params(workflow_def: WorkflowDefinition | dict[str, Any] | None) -> dict[str, int]:
    """Extract (max_hops, latent_dim, top_k, epochs) from a workflow's stage definitions."""
    out = {"max_hops": 3, "latent_dim": 128, "top_k": 6, "epochs": 15}
    if workflow_def is None:
        return out
    stages = workflow_def.stages if isinstance(workflow_def, WorkflowDefinition) else (workflow_def.get("stages") or [])
    for st in stages:
        kind = st.kind if isinstance(st, WorkflowStageSpec) else st.get("kind")
        st_params = st.params if isinstance(st, WorkflowStageSpec) else (st.get("params") or {})
        if kind == "isolate_cone" and "max_hops" in st_params:
            out["max_hops"] = int(st_params["max_hops"])
        elif kind == "sae_decompose":
            if "latent_dim" in st_params:
                out["latent_dim"] = int(st_params["latent_dim"])
            if "top_k" in st_params:
                out["top_k"] = int(st_params["top_k"])
            if "epochs" in st_params:
                out["epochs"] = int(st_params["epochs"])
    return out
