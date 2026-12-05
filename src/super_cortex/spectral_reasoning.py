"""Fully Spectral Neuro-Symbolic Reasoning Engine using Graph Signal Processing (arXiv:2508.14923v1).

Implements GSP as the fundamental computational backbone over the SOP knowledge graph:
  1. Symmetric Normalized Graph Laplacian: L_sym = I - D^{-1/2} A D^{-1/2} = U Lambda U^T
  2. Exact Graph Fourier Transform (GFT / IGFT) with Parseval energy conservation
  3. Chebyshev Polynomial Spectral Filters g_theta(L) X = sum_k theta_k T_k(L_tilde) X
  4. Multi-Band Spectral Filtering (Low-pass consensus, Band-pass multi-hop, High-pass contradiction/anomaly)
  5. Band-Selective Spectral Attention: H_spec = sum_b alpha_b g_b(L) X
  6. Spectral Rule Grounding: maps H_spec into symbolic SOP predicate truth scores tau(s, p, o) in [0, 1]
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np


@dataclass(frozen=True)
class SpectralDecomposition:
    nodes: list[str]
    eigenvalues: np.ndarray  # (N,) ascending in [0, 2]
    eigenvectors: np.ndarray  # (N, N) orthonormal columns U
    laplacian: np.ndarray  # (N, N) symmetric normalized Laplacian L_sym
    fiedler_value: float
    spectral_gap: float


class SpectralNeuroSymbolicEngine:
    """Graph Signal Processing (GSP) reasoning backbone for Super-Cortex SOP graphs."""

    def __init__(self, *, low_cutoff: float = 0.5, high_cutoff: float = 1.3) -> None:
        self.low_cutoff = low_cutoff
        self.high_cutoff = high_cutoff

    def build_laplacian(
        self,
        nodes: Sequence[str],
        edges: Sequence[tuple[str, str, float]],
    ) -> SpectralDecomposition:
        """Build symmetric normalized Laplacian L_sym = I - D^{-1/2} A D^{-1/2} and its GFT basis U."""
        node_list = list(dict.fromkeys(str(n) for n in nodes))
        n = len(node_list)
        if n == 0:
            empty = np.zeros((0, 0), dtype=np.float64)
            return SpectralDecomposition([], np.zeros(0), empty, empty, 0.0, 0.0)

        idx = {node: i for i, node in enumerate(node_list)}
        A = np.zeros((n, n), dtype=np.float64)
        for u, v, w in edges:
            iu = idx.get(str(u))
            iv = idx.get(str(v))
            if iu is None or iv is None or iu == iv:
                continue
            weight = max(0.0, float(w))
            A[iu, iv] += weight
            A[iv, iu] += weight

        deg = np.sum(A, axis=1)
        inv_sqrt_deg = np.where(deg > 1e-12, 1.0 / np.sqrt(np.maximum(deg, 1e-12)), 0.0)
        D_inv_sqrt = np.diag(inv_sqrt_deg)
        L_sym = np.eye(n, dtype=np.float64) - D_inv_sqrt @ A @ D_inv_sqrt
        L_sym = 0.5 * (L_sym + L_sym.T)  # enforce exact symmetry

        eigvals, eigvecs = np.linalg.eigh(L_sym)
        eigvals = np.clip(eigvals, 0.0, 2.0)

        fiedler = float(eigvals[1]) if n > 1 else 0.0
        # Spectral gap: smallest strictly positive eigenvalue
        pos = eigvals[eigvals > 1e-6]
        spectral_gap = float(pos[0]) if len(pos) > 0 else 0.0

        return SpectralDecomposition(
            nodes=node_list,
            eigenvalues=eigvals,
            eigenvectors=eigvecs,
            laplacian=L_sym,
            fiedler_value=round(fiedler, 6),
            spectral_gap=round(spectral_gap, 6),
        )

    # -- Exact Graph Fourier Transform (GFT / IGFT) ------------------------------------------

    @staticmethod
    def gft(decomp: SpectralDecomposition, X: np.ndarray) -> np.ndarray:
        """Forward Graph Fourier Transform: X_hat = U^T X."""
        return decomp.eigenvectors.T @ np.asarray(X, dtype=np.float64)

    @staticmethod
    def igft(decomp: SpectralDecomposition, X_hat: np.ndarray) -> np.ndarray:
        """Inverse Graph Fourier Transform: X = U X_hat."""
        return decomp.eigenvectors @ np.asarray(X_hat, dtype=np.float64)

    # -- Chebyshev Polynomial Spectral Filter (O(K |E|) scalable filtering) ------------------

    @staticmethod
    def chebyshev_filter(
        L_sym: np.ndarray,
        X: np.ndarray,
        theta: Sequence[float],
    ) -> np.ndarray:
        """Compute g_theta(L) X = sum_{k=0}^{K} theta_k T_k(L_tilde) X, where L_tilde = L_sym - I in [-1, 1]."""
        X_arr = np.asarray(X, dtype=np.float64)
        n = L_sym.shape[0]
        if n == 0 or not theta:
            return np.zeros_like(X_arr)
        L_tilde = L_sym - np.eye(n, dtype=np.float64)

        T_prev = X_arr
        out = float(theta[0]) * T_prev
        if len(theta) == 1:
            return out
        T_curr = L_tilde @ X_arr
        out = out + float(theta[1]) * T_curr
        for k in range(2, len(theta)):
            T_next = 2.0 * (L_tilde @ T_curr) - T_prev
            out = out + float(theta[k]) * T_next
            T_prev, T_curr = T_curr, T_next
        return out

    # -- Multi-Band Spectral Filtering & Band-Selective Attention ----------------------------

    def band_responses(self, eigvals: np.ndarray) -> dict[str, np.ndarray]:
        """Smooth Gaussian-tapered spectral filter banks for Low / Mid / High frequency bands."""
        lam = np.asarray(eigvals, dtype=np.float64)
        # Low-pass: smooth consensus & community structure (peaked at lambda=0)
        g_low = np.exp(-2.5 * (lam ** 2))
        # Band-pass: multi-hop relational reasoning (peaked around lambda=0.9)
        g_mid = np.exp(-4.0 * ((lam - 0.9) ** 2))
        # High-pass: contradiction / anomaly / sharp boundary discontinuities (peaked at lambda=2.0)
        g_high = np.exp(-2.5 * ((2.0 - lam) ** 2))
        return {"low": g_low, "mid": g_mid, "high": g_high}

    def band_selective_propagate(
        self,
        decomp: SpectralDecomposition,
        X: np.ndarray,
        *,
        band_weights: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Apply Band-Selective Spectral Attention: H_spec = sum_b alpha_b U g_b(Lambda) U^T X."""
        X_arr = np.atleast_2d(np.asarray(X, dtype=np.float64))
        if X_arr.shape[0] != len(decomp.nodes):
            raise ValueError(f"Signal rows ({X_arr.shape[0]}) must match graph nodes ({len(decomp.nodes)})")

        X_hat = self.gft(decomp, X_arr)
        bands = self.band_responses(decomp.eigenvalues)

        # Compute spectral energy per band for automatic attention if weights not supplied
        band_energies: dict[str, float] = {}
        filtered_bands: dict[str, np.ndarray] = {}
        for name, g_b in bands.items():
            # Multiply each frequency mode by g_b(lambda_i)
            mod = (g_b[:, None] * X_hat) if X_hat.ndim == 2 else (g_b * X_hat)
            band_energies[name] = float(np.sum(mod ** 2))
            filtered_bands[name] = self.igft(decomp, mod)

        if band_weights is None:
            # Softmax band-selective attention favoring informative bands (with gentle bias to low+mid)
            prior = {"low": 0.45, "mid": 0.40, "high": 0.15}
            total_e = sum(band_energies.values()) + 1e-12
            raw_alpha = {b: prior[b] * (0.5 + band_energies[b] / total_e) for b in bands}
            s = sum(raw_alpha.values())
            alphas = {b: round(v / s, 6) for b, v in raw_alpha.items()}
        else:
            s = sum(max(0.0, float(v)) for v in band_weights.values()) or 1.0
            alphas = {b: round(max(0.0, float(band_weights.get(b, 0.0))) / s, 6) for b in bands}

        H_spec = sum(alphas[b] * filtered_bands[b] for b in bands)
        # High-frequency anomaly score per node = L2 energy of high-pass component
        high_norm = np.linalg.norm(filtered_bands["high"], axis=1)
        anomaly_scores = {
            decomp.nodes[i]: round(float(high_norm[i]), 6)
            for i in range(len(decomp.nodes))
        }

        return {
            "H_spec": H_spec,
            "band_attention": alphas,
            "band_energies": {k: round(v, 6) for k, v in band_energies.items()},
            "high_freq_anomalies": anomaly_scores,
            "parseval_input_energy": round(float(np.sum(X_arr ** 2)), 6),
            "parseval_spectral_energy": round(float(np.sum(X_hat ** 2)), 6),
        }

    # -- Spectral Rule Grounding over SOP Predicates -----------------------------------------

    def ground_sop_predicates(
        self,
        decomp: SpectralDecomposition,
        H_spec: np.ndarray,
        candidate_triples: Sequence[tuple[str, str, str]],
    ) -> list[dict[str, Any]]:
        """Map spectrally propagated entity signals H_spec into symbolic SOP truth scores tau(s, p, o) in [0, 1]."""
        idx = {n: i for i, n in enumerate(decomp.nodes)}
        grounded: list[dict[str, Any]] = []
        for subj, pred, obj in candidate_triples:
            iu = idx.get(str(subj))
            iv = idx.get(str(obj))
            if iu is None or iv is None:
                grounded.append({
                    "subject": subj,
                    "predicate": pred,
                    "object": obj,
                    "spectral_truth_score": 0.0,
                    "grounded": False,
                })
                continue
            hu = H_spec[iu]
            hv = H_spec[iv]
            denom = float(np.linalg.norm(hu) * np.linalg.norm(hv))
            cos = float(np.dot(hu, hv) / denom) if denom > 1e-12 else 0.0
            # Map cosine in [-1, 1] -> probability tau in [0, 1] via calibrated sigmoid
            tau = 1.0 / (1.0 + math.exp(-4.0 * cos))
            grounded.append({
                "subject": subj,
                "predicate": pred,
                "object": obj,
                "spectral_cosine": round(cos, 6),
                "spectral_truth_score": round(tau, 6),
                "grounded": tau >= 0.55,
            })
        grounded.sort(key=lambda r: (-float(r["spectral_truth_score"]), str(r["subject"]), str(r["object"])))
        return grounded

    def spectral_communities(
        self,
        decomp: SpectralDecomposition,
        *,
        num_clusters: int | None = None,
    ) -> dict[str, int]:
        """Partition SOP entities into spectral communities using the Fiedler / low-frequency eigenvectors."""
        n = len(decomp.nodes)
        if n == 0:
            return {}
        if n <= 2:
            return {node: 0 for node in decomp.nodes}

        # Use Fiedler vector sign for bisection or k-means over lowest eigenvectors
        k = num_clusters if num_clusters is not None else max(2, min(8, int(math.sqrt(n / 2.0))))
        k = min(k, n)
        if k <= 2:
            fiedler_vec = decomp.eigenvectors[:, 1]
            return {decomp.nodes[i]: (0 if fiedler_vec[i] < 0 else 1) for i in range(n)}

        U_k = decomp.eigenvectors[:, :k]
        row_norms = np.linalg.norm(U_k, axis=1, keepdims=True)
        U_norm = U_k / np.maximum(row_norms, 1e-12)

        # Deterministic farthest-first seeding + Lloyd iterations
        centroids = np.zeros((k, k), dtype=np.float64)
        centroids[0] = U_norm[0]
        for c in range(1, k):
            dists = np.min(
                np.stack([np.sum((U_norm - centroids[j]) ** 2, axis=1) for j in range(c)], axis=1),
                axis=1,
            )
            centroids[c] = U_norm[int(np.argmax(dists))]

        labels = np.zeros(n, dtype=np.int64)
        for _ in range(15):
            dists = np.stack([np.sum((U_norm - centroids[j]) ** 2, axis=1) for j in range(k)], axis=1)
            new_labels = np.argmin(dists, axis=1)
            if np.array_equal(new_labels, labels):
                break
            labels = new_labels
            for j in range(k):
                members = U_norm[labels == j]
                if len(members) > 0:
                    centroids[j] = members.mean(axis=0)

        return {decomp.nodes[i]: int(labels[i]) for i in range(n)}
