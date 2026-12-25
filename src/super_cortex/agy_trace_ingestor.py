"""Deterministic AGY Agent Trace Ingestor for Super-Cortex v3 (Zep SOP + SAE + Spectral GSP + Policies-on-Paths)."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import EpistemicClass, LifecycleStatus, MemoryRecord, utc_now_iso
from .path_governance import PathGovernanceEngine, PathStep
from .pii_redactor import DeterministicPiiPhiRedactor
from .config import SuperCortexConfig
from .storage_backend import open_store
from .zep_memory import ZepTemporalMemory

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_REPO_RE = re.compile(r"\b(integrity-core|super-cortex|xibalba-shield|integrity-console)\b")
_FILE_RE = re.compile(r"\b([A-Za-z0-9_.-]+\.(?:py|ts|tsx|rs|sol|md|json|yaml|yml|html))\b")


def _iso_to_ms(ts: str | None) -> int:
    if not ts:
        return 0
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except (ValueError, TypeError):
        return 0


def _extract_sop_from_turn(
    session_id: str,
    user_prompt: str,
    tool_calls: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Deterministically extract clean Subject-Predicate-Object (SOP) triples from an AGY turn."""
    triples: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    agent_subj = "agent:agy"

    def _add(s: str, p: str, o: str) -> None:
        key = (s, p, o)
        if key not in seen and s != o:
            seen.add(key)
            triples.append({"subject": s, "predicate": p, "object": o})

    # Link repos mentioned in prompt
    for repo in _REPO_RE.findall(user_prompt):
        _add(agent_subj, "operates_on_repo", f"repo:{repo}")

    # Link tool executions & file targets
    for tc in tool_calls:
        tname = str(tc.get("name") or "").strip()
        if not tname:
            continue
        _add(agent_subj, "invokes_tool", f"tool:{tname}")
        args = tc.get("args") or {}
        if isinstance(args, dict):
            path_val = str(args.get("Path") or args.get("path") or "")
            cmd_val = str(args.get("CommandLine") or "")
            for repo in _REPO_RE.findall(path_val + " " + cmd_val):
                _add(f"tool:{tname}", "targets_repo", f"repo:{repo}")
            for fname in _FILE_RE.findall(path_val):
                _add(f"tool:{tname}", "touches_file", f"file:{fname}")
                for repo in _REPO_RE.findall(path_val):
                    _add(f"file:{fname}", "belongs_to_repo", f"repo:{repo}")

    return triples[:20]


