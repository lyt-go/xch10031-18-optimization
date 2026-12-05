"""结算归档仓库：持久化下载回执与阶段核销回执。

与 app.store 中按模块存 JSON 的做法不同，结算下载号与核销回执必须在
网络中断、进程重启后仍可凭编号重取，因此单独建表、单独事务。所有写操作
沿用 BEGIN IMMEDIATE，保证同一下载号的重试/补正在并发下仍然幂等。
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Iterator


class ArchiveStore:
    def __init__(self) -> None:
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS settlement_receipts (
                    receipt_no TEXT PRIMARY KEY,
                    scope_key TEXT NOT NULL,
                    fund_source TEXT NOT NULL,
                    phase_id INTEGER NOT NULL,
                    phase_name TEXT NOT NULL,
                    chain_id INTEGER NOT NULL,
                    version INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    superseded_no TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL,
                    claimed INTEGER NOT NULL DEFAULT 0,
                    writeoff_no TEXT,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS settlement_writeoffs (
                    writeoff_no TEXT PRIMARY KEY,
                    receipt_no TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    phase_id INTEGER NOT NULL,
                    phase_name TEXT NOT NULL,
                    chain_id INTEGER NOT NULL,
                    actual_vouchers TEXT NOT NULL,
                    actual_total REAL NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_receipts_scope ON "
                "settlement_receipts(scope_key, chain_id, version)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_writeoffs_chain ON "
                "settlement_writeoffs(chain_id)"
            )

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """写事务：BEGIN IMMEDIATE 串行化同库写入，提交前调用方负责落库。"""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    # ---- 下载回执 ----
    @staticmethod
    def _receipt_row(row: sqlite3.Row | tuple) -> dict[str, Any]:
        return {
            "receipt_no": row[0],
            "scope_key": row[1],
            "fund_source": row[2],
            "phase_id": row[3],
            "phase_name": row[4],
            "chain_id": row[5],
            "version": row[6],
            "kind": row[7],
            "superseded_no": row[8],
            "reason": row[9],
            "content_hash": row[10],
            "claimed": bool(row[11]),
            "writeoff_no": row[12],
            "payload": json.loads(row[13]),
            "created_at": row[14],
        }

    def get_receipt(self, db: sqlite3.Connection, receipt_no: str) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT receipt_no, scope_key, fund_source, phase_id, phase_name, chain_id, "
            "version, kind, superseded_no, reason, content_hash, claimed, writeoff_no, "
            "payload, created_at FROM settlement_receipts WHERE receipt_no=?",
            (receipt_no,),
        ).fetchone()
        return self._receipt_row(row) if row else None

    def find_active_receipt(
        self, db: sqlite3.Connection, scope_key: str, chain_id: int
    ) -> dict[str, Any] | None:
        """取同一范围+结算链上未被补正取代的最新回执；无则返回 None。"""
        row = db.execute(
            "SELECT receipt_no, scope_key, fund_source, phase_id, phase_name, chain_id, "
            "version, kind, superseded_no, reason, content_hash, claimed, writeoff_no, "
            "payload, created_at FROM settlement_receipts "
            "WHERE scope_key=? AND chain_id=? ORDER BY version DESC LIMIT 1",
            (scope_key, chain_id),
        ).fetchone()
        if not row:
            return None
        receipt = self._receipt_row(row)
        # 最新版本若已被取代，则该链当前没有可直接重取的有效回执
        return None if receipt["kind"] == "corrected" else receipt

    def list_chain_receipts(
        self, db: sqlite3.Connection, chain_id: int
    ) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT receipt_no, scope_key, fund_source, phase_id, phase_name, chain_id, "
            "version, kind, superseded_no, reason, content_hash, claimed, writeoff_no, "
            "payload, created_at FROM settlement_receipts "
            "WHERE chain_id=? ORDER BY version ASC",
            (chain_id,),
        ).fetchall()
        return [self._receipt_row(row) for row in rows]

    def list_receipts(self, db: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT receipt_no, scope_key, fund_source, phase_id, phase_name, chain_id, "
            "version, kind, superseded_no, reason, content_hash, claimed, writeoff_no, "
            "payload, created_at FROM settlement_receipts ORDER BY created_at DESC, receipt_no DESC"
        ).fetchall()
        return [self._receipt_row(row) for row in rows]

    def insert_receipt(self, db: sqlite3.Connection, receipt: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO settlement_receipts (receipt_no, scope_key, fund_source, phase_id, "
            "phase_name, chain_id, version, kind, superseded_no, reason, content_hash, claimed, "
            "writeoff_no, payload, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                receipt["receipt_no"],
                receipt["scope_key"],
                receipt["fund_source"],
                receipt["phase_id"],
                receipt["phase_name"],
                receipt["chain_id"],
                receipt["version"],
                receipt["kind"],
                receipt.get("superseded_no"),
                receipt.get("reason", ""),
                receipt["content_hash"],
                1 if receipt.get("claimed") else 0,
                receipt.get("writeoff_no"),
                json.dumps(receipt["payload"], ensure_ascii=False),
                receipt["created_at"],
            ),
        )

    def mark_receipt_corrected(
        self, db: sqlite3.Connection, receipt_no: str, corrected_no: str
    ) -> None:
        db.execute(
            "UPDATE settlement_receipts SET kind='corrected' WHERE receipt_no=?",
            (receipt_no,),
        )
        db.execute(
            "UPDATE settlement_receipts SET superseded_no=? WHERE receipt_no=?",
            (corrected_no, receipt_no),
        )

    def mark_receipt_claimed(
        self, db: sqlite3.Connection, receipt_no: str, writeoff_no: str
    ) -> None:
        db.execute(
            "UPDATE settlement_receipts SET claimed=1, writeoff_no=? WHERE receipt_no=?",
            (writeoff_no, receipt_no),
        )

    # ---- 核销回执 ----
    @staticmethod
    def _writeoff_row(row: sqlite3.Row | tuple) -> dict[str, Any]:
        return {
            "writeoff_no": row[0],
            "receipt_no": row[1],
            "scope_key": row[2],
            "phase_id": row[3],
            "phase_name": row[4],
            "chain_id": row[5],
            "actual_vouchers": json.loads(row[6]),
            "actual_total": row[7],
            "payload": json.loads(row[8]),
            "created_at": row[9],
        }

    def get_writeoff_by_chain(
        self, db: sqlite3.Connection, chain_id: int
    ) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT writeoff_no, receipt_no, scope_key, phase_id, phase_name, chain_id, "
            "actual_vouchers, actual_total, payload, created_at "
            "FROM settlement_writeoffs WHERE chain_id=? ORDER BY created_at DESC LIMIT 1",
            (chain_id,),
        ).fetchone()
        return self._writeoff_row(row) if row else None

    def get_writeoff_by_receipt(
        self, db: sqlite3.Connection, receipt_no: str
    ) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT writeoff_no, receipt_no, scope_key, phase_id, phase_name, chain_id, "
            "actual_vouchers, actual_total, payload, created_at "
            "FROM settlement_writeoffs WHERE receipt_no=? ORDER BY created_at DESC LIMIT 1",
            (receipt_no,),
        ).fetchone()
        return self._writeoff_row(row) if row else None

    def list_writeoffs_for_chain(
        self, db: sqlite3.Connection, chain_id: int
    ) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT writeoff_no, receipt_no, scope_key, phase_id, phase_name, chain_id, "
            "actual_vouchers, actual_total, payload, created_at "
            "FROM settlement_writeoffs WHERE chain_id=? ORDER BY created_at ASC",
            (chain_id,),
        ).fetchall()
        return [self._writeoff_row(row) for row in rows]

    def get_writeoff(self, db: sqlite3.Connection, writeoff_no: str) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT writeoff_no, receipt_no, scope_key, phase_id, phase_name, chain_id, "
            "actual_vouchers, actual_total, payload, created_at "
            "FROM settlement_writeoffs WHERE writeoff_no=?",
            (writeoff_no,),
        ).fetchone()
        return self._writeoff_row(row) if row else None

    def list_writeoffs(self, db: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT writeoff_no, receipt_no, scope_key, phase_id, phase_name, chain_id, "
            "actual_vouchers, actual_total, payload, created_at "
            "FROM settlement_writeoffs ORDER BY created_at DESC, writeoff_no DESC"
        ).fetchall()
        return [self._writeoff_row(row) for row in rows]

    def insert_writeoff(self, db: sqlite3.Connection, writeoff: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO settlement_writeoffs (writeoff_no, receipt_no, scope_key, phase_id, "
            "phase_name, chain_id, actual_vouchers, actual_total, payload, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                writeoff["writeoff_no"],
                writeoff["receipt_no"],
                writeoff["scope_key"],
                writeoff["phase_id"],
                writeoff["phase_name"],
                writeoff["chain_id"],
                json.dumps(writeoff["actual_vouchers"], ensure_ascii=False),
                writeoff["actual_total"],
                json.dumps(writeoff["payload"], ensure_ascii=False),
                writeoff["created_at"],
            ),
        )


archive_store = ArchiveStore()
