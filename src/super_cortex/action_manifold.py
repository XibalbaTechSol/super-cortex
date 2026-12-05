"""Spectral-Causal Action Operator Manifold with Combinatorial Hodge Decomposition & Control Barrier Functions.

Models an agent's action space not as a flat discrete tool enum, but as:
1. Graph-Laplacian perturbation operators (Rayleigh-Schrodinger spectral signatures).
2. Fiedler spectral embedding (u_2, u_3, u_4) for 3D geometric visualization.
3. Combinatorial Hodge decomposition of directed action flows:
      f = f_grad (net goal progress) + f_cyclic (curl/harmonic retry loops)
   satisfying exact L2 orthogonality <f_grad, f_cyclic> = 0.
4. Control Barrier Function (CBF) safety margins h(x_t, P_0:t) = 1 - p_violation
   derived from Policies-on-Paths runtime governance.
"""
from __future__ import annotations

import math
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from .bitemporal_store import BitemporalLedger
from .path_governance import PathGovernanceEngine, PathStep


def compute_hodge_decomposition(
    num_nodes: int,
    directed_edges: list[tuple[int, int]],
    flows: list[float],
) -> dict[str, Any]:
    """Exact combinatorial Hodge decomposition on a directed graph 1-cochain f.

    Given incidence matrix B1 (|V| x |E|) where column e for edge (u -> v) has
    B1[u, e] = -1 and B1[v, e] = +1:
      L0 = B1 @ B1.T
      phi = pinv(L0) @ B1 @ f
      f_grad = B1.T @ phi        (curl-free gradient / net progress component)
      f_cyclic = f - f_grad      (divergence-free curl + harmonic / cyclic loop component)
    """
    m = len(directed_edges)
    if num_nodes == 0 or m == 0:
        return {
            "total_energy": 0.0,
            "gradient_energy": 0.0,
            "cyclic_energy": 0.0,
            "gradient_energy_ratio": 0.0,
            "cyclic_curl_ratio": 0.0,
            "orthogonality_error": 0.0,
            "potentials": [0.0] * num_nodes,
            "grad_flows": [],
            "cyclic_flows": [],
            "is_cyclic_loop": [],
        }

    b1 = np.zeros((num_nodes, m), dtype=np.float64)
    for idx, (u, v) in enumerate(directed_edges):
        if u != v and 0 <= u < num_nodes and 0 <= v < num_nodes:
            b1[u, idx] = -1.0
            b1[v, idx] = 1.0

    f = np.asarray(flows, dtype=np.float64)
    # Solve min_phi ||B1.T @ phi - f||_2 via lstsq (equivalent to phi = pinv(L0) @ B1 @ f)
    phi, _, _, _ = np.linalg.lstsq(b1.T, f, rcond=1e-10)
    f_grad = b1.T @ phi
    f_cyclic = f - f_grad

    total_e = float(np.dot(f, f))
    grad_e = float(np.dot(f_grad, f_grad))
    cyc_e = float(np.dot(f_cyclic, f_cyclic))
    ortho_err = abs(float(np.dot(f_grad, f_cyclic)))

    grad_ratio = (grad_e / total_e) if total_e > 1e-12 else 0.0
    cyc_ratio = (cyc_e / total_e) if total_e > 1e-12 else 0.0

    # Flag an edge as a cyclic loop edge when its cyclic component dominates its gradient component
    is_cyclic = [
        bool(abs(float(f_cyclic[i])) > 1e-4 and abs(float(f_cyclic[i])) >= abs(float(f_grad[i])) * 0.85)
        for i in range(m)
    ]

    return {
        "total_energy": round(total_e, 6),
        "gradient_energy": round(grad_e, 6),
        "cyclic_energy": round(cyc_e, 6),
        "gradient_energy_ratio": round(grad_ratio, 6),
        "cyclic_curl_ratio": round(cyc_ratio, 6),
        "orthogonality_error": round(ortho_err, 12),
        "potentials": [round(float(x), 6) for x in phi],
        "grad_flows": [round(float(x), 6) for x in f_grad],
        "cyclic_flows": [round(float(x), 6) for x in f_cyclic],
        "is_cyclic_loop": is_cyclic,
    }


