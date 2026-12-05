"""Switchable Analytical Graph Lenses projecting the 5-paper union graph cleanly one lens at a time."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .bitemporal_store import BitemporalLedger
from .path_governance import PathGovernanceEngine, PathStep
from .zep_memory import ZepTemporalMemory

LENS_CATALOG: dict[str, dict[str, str]] = {
    "zep_sop": {
        "id": "zep_sop",
        "label": "SOP",
        "icon": "hub",
        "paper_ref": "arXiv:2501.13956v1",
        "title": "Zep Bitemporal SOP Entity Graph",
        "description": "Active Subject-Predicate-Object entity nodes and temporally valid edges (hides raw turns and internal latents).",
    },
    "spectral_gsp": {
        "id": "spectral_gsp",
        "label": "GSP",
        "icon": "waves",
        "paper_ref": "arXiv:2508.14923v1",
        "title": "Spectral GSP Communities & Band Energy",
        "description": "Fiedler spectral communities, low/mid/high band-selective propagation, and high-frequency anomaly hotspots.",
    },
    "sae_mechanistic": {
        "id": "sae_mechanistic",
        "label": "SAE",
        "icon": "neurology",
        "paper_ref": "arXiv:2503.05613v3 + 2611.08438v1",
        "title": "SAE Monosemantic Features & Causal Circuits",
        "description": "Sparse Autoencoder latent feature nodes linked via causally-ablated (CIE) mechanistic attribution edges.",
    },
    "path_governance": {
        "id": "path_governance",
        "label": "PATHS",
        "icon": "policy",
        "paper_ref": "arXiv:2603.16586v1",
        "title": "Policies-on-Paths Execution Trajectories",
        "description": "Episode and tool-execution paths colored by deterministic runtime governance verdicts (ALLOW / ESCALATE / BLOCK).",
    },
    "action_manifold": {
        "id": "action_manifold",
        "label": "ACTION",
        "icon": "alt_route",
        "paper_ref": "Spectral-Causal CBF + Hodge",
        "title": "Action Operator Manifold (Fiedler + Hodge Curl + CBF)",
        "description": "Fiedler 3D spectral embedding of action operators colored by Control Barrier Function safety margin with Hodge cyclic loop detection.",
    },
    "union": {
        "id": "union",
        "label": "UNION",
        "icon": "layers",
        "paper_ref": "5-Paper Union",
        "title": "Full Multi-Strata Union Graph",
        "description": "Cross-layer overlay combining SOP entities, spectral communities, SAE feature circuits, and episode trajectories.",
    },
}


def project_graph_lens(
    db_path: Path | str,
    *,
    lens: str = "zep_sop",
    namespace: str = "agent:agy",
    limit: int = 250,
) -> dict[str, Any]:
    """Project the underlying v2/v3 dual-plane graph through a single focused analytical lens."""
    lens_id = lens.strip().lower()
    if lens_id not in LENS_CATALOG:
        lens_id = "zep_sop"
    meta = LENS_CATALOG[lens_id]

    ledger = BitemporalLedger(db_path)
    now_ms = int(time.time() * 1000) + 10_000
    active = ledger.query_truth_gate(namespace, valid_time=now_ms, tx_time=now_ms, include_superseded_as_of_tx=False)

    if lens_id == "action_manifold":
        from .action_manifold import build_action_manifold

        manifold = build_action_manifold(db_path, namespace=namespace, limit=limit)
        return {
            "lens": lens_id,
            "meta": meta,
            "available_lenses": list(LENS_CATALOG.values()),
            "namespace": namespace,
            "node_count": manifold["node_count"],
            "edge_count": manifold["edge_count"],
            "nodes": manifold["nodes"],
            "edges": manifold["edges"],
            "metrics": {
                "active_facts": len(active),
                "fiedler_value": manifold["fiedler_value"],
                "hodge_decomposition": manifold["hodge_decomposition"],
                "cbf_summary": manifold["cbf_summary"],
                "top_cyclic_loops": manifold["top_cyclic_loops"],
                "action_operators": manifold["action_operators"][:10],
            },
        }

    # Separate SOP semantic rows from Episode rows
    sop_rows = [r for r in active if not str(r["subject_id"]).startswith("session:")][:limit]
    ep_rows = [r for r in active if str(r["subject_id"]).startswith("session:")][:limit]

    nodes_map: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    metrics: dict[str, Any] = {"active_facts": len(active)}

    def _add_node(nid: str, *, label: str, category: str, color: str, extra: dict[str, Any] | None = None) -> None:
        if nid not in nodes_map:
            nodes_map[nid] = {
                "id": nid,
                "label": label,
                "category": category,
                "color": color,
                **(extra or {}),
            }

    if lens_id in ("zep_sop", "union"):
        for r in sop_rows:
            s, p, o = str(r["subject_id"]), str(r["predicate"]), str(r["object_id"])
            _add_node(s, label=s, category="sop_entity", color="#00f0ff")
            _add_node(o, label=o, category="sop_entity", color="#38bdf8")
            edges.append({
                "id": str(r["fact_id"]),
                "source": s,
                "target": o,
                "predicate": p,
                "layer": "zep_sop",
                "salience": float(r.get("salience_score") or 0.8),
            })
        metrics["sop_edges"] = len(sop_rows)

    if lens_id in ("spectral_gsp", "sae_mechanistic", "union"):
        zep = ZepTemporalMemory(db_path)
        analysis = zep.build_spectral_communities_and_sae(namespace, valid_time=now_ms, tx_time=now_ms, train_epochs=15)

        if lens_id in ("spectral_gsp", "union"):
            palette = ["#00f0ff", "#00ffa3", "#a855f7", "#f59e0b", "#ec4899", "#3b82f6", "#14b8a6", "#f43f5e"]
            for comm in analysis.get("communities") or []:
                cid = int(comm["community_id"])
                c_node = f"community:{cid}"
                color = palette[cid % len(palette)]
                _add_node(
                    c_node,
                    label=f"C{cid} ({comm['member_count']})",
                    category="spectral_community",
                    color=color,
                    extra={"summary": comm["summary"]},
                )
                for member in comm.get("members_preview") or []:
                    _add_node(member, label=member, category="sop_entity", color=color)
                    edges.append({
                        "id": f"comm_{cid}_{member}",
                        "source": member,
                        "target": c_node,
                        "predicate": "member_of",
                        "layer": "spectral_gsp",
                    })
            metrics.update({
                "fiedler_value": analysis.get("fiedler_value"),
                "spectral_gap": analysis.get("spectral_gap"),
                "band_attention": analysis.get("band_attention"),
                "communities_count": len(analysis.get("communities") or []),
            })

        if lens_id in ("sae_mechanistic", "union"):
            mech = analysis.get("mechanistic_extraction") or {}
            for tr in mech.get("extracted_sop_triples") or []:
                s, p, o = str(tr["subject"]), str(tr["predicate"]), str(tr["object"])
                verified = tr.get("evidence_type") == "mechanistic_causal_ablation"
                _add_node(s, label=s, category="sop_entity", color="#38bdf8")
                _add_node(
                    o,
                    label=o.replace("sae_feature:", "SAE "),
                    category="sae_feature",
                    color="#00ffa3" if verified else "#f59e0b",
                    extra={"cie": tr.get("causal_indirect_effect"), "verified": verified},
                )
                edges.append({
                    "id": f"mech_{s}_{o}",
                    "source": s,
                    "target": o,
                    "predicate": p,
                    "layer": "sae_mechanistic",
                    "cie": tr.get("causal_indirect_effect"),
                    "verified": verified,
                })
            metrics["sae_metrics"] = analysis.get("sae_metrics")
            metrics["circuits_discovered"] = mech.get("circuits_discovered", 0)
            metrics["causally_verified_circuits"] = mech.get("causally_verified_circuits", 0)

    if lens_id in ("path_governance", "union"):
        path_gov = PathGovernanceEngine()
        verdict_counts = {"ALLOW": 0, "ESCALATE": 0, "BLOCK": 0}
        history_by_sess: dict[str, list[PathStep]] = {}
        prev_ep_by_sess: dict[str, str] = {}

        for r in ep_rows:
            sess = str(r["subject_id"])
            ep_node = str(r["object_id"])
            claim = json.loads(str(r.get("claim_json") or "{}"))
            text = str(claim.get("text") or "")
            step = PathStep(action="episode_turn", target=ep_node, scope=namespace)
            hist = history_by_sess.setdefault(sess, [])
            verdict = path_gov.evaluate("agent:agy", hist, step)
            verdict_counts[verdict.decision] += 1
            hist.append(step)

            color = "#00ffa3" if verdict.decision == "ALLOW" else ("#f59e0b" if verdict.decision == "ESCALATE" else "#f43f5e")
            _add_node(
                ep_node,
                label=ep_node.replace("episode:", ""),
                category="episode",
                color=color,
                extra={"decision": verdict.decision, "risk": verdict.violation_probability, "preview": text[:120]},
            )
            if sess in prev_ep_by_sess:
                edges.append({
                    "id": f"path_{prev_ep_by_sess[sess]}_{ep_node}",
                    "source": prev_ep_by_sess[sess],
                    "target": ep_node,
                    "predicate": f"next:{verdict.decision}",
                    "layer": "path_governance",
                    "risk": verdict.violation_probability,
                })
            prev_ep_by_sess[sess] = ep_node

        metrics["path_verdicts"] = verdict_counts

    return {
        "lens": lens_id,
        "meta": meta,
        "available_lenses": list(LENS_CATALOG.values()),
        "namespace": namespace,
        "node_count": len(nodes_map),
        "edge_count": len(edges),
        "nodes": list(nodes_map.values()),
        "edges": edges,
        "metrics": metrics,
    }
