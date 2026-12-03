"""PostgreSQL 16 & SQLite-fallback persistence ledger for KayaGraph MCP."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from src.schemas import AmberEnvelope

logger = logging.getLogger(__name__)

KAYAGRAPH_NAMESPACE_UUID = uuid.UUID("6f4a9b1e-5a8b-4e6c-9f8e-3c1f2e7a4b90")
GENESIS_HASH = "0" * 64


def _canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)


def _normalize_uuid(raw: str | None) -> str:
    if raw:
        try:
            return str(uuid.UUID(raw))
        except ValueError:
            return str(uuid.uuid5(KAYAGRAPH_NAMESPACE_UUID, raw))
    return str(uuid.uuid4())


def deterministic_idempotency_key(
    action_type: str,
    target_system: str,
    payload: dict[str, Any],
    scope_key: str | None = None,
) -> str:
    """Return deterministic UUIDv5 idempotency key for outbox actions."""
    material = scope_key if scope_key is not None else _canonical_json(payload)
    seed = f"{action_type}::{target_system}::{material}"
    return str(uuid.uuid5(KAYAGRAPH_NAMESPACE_UUID, seed))


class ProjectLedger:
    """Durable ledger backed by PostgreSQL 16 when reachable, SQLite otherwise."""

    def __init__(
        self,
        database_url: str | None = None,
        sqlite_path: str | Path | None = None,
        force_sqlite: bool = False,
    ) -> None:
        self.database_url = (
            "" if force_sqlite else (database_url or os.getenv("DATABASE_URL", "")).strip()
        )
        default_sqlite = os.getenv("KAYAGRAPH_SQLITE_PATH", ".cache/kayagraph_ledger.db")
        self.sqlite_path = Path(sqlite_path or default_sqlite)
        self.backend: str = "sqlite"
        self._pg_conn_str: str | None = None

        if self.database_url:
            if self._try_init_postgres():
                self.backend = "postgres"
                self._pg_conn_str = self.database_url
                return

        self._init_sqlite()
        self.backend = "sqlite"

    def _try_init_postgres(self) -> bool:
        try:
            import psycopg
        except ImportError:
            logger.warning("psycopg not installed; falling back to SQLite ledger.")
            return False

        try:
            with psycopg.connect(self.database_url, connect_timeout=2) as conn:
                with conn.cursor() as cur:
                    cur.execute(self._postgres_ddl())
                conn.commit()
            return True
        except Exception as exc:
            logger.info("PostgreSQL unreachable (%s); using SQLite fallback.", exc)
            return False

    def _init_sqlite(self) -> None:
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.sqlite_path) as conn:
            conn.executescript(self._sqlite_ddl())
            conn.commit()

    @staticmethod
    def _postgres_ddl() -> str:
        return """
        CREATE TABLE IF NOT EXISTS parsed_documents (
            sha256 VARCHAR(64) PRIMARY KEY,
            doc_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            page_count INTEGER NOT NULL,
            target_pages JSONB NOT NULL DEFAULT '[]'::jsonb,
            payload JSONB NOT NULL,
            parser_version TEXT NOT NULL DEFAULT '1.0.0',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS project_graph_runs (
            run_id UUID PRIMARY KEY,
            tool_name TEXT NOT NULL,
            project_id TEXT,
            status TEXT NOT NULL,
            calibrated_confidence DOUBLE PRECISION NOT NULL,
            envelope JSONB NOT NULL,
            audit_hash VARCHAR(64) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS action_outbox (
            outbox_id UUID PRIMARY KEY,
            idempotency_key UUID NOT NULL UNIQUE,
            run_id UUID REFERENCES project_graph_runs(run_id) ON DELETE SET NULL,
            action_type TEXT NOT NULL,
            target_system TEXT NOT NULL,
            payload JSONB NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS audit_ledger (
            seq BIGSERIAL PRIMARY KEY,
            entry_id UUID NOT NULL UNIQUE,
            run_id UUID REFERENCES project_graph_runs(run_id) ON DELETE SET NULL,
            tool_name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload JSONB NOT NULL,
            prev_hash VARCHAR(64) NOT NULL,
            entry_hash VARCHAR(64) NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """

    @staticmethod
    def _sqlite_ddl() -> str:
        return """
        CREATE TABLE IF NOT EXISTS parsed_documents (
            sha256 TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            page_count INTEGER NOT NULL,
            target_pages TEXT NOT NULL DEFAULT '[]',
            payload TEXT NOT NULL,
            parser_version TEXT NOT NULL DEFAULT '1.0.0',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS project_graph_runs (
            run_id TEXT PRIMARY KEY,
            tool_name TEXT NOT NULL,
            project_id TEXT,
            status TEXT NOT NULL,
            calibrated_confidence REAL NOT NULL,
            envelope TEXT NOT NULL,
            audit_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS action_outbox (
            outbox_id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            run_id TEXT,
            action_type TEXT NOT NULL,
            target_system TEXT NOT NULL,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS audit_ledger (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id TEXT NOT NULL UNIQUE,
            run_id TEXT,
            tool_name TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload TEXT NOT NULL,
            prev_hash TEXT NOT NULL,
            entry_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """

    def get_parsed_document(self, sha256: str) -> dict[str, Any] | None:
        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT payload FROM parsed_documents WHERE sha256 = %s",
                        (sha256,),
                    )
                    row = cur.fetchone()
                    return row[0] if row else None

        with sqlite3.connect(self.sqlite_path) as conn:
            cur = conn.execute(
                "SELECT payload FROM parsed_documents WHERE sha256 = ?",
                (sha256,),
            )
            row = cur.fetchone()
            return json.loads(row[0]) if row else None

    def save_parsed_document(
        self,
        sha256: str,
        doc_id: str,
        filename: str,
        page_count: int,
        target_pages: list[int],
        payload: dict[str, Any],
        parser_version: str = "1.0.0",
    ) -> None:
        target_json = json.dumps(target_pages)
        payload_json = json.dumps(payload, default=str)

        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO parsed_documents
                            (sha256, doc_id, filename, page_count, target_pages, payload, parser_version)
                        VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
                        ON CONFLICT (sha256) DO UPDATE SET
                            doc_id = EXCLUDED.doc_id,
                            filename = EXCLUDED.filename,
                            page_count = EXCLUDED.page_count,
                            target_pages = EXCLUDED.target_pages,
                            payload = EXCLUDED.payload,
                            parser_version = EXCLUDED.parser_version,
                            updated_at = NOW()
                        """,
                        (
                            sha256,
                            doc_id,
                            filename,
                            page_count,
                            target_json,
                            payload_json,
                            parser_version,
                        ),
                    )
                conn.commit()
            return

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute(
                """
                INSERT INTO parsed_documents
                    (sha256, doc_id, filename, page_count, target_pages, payload, parser_version)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (sha256) DO UPDATE SET
                    doc_id = excluded.doc_id,
                    filename = excluded.filename,
                    page_count = excluded.page_count,
                    target_pages = excluded.target_pages,
                    payload = excluded.payload,
                    parser_version = excluded.parser_version,
                    updated_at = datetime('now')
                """,
                (
                    sha256,
                    doc_id,
                    filename,
                    page_count,
                    target_json,
                    payload_json,
                    parser_version,
                ),
            )
            conn.commit()

    def record_run(
        self,
        envelope: AmberEnvelope[Any],
        project_id: str | None = None,
    ) -> str:
        run_uuid = _normalize_uuid(envelope.run_id)
        envelope_dict = envelope.model_dump(mode="json")
        envelope_json = json.dumps(envelope_dict, default=str)

        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO project_graph_runs
                            (run_id, tool_name, project_id, status, calibrated_confidence, envelope, audit_hash)
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
                        ON CONFLICT (run_id) DO UPDATE SET
                            status = EXCLUDED.status,
                            calibrated_confidence = EXCLUDED.calibrated_confidence,
                            envelope = EXCLUDED.envelope,
                            audit_hash = EXCLUDED.audit_hash
                        """,
                        (
                            run_uuid,
                            envelope.tool_name,
                            project_id,
                            envelope.status,
                            float(envelope.calibrated_confidence),
                            envelope_json,
                            envelope.audit_hash,
                        ),
                    )
                conn.commit()
        else:
            with sqlite3.connect(self.sqlite_path) as conn:
                conn.execute(
                    """
                    INSERT INTO project_graph_runs
                        (run_id, tool_name, project_id, status, calibrated_confidence, envelope, audit_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (run_id) DO UPDATE SET
                        status = excluded.status,
                        calibrated_confidence = excluded.calibrated_confidence,
                        envelope = excluded.envelope,
                        audit_hash = excluded.audit_hash
                    """,
                    (
                        run_uuid,
                        envelope.tool_name,
                        project_id,
                        envelope.status,
                        float(envelope.calibrated_confidence),
                        envelope_json,
                        envelope.audit_hash,
                    ),
                )
                conn.commit()

        self.append_audit(
            tool_name=envelope.tool_name,
            event_type="RUN_RECORDED",
            payload={
                "run_id": run_uuid,
                "status": envelope.status,
                "audit_hash": envelope.audit_hash,
                "calibrated_confidence": envelope.calibrated_confidence,
            },
            run_id=run_uuid,
        )
        return run_uuid

    def enqueue_action(
        self,
        action_type: str,
        target_system: str,
        payload: dict[str, Any],
        run_id: str | None = None,
        scope_key: str | None = None,
        initial_status: str = "pending",
    ) -> tuple[str, str, bool]:
        """Enqueue an idempotent action using deterministic UUIDv5 key."""
        idempotency_key = deterministic_idempotency_key(
            action_type=action_type,
            target_system=target_system,
            payload=payload,
            scope_key=scope_key,
        )
        outbox_id = str(uuid.uuid4())
        run_uuid = _normalize_uuid(run_id) if run_id else None
        payload_json = _canonical_json(payload)

        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO action_outbox
                            (outbox_id, idempotency_key, run_id, action_type, target_system, payload, status)
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s)
                        ON CONFLICT (idempotency_key) DO NOTHING
                        RETURNING outbox_id
                        """,
                        (
                            outbox_id,
                            idempotency_key,
                            run_uuid,
                            action_type,
                            target_system,
                            payload_json,
                            initial_status,
                        ),
                    )
                    inserted_row = cur.fetchone()
                    if inserted_row is None:
                        cur.execute(
                            "SELECT outbox_id FROM action_outbox WHERE idempotency_key = %s",
                            (idempotency_key,),
                        )
                        existing = cur.fetchone()
                        conn.commit()
                        return str(existing[0]), idempotency_key, False
                conn.commit()
            return outbox_id, idempotency_key, True

        with sqlite3.connect(self.sqlite_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO action_outbox
                    (outbox_id, idempotency_key, run_id, action_type, target_system, payload, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (idempotency_key) DO NOTHING
                """,
                (
                    outbox_id,
                    idempotency_key,
                    run_uuid,
                    action_type,
                    target_system,
                    payload_json,
                    initial_status,
                ),
            )
            inserted = cur.rowcount == 1
            if not inserted:
                row = conn.execute(
                    "SELECT outbox_id FROM action_outbox WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                outbox_id = str(row[0])
            conn.commit()
        return outbox_id, idempotency_key, inserted

    def get_outbox_item(self, idempotency_key: str) -> dict[str, Any] | None:
        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT outbox_id, idempotency_key, run_id, action_type, target_system, payload, status FROM action_outbox WHERE idempotency_key = %s",
                        (idempotency_key,),
                    )
                    row = cur.fetchone()
                    if not row:
                        return None
                    return {
                        "outbox_id": str(row[0]),
                        "idempotency_key": str(row[1]),
                        "run_id": str(row[2]) if row[2] else None,
                        "action_type": row[3],
                        "target_system": row[4],
                        "payload": row[5],
                        "status": row[6],
                    }

        with sqlite3.connect(self.sqlite_path) as conn:
            row = conn.execute(
                "SELECT outbox_id, idempotency_key, run_id, action_type, target_system, payload, status FROM action_outbox WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if not row:
                return None
            return {
                "outbox_id": str(row[0]),
                "idempotency_key": str(row[1]),
                "run_id": str(row[2]) if row[2] else None,
                "action_type": row[3],
                "target_system": row[4],
                "payload": json.loads(row[5]),
                "status": row[6],
            }

    def transition_outbox_action(
        self,
        *,
        idempotency_key: str,
        decision: Literal["APPROVED", "REJECTED"],
        reviewer_id: str,
        rationale: str,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Atomically transition AWAITING_HITL -> COMMITTED/REJECTED; block replay duplicates."""
        target_status = "COMMITTED" if decision == "APPROVED" else "REJECTED"
        decided_at = datetime.now(timezone.utc).isoformat()
        existing = self.get_outbox_item(idempotency_key)
        if existing is None:
            raise KeyError(f"Outbox item not found for idempotency_key={idempotency_key}")

        prev_status = str(existing["status"])
        if prev_status in {"COMMITTED", "REJECTED"}:
            cached = dict((existing["payload"] or {}).get("hitl_receipt") or {})
            cached.setdefault("run_id", run_id or existing.get("run_id") or "")
            cached.setdefault("outbox_id", existing["outbox_id"])
            cached.setdefault("idempotency_key", idempotency_key)
            cached.setdefault("decision", "APPROVED" if prev_status == "COMMITTED" else "REJECTED")
            cached.setdefault("previous_status", prev_status)
            cached.setdefault("current_status", prev_status)
            cached.setdefault("reviewer_id", reviewer_id)
            cached.setdefault("rationale", rationale)
            cached.setdefault("decided_at", decided_at)
            cached["duplicate_blocked"] = True
            return cached

        receipt = {
            "run_id": run_id or existing.get("run_id") or "",
            "outbox_id": existing["outbox_id"],
            "idempotency_key": idempotency_key,
            "decision": decision,
            "previous_status": prev_status,
            "current_status": target_status,
            "reviewer_id": reviewer_id,
            "rationale": rationale,
            "duplicate_blocked": False,
            "decided_at": decided_at,
        }
        updated_payload = dict(existing["payload"] or {})
        updated_payload["hitl_receipt"] = receipt
        payload_json = _canonical_json(updated_payload)

        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE action_outbox
                        SET status = %s, payload = %s::jsonb, attempts = attempts + 1, updated_at = NOW()
                        WHERE idempotency_key = %s AND status IN ('AWAITING_HITL', 'pending')
                        RETURNING outbox_id
                        """,
                        (target_status, payload_json, idempotency_key),
                    )
                    updated_row = cur.fetchone()
                conn.commit()
            if updated_row is None:
                return self.transition_outbox_action(
                    idempotency_key=idempotency_key,
                    decision=decision,
                    reviewer_id=reviewer_id,
                    rationale=rationale,
                    run_id=run_id,
                )
        else:
            with sqlite3.connect(self.sqlite_path) as conn:
                cur = conn.execute(
                    """
                    UPDATE action_outbox
                    SET status = ?, payload = ?, attempts = attempts + 1, updated_at = datetime('now')
                    WHERE idempotency_key = ? AND status IN ('AWAITING_HITL', 'pending')
                    """,
                    (target_status, payload_json, idempotency_key),
                )
                changed = cur.rowcount == 1
                conn.commit()
            if not changed:
                return self.transition_outbox_action(
                    idempotency_key=idempotency_key,
                    decision=decision,
                    reviewer_id=reviewer_id,
                    rationale=rationale,
                    run_id=run_id,
                )

        self.append_audit(
            tool_name="approve_or_reject_hitl_gate",
            event_type=f"HITL_{target_status}",
            payload=receipt,
            run_id=run_id or existing.get("run_id"),
        )
        return receipt

    def append_audit(
        self,
        tool_name: str,
        event_type: str,
        payload: dict[str, Any],
        run_id: str | None = None,
    ) -> dict[str, str]:
        """Append a SHA-256 hash-chained audit entry."""
        entry_id = str(uuid.uuid4())
        run_uuid = _normalize_uuid(run_id) if run_id else None
        canonical_payload = _canonical_json(payload)

        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute("LOCK TABLE audit_ledger IN EXCLUSIVE MODE")
                    cur.execute(
                        "SELECT entry_hash FROM audit_ledger ORDER BY seq DESC LIMIT 1"
                    )
                    row = cur.fetchone()
                    prev_hash = row[0] if row else GENESIS_HASH
                    entry_hash = self._hash_chain_step(
                        prev_hash=prev_hash,
                        entry_id=entry_id,
                        tool_name=tool_name,
                        event_type=event_type,
                        canonical_payload=canonical_payload,
                    )
                    cur.execute(
                        """
                        INSERT INTO audit_ledger
                            (entry_id, run_id, tool_name, event_type, payload, prev_hash, entry_hash)
                        VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)
                        """,
                        (
                            entry_id,
                            run_uuid,
                            tool_name,
                            event_type,
                            canonical_payload,
                            prev_hash,
                            entry_hash,
                        ),
                    )
                conn.commit()
            return {
                "entry_id": entry_id,
                "prev_hash": prev_hash,
                "entry_hash": entry_hash,
            }

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT entry_hash FROM audit_ledger ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            prev_hash = row[0] if row else GENESIS_HASH
            entry_hash = self._hash_chain_step(
                prev_hash=prev_hash,
                entry_id=entry_id,
                tool_name=tool_name,
                event_type=event_type,
                canonical_payload=canonical_payload,
            )
            conn.execute(
                """
                INSERT INTO audit_ledger
                    (entry_id, run_id, tool_name, event_type, payload, prev_hash, entry_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    run_uuid,
                    tool_name,
                    event_type,
                    canonical_payload,
                    prev_hash,
                    entry_hash,
                ),
            )
            conn.commit()
        return {
            "entry_id": entry_id,
            "prev_hash": prev_hash,
            "entry_hash": entry_hash,
        }

    @staticmethod
    def _hash_chain_step(
        prev_hash: str,
        entry_id: str,
        tool_name: str,
        event_type: str,
        canonical_payload: str,
    ) -> str:
        preimage = f"{prev_hash}|{entry_id}|{tool_name}|{event_type}|{canonical_payload}"
        return hashlib.sha256(preimage.encode("utf-8")).hexdigest()

    def verify_audit_chain(self) -> tuple[bool, int]:
        """Verify integrity of the entire SHA-256 hash chain."""
        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT entry_id, tool_name, event_type, payload, prev_hash, entry_hash FROM audit_ledger ORDER BY seq ASC"
                    )
                    rows = cur.fetchall()
        else:
            with sqlite3.connect(self.sqlite_path) as conn:
                rows = conn.execute(
                    "SELECT entry_id, tool_name, event_type, payload, prev_hash, entry_hash FROM audit_ledger ORDER BY seq ASC"
                ).fetchall()

        expected_prev = GENESIS_HASH
        for entry_id, tool_name, event_type, payload, prev_hash, entry_hash in rows:
            if prev_hash != expected_prev:
                return False, len(rows)
            payload_obj = json.loads(payload) if isinstance(payload, str) else payload
            expected_hash = self._hash_chain_step(
                prev_hash=prev_hash,
                entry_id=str(entry_id),
                tool_name=tool_name,
                event_type=event_type,
                canonical_payload=_canonical_json(payload_obj),
            )
            if entry_hash != expected_hash:
                return False, len(rows)
            expected_prev = entry_hash
        return True, len(rows)

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        run_uuid = _normalize_uuid(run_id)
        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT envelope FROM project_graph_runs WHERE run_id = %s",
                        (run_uuid,),
                    )
                    row = cur.fetchone()
                    return row[0] if row else None

        with sqlite3.connect(self.sqlite_path) as conn:
            row = conn.execute(
                "SELECT envelope FROM project_graph_runs WHERE run_id = ?",
                (run_uuid,),
            ).fetchone()
            return json.loads(row[0]) if row else None

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        """List recent project_graph_runs ordered newest first."""
        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT run_id, tool_name, project_id, status, calibrated_confidence, audit_hash, created_at
                        FROM project_graph_runs
                        ORDER BY created_at DESC
                        LIMIT %s
                        """,
                        (int(limit),),
                    )
                    rows = cur.fetchall()
                    return [
                        {
                            "run_id": str(r[0]),
                            "tool_name": r[1],
                            "project_id": r[2],
                            "status": r[3],
                            "calibrated_confidence": float(r[4]),
                            "audit_hash": r[5],
                            "created_at": r[6].isoformat() if hasattr(r[6], "isoformat") else str(r[6]),
                        }
                        for r in rows
                    ]

        with sqlite3.connect(self.sqlite_path) as conn:
            rows = conn.execute(
                """
                SELECT run_id, tool_name, project_id, status, calibrated_confidence, audit_hash, created_at
                FROM project_graph_runs
                ORDER BY rowid DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [
                {
                    "run_id": str(r[0]),
                    "tool_name": r[1],
                    "project_id": r[2],
                    "status": r[3],
                    "calibrated_confidence": float(r[4]),
                    "audit_hash": r[5],
                    "created_at": str(r[6]),
                }
                for r in rows
            ]

    def get_audit_entries(self, run_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Return SHA-256 hash-chained audit_ledger entries."""
        run_uuid = _normalize_uuid(run_id) if run_id else None
        if self.backend == "postgres":
            import psycopg

            with psycopg.connect(self._pg_conn_str) as conn:
                with conn.cursor() as cur:
                    if run_uuid:
                        cur.execute(
                            """
                            SELECT seq, entry_id, run_id, tool_name, event_type, prev_hash, entry_hash, created_at
                            FROM audit_ledger
                            WHERE run_id = %s
                            ORDER BY seq ASC
                            LIMIT %s
                            """,
                            (run_uuid, int(limit)),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT seq, entry_id, run_id, tool_name, event_type, prev_hash, entry_hash, created_at
                            FROM audit_ledger
                            ORDER BY seq DESC
                            LIMIT %s
                            """,
                            (int(limit),),
                        )
                    rows = cur.fetchall()
                    return [
                        {
                            "seq": int(r[0]),
                            "entry_id": str(r[1]),
                            "run_id": str(r[2]) if r[2] else None,
                            "tool_name": r[3],
                            "event_type": r[4],
                            "prev_hash": r[5],
                            "entry_hash": r[6],
                            "created_at": r[7].isoformat() if hasattr(r[7], "isoformat") else str(r[7]),
                        }
                        for r in rows
                    ]

        with sqlite3.connect(self.sqlite_path) as conn:
            if run_uuid:
                rows = conn.execute(
                    """
                    SELECT seq, entry_id, run_id, tool_name, event_type, prev_hash, entry_hash, created_at
                    FROM audit_ledger
                    WHERE run_id = ?
                    ORDER BY seq ASC
                    LIMIT ?
                    """,
                    (run_uuid, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT seq, entry_id, run_id, tool_name, event_type, prev_hash, entry_hash, created_at
                    FROM audit_ledger
                    ORDER BY seq DESC
                    LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            return [
                {
                    "seq": int(r[0]),
                    "entry_id": str(r[1]),
                    "run_id": str(r[2]) if r[2] else None,
                    "tool_name": r[3],
                    "event_type": r[4],
                    "prev_hash": r[5],
                    "entry_hash": r[6],
                    "created_at": str(r[7]),
                }
                for r in rows
            ]
