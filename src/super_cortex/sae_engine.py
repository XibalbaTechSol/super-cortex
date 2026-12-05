"""TopK Sparse Autoencoder (SAE) Engine for Monosemantic Feature Disentanglement (arXiv:2503.05613v3)."""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def deterministic_text_embedding(text: str, *, dim: int = 64) -> np.ndarray:
    """Zero-inference, deterministic hashed n-gram embedding unit vector in R^dim."""
    vec = np.zeros(dim, dtype=np.float64)
    tokens = _TOKEN_RE.findall((text or "").lower())
    if not tokens:
        return vec
    # Unigrams + bigrams for richer semantic superposition
    grams = list(tokens) + [f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)]
    for gram in grams:
        digest = hashlib.sha256(gram.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = float(np.linalg.norm(vec))
    if norm > 1e-12:
        vec /= norm
    return vec


@dataclass(frozen=True)
class SAEMetrics:
    input_dim: int
    latent_dim: int
    top_k: int
    samples: int
    mean_l0: float
    mse: float
    explained_variance_r2: float
    dead_feature_ratio: float
    active_features: int


class TopKSparseAutoencoder:
    """Overcomplete TopK Sparse Autoencoder (arXiv:2503.05613v3).

    Architecture:
      - Pre-encoder centering: x_c = x - b_dec
      - Sparse TopK ReLU encoder: z = TopK(ReLU(W_enc @ x_c + b_enc), k)
      - Unit-norm dictionary decoder: x_hat = W_dec @ z + b_dec, ||W_dec[:, j]||_2 = 1
    """

    def __init__(
        self,
        input_dim: int = 64,
        latent_dim: int = 256,
        top_k: int = 8,
        *,
        seed: int = 42,
    ) -> None:
        if latent_dim < input_dim:
            raise ValueError("SAE must be overcomplete (latent_dim >= input_dim)")
        if not (1 <= top_k <= latent_dim):
            raise ValueError("top_k must be in [1, latent_dim]")

        self.input_dim = input_dim
        self.latent_dim = latent_dim
        self.top_k = top_k

        rng = np.random.default_rng(seed)
        # Initialize decoder dictionary with unit-norm columns and tie initial encoder to W_dec.T
        w_dec = rng.normal(0.0, 1.0, size=(input_dim, latent_dim))
        norms = np.linalg.norm(w_dec, axis=0, keepdims=True)
        self.W_dec = w_dec / np.maximum(norms, 1e-12)
        self.W_enc = self.W_dec.T.copy()
        self.b_enc = np.zeros(latent_dim, dtype=np.float64)
        self.b_dec = np.zeros(input_dim, dtype=np.float64)
        self._feature_fire_counts = np.zeros(latent_dim, dtype=np.int64)

    def _normalize_decoder(self) -> None:
        norms = np.linalg.norm(self.W_dec, axis=0, keepdims=True)
        self.W_dec /= np.maximum(norms, 1e-12)

    def encode(self, X: np.ndarray) -> np.ndarray:
        """Encode batch X (N, input_dim) into sparse latent activations Z (N, latent_dim) with ||z_i||_0 <= top_k."""
        X_arr = np.atleast_2d(np.asarray(X, dtype=np.float64))
        pre = np.maximum(0.0, (X_arr - self.b_dec) @ self.W_enc.T + self.b_enc)
        Z = np.zeros_like(pre)
        if self.top_k >= self.latent_dim:
            return pre
        # Exact TopK mask per row
        idx = np.argpartition(pre, -self.top_k, axis=1)[:, -self.top_k :]
        rows = np.arange(pre.shape[0])[:, None]
        vals = pre[rows, idx]
        Z[rows, idx] = vals
        return Z

    def decode(self, Z: np.ndarray) -> np.ndarray:
        """Reconstruct X_hat = Z @ W_dec.T + b_dec."""
        Z_arr = np.atleast_2d(np.asarray(Z, dtype=np.float64))
        return Z_arr @ self.W_dec.T + self.b_dec

    def fit(
        self,
        X: np.ndarray,
        *,
        epochs: int = 30,
        lr: float = 0.08,
        l1_coeff: float = 1e-3,
    ) -> SAEMetrics:
        """Train SAE via deterministic gradient descent with decoder unit-norm projection."""
        X_arr = np.atleast_2d(np.asarray(X, dtype=np.float64))
        n = X_arr.shape[0]
        if n == 0:
            raise ValueError("Cannot train SAE on empty dataset")

        self.b_dec = X_arr.mean(axis=0)
        for _ in range(epochs):
            X_c = X_arr - self.b_dec
            Z = self.encode(X_arr)
            X_hat = self.decode(Z)
            err = X_hat - X_arr  # (N, d)

            # Gradients
            grad_W_dec = (err.T @ Z) / n
            grad_b_dec = err.mean(axis=0)

            active_mask = (Z > 0.0).astype(np.float64)
            grad_Z = (err @ self.W_dec + l1_coeff * active_mask) * active_mask
            grad_W_enc = (grad_Z.T @ X_c) / n
            grad_b_enc = grad_Z.mean(axis=0)

            self.W_dec -= lr * grad_W_dec
            self.b_dec -= lr * grad_b_dec
            self.W_enc -= lr * grad_W_enc
            self.b_enc -= lr * grad_b_enc
            self._normalize_decoder()

        return self.evaluate(X_arr)

    def evaluate(self, X: np.ndarray) -> SAEMetrics:
        """Compute arXiv:2503.05613v3 structural & functional SAE metrics (L0, MSE, R^2, dead feature ratio)."""
        X_arr = np.atleast_2d(np.asarray(X, dtype=np.float64))
        Z = self.encode(X_arr)
        X_hat = self.decode(Z)

        l0_per_sample = np.sum(Z > 0.0, axis=1)
        mean_l0 = float(np.mean(l0_per_sample))
        mse = float(np.mean((X_arr - X_hat) ** 2))

        total_var = float(np.var(X_arr))
        explained_r2 = 1.0 - (mse / total_var) if total_var > 1e-12 else 1.0

        fired = np.sum(Z > 0.0, axis=0)
        self._feature_fire_counts = fired.astype(np.int64)
        active_features = int(np.sum(fired > 0))
        dead_ratio = 1.0 - (active_features / float(self.latent_dim))

        return SAEMetrics(
            input_dim=self.input_dim,
            latent_dim=self.latent_dim,
            top_k=self.top_k,
            samples=int(X_arr.shape[0]),
            mean_l0=round(mean_l0, 4),
            mse=round(mse, 6),
            explained_variance_r2=round(explained_r2, 4),
            dead_feature_ratio=round(dead_ratio, 4),
            active_features=active_features,
        )

    def explain_features(
        self,
        items: Sequence[dict[str, Any]],
        X: np.ndarray,
        *,
        top_features: int = 12,
        top_examples_per_feature: int = 3,
    ) -> list[dict[str, Any]]:
        """Input-based SAE feature explanation (arXiv:2503.05613v3 §3.1): top-activating records per latent."""
        X_arr = np.atleast_2d(np.asarray(X, dtype=np.float64))
        Z = self.encode(X_arr)
        total_act = np.sum(Z, axis=0)
        ranked_feats = np.argsort(-total_act)[:top_features]

        explanations: list[dict[str, Any]] = []
        for f_idx in ranked_feats:
            if total_act[f_idx] <= 0.0:
                continue
            col = Z[:, f_idx]
            top_docs = np.argsort(-col)[:top_examples_per_feature]
            examples = []
            for d_idx in top_docs:
                if col[d_idx] <= 0.0:
                    continue
                rec = items[int(d_idx)]
                examples.append({
                    "id": rec.get("id") or rec.get("fact_id") or str(d_idx),
                    "activation": round(float(col[d_idx]), 4),
                    "preview": str(rec.get("text") or rec.get("label") or "")[:140],
                })
            explanations.append({
                "feature_id": int(f_idx),
                "total_activation": round(float(total_act[f_idx]), 4),
                "fire_count": int(np.sum(col > 0.0)),
                "top_activating_examples": examples,
            })
        return explanations

    def steer_vector(self, x: np.ndarray, feature_id: int, *, strength: float = 1.5) -> np.ndarray:
        """Concept steering (arXiv:2503.05613v3 §5): clamp/amplify a monosemantic latent feature and decode."""
        z = self.encode(x)[0]
        z[feature_id] = max(0.0, float(z[feature_id]) + strength)
        return self.decode(z)[0]