def compute_spectral_action_operators(
    node_ids: list[str],
    undirected_edges: list[tuple[int, int, float]],
    *,
    coord_scale: float = 135.0,
) -> dict[str, Any]:
    """Compute L_sym eigenpairs, Fiedler 3D coordinates (u2, u3, u4), and spectral perturbation signatures."""
    n = len(node_ids)
    if n == 0:
        return {
            "fiedler_value": 0.0,
            "coords": {},
            "perturbations": {},
        }

    adj = np.zeros((n, n), dtype=np.float64)
    for u, v, w in undirected_edges:
        if u != v and 0 <= u < n and 0 <= v < n:
            adj[u, v] += w
            adj[v, u] += w

    deg = adj.sum(axis=1)
    inv_sqrt_deg = np.where(deg > 1e-12, 1.0 / np.sqrt(np.maximum(deg, 1e-12)), 0.0)
    d_inv_sqrt = np.diag(inv_sqrt_deg)
    l_sym = np.eye(n, dtype=np.float64) - (d_inv_sqrt @ adj @ d_inv_sqrt)
    l_sym = 0.5 * (l_sym + l_sym.T)

    eigvals, eigvecs = np.linalg.eigh(l_sym)
    eigvals = np.clip(eigvals, 0.0, 2.0)

    # Fiedler value = smallest strictly positive eigenvalue (or eigvals[1] if n >= 2)
    positive = [float(ev) for ev in eigvals if ev > 1e-7]
    fiedler = positive[0] if positive else (float(eigvals[1]) if n >= 2 else 0.0)

    # Fiedler 3D spectral coordinates (u2, u3, u4) with graceful fallback for tiny graphs
    def _col(k: int) -> np.ndarray:
        if k < n:
            col = eigvecs[:, k].copy()
            mx = float(np.max(np.abs(col)))
            return (col / mx) * coord_scale if mx > 1e-9 else col
        return np.zeros(n, dtype=np.float64)

    xs = _col(1)
    ys = _col(2)
    zs = _col(3)

    # Fallback radial spread if all 3 coordinates collapse (e.g. disconnected 1-2 node graph)
    golden = 2.399963229728653
    coords: dict[str, tuple[float, float, float]] = {}
    for i, nid in enumerate(node_ids):
        x, y, z = float(xs[i]), float(ys[i]), float(zs[i])
        if abs(x) + abs(y) + abs(z) < 1e-4:
            r = 35.0 + 12.0 * math.sqrt(i + 1)
            x = r * math.cos(i * golden)
            y = ((i % 5) - 2) * 18.0
            z = r * math.sin(i * golden)
        coords[nid] = (round(x, 3), round(y, 3), round(z, 3))

    # First-order Rayleigh-Schrodinger spectral perturbation signature per node:
    # For node i with incident weight sum d_i, unit perturbation Delta L_i localized at i
    # shifts mode k proportionally to (u_k[i])^2 * (1 + d_i / max_d), binned into low/mid/high bands.
    low_mask = eigvals <= 0.4
    mid_mask = (eigvals > 0.4) & (eigvals <= 1.2)
    high_mask = eigvals > 1.2
    max_deg = float(np.max(deg)) if n > 0 and float(np.max(deg)) > 1e-9 else 1.0

    u_sq = eigvecs ** 2  # shape (n, n): row i, col k
    perturbations: dict[str, dict[str, float]] = {}
    for i, nid in enumerate(node_ids):
        scale = 1.0 + float(deg[i]) / max_deg
        d_low = float(u_sq[i, low_mask].sum()) * scale if np.any(low_mask) else 0.0
        d_mid = float(u_sq[i, mid_mask].sum()) * scale if np.any(mid_mask) else 0.0
        d_high = float(u_sq[i, high_mask].sum()) * scale if np.any(high_mask) else 0.0
        total = d_low + d_mid + d_high
        norm = total if total > 1e-12 else 1.0
        perturbations[nid] = {
            "delta_low": round(d_low / norm, 4),
            "delta_mid": round(d_mid / norm, 4),
            "delta_high": round(d_high / norm, 4),
            "operator_norm": round(total, 4),
        }

    return {
        "fiedler_value": round(fiedler, 6),
        "coords": coords,
        "perturbations": perturbations,
    }


