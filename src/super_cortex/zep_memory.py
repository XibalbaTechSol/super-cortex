"""Zep / Graphiti-Aligned Temporal Knowledge Graph Memory Architecture (arXiv:2501.13956v1).

Implements the 3 hierarchical subgraphs over Super-Cortex's bitemporal SQLite ledger:
  1. Episode Subgraph (G_e): Raw agent episodes/turns with provenance links to extracted SOP entities.
  2. Semantic Entity Subgraph (G_s): SOP (Subject-Predicate-Object) entity nodes and temporal fact edges
     with automatic temporal edge invalidation on contradiction/supersession.
  3. Community Subgraph (G_c): Spectral entity clusters (via SpectralNeuroSymbolicEngine) with
     synthesized community summaries for global cross-session retrieval.

Hybrid Retrieval combines Cosine Similarity + BM25 Lexical Search + Breadth-First Graph Traversal
fused via Reciprocal Rank Fusion (RRF).
"""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

import numpy as np

from .bitemporal_store import BitemporalLedger
from .classifier import extract_triples
from .pii_redactor import DeterministicPiiPhiRedactor
from .sae_engine import TopKSparseAutoencoder, deterministic_text_embedding
from .spectral_reasoning import SpectralNeuroSymbolicEngine
from .tiered_vector import TieredVectorIndex

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class ZepTemporalMemory:
    """Three-subgraph bitemporal knowledge graph memory (arXiv:2501.13956v1) + SAE + Spectral GSP."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        embedding_dim: int = 64,
        sae_latent_dim: int = 256,
        sae_top_k: int = 8,
    ) -> None:
        self.db_path = Path(db_path)
        self.ledger = BitemporalLedger(self.db_path)
        self.vector_index = TieredVectorIndex(self.db_path)
        self.spectral = SpectralNeuroSymbolicEngine()
        self.sae = TopKSparseAutoencoder(input_dim=embedding_dim, latent_dim=sae_latent_dim, top_k=sae_top_k)
        self.redactor = DeterministicPiiPhiRedactor(master_salt=str(self.db_path).encode("utf-8"))
        self.embedding_dim = embedding_dim

    # -- Subgraph 1 & 2: Episode Ingestion + SOP Entity/Edge Extraction + Temporal Invalidation --

    def ingest_episode(
        self,
        namespace: str,
        *,
        episode_id: str,
        session_id: str,
        content: str,
        valid_time: int,
        tx_time: int,
        triples: list[dict[str, Any]] | None = None,
        actor_id: str = "agent:agy",
        invalidate_contradictions: bool = True,
    ) -> dict[str, Any]:
        """Ingest a raw episode into G_e, extract SOP edges into G_s, and invalidate superseded edges."""
        redacted = self.redactor.scrub(content, namespace=namespace)
        clean_text = redacted.scrubbed_text

        # 1. Episode Subgraph (G_e) node
        ep_fact = self.ledger.insert_fact(
            namespace=namespace,
            subject_id=f"session:{session_id}",
            predicate="has_episode",
            object_id=f"episode:{episode_id}",
            claim_data={
                "subgraph": "episode",
                "episode_id": episode_id,
                "session_id": session_id,
                "text": clean_text,
                "redaction_count": redacted.redaction_count,
            },
            valid_from=valid_time,
            tx_from=tx_time,
            extractor_version="zep-v3",
            source_doc_hash=redacted.redaction_digest,
            tier="EPISODIC",
            salience_score=0.65,
            actor_id=actor_id,
            purpose_tag="zep_episode_ingest",
        )
        ep_vec = deterministic_text_embedding(clean_text, dim=self.embedding_dim)
        self.vector_index.upsert_vector(namespace, ep_fact["fact_id"], ep_vec.tolist(), vector_version=1)

        # 2. Semantic Entity Subgraph (G_s): SOP Nodes & Temporal Edges
        extracted = triples if triples is not None else extract_triples(clean_text)
        sop_facts: list[dict[str, Any]] = []
        invalidated_ids: list[str] = []

        for idx, tr in enumerate(extracted):
            subj = str(tr.get("subject") or "").strip()
            pred = str(tr.get("predicate") or "").strip()
            obj = str(tr.get("object") or "").strip()
            if not (subj and pred and obj):
                continue

            # Temporal Edge Invalidation (Zep §3.2): if an active edge with same (subject, predicate)
            # and DIFFERENT object exists, supersede/invalidate the old edge!
            superseded_old = None
            if invalidate_contradictions:
                with self.ledger._get_conn() as conn:
                    old = conn.execute(
                        """SELECT fact_id, object_id FROM cortex_facts
                           WHERE namespace = ? AND status = 'ACTIVE'
                             AND subject_id = ? AND predicate = ? AND object_id != ?
                           ORDER BY tx_from DESC LIMIT 1""",
                        (namespace, subj, pred, obj),
                    ).fetchone()
                if old is not None:
                    superseded_old = str(old["fact_id"])

            claim_payload = {
                "subgraph": "semantic_sop",
                "episode_id": episode_id,
                "session_id": session_id,
                "subject": subj,
                "predicate": pred,
                "object": obj,
                "text": f"{subj} {pred} {obj}",
            }

            if superseded_old is not None:
                rec = self.ledger.supersede_fact(
                    namespace,
                    superseded_old,
                    claim_payload,
                    subject_id=subj,
                    predicate=pred,
                    object_id=obj,
                    valid_from=valid_time,
                    tx_time=tx_time + idx + 1,
                    actor_id=actor_id,
                    purpose_tag="zep_temporal_invalidation",
                )
                self.vector_index.record_supersede_tombstone(
                    namespace, superseded_old, obsolete_up_to_ver=1, tx_time=tx_time + idx + 1
                )
                invalidated_ids.append(superseded_old)
            else:
                from .crypto_v2 import compute_fact_id

                expected_fid = compute_fact_id(namespace, subj, pred, obj, valid_time, tx_time + idx + 1)
                existing_exact = self.ledger.get_fact(expected_fid)
                if existing_exact is not None:
                    with self.ledger._get_conn() as conn:
                        conn.execute(
                            "UPDATE cortex_fact_telemetry SET corroboration_count = corroboration_count + 1 WHERE fact_id = ?",
                            (expected_fid,),
                        )
                        conn.commit()
                    rec = existing_exact
                else:
                    rec = self.ledger.insert_fact(
                        namespace=namespace,
                        subject_id=subj,
                        predicate=pred,
                        object_id=obj,
                        claim_data=claim_payload,
                        valid_from=valid_time,
                        tx_from=tx_time + idx + 1,
                        extractor_version="zep-sop-v3",
                        source_doc_hash=redacted.redaction_digest,
                        tier="SEMANTIC",
                        salience_score=0.80,
                        actor_id=actor_id,
                        purpose_tag="zep_sop_edge",
                    )

            sop_vec = deterministic_text_embedding(f"{subj} {pred} {obj}", dim=self.embedding_dim)
            self.vector_index.upsert_vector(namespace, rec["fact_id"], sop_vec.tolist(), vector_version=1)
            sop_facts.append(rec)

        return {
            "episode_fact_id": ep_fact["fact_id"],
            "sop_edges_created": len(sop_facts),
            "sop_fact_ids": [f["fact_id"] for f in sop_facts],
            "invalidated_fact_ids": invalidated_ids,
            "redaction_count": redacted.redaction_count,
        }

    # -- Subgraph 3: Spectral Community Subgraph (G_c) + SAE + Spectral GSP Analysis ---------

    def build_spectral_communities_and_sae(
        self,
        namespace: str,
        *,
        valid_time: int,
        tx_time: int,
        train_epochs: int = 25,
    ) -> dict[str, Any]:
        """Construct G_c spectral communities, fit TopK SAE over SOP entities, and run Spectral GSP."""
        active = self.ledger.query_truth_gate(
            namespace, valid_time=valid_time, tx_time=tx_time, include_superseded_as_of_tx=False
        )
        sop_rows = [r for r in active if not str(r["subject_id"]).startswith("session:")]
        nodes: list[str] = []
        node_texts: dict[str, list[str]] = defaultdict(list)
        edges: list[tuple[str, str, float]] = []
        triples: list[tuple[str, str, str]] = []

        for r in sop_rows:
            s = str(r["subject_id"])
            p = str(r["predicate"])
            o = str(r["object_id"])
            nodes.extend([s, o])
            node_texts[s].append(f"{s} {p} {o}")
            node_texts[o].append(f"{s} {p} {o}")
            edges.append((s, o, max(0.1, float(r.get("salience_score") or 0.8))))
            triples.append((s, p, o))

        decomp = self.spectral.build_laplacian(nodes, edges)
        if not decomp.nodes:
            return {"node_count": 0, "edge_count": 0, "communities": {}, "sae_metrics": None}

        # Build dense entity signal matrix X (|V|, embedding_dim)
        X = np.vstack([
            deterministic_text_embedding(" ".join(node_texts[n]), dim=self.embedding_dim)
            for n in decomp.nodes
        ])

        # Fit TopK SAE (arXiv:2503.05613v3) on entity embeddings -> sparse latent signals Z (|V|, M)
        sae_metrics = self.sae.fit(X, epochs=train_epochs)
        Z_sparse = self.sae.encode(X)

        # Propagate sparse SAE features through Spectral GSP backbone (arXiv:2508.14923v1)
        gsp = self.spectral.band_selective_propagate(decomp, Z_sparse)
        grounded = self.spectral.ground_sop_predicates(decomp, gsp["H_spec"], triples[:50])
        communities = self.spectral.spectral_communities(decomp)

        # Group community summaries (G_c)
        comm_members: dict[int, list[str]] = defaultdict(list)
        for node, cid in communities.items():
            comm_members[cid].append(node)
        community_summaries = [
            {
                "community_id": cid,
                "member_count": len(members),
                "members_preview": sorted(members)[:8],
                "summary": f"Spectral Community #{cid} ({len(members)} SOP entities): {', '.join(sorted(members)[:5])}",
            }
            for cid, members in sorted(comm_members.items())
        ]

        entity_items = [{"id": n, "label": n, "text": " ".join(node_texts[n])[:180]} for n in decomp.nodes]
        feature_explanations = self.sae.explain_features(entity_items, X, top_features=8, top_examples_per_feature=3)

        # Mechanistic Interpretability Knowledge Extraction & Causal Ablation (arXiv:2611.08438v1)
        from .mechanistic_extractor import MechanisticKnowledgeExtractor

        mech = MechanisticKnowledgeExtractor(self.sae, self.spectral)
        mechanistic_report = mech.extract_mechanistic_knowledge(decomp, entity_items, top_circuits=8)

        return {
            "node_count": len(decomp.nodes),
            "edge_count": len(edges),
            "fiedler_value": decomp.fiedler_value,
            "spectral_gap": decomp.spectral_gap,
            "band_attention": gsp["band_attention"],
            "band_energies": gsp["band_energies"],
            "parseval_input_energy": gsp["parseval_input_energy"],
            "parseval_spectral_energy": gsp["parseval_spectral_energy"],
            "communities": community_summaries,
            "grounded_triples_count": sum(1 for g in grounded if g["grounded"]),
            "grounded_triples_sample": grounded[:10],
            "sae_metrics": {
                "input_dim": sae_metrics.input_dim,
                "latent_dim": sae_metrics.latent_dim,
                "top_k": sae_metrics.top_k,
                "mean_l0": sae_metrics.mean_l0,
                "mse": sae_metrics.mse,
                "explained_variance_r2": sae_metrics.explained_variance_r2,
                "dead_feature_ratio": sae_metrics.dead_feature_ratio,
                "active_features": sae_metrics.active_features,
            },
            "sae_feature_explanations": feature_explanations,
            "mechanistic_extraction": mechanistic_report,
        }

    # -- Zep Hybrid Retrieval: Cosine + BM25 + BFS Graph Traversal fused via RRF -------------

    def hybrid_search(
        self,
        namespace: str,
        query: str,
        *,
        valid_time: int,
        tx_time: int,
        top_k: int = 10,
        rrf_k: int = 60,
    ) -> dict[str, Any]:
        """Zep/Graphiti Hybrid Search: Cosine + BM25 + BFS Graph Traversal fused via RRF."""
        active = self.ledger.query_truth_gate(
            namespace, valid_time=valid_time, tx_time=tx_time, include_superseded_as_of_tx=False
        )
        if not active:
            return {"query": query, "results": [], "candidate_count": 0}

        by_id = {str(r["fact_id"]): r for r in active}
        candidate_ids = set(by_id.keys())

        # 1. Cosine Semantic Ranking (via churn-safe TieredVectorIndex)
        q_vec = deterministic_text_embedding(query, dim=self.embedding_dim)
        cos_hits = self.vector_index.search(namespace, q_vec.tolist(), candidate_fact_ids=candidate_ids, top_k=len(candidate_ids))
        cos_rank = {fid: rank + 1 for rank, (fid, _) in enumerate(cos_hits)}

        # 2. BM25 Lexical Ranking
        q_tokens = _TOKEN_RE.findall(query.lower())
        doc_tokens: dict[str, list[str]] = {}
        df: dict[str, int] = defaultdict(int)
        for fid, row in by_id.items():
            txt = f"{row['subject_id']} {row['predicate']} {row['object_id']} {row.get('claim_json') or ''}".lower()
            toks = _TOKEN_RE.findall(txt)
            doc_tokens[fid] = toks
            for t in set(toks):
                df[t] += 1

        N = len(by_id)
        avgdl = sum(len(t) for t in doc_tokens.values()) / max(1.0, float(N))
        k1, b = 1.5, 0.75
        bm25_scores: list[tuple[str, float]] = []
        for fid, toks in doc_tokens.items():
            dl = len(toks)
            tf_map: dict[str, int] = defaultdict(int)
            for t in toks:
                tf_map[t] += 1
            score = 0.0
            for qt in q_tokens:
                if qt not in tf_map:
                    continue
                idf = math.log(1.0 + (N - df[qt] + 0.5) / (df[qt] + 0.5))
                tf = tf_map[qt]
                score += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / max(1.0, avgdl)))
            bm25_scores.append((fid, score))
        bm25_scores.sort(key=lambda x: (-x[1], x[0]))
        bm25_rank = {fid: rank + 1 for rank, (fid, sc) in enumerate(bm25_scores) if sc > 0.0}

        # 3. Breadth-First Search (BFS) over SOP Entity Graph seeded from top-3 BM25/Cosine hits
        adj: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for fid, row in by_id.items():
            s, o = str(row["subject_id"]), str(row["object_id"])
            adj[s].append((o, fid))
            adj[o].append((s, fid))

        seed_fids = [fid for fid, _ in bm25_scores[:3] if fid in by_id] or [fid for fid, _ in cos_hits[:3]]
        bfs_dist: dict[str, int] = {}
        queue: deque[tuple[str, int]] = deque()
        for sf in seed_fids:
            bfs_dist[sf] = 0
            row = by_id[sf]
            queue.append((str(row["subject_id"]), 1))
            queue.append((str(row["object_id"]), 1))
        visited_nodes: set[str] = set()
        while queue:
            node, dist = queue.popleft()
            if dist > 2 or node in visited_nodes:
                continue
            visited_nodes.add(node)
            for nbr, edge_fid in adj.get(node, []):
                if edge_fid not in bfs_dist or dist < bfs_dist[edge_fid]:
                    bfs_dist[edge_fid] = dist
                if nbr not in visited_nodes:
                    queue.append((nbr, dist + 1))

        bfs_ordered = sorted(bfs_dist.items(), key=lambda x: (x[1], x[0]))
        bfs_rank = {fid: rank + 1 for rank, (fid, _) in enumerate(bfs_ordered)}

        # 4. Reciprocal Rank Fusion (RRF)
        fused: list[tuple[float, str, dict[str, Any]]] = []
        for fid, row in by_id.items():
            rrf = 0.0
            if fid in cos_rank:
                rrf += 1.0 / (rrf_k + cos_rank[fid])
            if fid in bm25_rank:
                rrf += 1.0 / (rrf_k + bm25_rank[fid])
            if fid in bfs_rank:
                rrf += 1.0 / (rrf_k + bfs_rank[fid])
            if rrf > 0.0:
                enriched = dict(row)
                enriched["rrf_score"] = round(rrf, 6)
                enriched["ranks"] = {
                    "cosine": cos_rank.get(fid),
                    "bm25": bm25_rank.get(fid),
                    "bfs": bfs_rank.get(fid),
                }
                fused.append((rrf, fid, enriched))

        fused.sort(key=lambda x: (-x[0], x[1]))
        top_results = [item[2] for item in fused[:top_k]]
        if top_results:
            self.ledger.touch_telemetry([str(r["fact_id"]) for r in top_results], accessed_at=tx_time)

        return {
            "query": query,
            "namespace": namespace,
            "candidate_count": len(active),
            "results": top_results,
        }
