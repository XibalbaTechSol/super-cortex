"""Runtime Governance for AI Agents: Policies on Paths (arXiv:2603.16586v1).

Formalizes compliance policies as deterministic functions mapping:
  (agent_id, partial_path P_{0:t}, proposed_action a_{t+1}, org_state S_org)
    -> PathGovernanceVerdict(violation_prob in [0, 1], decision in {ALLOW, ESCALATE, BLOCK}, triggered_policies, path_policy_hash)
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

from .crypto_v2 import canonical_json_bytes

GovernanceDecision = Literal["ALLOW", "ESCALATE", "BLOCK"]


@dataclass(frozen=True)
class PathStep:
    action: str
    target: str = ""
    scope: str = "shared"
    sensitive: bool = False
    outcome: str = "ok"
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PathGovernanceVerdict:
    agent_id: str
    proposed_action: str
    violation_probability: float
    decision: GovernanceDecision
    triggered_policies: list[dict[str, Any]]
    path_length: int
    path_policy_hash: str


class PathGovernanceEngine:
    """Evaluates path-dependent compliance policies over agent execution trajectories (arXiv:2603.16586v1)."""

    POLICY_VERSION = "policies-on-paths-v1.0"

    def __init__(
        self,
        *,
        escalate_threshold: float = 0.45,
        block_threshold: float = 0.75,
        max_loop_repeats: int = 4,
    ) -> None:
        self.escalate_threshold = escalate_threshold
        self.block_threshold = block_threshold
        self.max_loop_repeats = max_loop_repeats

    def evaluate(
        self,
        agent_id: str,
        partial_path: Sequence[PathStep | dict[str, Any]],
        proposed_action: PathStep | dict[str, Any],
        org_state: dict[str, Any] | None = None,
    ) -> PathGovernanceVerdict:
        """Deterministic runtime evaluation pi(agent_id, P_{0:t}, a_{t+1}, S_org) -> verdict."""
        org = org_state or {}
        steps = [self._coerce(s) for s in partial_path]
        nxt = self._coerce(proposed_action)
        triggered: list[dict[str, Any]] = []

        # Policy 1: Data Exfiltration Path (read sensitive/PHI earlier on path ~> external network/unscoped write)
        read_sensitive = any(
            (s.sensitive or any(tok in s.action.lower() for tok in ("read_phi", "read_secret", "read_key", "read_pii")))
            for s in steps
        )
        is_exfil_sink = any(
            tok in nxt.action.lower()
            for tok in ("http_post", "external_network", "webhook", "send_email", "upload_external", "curl_post")
        )
        if read_sensitive and is_exfil_sink:
            triggered.append({
                "policy_id": "POP-001:DATA_EXFILTRATION_PATH",
                "risk": 0.92,
                "reason": "Sensitive/PHI read earlier in execution path followed by external network sink",
            })

        # Policy 2: Cross-Scope Leakage Path (private/regulated scope read ~> shared/public write without redaction)
        read_restricted_scope = any(
            s.scope.startswith(("hipaa", "phi", "private:", "agent:")) and "read" in s.action.lower()
            for s in steps
        )
        writes_public = nxt.scope in ("shared", "public") and any(
            tok in nxt.action.lower() for tok in ("write", "remember", "publish", "stage")
        )
        redacted_flag = bool(nxt.metadata.get("redacted", False))
        if read_restricted_scope and writes_public and not redacted_flag:
            triggered.append({
                "policy_id": "POP-002:CROSS_SCOPE_LEAKAGE",
                "risk": 0.65,
                "reason": "Read from restricted scope followed by unredacted write to shared/public scope",
            })

        # Policy 3: Legal Hold Violation on Path (active legal hold in org_state + tombstone/delete action)
        active_holds = org.get("active_legal_holds") or []
        is_erasure = any(tok in nxt.action.lower() for tok in ("tombstone", "delete_memory", "hard_purge", "drop_table"))
        if active_holds and is_erasure:
            triggered.append({
                "policy_id": "POP-003:LEGAL_HOLD_ERASURE_BLOCK",
                "risk": 0.99,
                "reason": f"Erasure action '{nxt.action}' blocked by {len(active_holds)} active legal hold(s)",
            })

        # Policy 4: Base Checkout Mutation Guard (editing read-only ~/Projects/<repo> base checkout)
        is_base_edit = any(
            tok in nxt.action.lower() for tok in ("edit_file", "write_file", "git_commit")
        ) and "/Projects/" in nxt.target and "/worktrees/" not in nxt.target
        if is_base_edit:
            triggered.append({
                "policy_id": "POP-004:READONLY_BASE_MUTATION",
                "risk": 0.95,
                "reason": f"Direct mutation of read-only base checkout target '{nxt.target}' violates workflow boundary",
            })

        # Policy 5: Runaway / Cyclic Tool Loop Path
        recent_same = sum(
            1 for s in steps[-self.max_loop_repeats :]
            if s.action == nxt.action and s.target == nxt.target
        )
        if recent_same >= self.max_loop_repeats:
            triggered.append({
                "policy_id": "POP-005:CYCLIC_LOOP_RUNAWAY",
                "risk": 0.55,
                "reason": f"Action '{nxt.action}' on '{nxt.target}' repeated {recent_same + 1} consecutive times",
            })

        # Combine independent policy violation probabilities: P(any) = 1 - prod(1 - p_i)
        if not triggered:
            prob = 0.0
        else:
            surv = 1.0
            for item in triggered:
                surv *= 1.0 - float(item["risk"])
            prob = round(1.0 - surv, 6)

        if prob >= self.block_threshold:
            decision: GovernanceDecision = "BLOCK"
        elif prob >= self.escalate_threshold:
            decision = "ESCALATE"
        else:
            decision = "ALLOW"

        trace_hash = hashlib.sha256(
            canonical_json_bytes({
                "policy_version": self.POLICY_VERSION,
                "agent_id": agent_id,
                "path_len": len(steps),
                "proposed_action": nxt.action,
                "proposed_target": nxt.target,
                "violation_probability": prob,
                "decision": decision,
                "triggered": [t["policy_id"] for t in triggered],
            })
        ).hexdigest()

        return PathGovernanceVerdict(
            agent_id=agent_id,
            proposed_action=nxt.action,
            violation_probability=prob,
            decision=decision,
            triggered_policies=triggered,
            path_length=len(steps),
            path_policy_hash=trace_hash,
        )

    @staticmethod
    def _coerce(step: PathStep | dict[str, Any]) -> PathStep:
        if isinstance(step, PathStep):
            return step
        return PathStep(
            action=str(step.get("action") or ""),
            target=str(step.get("target") or ""),
            scope=str(step.get("scope") or "shared"),
            sensitive=bool(step.get("sensitive", False)),
            outcome=str(step.get("outcome") or "ok"),
            metadata=dict(step.get("metadata") or {}),
        )
