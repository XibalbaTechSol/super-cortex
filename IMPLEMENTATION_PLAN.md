# Super-Cortex Implementation Plan & Roadmap

## Overview

This document tracks completed architectural milestones and upcoming development phases for Super-Cortex (`super-cortex`), consolidating legacy roadmaps into a single source of truth.

---

## Completed Milestones

### Phase 1: Standalone Architecture & Daemon Removal [MERGED - PR #211]
- [x] Implemented native in-process `LocalCortexClient` backed by `ProvenanceStore`.
- [x] Decoupled external Supermemory daemon (`:6767`) requirement; Super-Cortex runs 100% standalone.
- [x] 241/241 pytest test suite passing cleanly.

### Phase 2: Neuro-Symbolic 5-Paper Pipeline [MERGED - PRs #218–#222]
- [x] **Zep / Graphiti Bitemporal SOP Engine**: Temporal contradiction detection and edge superseding.
- [x] **TopK Sparse Autoencoder (SAE)**: Overcomplete sparse latent projections with unit-norm decoder atoms.
- [x] **Spectral Graph Signal Processing (GSP)**: Graph Laplacian decomposition and Fiedler community detection.
- [x] **Mechanistic Interpretability**: Zero-ablation causal indirect effect (CIE) attribution.
- [x] **Policies on Paths (POP)**: Path gating (`ALLOW`, `ESCALATE`, `BLOCK`) and legal hold management (POP-003).

### Phase 3: Zero-CDN 3D Graph Studio (:4174) [MERGED - PRs #208–#210, #222]
- [x] Six switchable 3D graph lenses: SOP, GSP, SAE, Paths, Action Manifold, and Union.
- [x] Researcher UX: Auto-labeled SAE features, 3D hover highlight, right-docked audit panel, and interactive Edge Style Legend.
- [x] Export capabilities: Reproducible audit export in JSON and CSV formats.
- [x] Plain/Tech vocabulary switcher and Domain Lens Picker (Medical Research, Software Engineering, Quantitative Finance).

### Phase 4: Identity & Security Hardening [MERGED - PRs #219, #229]
- [x] Unified Auth0 shared tenant (`dev-17fzdbemoh2eupfy.us.auth0.com`) with multi-audience support and clean session logout.
- [x] Non-forgeable ZKP attestation tags and fail-closed path gating.
- [x] Scope-isolated workflow snapshots and deterministic PII/PHI redactor.

---

## Active & Upcoming Roadmap

### Phase 5: Autonomous Model-Agnostic Extraction [IN PROGRESS]
- [ ] Implement self-guided background extraction worker allowing connected agents (AGY, Claude, Hermes) to claim pending raw notes without token costs on the server.
- [ ] Verbatim quotation enforcement: automated rejection of extracted memories lacking direct textual anchors.
- [ ] Integration with `IntegritySDK` telemetry pipeline for automatic memory anchoring on Base L2.

### Phase 6: Sub-50ms Graph Query Optimization [PLANNED]
- [ ] MongoDB query/index optimization (compound indexes, projection trimming) — replaces the former SQLite/FTS5 item; the SQLite stores were deleted in the 2026-12 cutover and MongoDB Atlas is the only backend.
- [ ] In-memory sparse matrix caching for spectral graph decompositions.
- [ ] Multi-tenant scope partitioning for institutional clusters.

### Consolidation follow-up
- [ ] Fold `docs/design/engine-principals.md` into this plan and `SPECIFICATION.md` once `feat/engine-principals` lands, then archive the design doc.
