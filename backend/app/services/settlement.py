"""结算导出与阶段核销领域服务。

闭环关系：
  经费支出（已结算归档的拨付证据）
    -- 按「资金来源 + 恢复阶段」选源导出，生成带下载号的结算回执 -->
  灾后恢复（凭下载号在恢复页核验并办理阶段核销）
    -- 把实际签收的凭条编号与金额反馈回经费支出 -->
  经费支出（核销引用可回查当时的付款凭条与实际金额）。

关键不变量：
1. 每份结算回执只包含本次选定资金来源、选定恢复阶段下已归档（已结算）的支出；
2. 同一下载号重取（网络中断重试）返回同一内容与同一使用范围，内容指纹可核验；
3. 同一笔结算（结算链 chain_id）只能被核销一次，重复领取返回既有核销回执而不重复核销；
4. 补正生成补正件并保留原件，原件内容与当时金额始终可回查；
5. 已被核销引用的回执可回查当时冻结的付款凭条、金额以及实际签收反馈。

所有写操作都在 archive_store 的单一连接、单一事务内完成；经费台账（modules 表）
与下载/核销回执表在同一事务内提交，避免跨表部分写入。
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import hashlib
import json
from typing import Any

from app.archive_store import archive_store
from app.store import store

FUND_MODULE = "fund_expend"
REHAB_MODULE = "rehab_plan"
# 已结算（结算归档）及其下游已审计都属于已归档状态，拨付证据持续有效，
# 避免审计确认后核验指纹因状态流转而误报不一致。
ARCHIVED_STATUSES = {"已结算", "已审计"}


class SettlementError(Exception):
    """业务校验失败：消息可直接展示给前端。"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _phase_id_of(fund_row: dict[str, Any]) -> int | None:
    ids = fund_row.get("_cross_refs", {}).get(REHAB_MODULE) or []
    return int(ids[0]) if ids else None


def _evidence_of(fund_row: dict[str, Any]) -> list[dict[str, Any]]:
    evidence = fund_row.get("拨付证据")
    return evidence if isinstance(evidence, list) else []


def _scope_key(fund_source: str, phase_id: int) -> str:
    return f"{fund_source.strip()}::phase-{phase_id}"