def classify_cbf_margin(violation_probability: float) -> tuple[float, str, str]:
    """Compute Control Barrier Function safety margin h = 1 - p_violation, zone, and color."""
    h = max(0.0, min(1.0, 1.0 - float(violation_probability)))
    if h >= 0.7:
        return round(h, 4), "interior", "#00f0ff"
    if h >= 0.3:
        return round(h, 4), "boundary", "#f59e0b"
    return round(h, 4), "exterior", "#ef4444"


def build_action_manifold(
    db_path: Path | str,
    *,
    namespace: str = "agent:agy",
    limit: int = 250,
) -> dict[str, Any]:
    """Build the full Spectral-Causal Action Manifold over the live bitemporal ledger."""
    ledger = BitemporalLedger(db_path)
    now_ms = int(time.time() * 1000) + 10_000
    active = ledger.query_truth_gate(
        namespace,
        valid_time=now_ms,
        tx_time=now_ms,
        include_superseded_as_of_tx=False,
    )

    # Filter action-bearing SOP edges (tool invocations, file touches, repo ops)
    action_predicates = {"invokes_tool", "touches_file", "targets_repo", "belongs_to_repo", "operates_on_repo"}
    action_rows = [r for r in active if str(r["predicate"]) in action_predicates]
    if not action_rows:
        action_rows = list(active)
    action_rows = action_rows[:limit]

    # Aggregate directed flows f(u -> v) and undirected weights
    edge_flow_map: dict[tuple[str, str], dict[str, Any]] = {}
    node_set: list[str] = []
    node_idx: dict[str, int] = {}

    def _intern(nid: str) -> int:
        if nid not in node_idx:
            node_idx[nid] = len(node_set)
            node_set.append(nid)
        return node_idx[nid]

    for r in action_rows:
        s = str(r["subject_id"])
        o = str(r["object_id"])
        p = str(r["predicate"])
        if s == o:
            continue
        _intern(s)
        _intern(o)
        key = (s, o)
        entry = edge_flow_map.setdefault(
            key,
            {"source": s, "target": o, "predicate": p, "flow": 0.0, "fact_id": str(r["fact_id"])},
        )
        entry["flow"] += float(r.get("salience_score") or 1.0)

    directed_edges_idx: list[tuple[int, int]] = []
    undirected_edges_idx: list[tuple[int, int, float]] = []
    flows: list[float] = []
    edge_keys = list(edge_flow_map.keys())
    for key in edge_keys:
        entry = edge_flow_map[key]
        u, v = node_idx[entry["source"]], node_idx[entry["target"]]
        directed_edges_idx.append((u, v))
        undirected_edges_idx.append((u, v, float(entry["flow"])))
        flows.append(float(entry["flow"]))

    # 1. Combinatorial Hodge decomposition over action flows
    hodge = compute_hodge_decomposition(len(node_set), directed_edges_idx, flows)

    # 2. Spectral Laplacian eigenpairs, Fiedler 3D coordinates, & perturbation operators
    spectral = compute_spectral_action_operators(node_set, undirected_edges_idx)

    # 3. Control Barrier Function (CBF) evaluation via PathGovernanceEngine
    path_gov = PathGovernanceEngine()
    cbf_counts = {"interior": 0, "boundary": 0, "exterior": 0}
    node_cbf: dict[str, dict[str, Any]] = {}
    history: list[PathStep] = []

    for nid in node_set:
        action_name = nid.split(":", 1)[1] if nid.startswith("tool:") else "inspect_entity"
        target_name = nid.split(":", 1)[1] if ":" in nid else nid
        step = PathStep(action=action_name, target=target_name, scope=namespace)
        verdict = path_gov.evaluate(namespace, history[-12:], step)
        h_val, zone, color = classify_cbf_margin(verdict.violation_probability)
        cbf_counts[zone] += 1
        node_cbf[nid] = {
            "cbf_margin": h_val,
            "cbf_zone": zone,
            "color": color,
            "decision": verdict.decision,
            "path_policy_hash": verdict.path_policy_hash,
        }
        history.append(step)

    # Assemble 3D manifold nodes with exact Fiedler coordinates (x, y, z)
    nodes: list[dict[str, Any]] = []
    for i, nid in enumerate(node_set):
        x, y, z = spectral["coords"][nid]
        pert = spectral["perturbations"][nid]
        cbf = node_cbf[nid]
        category = (
            "action_operator" if nid.startswith("tool:") else
            "file_target" if nid.startswith("file:") else
            "repo_target" if nid.startswith("repo:") else
            "sop_entity"
        )
        nodes.append({
            "id": nid,
            "label": nid,
            "category": category,
            "color": cbf["color"],
            "x": x,
            "y": y,
            "z": z,
            "hodge_potential": hodge["potentials"][i],
            "cbf_margin": cbf["cbf_margin"],
            "cbf_zone": cbf["cbf_zone"],
            "spectral_perturbation": pert,
        })

    # Assemble directed flow edges annotated with Hodge gradient vs cyclic curl
    edges: list[dict[str, Any]] = []
    top_cyclic_loops: list[dict[str, Any]] = []
    for i, key in enumerate(edge_keys):
        entry = edge_flow_map[key]
        is_cyc = hodge["is_cyclic_loop"][i]
        grad_f = hodge["grad_flows"][i]
        cyc_f = hodge["cyclic_flows"][i]
        edge_obj = {
            "id": entry["fact_id"],
            "source": entry["source"],
            "target": entry["target"],
            "predicate": entry["predicate"],
            "layer": "action_manifold",
            "flow": round(float(entry["flow"]), 4),
            "grad_flow": grad_f,
            "cyclic_flow": cyc_f,
            "is_cyclic_loop": is_cyc,
            "color": "#f43f5e" if is_cyc else "#00ffa3",
        }
        edges.append(edge_obj)
        if is_cyc:
            top_cyclic_loops.append({
                "source": entry["source"],
                "target": entry["target"],
                "predicate": entry["predicate"],
                "cyclic_flow": cyc_f,
                "grad_flow": grad_f,
            })

    top_cyclic_loops.sort(key=lambda e: abs(float(e["cyclic_flow"])), reverse=True)

    # Summarize top action operators by spectral perturbation norm
    action_ops = [
        {
            "action_id": n["id"],
            "cbf_margin": n["cbf_margin"],
            "cbf_zone": n["cbf_zone"],
            "hodge_potential": n["hodge_potential"],
            **n["spectral_perturbation"],
        }
        for n in nodes
        if n["category"] == "action_operator"
    ]
    action_ops.sort(key=lambda a: float(a["operator_norm"]), reverse=True)

    return {
        "namespace": namespace,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "fiedler_value": spectral["fiedler_value"],
        "hodge_decomposition": {
            "total_energy": hodge["total_energy"],
            "gradient_energy": hodge["gradient_energy"],
            "cyclic_energy": hodge["cyclic_energy"],
            "gradient_energy_ratio": hodge["gradient_energy_ratio"],
            "cyclic_curl_ratio": hodge["cyclic_curl_ratio"],
            "orthogonality_error": hodge["orthogonality_error"],
            "cyclic_loop_edge_count": len(top_cyclic_loops),
        },
        "cbf_summary": cbf_counts,
        "top_cyclic_loops": top_cyclic_loops[:15],
        "action_operators": action_ops[:20],
        "nodes": nodes,
        "edges": edges,
    }
