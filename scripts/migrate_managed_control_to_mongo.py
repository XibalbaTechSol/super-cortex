"""One-time migration: legacy ``managed_control.sqlite3`` -> MongoDB control plane.

Reads the SQLite managed-control database and writes every live table into
the MongoDB collections (via ``ControlPlaneRepository`` where it has an API,
direct inserts mirroring its document shapes elsewhere). Idempotent: every
write is keyed/upserted by the natural id, so rerunning converges.

Tables with no remaining runtime reader (``checkout_requests``,
``email_verifications``, ``password_reset_tokens``) are reported and skipped.

Usage:
    python scripts/migrate_managed_control_to_mongo.py [--sqlite PATH] [--dry-run]
    python scripts/migrate_managed_control_to_mongo.py --from-snapshot   # Render GridFS snapshot

MongoDB URI comes from --uri, $MONGODB_URI, or ~/.config/super-cortex-engine/atlas.env.
Snapshot mode needs $SUPER_CORTEX_SNAPSHOT_KEY (the Render service env var).
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from pymongo import MongoClient  # noqa: E402

from super_cortex.mongo.control_plane import ControlPlaneRepository  # noqa: E402
from super_cortex.plans import PLANS  # noqa: E402
from super_cortex.secrets_at_rest import (  # noqa: E402
    SNAPSHOT_KEY_ENV,
    decrypt_bytes,
    parse_key_material,
)

ATLAS_ENV = Path.home() / ".config/super-cortex-engine/atlas.env"
SKIP_TABLES = ("checkout_requests", "email_verifications", "password_reset_tokens")


def resolve_uri(arg: str | None) -> tuple[str, str]:
    if arg:
        uri = arg
    elif os.environ.get("MONGODB_URI", "").strip():
        uri = os.environ["MONGODB_URI"].strip()
    elif ATLAS_ENV.exists():
        uri = ""
        for line in ATLAS_ENV.read_text().splitlines():
            if line.startswith("MONGODB_URI="):
                uri = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
        if not uri:
            raise SystemExit(f"MONGODB_URI not found in {ATLAS_ENV}")
    else:
        raise SystemExit("MONGODB_URI is required (--uri, env, or atlas.env)")
    tail = uri.split("://", 1)[1]
    db_name = tail.split("/", 1)[1].split("?", 1)[0] if "/" in tail else ""
    db_name = db_name or os.environ.get("MONGODB_DB_NAME", "super_cortex")
    return uri, db_name


def rows(conn: sqlite3.Connection, table: str, order: str = "") -> list[dict]:
    conn.row_factory = sqlite3.Row
    sql = f"SELECT * FROM {table}" + (f" ORDER BY {order}" if order else "")
    return [dict(r) for r in conn.execute(sql).fetchall()]


def _nonnull(doc: dict) -> dict:
    """Drop None-valued fields: envelope validators type optional fields as
    strings, so a present-but-null value fails where an absent one passes."""
    return {k: v for k, v in doc.items() if v is not None}


def migrate(conn: sqlite3.Connection, repo: ControlPlaneRepository, db, dry: bool) -> dict[str, int]:
    report: dict[str, int] = {}

    def counted(table: str, n: int) -> None:
        report[table] = n
        if not dry:
            pass

    # accounts (+ credentials): ensure_account anchors by id; password fields
    # are additional document fields (validators allow additional properties).
    acct_rows = rows(conn, "accounts", "created_at")
    counted("accounts", len(acct_rows))
    if not dry:
        for r in acct_rows:
            try:
                agent_ids = json.loads(r.get("agent_ids_json") or "[]")
            except Exception:
                agent_ids = []
            repo.ensure_account(
                account_id=r["id"],
                email=r.get("email") or "",
                display_name=r.get("display_name") or "",
                principal_id=r.get("profile_id"),
                status="active" if (r.get("status") or "active") == "active" else "disabled",
                agent_ids=agent_ids,
            )
            if r.get("password_hash") and r.get("password_salt"):
                repo.set_account_password(r["id"], r["password_hash"], r["password_salt"])
            repo.set_account_fields(r["id"], {
                "role": r.get("role") or "operator",
                "email_verified": r.get("email_verified", 1),
                "approval_status": r.get("approval_status") or "approved",
            })

    tenant_rows = rows(conn, "managed_tenants", "created_at")
    counted("managed_tenants", len(tenant_rows))
    if not dry:
        for r in tenant_rows:
            plan = r.get("plan") if r.get("plan") in PLANS else "free"
            repo.upsert_tenant(
                tenant_id=r["id"], name=f"Workspace {r['id']}", plan=plan,
                status="active", owner_account_id=r.get("owner_account_id"),
            )
            repo.update_tenant_plan(
                r["id"], billing_status=str(r.get("status") or "free"),
                period_end=r.get("period_end"),
                cancel_at_period_end=bool(r.get("cancel_at_period_end")),
            )
            repo.set_billing_links(
                r["id"], customer_id=r.get("customer_id"),
                subscription_id=r.get("subscription_id"),
            )

    session_rows = rows(conn, "account_sessions", "created_at")
    counted("account_sessions", len(session_rows))
    if not dry:
        for r in session_rows:
            db["auth_sessions"].update_one(
                {"token_hash": r["token_hash"]},
                {"$setOnInsert": _nonnull({
                    "session_id": f"ses_{uuid.uuid4().hex[:16]}",
                    "account_id": r["account_id"],
                    "tenant_id": r.get("tenant_id"),
                    "token_hash": r["token_hash"],
                    "csrf_token": r.get("csrf_token"),
                    "expires_at": r["expires_at"],
                    "revoked_at": r.get("revoked_at"),
                    "last_used_at": None,
                    "user_agent": None,
                    "ip": None,
                    "schema_version": 1,
                    "created_at": r.get("created_at"),
                })},
                upsert=True,
            )

    usage_rows = rows(conn, "managed_usage")
    counted("managed_usage", len(usage_rows))
    if not dry:
        for r in usage_rows:
            db["managed_usage"].update_one(
                {"tenant_id": r["tenant_id"], "month": r["month"], "meter": r["meter"]},
                {"$set": _nonnull({"amount": int(r["amount"]), "updated_at": r.get("updated_at")}),
                 "$setOnInsert": {"schema_version": 1, "created_at": r.get("created_at")}},
                upsert=True,
            )

    op_rows = rows(conn, "managed_operations")
    counted("managed_operations", len(op_rows))
    if not dry:
        for r in op_rows:
            db["managed_operations"].update_one(
                {"tenant_id": r["tenant_id"], "request_key": r["request_key"]},
                {"$setOnInsert": {
                    "fingerprint": r.get("fingerprint") or "",
                    "schema_version": 1, "created_at": r.get("created_at"),
                }},
                upsert=True,
            )

    stripe_rows = rows(conn, "stripe_events")
    counted("stripe_events", len(stripe_rows))
    if not dry:
        for r in stripe_rows:
            repo.record_stripe_event(r["id"])

    event_rows = rows(conn, "auth_events", "id")
    counted("auth_events", len(event_rows))
    if not dry:
        for r in event_rows:
            repo.record_auth_event(
                profile_id=r.get("profile_id") or "",
                email=r.get("email") or "",
                event_type=r["event_type"],
                detail=r.get("detail") or "",
                now=r.get("created_at"),
            )

    pairing_rows = rows(conn, "device_pairing_requests", "created_at")
    counted("device_pairing_requests", len(pairing_rows))
    if not dry:
        for r in pairing_rows:
            doc = _nonnull({
                "id": r["id"], "user_code": r.get("user_code"),
                "device_id": r.get("device_id"), "device_name": r.get("device_name"),
                "agent_did": r.get("agent_did"), "agent_name": r.get("agent_name"),
                "callback_url": r.get("callback_url"),
                "created_at": r.get("created_at"), "expires_at": r.get("expires_at"),
                "status": r.get("status") or "pending",
                "approved_account_id": r.get("approved_account_id"),
                "approved_tenant_id": r.get("approved_tenant_id"),
                "issued_token": r.get("issued_token"),
                "redeemed_at": r.get("redeemed_at"),
                "schema_version": 1,
            })
            db["device_pairing_requests"].update_one(
                {"id": r["id"]}, {"$setOnInsert": doc}, upsert=True
            )

    inquiry_rows = rows(conn, "contact_inquiries", "created_at")
    counted("contact_inquiries", len(inquiry_rows))
    if not dry:
        for r in inquiry_rows:
            repo.save_contact_inquiry(
                name=r.get("name") or "", email=r.get("email") or "",
                organization=r.get("organization") or "", message=r.get("message") or "",
                now=r.get("created_at"),
            )

    membership_rows = rows(conn, "workspace_memberships", "created_at")
    counted("workspace_memberships", len(membership_rows))
    if not dry:
        for r in membership_rows:
            repo.upsert_workspace_membership(
                tenant_id=r["tenant_id"], account_id=r["account_id"],
                role=r.get("role") or "member", invited_by=r.get("invited_by"),
                now=r.get("created_at"),
            )

    invite_rows = rows(conn, "workspace_invitations", "created_at")
    counted("workspace_invitations", len(invite_rows))
    if not dry:
        for r in invite_rows:
            db["workspace_invitations"].update_one(
                {"invitation_id": r["id"]},
                {"$setOnInsert": _nonnull({
                    "invitation_id": r["id"], "tenant_id": r["tenant_id"],
                    "email": r.get("email"), "role": r.get("role"),
                    "token_hash": r.get("token_hash"), "invited_by": r.get("invited_by"),
                    "expires_at": r.get("expires_at"), "accepted_at": r.get("accepted_at"),
                    "created_at": r.get("created_at"),
                    "updated_at": r.get("updated_at") or r.get("created_at"),
                    "schema_version": 1,
                })},
                upsert=True,
            )

    for table in SKIP_TABLES:
        try:
            counted(f"{table} (skipped)", len(rows(conn, table)))
        except sqlite3.Error:
            counted(f"{table} (skipped)", 0)
    return report


def snapshot_sqlite_path(db, snapshot_key: str = "managed_control.sqlite3") -> Path:
    """Fetch + verify + decrypt the latest GridFS snapshot to a temp file."""
    import gridfs

    raw_key = os.environ.get(SNAPSHOT_KEY_ENV, "").strip()
    if not raw_key:
        raise SystemExit(f"{SNAPSHOT_KEY_ENV} is required for --from-snapshot")
    key = parse_key_material(raw_key, SNAPSHOT_KEY_ENV)
    bucket = os.environ.get("SUPER_CORTEX_SNAPSHOT_BUCKET", "snapshots")
    fs = gridfs.GridFS(db, collection=bucket)

    def latest(name: str):
        found = fs.find_one({"filename": name}, sort=[("uploadDate", -1)])
        return found.read() if found is not None else None

    ciphertext = latest(snapshot_key)
    manifest_raw = latest(snapshot_key + ".manifest.json")
    if ciphertext is None or manifest_raw is None:
        raise SystemExit(f"snapshot {snapshot_key!r} (or its manifest) not found in GridFS bucket {bucket!r}")
    manifest = json.loads(manifest_raw.decode("utf-8"))

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    signing_key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None,
        info=b"super-cortex:snapshot-manifest-hmac",
    ).derive(key)
    canonical = json.dumps(
        {k: v for k, v in manifest.items() if k != "hmac_sha256"},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    expected = hmac.new(signing_key, canonical, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(manifest.get("hmac_sha256") or "")):
        raise SystemExit("snapshot manifest HMAC verification failed")

    plaintext = decrypt_bytes(ciphertext, key, aad=f"snapshot:{snapshot_key}")
    if hashlib.sha256(plaintext).hexdigest() != manifest.get("plaintext_sha256"):
        raise SystemExit("snapshot plaintext hash mismatch")
    if not plaintext.startswith(b"SQLite format 3\x00"):
        raise SystemExit("decrypted snapshot is not a SQLite database")

    tmp = tempfile.NamedTemporaryFile(
        prefix="managed_control_snapshot_", suffix=".sqlite3", delete=False
    )
    tmp.write(plaintext)
    tmp.close()
    return Path(tmp.name)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sqlite", default=str(Path.home() / ".super-cortex/managed_control.sqlite3"))
    ap.add_argument("--uri", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--from-snapshot", action="store_true",
                    help="migrate the latest GridFS managed_control snapshot instead of a local file")
    args = ap.parse_args()

    uri, db_name = resolve_uri(args.uri)
    client = MongoClient(uri, serverSelectionTimeoutMS=15000)
    db = client[db_name]
    repo = ControlPlaneRepository(db)

    sqlite_path = Path(args.sqlite)
    tmp_path: Path | None = None
    if args.from_snapshot:
        sqlite_path = snapshot_sqlite_path(db)
        tmp_path = sqlite_path
        print(f"snapshot sqlite: {sqlite_path}")
    if not sqlite_path.exists():
        print(f"no SQLite database at {sqlite_path}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    try:
        report = migrate(conn, repo, db, dry=args.dry_run)
    finally:
        conn.close()
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    mode = "DRY RUN" if args.dry_run else "MIGRATED"
    print(f"{mode} -> mongodb://.../{db_name}")
    for table, n in report.items():
        print(f"  {table}: {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