def _content_hash(scope_key: str, items: list[dict[str, Any]]) -> str:
    """对使用范围与冻结内容计算指纹；金额固定为两位小数，避免格式抖动。"""
    digest_base = {
        "scope_key": scope_key,
        "items": [
            {
                "fund_id": item["fund_id"],
                "voucher_no": item["voucher_no"],
                "amount": round(float(item["amount"]), 2),
                "payment_basis": item["payment_basis"],
                "pay_date": item["pay_date"],
            }
            for item in items
        ],
    }
    encoded = json.dumps(digest_base, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class SettlementService:
    # ---------- 选源：恢复阶段与资金来源 ----------
    def list_phases(self) -> list[dict[str, Any]]:
        """列出存在已归档拨付证据的恢复阶段及其可选资金来源。"""
        with closing(store.connect()) as db:
            rehab_by_id = {int(row["id"]): row for row in store.read(db, REHAB_MODULE)}
            grouped: dict[int, dict[str, Any]] = {}
            for fund_row in store.read(db, FUND_MODULE):
                if fund_row.get("status") not in ARCHIVED_STATUSES:
                    continue
                phase_id = _phase_id_of(fund_row)
                evidence = _evidence_of(fund_row)
                if phase_id is None or not evidence:
                    continue
                bucket = grouped.setdefault(
                    phase_id, {"sources": set(), "evidence_count": 0}
                )
                bucket["sources"].add(str(fund_row.get("资金来源", "")).strip())
                bucket["evidence_count"] += len(evidence)
        return [
            {
                "phase_id": phase_id,
                "phase_name": rehab_by_id.get(phase_id, {}).get(
                    "恢复区域", f"恢复阶段 {phase_id}"
                ),
                "rehab_status": rehab_by_id.get(phase_id, {}).get("status", ""),
                "sources": sorted(grouped[phase_id]["sources"]),
                "evidence_count": grouped[phase_id]["evidence_count"],
            }
            for phase_id in sorted(grouped)
        ]

    def _archived_items(
        self, db, fund_source: str, phase_id: int
    ) -> list[dict[str, Any]]:
        """取出本次选源+恢复阶段下、且已归档的支出凭条。

        未结算、其他资金来源、其他恢复阶段的支出一律排除，保证回执范围可对上。
        """
        source = fund_source.strip()
        items: list[dict[str, Any]] = []
        for fund_row in store.read(db, FUND_MODULE):
            if fund_row.get("status") not in ARCHIVED_STATUSES:
                continue
            if str(fund_row.get("资金来源", "")).strip() != source:
                continue
            if _phase_id_of(fund_row) != phase_id:
                continue
            for evidence in _evidence_of(fund_row):
                amount = float(
                    evidence.get("当前可用金额", evidence.get("拨付金额", 0)) or 0
                )
                items.append(
                    {
                        "fund_id": int(fund_row["id"]),
                        "fund_item": fund_row.get("支出项目", ""),
                        "fund_source": source,
                        "phase_id": phase_id,
                        "voucher_no": evidence.get("凭条编号", ""),
                        "voucher_origin_no": evidence.get("凭条编号", ""),
                        "amount": amount,
                        "archived_amount": float(evidence.get("拨付金额", 0) or 0),
                        "payment_basis": evidence.get("付款依据", ""),
                        "pay_date": evidence.get("拨付日期", ""),
                    }
                )
        items.sort(key=lambda item: (item["fund_id"], item["voucher_no"]))
        return items

    def _phase(self, db, phase_id: int) -> dict[str, Any]:
        rehab = next(
            (row for row in store.read(db, REHAB_MODULE) if int(row["id"]) == phase_id),
            None,
        )
        if rehab is None:
            raise SettlementError(f"恢复阶段 {phase_id} 不存在")
        return rehab

    # ---------- 下载号：创建/重试（幂等） ----------
    def issue_receipt(self, fund_source: str, phase_id: int) -> dict[str, Any]:
        if not fund_source or not fund_source.strip():
            raise SettlementError("必须选定资金来源")
        with archive_store.transaction() as db:
            rehab = self._phase(db, phase_id)
            phase_name = rehab.get("恢复区域", f"恢复阶段 {phase_id}")
            scope_key = _scope_key(fund_source, phase_id)
            items = self._archived_items(db, fund_source, phase_id)
            if not items:
                raise SettlementError(
                    "该资金来源与恢复阶段下没有已结算归档的拨付证据，无法导出结算回执"
                )
            chain_id = self._chain_id(fund_source, phase_id, items)
            fingerprint = _content_hash(scope_key, items)
            active = archive_store.find_active_receipt(db, scope_key, chain_id)
            if active is not None:
                # 网络中断重试：范围与内容未变则原样重取旧号，绝不生成新号
                if active["content_hash"] == fingerprint:
                    return self._public_receipt(db, active, replayed=True)
                raise SettlementError(
                    "同一范围存在内容不一致的在途回执，请先完成补正后再导出"
                )
            receipt = {
                "receipt_no": self._new_receipt_no(db, "XZ"),
                "scope_key": scope_key,
                "fund_source": fund_source.strip(),
                "phase_id": phase_id,
                "phase_name": phase_name,
                "chain_id": chain_id,
                "version": self._next_version(db, chain_id),
                "kind": "original",
                "superseded_no": None,
                "reason": "",
                "content_hash": fingerprint,
                "claimed": False,
                "writeoff_no": None,
                "created_at": _now(),
                "payload": {
                    "scope": {
                        "fund_source": fund_source.strip(),
                        "phase_id": phase_id,
                        "phase_name": phase_name,
                        "archived_only": True,
                    },
                    "items": items,
                    "total_amount": round(sum(i["amount"] for i in items), 2),
                    "item_count": len(items),
                },
            }
            archive_store.insert_receipt(db, receipt)
            return self._public_receipt(db, receipt, replayed=False)

    def _chain_id(
        self, fund_source: str, phase_id: int, items: list[dict[str, Any]]
    ) -> int:
        """结算链：同一资金来源+阶段+同一组归档凭条视为同一笔结算。

        补正只改金额不改凭条集合，chain_id 保持稳定，据此防止重复核销。
        """
        basis = fund_source.strip() + "|" + str(phase_id) + "|" + ",".join(
            f"{item['fund_id']}:{item['voucher_origin_no']}" for item in items
        )
        return int(hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12], 16)

    def _next_version(self, db, chain_id: int) -> int:
        rows = archive_store.list_chain_receipts(db, chain_id)
        return max((row["version"] for row in rows), default=0) + 1

    @staticmethod
    def _new_receipt_no(db, prefix: str) -> str:
        today = datetime.now().strftime("%Y%m%d")
        seq = max(
            (
                int(row["receipt_no"].rsplit("-", 1)[-1])
                for row in archive_store.list_receipts(db)
                if row["receipt_no"].startswith(f"{prefix}-{today}-")
                and row["receipt_no"].rsplit("-", 1)[-1].isdigit()
            ),
            default=0,
        )
        return f"{prefix}-{today}-{seq + 1:04d}"

    @staticmethod
    def _new_writeoff_no(db) -> str:
        today = datetime.now().strftime("%Y%m%d")
        seq = max(
            (
                int(row["writeoff_no"].rsplit("-", 1)[-1])
                for row in archive_store.list_writeoffs(db)
                if row["writeoff_no"].startswith(f"HX-{today}-")
                and row["writeoff_no"].rsplit("-", 1)[-1].isdigit()
            ),
            default=0,
        )
        return f"HX-{today}-{seq + 1:04d}"

    # ---------- 补正：金额更正，保留原件 ----------
    def correct_receipt(
        self,
        original_no: str,
        corrections: list[dict[str, Any]],
        reason: str,
    ) -> dict[str, Any]:
        if not reason or not reason.strip():
            raise SettlementError("补正必须填写更正原因")
        if not corrections:
            raise SettlementError("没有有效的补正项")
        with archive_store.transaction() as db:
            original = archive_store.get_receipt(db, original_no)
            if original is None:
                raise SettlementError(f"下载号 {original_no} 不存在，无法补正")
            if original["kind"] == "corrected":
                raise SettlementError("该下载号已被补正取代，应对其最新补正件继续处理")

            correction_map: dict[tuple[int, str], float] = {}
            for entry in corrections:
                voucher_no = str(entry.get("voucher_no", "")).strip()
                fund_id = entry.get("fund_id")
                if not voucher_no or fund_id is None:
                    raise SettlementError(
                        "补正项必须包含经费台账编号 fund_id 与凭条编号 voucher_no"
                    )
                amount = float(entry.get("amount"))
                if amount < 0:
                    raise SettlementError("更正金额不能为负数")
                correction_map[(int(fund_id), voucher_no)] = round(amount, 2)

            old_items = original["payload"]["items"]
            unknown = [
                f"{fund_id}/{voucher_no}"
                for fund_id, voucher_no in correction_map
                if not any(
                    item["fund_id"] == fund_id
                    and item["voucher_origin_no"] == voucher_no
                    for item in old_items
                )
            ]
            if unknown:
                raise SettlementError(
                    f"补正凭条不在原下载号范围内：{'、'.join(unknown)}"
                )

            # 1) 同一事务回写经费支出：记录更正历史，更新当前可用金额，原件金额保留
            fund_rows = store.read(db, FUND_MODULE)
            self._apply_corrections_to_fund(
                fund_rows, original, correction_map, reason.strip()
            )
            store.write(db, FUND_MODULE, fund_rows)

            # 2) 以最新可用金额重建同一范围内容，生成补正件（原下载号保留可回查）
            items = self._archived_items(
                db, original["fund_source"], original["phase_id"]
            )
            fingerprint = _content_hash(original["scope_key"], items)
            corrected_no = self._new_receipt_no(db, "BZ")
            corrected = {
                "receipt_no": corrected_no,
                "scope_key": original["scope_key"],
                "fund_source": original["fund_source"],
                "phase_id": original["phase_id"],
                "phase_name": original["phase_name"],
                "chain_id": original["chain_id"],
                "version": self._next_version(db, original["chain_id"]),
                "kind": "amended",
                "superseded_no": original_no,
                "reason": reason.strip(),
                "content_hash": fingerprint,
                "claimed": False,
                "writeoff_no": None,
                "created_at": _now(),
                "payload": {
                    "scope": original["payload"]["scope"],
                    "items": items,
                    "total_amount": round(sum(i["amount"] for i in items), 2),
                    "item_count": len(items),
                    "original_receipt_no": original_no,
                    "original_content_hash": original["content_hash"],
                    "corrections": [
                        {
                            "fund_id": fund_id,
                            "voucher_no": voucher_no,
                            "corrected_amount": amount,
                        }
                        for (fund_id, voucher_no), amount in sorted(correction_map.items())
                    ],
                },
            }
            archive_store.mark_receipt_corrected(db, original_no, corrected_no)
            archive_store.insert_receipt(db, corrected)
            return self._public_receipt(db, corrected, replayed=False)

    def _apply_corrections_to_fund(
        self,
        fund_rows: list[dict[str, Any]],
        receipt: dict[str, Any],
        correction_map: dict[tuple[int, str], float],
        reason: str,
    ) -> None:
        for (fund_id, voucher_no), new_amount in correction_map.items():
            fund_row = next((row for row in fund_rows if int(row["id"]) == fund_id), None)
            if fund_row is None:
                raise SettlementError(f"经费台账 {fund_id} 不存在或已归档移除")
            evidence_list = _evidence_of(fund_row)
            target = next(
                (item for item in evidence_list if item.get("凭条编号") == voucher_no),
                None,
            )
            if target is None:
                raise SettlementError(f"经费台账 {fund_id} 下找不到凭条 {voucher_no}")
            old_amount = float(
                target.get("当前可用金额", target.get("拨付金额", 0)) or 0
            )
            target.setdefault("更正记录", []).append(
                {
                    "原下载号": receipt["receipt_no"],
                    "更正前金额": old_amount,
                    "更正后金额": new_amount,
                    "更正原因": reason,
                    "更正时间": _now(),
                }
            )
            target["当前可用金额"] = new_amount

    # ---------- 恢复页：凭下载号核验并办理阶段核销 ----------
    def claim_writeoff(
        self,
        receipt_no: str,
        actual_vouchers: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not actual_vouchers:
            raise SettlementError("阶段核销必须反馈实际签收的凭条编号与金额")
        with archive_store.transaction() as db:
            receipt = archive_store.get_receipt(db, receipt_no)
            if receipt is None:
                raise SettlementError(f"下载号 {receipt_no} 不存在，无法核验")
            if receipt["kind"] == "corrected":
                latest = self._latest_chain_receipt(db, receipt["chain_id"])
                raise SettlementError(
                    f"下载号 {receipt_no} 已被补正件 {latest['receipt_no']} 取代，"
                    "请使用补正件办理核销，原件仍可回查"
                )

            # 防重复核销：同一结算链已核销则原样返回既有回执，不二次入账
            existing = archive_store.get_writeoff_by_chain(db, receipt["chain_id"])
            if existing is not None:
                return self._public_writeoff(
                    db, existing,
                    reused=True,
                    message="该结算已办理过阶段核销，重复领取未再次核销",
                )

            frozen_items = receipt["payload"]["items"]
            frozen_index = {
                (item["fund_id"], item["voucher_origin_no"]): item
                for item in frozen_items
            }
            normalized: list[dict[str, Any]] = []
            seen: set[tuple[int, str]] = set()
            for feedback in actual_vouchers:
                voucher_no = str(feedback.get("voucher_no", "")).strip()
                fund_id = feedback.get("fund_id")
                actual_amount = feedback.get("actual_amount")
                if not voucher_no or fund_id is None or actual_amount is None:
                    raise SettlementError(
                        "每条签收反馈必须包含 fund_id、voucher_no、actual_amount"
                    )
                key = (int(fund_id), voucher_no)
                if key in seen:
                    raise SettlementError(f"凭条 {voucher_no} 在本次反馈中重复出现")
                seen.add(key)
                frozen = frozen_index.get(key)
                if frozen is None:
                    raise SettlementError(
                        f"凭条 {voucher_no} 不在下载号 {receipt_no} 的使用范围内，不能据此核销"
                    )
                actual_amount = float(actual_amount)
                if actual_amount < 0:
                    raise SettlementError("实际签收金额不能为负数")
                normalized.append(
                    {
                        "fund_id": key[0],
                        "voucher_no": voucher_no,
                        "actual_amount": round(actual_amount, 2),
                        "receipt_amount": round(float(frozen["amount"]), 2),
                        "payment_basis": frozen["payment_basis"],
                    }
                )
            if len(normalized) != len(frozen_items):
                raise SettlementError(
                    f"下载号含 {len(frozen_items)} 条归档凭条，本次仅反馈 {len(normalized)} 条，"
                    "阶段核销须逐笔反馈实际签收情况"
                )

            actual_total = round(sum(i["actual_amount"] for i in normalized), 2)
            writeoff = {
                "writeoff_no": self._new_writeoff_no(db),
                "receipt_no": receipt_no,
                "scope_key": receipt["scope_key"],
                "phase_id": receipt["phase_id"],
                "phase_name": receipt["phase_name"],
                "chain_id": receipt["chain_id"],
                "actual_vouchers": normalized,
                "actual_total": actual_total,
                "created_at": _now(),
                "payload": {
                    "fund_source": receipt["fund_source"],
                    "receipt_content_hash": receipt["content_hash"],
                    "receipt_total": receipt["payload"]["total_amount"],
                    "frozen_items": frozen_items,
                },
            }
            archive_store.insert_writeoff(db, writeoff)
            archive_store.mark_receipt_claimed(db, receipt_no, writeoff["writeoff_no"])

            # 实际签收凭条与金额反馈回经费支出（同一事务）
            fund_rows = store.read(db, FUND_MODULE)
            self._feedback_to_fund(fund_rows, receipt, normalized, writeoff["writeoff_no"])
            store.write(db, FUND_MODULE, fund_rows)
            return self._public_writeoff(
                db, writeoff,
                reused=False,
                message="阶段核销已办理，实际签收凭条与金额已反馈经费支出",
            )

    def _feedback_to_fund(
        self,
        fund_rows: list[dict[str, Any]],
        receipt: dict[str, Any],
        normalized: list[dict[str, Any]],
        writeoff_no: str,
    ) -> None:
        by_fund: dict[int, list[dict[str, Any]]] = {}
        for item in normalized:
            by_fund.setdefault(item["fund_id"], []).append(item)
        for fund_id, items in by_fund.items():
            fund_row = next((row for row in fund_rows if int(row["id"]) == fund_id), None)
            if fund_row is None:
                continue
            feedback = fund_row.setdefault("核销反馈", [])
            for item in items:
                feedback.append(
                    {
                        "核销回执号": writeoff_no,
                        "下载号": receipt["receipt_no"],
                        "恢复阶段": receipt["phase_name"],
                        "凭条编号": item["voucher_no"],
                        "实际签收金额": item["actual_amount"],
                        "回执金额": item["receipt_amount"],
                        "反馈时间": _now(),
                    }
                )

    # ---------- 查询/回查 ----------
    def get_receipt_detail(self, receipt_no: str) -> dict[str, Any]:
        with archive_store.transaction() as db:
            receipt = archive_store.get_receipt(db, receipt_no)
            if receipt is None:
                raise SettlementError(f"下载号 {receipt_no} 不存在")
            return self._public_receipt(db, receipt, replayed=False)

    def get_writeoff_detail(self, writeoff_no: str) -> dict[str, Any]:
        with archive_store.transaction() as db:
            writeoff = archive_store.get_writeoff(db, writeoff_no)
            if writeoff is None:
                raise SettlementError(f"核销回执号 {writeoff_no} 不存在")
            receipt = archive_store.get_receipt(db, writeoff["receipt_no"])
            return self._public_writeoff(db, writeoff, reused=False, message="回查成功")

    def list_receipts(self) -> list[dict[str, Any]]:
        with archive_store.transaction() as db:
            return [
                self._public_receipt(db, row, replayed=False)
                for row in archive_store.list_receipts(db)
            ]

    def list_writeoffs(self) -> list[dict[str, Any]]:
        with archive_store.transaction() as db:
            result = []
            for writeoff in archive_store.list_writeoffs(db):
                receipt = archive_store.get_receipt(db, writeoff["receipt_no"])
                result.append(
                    self._public_writeoff(db, writeoff, reused=False, message="")
                )
            return result

    def verify_for_rehab(self, receipt_no: str) -> dict[str, Any]:
        """恢复页核验：返回使用范围、内容指纹、归档凭条、当前可用金额与核销状态。"""
        with archive_store.transaction() as db:
            receipt = archive_store.get_receipt(db, receipt_no)
            if receipt is None:
                raise SettlementError(f"下载号 {receipt_no} 不存在")
            current_items = self._archived_items(
                db, receipt["fund_source"], receipt["phase_id"]
            )
            current_hash = _content_hash(receipt["scope_key"], current_items)
            writeoff = archive_store.get_writeoff_by_receipt(db, receipt_no)
            public = self._public_receipt(db, receipt, replayed=False)
            public["verification"] = {
                "content_intact": receipt["content_hash"] == current_hash,
                "frozen_hash": receipt["content_hash"],
                "current_hash": current_hash,
                "already_claimed": receipt["claimed"],
                "writeoff_no": receipt["writeoff_no"],
                "latest_receipt_no": self._latest_chain_receipt(
                    db, receipt["chain_id"]
                )["receipt_no"],
                "writeoff_feedback": writeoff["actual_vouchers"] if writeoff else None,
                "current_available_items": current_items,
            }
            return public

    # ---------- 组装输出 ----------
    def _public_receipt(self, db, receipt: dict[str, Any], *, replayed: bool) -> dict[str, Any]:
        writeoff = archive_store.get_writeoff_by_receipt(db, receipt["receipt_no"])
        return {
            "receipt_no": receipt["receipt_no"],
            "download_no": receipt["receipt_no"],
            "replayed": replayed,
            "kind": receipt["kind"],
            "kind_label": {"original": "首件", "amended": "补正件", "corrected": "已被补正"}.get(
                receipt["kind"], receipt["kind"]
            ),
            "version": receipt["version"],
            "chain_id": receipt["chain_id"],
            "superseded_no": receipt.get("superseded_no"),
            "reason": receipt.get("reason", ""),
            "fund_source": receipt["fund_source"],
            "phase_id": receipt["phase_id"],
            "phase_name": receipt["phase_name"],
            "scope": receipt["payload"]["scope"],
            "content_hash": receipt["content_hash"],
            "claimed": receipt["claimed"],
            "writeoff_no": receipt.get("writeoff_no"),
            "items": receipt["payload"]["items"],
            "total_amount": receipt["payload"]["total_amount"],
            "item_count": receipt["payload"]["item_count"],
            "created_at": receipt["created_at"],
            "writeoff_feedback": writeoff["actual_vouchers"] if writeoff else None,
        }

    def _public_writeoff(
        self, db, writeoff: dict[str, Any], *, reused: bool, message: str
    ) -> dict[str, Any]:
        receipt = archive_store.get_receipt(db, writeoff["receipt_no"])
        return {
            "writeoff_no": writeoff["writeoff_no"],
            "reused": reused,
            "message": message,
            "receipt_no": writeoff["receipt_no"],
            "chain_id": writeoff["chain_id"],
            "scope_key": writeoff["scope_key"],
            "phase_id": writeoff["phase_id"],
            "phase_name": writeoff["phase_name"],
            "fund_source": writeoff["payload"]["fund_source"],
            "actual_vouchers": writeoff["actual_vouchers"],
            "actual_total": writeoff["actual_total"],
            "receipt_total": writeoff["payload"]["receipt_total"],
            "receipt_content_hash": writeoff["payload"]["receipt_content_hash"],
            "frozen_items": writeoff["payload"]["frozen_items"],
            "created_at": writeoff["created_at"],
            "receipt_status": receipt["kind"] if receipt else None,
        }

    def _latest_chain_receipt(self, db, chain_id: int) -> dict[str, Any]:
        rows = archive_store.list_chain_receipts(db, chain_id)
        if not rows:
            raise SettlementError(f"结算链 {chain_id} 没有任何下载回执")
        return max(rows, key=lambda row: row["version"])


settlement_service = SettlementService()