def ingest_all_agy_traces(
    db_path: Path | str,
    *,
    brain_root: Path | str | None = None,
    namespace: str = "agent:agy",
    max_sessions: int | None = None,
    max_turns_per_session: int = 8,
    run_spectral_and_sae: bool = True,
) -> dict[str, Any]:
    """Ingest AGY session transcripts into a clean Super-Cortex v3 DB (v1 graph + v2 Zep/SOP + Path Governance + SAE/GSP)."""
    brain_dir = Path(brain_root) if brain_root else (Path.home() / ".gemini" / "antigravity-cli" / "brain")
    db = Path(db_path)

    store = open_store(SuperCortexConfig(db_path=db))
    zep = ZepTemporalMemory(db)
    path_gov = PathGovernanceEngine()
    redactor = DeterministicPiiPhiRedactor(master_salt=str(db).encode("utf-8"))

    transcript_paths = sorted(brain_dir.glob("*/.system_generated/logs/transcript.jsonl"))
    if max_sessions is not None:
        transcript_paths = transcript_paths[:max_sessions]

    sessions_ingested = 0
    episodes_ingested = 0
    sop_edges_created = 0
    invalidated_edges = 0
    gov_counts = {"ALLOW": 0, "ESCALATE": 0, "BLOCK": 0}
    entity_set: set[str] = set()
    v1_relation_seen: set[tuple[str, str, str]] = set()
    latest_ts = 0
    monotonic_tx = 1_700_000_000_000

    for tpath in transcript_paths:
        session_id = tpath.parent.parent.parent.name
        try:
            lines = tpath.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if not lines:
            continue

        turns_collected = 0
        current_prompt = ""
        current_ts_iso = utc_now_iso()
        current_ts_ms = 1
        current_tools: list[dict[str, Any]] = []
        path_history: list[PathStep] = []

        def _flush_turn(turn_idx: int) -> None:
            nonlocal episodes_ingested, sop_edges_created, invalidated_edges, latest_ts, monotonic_tx
            if not current_prompt and not current_tools:
                return
            scrubbed_prompt = redactor.scrub(current_prompt[:800], namespace=namespace).scrubbed_text
            tool_names = [str(tc.get("name") or "") for tc in current_tools if tc.get("name")]
            ep_text = f"Session {session_id[:8]} | Prompt: {scrubbed_prompt}"
            if tool_names:
                ep_text += f" | Tools: {', '.join(tool_names[:8])}"

            sop_triples = _extract_sop_from_turn(session_id, scrubbed_prompt, current_tools)
            valid_val = max(1, current_ts_ms + turn_idx * 100)
            monotonic_tx = max(monotonic_tx + 1000, valid_val)
            tx_val = monotonic_tx
            latest_ts = max(latest_ts, tx_val)

            # 1. Record in Zep 3-subgraph bitemporal ledger (Episode G_e + SOP G_s)
            res = zep.ingest_episode(
                namespace,
                episode_id=f"{session_id[:12]}_t{turn_idx}",
                session_id=session_id,
                content=ep_text,
                valid_time=valid_val,
                tx_time=tx_val,
                triples=sop_triples,
                actor_id="agent:agy",
                invalidate_contradictions=False,
            )
            episodes_ingested += 1
            sop_edges_created += res["sop_edges_created"]
            invalidated_edges += len(res["invalidated_fact_ids"])

            # 2. Mirror concise memory + SOP entities/relations into v1 ProvenanceStore for 3D Studio Viewer
            mem_id = f"agy_{hashlib.sha256(f'{session_id}:{turn_idx}'.encode()).hexdigest()[:16]}"
            store.save_memory(
                MemoryRecord(
                    id=mem_id,
                    text=ep_text[:600],
                    epistemic_class=EpistemicClass.FACT,
                    lifecycle_status=LifecycleStatus.ACTIVE,
                    content_hash=hashlib.sha256(ep_text.encode("utf-8")).hexdigest(),
                    namespace=namespace,
                    metadata={"scope": namespace, "session_id": session_id, "agent_id": "agy", "tools": tool_names[:8]},
                    created_at=current_ts_iso,
                    updated_at=current_ts_iso,
                )
            )
            for tr in sop_triples:
                s, p, o = tr["subject"], tr["predicate"], tr["object"]
                entity_set.add(s)
                entity_set.add(o)
                if (s, p, o) not in v1_relation_seen:
                    v1_relation_seen.add((s, p, o))
                    store.add_relation(subject=s, predicate=p, object=o, confidence=0.9, evidence_links=[mem_id])

        for raw_line in lines:
            if turns_collected >= max_turns_per_session:
                break
            try:
                rec = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            rtype = rec.get("type")
            if rtype == "USER_INPUT":
                if current_prompt or current_tools:
                    _flush_turn(turns_collected)
                    turns_collected += 1
                    current_tools = []
                raw_content = str(rec.get("content") or "")
                m = _USER_REQ_RE.search(raw_content)
                current_prompt = (m.group(1) if m else raw_content).strip()
                current_ts_iso = str(rec.get("created_at") or utc_now_iso())
                current_ts_ms = _iso_to_ms(current_ts_iso) or (1_700_000_000_000 + sessions_ingested * 10_000)
            elif rtype == "PLANNER_RESPONSE":
                tcs = rec.get("tool_calls") or []
                for tc in tcs:
                    if not isinstance(tc, dict):
                        continue
                    current_tools.append(tc)
                    tname = str(tc.get("name") or "")
                    args = tc.get("args") or {}
                    target = str(args.get("Path") or args.get("CommandLine") or "")[:160] if isinstance(args, dict) else ""
                    step = PathStep(action=tname, target=target, scope=namespace)
                    verdict = path_gov.evaluate("agent:agy", path_history, step)
                    gov_counts[verdict.decision] += 1
                    path_history.append(step)

        if turns_collected < max_turns_per_session and (current_prompt or current_tools):
            _flush_turn(turns_collected)
            turns_collected += 1

        if turns_collected > 0:
            sessions_ingested += 1

    # Register unique SOP entities into v1 entities table
    for label in sorted(entity_set):
        try:
            store.upsert_entity(label=label, aliases=[], evidence_links=[])
        except Exception:
            pass

    chain_status = zep.ledger.verify_namespace_chain(namespace)
    spectral_sae_report = None
    if run_spectral_and_sae and episodes_ingested > 0:
        spectral_sae_report = zep.build_spectral_communities_and_sae(
            namespace,
            valid_time=latest_ts + 1000,
            tx_time=latest_ts + 1000,
            train_epochs=25,
        )

    return {
        "db_path": str(db),
        "namespace": namespace,
        "transcripts_found": len(transcript_paths),
        "sessions_ingested": sessions_ingested,
        "episodes_ingested": episodes_ingested,
        "sop_nodes_count": len(entity_set),
        "sop_edges_created": sop_edges_created,
        "unique_v1_sop_relations": len(v1_relation_seen),
        "invalidated_edges": invalidated_edges,
        "path_governance_verdicts": gov_counts,
        "namespace_chain_valid": bool(chain_status.get("valid")),
        "spectral_and_sae": spectral_sae_report,
    }
