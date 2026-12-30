# Super-Cortex (`super-cortex`)

[![CI](https://github.com/XibalbaTechSol/super-cortex/actions/workflows/ci.yml/badge.svg)](https://github.com/XibalbaTechSol/super-cortex/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

High-performance, cryptographic bitemporal Knowledge Graph memory engine, **Five-Paper Neuro-Symbolic Reasoning Core (v3)**, **Spectral-Causal Action Operator Manifold**, zero-CDN 3D neural manifold visualizer, and Model Context Protocol (MCP) server for the Xibalba ecosystem. By default it runs **native/in-process** (`native_local`): `LocalCortexClient` over the on-disk provenance store, with no external daemon or URL required. Optionally, setting `SUPERMEMORY_URL` (or `SUPER_CORTEX_ENGINE_MODE=external_http`) switches to an HTTP backend — the **SuperCortex engine** (`super_cortex.engine`, see [docs/ENGINE.md](docs/ENGINE.md)) or Supermemory Local, which serve the same HTTP API.

> **Bring your own model.** Learning memories from raw notes needs an LLM. Super-Cortex lets the agent you already run do it: your session claims pending documents, extracts memories with its own model, and submits them, so extraction costs nothing extra. Every memory must quote its source verbatim or it is rejected. See [Bring your own model](#bring-your-own-model-session-extraction).

---

> **Ecosystem authority:** cross-product boundaries (what Super-Cortex must and must not be) are defined in [integrity-core's ecosystem authority](https://github.com/XibalbaTechSol/integrity-core/blob/main/docs/ecosystem/ECOSYSTEM.md). This repo's `docs/` cover Super-Cortex-local design only and do not redefine cross-product authority.

## Quick start for developers

Prerequisites: Python 3.12+ with [uv](https://docs.astral.sh/uv/), and MongoDB Atlas (`MONGODB_URI` — the only storage backend; see [docs/MONGODB_DEPLOYMENT.md](docs/MONGODB_DEPLOYMENT.md)).

```bash
git clone https://github.com/XibalbaTechSol/super-cortex.git
cd super-cortex
make setup      # uv sync
make test       # uv run pytest -q
make doctor     # verify backend connectivity and chain integrity
make viewer     # 3D Studio UI on http://127.0.0.1:4174
```

Full guide: [Quickstart](#quickstart) below · Spec: [SPECIFICATION.md](SPECIFICATION.md) · Plan: [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) · Contributing: [CONTRIBUTING.md](CONTRIBUTING.md) · Security: [SECURITY.md](SECURITY.md)

## Abstract

Super-Cortex is the memory and evidence plane for AI agents in the Integrity
ecosystem: a cryptographic bitemporal knowledge-graph engine that ingests agent
traces and documents, extracts provenance-bound memories that must quote their
source verbatim, and serves them over MCP/REST and a 3D studio — by default
in-process (`native_local`) against MongoDB, with extraction powered by your
own agent's model (bring-your-own-model). It stores, indexes, and serves
replay; it is never a second verifier — AIS and verification authority remain
with the integrity-core oracle.

## Identity (Three Tiers)

Super-Cortex is the memory/evidence plane inside a three-tier identity stack
it does not own and never overrides:

1. **Sovereign identity** — Integrity DID + `XibalbaAgentRegistry` (integrity-core):
   the source of truth for who an agent is.
2. **Confined actor** — policy-confined `SovereignAgent` execution behind BCC
   gating: where custody, spend limits, and execution policy are enforced.
3. **Public passport** — canonical ERC-8004 record: discovery, `agentWallet`,
   reputation portability. Cortex records this DID/`agent_did` on every memory
   and provenance event, ingests OTEL spans as typed evidence, and returns
   hash-chained, signed receipts — memory with attribution, never anonymous
   state. (Verification *strength* tiers/AIS ceilings are a separate axis,
   documented in integrity-core's identity-ceiling wiki concept.)

## Features

### Implemented (complete)

- **Standalone native engine (Phase 1):** in-process `LocalCortexClient` over
  the provenance store; no external daemon required. MongoDB Atlas is the only
  storage backend (SQLite deleted in the 2026-12 cutover; see
  `docs/MONGODB_DEPLOYMENT.md`).
- **Neuro-symbolic five-paper pipeline (Phase 2):** bitemporal SOP graph with
  temporal contradiction invalidation (Zep/Graphiti), TopK sparse autoencoders,
  spectral graph signal processing (Fiedler communities, rule grounding),
  mechanistic-interpretability circuit attribution, and Policies-on-Paths
  gating (`ALLOW` / `ESCALATE` / `BLOCK` + hash).
- **3D Studio (Phase 3):** six switchable graph lenses, audit panel, JSON/CSV
  audit export, plain/tech vocabulary and domain-lens pickers.
- **Identity & security hardening (Phase 4):** shared Auth0 tenant
  (`dev-17fzdbemoh2eupfy.us.auth0.com`) with multi-audience support, fail-closed
  path gating, scope-isolated snapshots, deterministic PII/PHI redactor.
- **MCP server + session extraction:** traces from AGY/Claude/Hermes/Codex via
  MCP/CLI/watcher with redact-before-commit; connected agents extract memories
  with their own model subject to verbatim-quote enforcement (see
  [Bring your own model](#bring-your-own-model-session-extraction)).

### In progress

- **Phase 5 — Autonomous model-agnostic extraction:** self-guided background
  worker for claiming pending notes, automated verbatim-quote rejection, and
  IntegritySDK telemetry anchoring on Base L2 (see `IMPLEMENTATION_PLAN.md`).

### Planned

- [ ] Phase 6: MongoDB query/index optimization, in-memory sparse-matrix
  caching, multi-tenant scope partitioning.
- [ ] Fold `docs/design/engine-principals.md` into spec/plan once
  `feat/engine-principals` lands.

## Configuration

Key environment variables (full guide: `docs/MONGODB_DEPLOYMENT.md`,
`docs/ENGINE.md`):

| Variable | Purpose |
|---|---|
| `MONGODB_URI` | **Required** — MongoDB Atlas connection string; the process refuses to start without it |
| `MONGODB_DB_NAME` | Database name (default `super_cortex`) |
| `CORTEX_TENANT_ID` / `CORTEX_NAMESPACES` / `CORTEX_DEFAULT_NAMESPACE` | Tenant identity this install writes as |
| `SUPERMEMORY_URL` / `SUPERMEMORY_API_KEY` | Optional HTTP backend (SuperCortex engine or Supermemory Local) |
| `SUPER_CORTEX_ENGINE_MODE=external_http` | Switch from native in-process to the HTTP engine backend |

## Architecture Overview (v3 Unified Five-Paper Pipeline)

Super-Cortex v3 unifies five research architectures over a **bitemporal Subject–Predicate–Object (SOP) Knowledge Graph** anchored to a **256-bit Sparse Merkle Tree (StateSMT)** and an append-only SHA-256 event log:

```mermaid
flowchart LR
    subgraph Ingest["1. Trace & Document Ingestion"]
        T1["Agent Traces<br/>(AGY / Claude / Hermes / Codex)"]
        T2["Web Clipper, CLI & Watcher"]
        RED["PII / PHI & Secret Redactor<br/>(Salted HMAC Pseudonyms)"]
        T1 --> RED
        T2 --> RED
    end

    subgraph Extraction["2. Five-Paper Neuro-Symbolic Core"]
        ZEP["Zep / Graphiti (2501.13956v1)<br/>Episode G_e → Bitemporal SOP G_s<br/>Temporal Contradiction Invalidation"]
        SAE["TopK SAE (2503.05613v3)<br/>64-D → 256-D Overcomplete Sparse Latents<br/>Unit-Norm Decoder Atoms"]
        GSP["Spectral GSP (2508.14923v1)<br/>L_sym = UΛUᵀ · Low / Mid / High Bands<br/>Fiedler Communities & Rule Grounding"]
        MECH["Mechanistic Interp (2611.08438v1)<br/>Zero-Ablation Causal Indirect Effect (CIE)<br/>Attributed Circuit SOP Edges"]
        POP["Policies on Paths (2603.16586v1)<br/>π(agent, P_0:t, a_t+1, S_org)<br/>ALLOW / ESCALATE / BLOCK + Hash"]
        RED --> ZEP
        RED --> POP
        ZEP --> SAE --> GSP --> MECH
    end

    subgraph Ledger["3. Cryptographic Dual-Plane Storage"]
        SM["Native LocalCortexClient (default, lexical search)<br/>or optional Engine/Supermemory HTTP backend (FTS5 + vector)"]
        DB["Provenance Ledger (MongoDB Atlas)<br/>Bitemporal Facts · SHA-256 Chain · 256-bit StateSMT"]
        MECH --> DB
        POP --> DB
        ZEP --> SM
    end

    subgraph Studio["4. Zero-CDN Offline Studio (:4174)"]
        LENS["6 Switchable 3D Graph Lenses<br/>SOP · GSP · SAE · Paths · Action Manifold · Union"]
        DB --> LENS
        SM --> LENS
    end
```

---

## Super-Cortex v3: Research Foundations & Implemented Engines

| Pillar | Reference | Core Mathematical Mechanism | Module |
|---|---|---|---|
| **1. Bitemporal SOP Graph** | [Zep / Graphiti (`arXiv:2501.13956v1`)](https://arxiv.org/abs/2501.13956v1) | Hierarchical 3-subgraph synthesis ($\mathcal{G}_e, \mathcal{G}_s, \mathcal{G}_c$), bitemporal intervals $(t_{\text{valid}}, t_{\text{invalid}}, t'_{\text{tx\_from}}, t'_{\text{tx\_to}})$, temporal contradiction invalidation, and hybrid Cosine + BM25 + BFS + RRF search. | [zep_memory.py](src/super_cortex/zep_memory.py) |
| **2. Sparse Feature Disentanglement** | [SAE Survey (`arXiv:2503.05613v3`)](https://arxiv.org/abs/2503.05613v3) | Overcomplete TopK Sparse Autoencoder $z = \text{TopK}(\text{ReLU}(W_{\text{enc}}(x - b_{\text{dec}}) + b_{\text{enc}}), k)$ with unit-norm decoder atoms, $L_0$/MSE/$R^2$/dead-feature telemetry, and input-based feature explanations. | [sae_engine.py](src/super_cortex/sae_engine.py) |
| **3. Spectral Graph Signal Processing** | [Spectral Neuro-Symbolic GSP (`arXiv:2508.14923v1`)](https://arxiv.org/abs/2508.14923v1) | Symmetric normalized Laplacian $L_{\text{sym}} = I - D^{-1/2} A D^{-1/2} = U\Lambda U^\top$, Parseval-preserving Graph Fourier Transform, Band-Selective Spectral Attention (Low/Mid/High), Fiedler communities, and Spectral Rule Grounding. | [spectral_reasoning.py](src/super_cortex/spectral_reasoning.py) |
| **4. Trajectory Governance** | [Policies on Paths (`arXiv:2603.16586v1`)](https://arxiv.org/abs/2603.16586v1) | Path-dependent runtime policy evaluator $\pi(\text{agent}, P_{0:t}, a_{t+1}, S_{\text{org}}) \to (p_{\text{violation}}, \{\text{ALLOW, ESCALATE, BLOCK}\})$ with deterministic `path_policy_hash` anchoring. | [path_governance.py](src/super_cortex/path_governance.py) |
| **5. Causal Circuit Extraction** | [Mechanistic Interp (`arXiv:2611.08438v1`)](https://arxiv.org/abs/2611.08438v1) | Zero-ablation knock-out inside the Spectral GSP backbone measuring Causal Indirect Effect $\text{CIE} = \|H_{\text{spec}} - H_{\text{spec}}^{\text{ablated}}\|_2 / \|H_{\text{spec}}\|_2$; only causally verified circuits are promoted into `activates_mechanistic_feature` triples. | [mechanistic_extractor.py](src/super_cortex/mechanistic_extractor.py) |
| **6. Action Operator Manifold** | Spectral-Causal CBF + Combinatorial Hodge | Models actions as Laplacian perturbation operators $\delta\lambda_k(a) = u_k^\top (\Delta L_a) u_k$, decomposes directed action flows via exact **Hodge decomposition** ($f = f_{\text{grad}} + f_{\text{cyclic}}$), and colors nodes by **Control Barrier Function (CBF)** safety margin $h = 1 - p_{\text{violation}}$ in Fiedler 3D coordinates $(u_2, u_3, u_4)$. | [action_manifold.py](src/super_cortex/action_manifold.py) |

---

## Spectral-Causal Action Operator Manifold (Hodge + CBF)

Instead of representing an agent's action space as a flat discrete enum of tool strings, Super-Cortex models actions geometrically on the knowledge graph:

```mermaid
flowchart TD
    FLOW["Directed Action Flow 1-Cochain f ∈ ℝ^|E|<br/>(invokes_tool · touches_file · operates_on_repo)"]

    subgraph Hodge["Combinatorial Hodge Decomposition (L0 = B1 B1ᵀ)"]
        POT["Least-Squares Potential<br/>φ = L0⁺ B1 f"]
        GRAD["Gradient Flow f_grad = B1ᵀ φ<br/>(Net Goal Progress — Emerald)"]
        CURL["Cyclic / Curl Flow f_cyclic = f − f_grad<br/>(Retry Thrashing Loops — Crimson)"]
        ORTHO["Exact L2 Orthogonality<br/>⟨f_grad, f_cyclic⟩ = 0"]
        POT --> GRAD
        POT --> CURL
        GRAD --- ORTHO --- CURL
    end

    subgraph Spectral["Laplacian Operator & Fiedler Geometry"]
        LSYM["Normalized Laplacian L_sym = UΛUᵀ"]
        FIED["Fiedler 3D Spectral Coordinates<br/>(u2, u3, u4) ∈ ℝ³"]
        PERT["Rayleigh–Schrödinger Perturbation<br/>(δλ_low, δλ_mid, δλ_high)"]
        LSYM --> FIED
        LSYM --> PERT
    end

    subgraph CBF["Control Barrier Function Cone A_safe(P_0:t)"]
        MARGIN["Safety Margin h(x_t, P_0:t) = 1 − p_violation"]
        INT["Interior (h ≥ 0.7) → ALLOW (Cyan)"]
        BND["Boundary (0.3 ≤ h < 0.7) → ESCALATE (Amber)"]
        EXT["Exterior (h < 0.3) → BLOCK (Crimson)"]
        MARGIN --> INT
        MARGIN --> BND
        MARGIN --> EXT
    end

    FLOW --> POT
    FLOW --> LSYM
    FLOW --> MARGIN
    FIED --> VIEW["3D Action Manifold Lens<br/>GET /api/v3/action-manifold"]
    CURL --> VIEW
    INT --> VIEW
    BND --> VIEW
    EXT --> VIEW
```

---

## 6 Switchable Analytical Graph Lenses (Zero-Text Icon Console)

Viewing all strata simultaneously creates visual hairballs. Super-Cortex Studio (`http://127.0.0.1:4174`) provides an **icon-only, zero-CDN 3D Graph Console** with vendored `Material Symbols Outlined` and 6 switchable analytical lenses via `GET /api/v3/graph/lens?lens=<id>`:

```mermaid
flowchart LR
    DB[("Bitemporal SOP Ledger<br/>+ 256-bit StateSMT")] --> API["GET /api/v3/graph/lens"]
    API --> L1["hub · zep_sop<br/>Bitemporal SOP Entities"]
    API --> L2["waves · spectral_gsp<br/>Fiedler Communities & Band Energy"]
    API --> L3["neurology · sae_mechanistic<br/>TopK SAE Features & CIE Circuits"]
    API --> L4["policy · path_governance<br/>Trajectory ALLOW/ESCALATE/BLOCK"]
    API --> L5["alt_route · action_manifold<br/>Fiedler 3D + Hodge Loops + CBF"]
    API --> L6["layers · union<br/>Full Multi-Strata Overlay"]
    L1 & L2 & L3 & L4 & L5 & L6 --> WEBGL["Three.js WebGL Manifold<br/>(Vendored Local Assets · 0 CDN Requests)"]
```

### v3 REST Endpoints
- `POST /api/v3/zep/search` — Bitemporal hybrid Cosine + BM25 + BFS + RRF search
- `GET /api/v3/spectral/reason?namespace=agent:agy` — Full Spectral GSP + TopK SAE + Mechanistic Causal Ablation report
- `POST /api/v3/governance/evaluate-path` — Deterministic Policies-on-Paths runtime verdict & `path_policy_hash`
- `GET /api/v3/graph/lens?lens=<id>&namespace=agent:agy` — Focused projection for any of the 6 analytical lenses
- `GET /api/v3/action-manifold?namespace=agent:agy` — Action Operator Manifold with Hodge decomposition, cyclic loop flags, and CBF margins

---

## Repository Directory Structure

```
super-cortex/
├── src/super_cortex/          # Core memory engine, v3 neuro-symbolic stack, REST & MCP APIs
│   ├── engine/                # SuperCortex backend (chunking, embedder, dreaming, storage)
│   ├── retrieval_eval/        # Retrieval benchmarking, metrics, and dataset runners
│   ├── zep_memory.py          # Paper 1: Zep / Graphiti bitemporal 3-subgraph memory & hybrid search
│   ├── sae_engine.py          # Paper 2: Overcomplete TopK Sparse Autoencoder & feature explanations
│   ├── spectral_reasoning.py  # Paper 3: Spectral GSP Laplacian, Chebyshev filters, & rule grounding
│   ├── path_governance.py     # Paper 4: Policies-on-Paths trajectory evaluator & policy hash
│   ├── mechanistic_extractor.py # Paper 5: Zero-ablation CIE causal circuit extractor
│   ├── action_manifold.py     # Spectral-Causal Action Operator Manifold (Hodge + CBF + Fiedler)
│   ├── graph_lenses.py        # 6 switchable analytical graph lens projection engine
│   ├── api.py                 # Starlette HTTP service & WebSocket delta streaming endpoints
│   ├── server.py              # Model Context Protocol (MCP) tool registrations & handlers
│   └── agent0_bridge.py       # Agent0 / ERC-8004 public passport bridge
├── viewer/                    # Zero-CDN offline Studio 3D neural manifold & landing page
│   ├── index.html             # Three.js WebGL manifold, icon-only 3D console, & landing page
│   ├── clipper.html           # Web clipper bookmarklet popup interface
│   └── vendor/                # Air-gapped local assets (Three.js, Tailwind, Material Symbols woff2)
├── extension/                 # Chromium Manifest V3 browser extension source
├── deploy/                    # Cloud deployment configurations (Render, Docker)
├── docs/                      # Architecture & engineering specifications
├── notebooks/                 # Spectral analysis & trajectory analytics notebooks
├── scripts/                   # Utility, AGY trace ingestion, and database seed scripts
└── tests/                     # Full pytest validation suite
```

---

## Core Invariants

1. **Zero-Inference Latency & Determinism**:
   - Extraction of epistemic classes, PARA categories, and Subject-Object-Predicate (SOP) relational propositions is accomplished via deterministic regex and grammars—zero external LLM API cost, zero network latency, and zero model hallucinations.
2. **Cryptographic Provenance Hash-Chains**:
   - Append-only tamper-evident event history where every state transition (`remember`, `contradict`, `supersede`, `forget`, `link_entities`) is chained via SHA-256 (`prior_hash -> event_hash`).
3. **Session-Level Merkle Roots & Turn Proofs**:
   - Multi-turn agent interaction turns are hashed and committed into domain-separated Merkle trees (`memory_session_merkle_root`), producing verifiable cryptographic inclusion proofs (`.cortex.proof`).
4. **Bitemporal Knowledge Tracking**:
   - Distinct separation between event assertion time (`created_at`) and domain truth validity (`valid_from`, `valid_until`, `is_currently_valid`, `superseded_by`).
5. **Graph Laplacian Spectral Math**:
   - Continuous computation of the normalized graph Laplacian spectrum ($\lambda_0..\lambda_4$), algebraic connectivity ($\lambda_2$), and Fiedler vector graph partitioning.
6. **Agent Scopes & ABAC Enclaves**:
   - Multi-agent isolation preventing cross-agent memory contamination between private agent enclaves (`agent:claude`, `agent:xibalba`, `agent:hermes`) and the shared knowledge fabric.

---

## Quickstart

### Prerequisites
- Python 3.12+ with `uv`
- MongoDB Atlas is the only backend: set `MONGODB_URI` (see [docs/MONGODB_DEPLOYMENT.md](docs/MONGODB_DEPLOYMENT.md)); `native_local` mode then runs in-process against MongoDB. Optional HTTP backend: set `SUPERMEMORY_URL` + `SUPERMEMORY_API_KEY` to point at the SuperCortex engine ([docs/ENGINE.md](docs/ENGINE.md), `127.0.0.1:6768`) or Supermemory Local (`127.0.0.1:6767`); session extraction requires this HTTP backend.

### Diagnostic Doctor
Verify daemon connectivity, API key authorization, and database chain integrity:
```bash
uv run super-cortex doctor
```

### Prompt-Ready Context Injection (<5ms)
Output zero-inference prompt markdown for direct injection into system prompts:
```bash
# Print markdown context block for shared scope
uv run super-cortex context --scope shared

# Pipe directly into agent or llm CLI
uv run super-cortex context --scope agent:claude | claude -p "Answer based on context"

# Output structured JSON
uv run super-cortex context --scope shared --format json
```

### Direct Ingestion (CLI)
Ingest web pages, local documentation, or markdown files into the configured memory backend (native local by default) and the provenance ledger:
```bash
# Ingest local file
uv run super-cortex ingest ~/Documents/Notes/spec.md --scope shared

# Ingest and scrape web documentation
uv run super-cortex ingest https://docs.anthropic.com/en/docs/overview --scope shared
```

### Directory Auto-Watcher Daemon
Continuously monitor a directory for new or modified markdown, text, or JSON files and index them into memory automatically:
```bash
uv run super-cortex watch ~/Documents/Notes/ --scope shared --interval 2.0
```

### Launching the Studio Web Interface
Start the full 9-view 3D Neural Graph Manifold Studio:
```bash
uv run super-cortex viewer --port 4174
```
Open [http://127.0.0.1:4174](http://127.0.0.1:4174) in your browser.

---

## Bring Your Own Model: Session Extraction

Raw documents become learned memories through extraction, which needs an LLM. Instead of the engine calling a hosted model, the agent session you are already running can do the work on its own inference, at no extra cost.

1. **Claim**: the engine leases up to 10 pending documents (15 minutes) and returns the extractor instructions, the prompt (documents `D1..Dn`, related memories `M1..Mn`) and the JSON schema.
2. **Extract**: your model writes short memories, each with a quote copied from its document, a `kind` and a `certainty`.
3. **Submit**: the engine keeps a memory only if its quote is found in the document. It rejects anything that looks like a secret, merges near-duplicates, supersedes stale facts, and applies the certainty floors. Each memory records `generator: session:<model>`.

From any MCP agent (Claude Code, Codex, Antigravity, Cursor, Hermes):

```text
memory_extraction_claim(namespace?, limit?)    -> claimId, instructions, prompt, responseSchema
memory_extraction_submit(claim_id, documents, model?)
memory_extraction_release(claim_id)            # give it back unfinished
```

From the command line, with any agent CLI that reads a prompt on stdin:

```bash
uv run super-cortex extract run --with "claude -p"          # loop until the queue is empty
uv run super-cortex extract run --with "codex exec" -n shared --max-claims 5

# or by hand
uv run super-cortex extract claim --prompt > prompt.txt     # claimId is printed to stderr
uv run super-cortex extract submit <claimId> answer.json --model my-model
```

Namespaces whose policy is `dreaming: off` are never handed to any model. Session extraction needs the SuperCortex engine backend ([docs/ENGINE.md](docs/ENGINE.md#bring-your-own-model-session-extraction)); the background Gemini worker can run alongside it, and the two never extract the same documents.

---

## 1-Click Browser Web Clipper

Super-Cortex provides a zero-install browser bookmarklet for 1-click ingestion of web articles, documentation, and GitHub repos.

1. Open [http://127.0.0.1:4174/clipper.html](http://127.0.0.1:4174/clipper.html) in your browser.
2. Drag the cyan **`⚡ Clip to Super-Cortex`** button to your browser's Bookmarks Bar.
3. On any webpage, click the bookmarklet to scrape, extract epistemic rules, and anchor it into Super-Cortex.

---

## Data Science, Graph ML & Reasoning Trajectory Hub

Super-Cortex provides native data science export capabilities (NetworkX/Polars/Pandas/PyG objects require those optional packages; otherwise dict/spec forms are returned), graph theory quantitative analytics, and AI reasoning trajectory dataset hubs. See [docs/DATA_SCIENCE.md](docs/DATA_SCIENCE.md) for full documentation.

### 1. Python SDK Interoperability
```python
from super_cortex.memory import SuperCortex

cortex = SuperCortex()

# Direct conversion into standard analytical objects
G = cortex.to_networkx(scope="shared")              # NetworkX DiGraph
nodes_df, edges_df = cortex.to_polars(scope="shared") # Polars DataFrames
pyg_data = cortex.to_pyg(scope="shared")             # PyTorch Geometric Data tensor

# Quantitative graph analytics
scorecard = cortex.get_graph_analytics(scope="shared") # Modularity Q, clustering, centralities
communities = cortex.get_communities(scope="shared")   # Louvain community clusters
spectral = cortex.get_spectral_properties(scope="shared") # Laplacian eigenvalues, Fiedler vector

# AI Fine-tuning datasets
sft_dataset = cortex.export_sft_dataset(scope="shared")  # ChatML with thinking traces
dpo_pairs = cortex.export_dpo_dataset(scope="shared")    # Chosen/Rejected preference pairs
grpo_samples = cortex.export_grpo_dataset(scope="shared") # RLVR verification samples
```

### 2. Direct REST Export Endpoints
- **NetworkX & Gephi:** `GET /api/export/networkx?format=json|graphml`
- **DataFrames:** `GET /api/export/dataframe?table=nodes|edges&format=csv|json`
- **PyTorch Geometric:** `GET /api/export/pyg`
- **Dynamic Jupyter Notebooks:** `GET /api/export/notebook?template=spectral|gnn|trajectories`
- **AI Fine-Tuning Datasets:** `GET /api/export/trajectories?format=sft|dpo|grpo&as_jsonl=true`
- **Quantitative Analytics:** `GET /api/analytics/summary`, `/api/analytics/communities`, `/api/analytics/centrality`, `/api/analytics/spectral`

### 3. Pre-Packaged Runnable Notebooks
- [`notebooks/01_spectral_graph_analysis.ipynb`](notebooks/01_spectral_graph_analysis.ipynb): Graph Laplacian spectra, algebraic connectivity ($\lambda_2$), and Louvain community visualization.
- [`notebooks/02_gnn_node_classification.ipynb`](notebooks/02_gnn_node_classification.ipynb): End-to-end PyTorch Geometric GCN training on live graph tensors.
- [`notebooks/03_reasoning_trajectory_analytics.ipynb`](notebooks/03_reasoning_trajectory_analytics.ipynb): Reward margin analysis and token distributions for fine-tuning.

---

## Studio Views (9 Interactive Workbenches)

| View | Access Key | Purpose |
|---|---|---|
| **3D Neural Graph Manifold** | `[1]` | Real-time Three.js WebGL lattice with 3D/2D projection, raycasting, camera flythrough, and SOP relational edges. |
| **Session Timeline** | `[2]` | Multi-turn dialogue playback with turn-by-turn prompt/response inspection and Merkle inclusion proof export. |
| **Spectral Math Studio** | `[3]` | Laplacian spectrum calculation ($\lambda_0..\lambda_4$), algebraic connectivity ($\lambda_2$), and Dirichlet energy analysis. |
| **Dialogue Graph** | `[4]` | Cumulative dialogue reasoning trajectories, synaptic curved connectors, and tool executions. |
| **Memory Fabric Catalog** | `[5]` | Filterable catalog with bitemporal validity tags, SOP Triples badges, and 3D focus navigation. |
| **Connectors & Ingestion Hub** | `[6]` | Continuous connectors hub, live URL scraper, local file ingestor, and 1-click Web Clipper launcher. |
| **Extraction Studio** | `[7]` | Live zero-inference workbench with presets (Rule, Decision, Milestone, Resource) and memory backfill. |
| **Agent Scopes & MCP** | `[8]` | Multi-agent ABAC scope manager, agent registration table, and stdio config generators for Claude Code, Cursor, and AGY. |
| **AIS Cryptographic Audit** | `[9]` | Verifiable 32-block SHA-256 event ledger, AIS invariant monitors ($S_g, S_c, S_l=1.000$), and contradiction scanner. |

---

## 3D Manifold: Subgraph Folding, Custom Nodes, & Layout Optimization

Super-Cortex features an interactive 3D WebGL neural manifold engine built with Three.js, supporting large-scale cognitive graphs (>1,600 nodes, 3,100 relations across 27+ scopes) targeting 60 FPS on typical hardware:

- **Scope Subgraph Folding & Hierarchical Clustering**:
  - Collapse entire scopes of member nodes into compact **Subgraph Super-Nodes** (or their equatorial orbital hubs).
  - **Rendering Acceleration**: Reduces active mesh instances and edge tubes by up to 96%, culling draw calls and maintaining 60 FPS.
  - **Dynamic Meta-Edge Bundling**: Intra-scope edges within folded subgraphs are suppressed; cross-scope links dynamically bundle into weighted meta-edges with tube thickness scaling logarithmically with link volume.
  - **Smart Adaptive Threshold**: Graphs with $\ge 250$ nodes automatically initialize in macro constellation mode with non-`shared` scopes folded, providing immediate high-level clarity and sub-millisecond startup.
  - **Smooth Spring Blossom & Collapse**: 350ms outward radial burst on expansion and inward contraction on fold, preserving spatial orientation.
  - **1-Click Macro Controls**: Global `[FOLD ALL]` and `[EXPAND ALL]` buttons in the HUD header, individual chip toggles, and double-click interaction on 3D Scope Hubs.
- **Custom Node & Relationship Studio**:
  - Full modal studio (`+ Ingest Memory [C]`) to create custom nodes with arbitrary custom scopes (`POST /api/nodes`), dynamic key-value properties dictionaries, and directed/bidirectional relationships.
  - Automatic federation of custom scopes into equatorial orbital hubs.
  - Inline properties editing (`+ Add Prop`) and relationship connector in the Node Inspector drawer.
- **3D Manifold Layout Tuning & Collision Relaxation**:
  - Interactive tuning panel with sliders for `minNodePadding` (default 26u), `scopeSeparation` (default 150u), `typeSpread` (default 1.3x), `orbitScale`, `deckElevation`, `forceRepulsion`, and `autoFoldThreshold`.
  - $O(N)$ 3D spatial voxel hash grid collision relaxation (`resolveNodeCollisions3D`) combined with harmonic Coulomb repulsion, designed to resolve node overlap across all layout modes (Galaxy, Concentric, Decks, Helix, Force, Spectral/Clusters, Chain-of-Thought).
  - Server-side parameter persistence via `GET /api/config/layout-params` and `POST /api/config/layout-params`.

---

## MCP Server Configuration

Super-Cortex implements the Model Context Protocol (MCP) over `stdio` locally (44 tools, single-operator) and as a hosted Streamable HTTP subset at `POST /mcp` on the managed deployment (tenant-scoped memory/thought/OTel tools behind hosted auth), plus a minimal A2A surface (`GET /.well-known/agent-card.json`, `POST /a2a`). Hosted writes return Ed25519-signed, hash-chained receipts. See [docs/HOSTED_AGENT_PROTOCOLS.md](docs/HOSTED_AGENT_PROTOCOLS.md).

### Claude Code (`~/.claude.json` or `claude mcp add`)
```json
{
  "mcpServers": {
    "super-cortex": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/super-cortex", "super-cortex", "run", "--transport", "stdio"]
    }
  }
}
```

### Cursor (`~/.cursor/mcp.json`)
```json
{
  "mcpServers": {
    "super-cortex": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/super-cortex", "super-cortex", "run", "--transport", "stdio"]
    }
  }
}
```

### Antigravity (`~/.gemini/antigravity-cli/mcp_config.json`)
```json
{
  "mcpServers": {
    "super_cortex": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/super-cortex", "super-cortex", "run", "--transport", "stdio"]
    }
  }
}
```

---

## Background Daemon & Systemd Units

To keep the memory backend and Super-Cortex Studio running on system startup (unit names are examples; see [docs/ENGINE.md](docs/ENGINE.md) for moving clients from Supermemory to the engine):

```bash
# Enable and start the SuperCortex engine
systemctl --user enable --now super-cortex-engine.service

# Enable and start Super-Cortex Studio interface (port 4174)
systemctl --user enable super-cortex-studio.service
systemctl --user start super-cortex-studio.service

# Check status
systemctl --user status super-cortex-studio.service
```

---

## Managed Plans

The managed control plane catalog in code (`src/super_cortex/plans.py`) is:

| Plan | Price | Memories | Writes/month | Retrievals/month |
| :--- | ---: | ---: | ---: | ---: |
| Free | $0/month | 1,000 | 250 | 1,000 |
| Pro | $29/month | 25,000 | 5,000 | 25,000 |
| Team | $149/month | 250,000 | 50,000 | 250,000 |

Limits are enforced in code. Live billing depends on Stripe keys/prices being configured for a deployment; local/self-hosted use does not require a plan.

---

## Testing & Quality Assurance

Run the test suite:
```bash
uv run pytest -v
```
Tests cover store operations, cryptographic chain integrity, MCP server endpoints and the engine (retention policy, dreaming, certainty floors, profile dating). Engine-only tests need the `engine-local` extra: `uv run --extra engine-local pytest`.

---

## License

MIT — see [LICENSE](LICENSE). Contributing: [CONTRIBUTING.md](CONTRIBUTING.md) · Security: [SECURITY.md](SECURITY.md) · Spec: [SPECIFICATION.md](SPECIFICATION.md) · Plan: [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)

## Organization & Executive Inquiries

**Xibalba Solutions LLC**
- **Corporate Portal:** [https://xibalbasolutions.com](https://xibalbasolutions.com)
- **Executive Contact:** [jacob@xibalbasolutions.com](mailto:jacob@xibalbasolutions.com)
- **Direct Telephone:** `+1 (262) 864-1589`
- **Headquarters:** Wisconsin, United States
- **Commercial Verticals:**
  - **Integrity Protocol:** On-chain agent control layer, verifiable DIDs, and deterministic AIS feedback.
  - **Super-Cortex:** Local-first 3D graph memory, Merkle-attested provenance, and agent trajectory planning.
  - **Xibalba Shield:** Deterministic response governance, boundary gating, and host containment.

