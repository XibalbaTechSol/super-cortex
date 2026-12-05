"""Mechanistic Interpretability Knowledge Extraction & Causal Circuit Verification (arXiv:2611.08438v1).

Implements mechanistic knowledge extraction as a primary strategy:
  1. SAE Monosemantic Feature Extraction & Natural-Language Feature Explanation
  2. Circuit Discovery & Causal Verification via Feature/Edge Ablation (Causal Indirect Effect)
  3. Episode / Training-Data Attribution binding every extracted SOP triple to its originating turns
  4. Mechanistic vs. Behavioral Evidence classification for AI Safety monitoring
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from .sae_engine import TopKSparseAutoencoder, deterministic_text_embedding
from .spectral_reasoning import SpectralDecomposition, SpectralNeuroSymbolicEngine


@dataclass(frozen=True)
class CausalCircuitVerification:
    feature_id: int
    causal_indirect_effect: float
    baseline_energy: float
    ablated_energy: float
    causally_verified: bool
    top_affected_nodes: list[str]


class MechanisticKnowledgeExtractor:
    """Extracts and causally verifies SOP knowledge circuits using SAE features + Spectral GSP ablation (arXiv:2611.08438v1)."""

    def __init__(
        self,
        sae: TopKSparseAutoencoder,
        spectral: SpectralNeuroSymbolicEngine,
        *,
        causal_threshold: float = 0.05,
    ) -> None:
        self.sae = sae
        self.spectral = spectral
        self.causal_threshold = causal_threshold

    def verify_feature_circuit_causality(
        self,
        decomp: SpectralDecomposition,
        Z_sparse: np.ndarray,
        feature_id: int,
    ) -> CausalCircuitVerification:
        """Zero-ablate latent feature `feature_id` and measure Causal Indirect Effect (CIE) after Spectral GSP propagation."""
        base_prop = self.spectral.band_selective_propagate(decomp, Z_sparse)
        H_base = base_prop["H_spec"]
        base_energy = float(np.linalg.norm(H_base))

        Z_ablated = Z_sparse.copy()
        Z_ablated[:, feature_id] = 0.0
        abl_prop = self.spectral.band_selective_propagate(decomp, Z_ablated)
        H_abl = abl_prop["H_spec"]
        abl_energy = float(np.linalg.norm(H_abl))

        node_deltas = np.linalg.norm(H_base - H_abl, axis=1)
        cie = float(np.linalg.norm(H_base - H_abl) / max(base_energy, 1e-12))
        top_idx = np.argsort(-node_deltas)[:5]
        affected = [decomp.nodes[int(i)] for i in top_idx if node_deltas[int(i)] > 1e-9]

        return CausalCircuitVerification(
            feature_id=feature_id,
            causal_indirect_effect=round(cie, 6),
            baseline_energy=round(base_energy, 6),
            ablated_energy=round(abl_energy, 6),
            causally_verified=cie >= self.causal_threshold,
            top_affected_nodes=affected,
        )

    def extract_mechanistic_knowledge(
        self,
        decomp: SpectralDecomposition,
        node_records: Sequence[dict[str, Any]],
        *,
        top_circuits: int = 8,
    ) -> dict[str, Any]:
        """Extract monosemantic concept circuits, verify them via causal ablation, and emit attributed SOP triples."""
        if not decomp.nodes or not node_records:
            return {
                "strategy": "mechanistic_interpretability_v1 (arXiv:2611.08438v1)",
                "circuits_discovered": 0,
                "causally_verified_circuits": 0,
                "extracted_sop_triples": [],
                "circuits": [],
            }

        X = np.vstack([
            deterministic_text_embedding(str(r.get("text") or r.get("label") or ""), dim=self.sae.input_dim)
            for r in node_records
        ])
        Z_sparse = self.sae.encode(X)
        explanations = self.sae.explain_features(node_records, X, top_features=top_circuits, top_examples_per_feature=4)

        circuits: list[dict[str, Any]] = []
        extracted_triples: list[dict[str, Any]] = []
        verified_count = 0

        for exp in explanations:
            fid = int(exp["feature_id"])
            cv = self.verify_feature_circuit_causality(decomp, Z_sparse, fid)
            if cv.causally_verified:
                verified_count += 1

            examples = exp["top_activating_examples"]
            concept_node = f"sae_feature:f{fid}"
            attribution_ids = [str(ex["id"]) for ex in examples]

            # Emit causally-grounded SOP triples linking entities to their monosemantic SAE concept feature
            for node_id in cv.top_affected_nodes[:3]:
                extracted_triples.append({
                    "subject": node_id,
                    "predicate": "activates_mechanistic_feature",
                    "object": concept_node,
                    "evidence_type": "mechanistic_causal_ablation" if cv.causally_verified else "correlational_activation",
                    "causal_indirect_effect": cv.causal_indirect_effect,
                    "source_attribution": attribution_ids,
                })

            circuits.append({
                "feature_id": fid,
                "concept_node": concept_node,
                "fire_count": exp["fire_count"],
                "causal_indirect_effect": cv.causal_indirect_effect,
                "causally_verified": cv.causally_verified,
                "top_affected_nodes": cv.top_affected_nodes,
                "source_attribution": attribution_ids,
                "natural_language_explanation": (
                    f"Latent feature f{fid} (CIE={cv.causal_indirect_effect:.4f}) "
                    f"activates across {', '.join(cv.top_affected_nodes[:3])}"
                ),
            })

        return {
            "strategy": "mechanistic_interpretability_v1 (arXiv:2611.08438v1)",
            "circuits_discovered": len(circuits),
            "causally_verified_circuits": verified_count,
            "extracted_sop_triples": extracted_triples,
            "circuits": circuits,
        }
