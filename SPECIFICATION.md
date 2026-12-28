# Super-Cortex Specification (v3.0)

> **Ecosystem authority:** cross-product boundaries are defined in [integrity-core's ecosystem authority](https://github.com/XibalbaTechSol/integrity-core/blob/main/docs/ecosystem/ECOSYSTEM.md). This file is Super-Cortex's single spec; `IMPLEMENTATION_PLAN.md` is the single plan.

## 1. System Architecture & Dual-Plane Storage

Super-Cortex is a cryptographic bitemporal Knowledge Graph memory engine, **Five-Paper Neuro-Symbolic Reasoning Core**, and spectral-causal action operator manifold for the Xibalba autonomous agent ecosystem. It operates across two tightly coupled storage planes:

```text
+----------------------------------------------------------------------------+
|                          Agent Runtime Fleet                               |
|        (Hermes 3, Claude Code, Antigravity, Open Interpreter)              |
+-------------------------------------+--------------------------------------+
                                      | MCPServer (mcp SDK, stdio)
                                      v
+----------------------------------------------------------------------------+
|                          Super-Cortex Engine                               |
|                                                                            |
|   +--------------------------------------------------------------------+   |
|   |         MCPServer & Zero-CDN Offline Studio (:4174)                |   |
|   +----------------------------------+---------------------------------+   |
|                                      |                                     |
|                 +--------------------+-------------------+                 |
|                 v                                        v                 |
|   +----------------------------+           +---------------------------+   |
|   | Provenance Ledger & SMT    |           | Semantic Memory Engine    |   |
|   | - SHA-256 Hash Chain       |           | - Native LocalCortexClient|   |
|   | - 256-bit Sparse Merkle    |           | - Lexical search (native) |   |
|   |   Tree (StateSMT)          |           | - Verbatim Source Quotes  |   |
|   | - Bitemporal SOP Facts     |           | - Zero External Daemons   |   |
|   | - MongoDB-backed stores    |           |   Required                |   |
|   +----------------------------+           +---------------------------+   |
+----------------------------------------------------------------------------+
                 |                                         |
                 v                                         v
    MongoDB Atlas (only backend)              Same deployment (native_local)
                                              Engine service: same MongoDB backend
```

Super-Cortex runs standalone by default (`native_local`) via in-process `LocalCortexClient` backed by the `ProvenanceStore`, with lexical search and no external daemon. MongoDB Atlas is the only storage backend: the SQLite stores were deleted in the 2026-12 cutover, and every storage plane opens through `super_cortex.storage_backend`, which requires `MONGODB_URI` and refuses to start without it (see `docs/MONGODB_DEPLOYMENT.md`). Setting `SUPERMEMORY_URL` / `SUPER_CORTEX_ENGINE_MODE=external_http` instead uses the separate engine service over HTTP (same MongoDB backend) or Supermemory Local. There is no Streamlit component.

---

## 2. Five-Paper Neuro-Symbolic Reasoning Core

Super-Cortex integrates five foundational research architectures into a single pipeline:

1. **Bitemporal Knowledge Graph (Zep / Graphiti - arXiv:2501.13956v1):**
   - Ingests episodes into Subject-Predicate-Object ($S, P, O$) triples.
   - Bitemporal validity tracking: assertion time ($t_{\text{assert}}$) and valid world time ($[t_{\text{start}}, t_{\text{end}}]$).
   - Automated contradiction detection: conflicting assertions invalidate older edges without deleting historical state.

2. **TopK Sparse Autoencoders (SAE - arXiv:2503.05613v3):**
   - Projects 64-dimensional dense node embeddings into 256-dimensional overcomplete sparse latent spaces.
   - Enforces unit-norm decoder atoms with TopK sparsity ($k=8$), enabling interpretable feature decomposition.

3. **Spectral Graph Signal Processing (GSP - arXiv:2508.14923v1):**
   - Computes symmetric normalized graph Laplacian $L_{\text{sym}} = I - D^{-1/2} A D^{-1/2} = U \Lambda U^T$.
   - Fiedler vector spectral partitioning decomposes knowledge communities and filters noise via Low/Mid/High bandpass operators.

4. **Mechanistic Interpretability & Circuit Attribution (arXiv:2611.08438v1):**
   - Zero-ablation causal indirect effect (CIE) metrics quantify the exact contribution of specific triples to an agent's reasoning trajectory.
   - Edges carry quantitative attribution scores linking inputs to outputs.

5. **Policies on Paths (POP - arXiv:2603.16586v1):**
   - Dynamic path policy evaluation $\pi(\text{agent}, P_{0:t}, a_{t+1}, S_{\text{org}})$ gating memory traversal into `ALLOW`, `ESCALATE`, or `BLOCK` states.
   - Immutable audit tagging guarantees compliance with tenant boundaries and legal holds (POP-003).

---

## 3. Cryptographic Ledger Contract

### 3.1 Event Hash Chain
Every memory mutation emits an immutable `EventRecord`:
$$E_i = (\text{id}_i, H_{i-1}, H_i, \text{actor}, \text{transition}, t_i, P_i)$$
Where:
- $H_0 = 0^{64}$ (Genesis Hash)
- $P_i$ is the canonical RFC 8785 JSON representation of the transition payload
- $H_i = \text{SHA256}(H_{i-1} \parallel t_i \parallel \text{actor} \parallel \text{transition} \parallel P_i)$

### 3.2 256-Bit Sparse Merkle Tree (StateSMT)
The authoritative truth state of all active memories is indexed by a 256-bit Sparse Merkle Tree:
- **Leaf Key**: $K = \text{SHA256}(\text{scope} \parallel \text{entity\_id})$
- **Leaf Value**: $V = \text{SHA256}(S \parallel P \parallel O \parallel t_{\text{valid}})$
- Enables $O(\log N)$ non-membership proofs and zero-knowledge state inclusion proofs for smart contracts.

---

## 4. Epistemic Classification & Action Manifold

Stored memories are strictly typed across 8 epistemic categories:
- **`fact`**: Empirically verified or ground-truth assertion with source quote.
- **`inference`**: Derived conclusion from causal or neuro-symbolic reasoning.
- **`assumption`**: Operating premise with pending verification.
- **`belief`**: Prior confidence state subject to Bayesian updating.
- **`goal`**: Desired target state or agent directive.
- **`observation`**: Runtime telemetry or sensor event.
- **`rule`**: Binding policy constraint or compliance guardrail.
- **`decision`**: A recorded choice or commitment.

State transitions follow auditable lifecycle paths: `active` $\rightarrow$ `superseded`, `contradicted`, `quarantined`, or `forgotten` (soft-deleted from index, preserved in cryptographic event log).
