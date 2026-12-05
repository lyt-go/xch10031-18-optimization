"""结算导出与恢复阶段核销接口。

固定路径放在通用资源路由 /api/{module} 之前注册，避免被动态路径抢先匹配。
"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.services.settlement import SettlementError, settlement_service

router = APIRouter(prefix="/api/settlement", tags=["结算导出与阶段核销"])


class ScopePayload(BaseModel):
    fund_source: str
    phase_id: int


class CorrectionItem(BaseModel):
    fund_id: int
    voucher_no: str
    amount: float


class CorrectPayload(BaseModel):
    original_no: str
    reason: str
    corrections: list[CorrectionItem] = Field(default_factory=list)


class ActualVoucher(BaseModel):
    fund_id: int
    voucher_no: str
    actual_amount: float


class WriteoffPayload(BaseModel):
    receipt_no: str
    actual_vouchers: list[ActualVoucher] = Field(default_factory=list)


class ReceiptNoPayload(BaseModel):
    receipt_no: str


def _guard(call):
    try:
        return call()
    except SettlementError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/phases")
def phases() -> dict[str, Any]:
    """恢复页选源：列出含已归档拨付证据的恢复阶段与资金来源。"""
    return {"items": settlement_service.list_phases()}


@router.post("/receipts")
def issue_receipt(payload: ScopePayload) -> dict[str, Any]:
    """按资金来源+恢复阶段导出结算回执；网络中断重试时凭相同范围返回原下载号。"""
    return _guard(
        lambda: settlement_service.issue_receipt(payload.fund_source, payload.phase_id)
    )


@router.post("/receipts/correct")
def correct_receipt(payload: CorrectPayload) -> dict[str, Any]:
    """金额更正：原下载号保留可回查，另发补正件（新下载号）。"""
    return _guard(
        lambda: settlement_service.correct_receipt(
            payload.original_no,
            [item.model_dump() for item in payload.corrections],
            payload.reason,
        )
    )


@router.get("/receipts")
def list_receipts() -> dict[str, Any]:
    return {"items": settlement_service.list_receipts()}


@router.get("/receipts/{receipt_no}")
def receipt_detail(receipt_no: str) -> dict[str, Any]:
    """按下载号回查回执内容、使用范围、冻结凭条与核销反馈。"""
    return _guard(lambda: settlement_service.get_receipt_detail(receipt_no))


@router.get("/receipts/{receipt_no}/verify")
def verify_receipt(receipt_no: str) -> dict[str, Any]:
    """恢复页核验下载号：内容指纹、范围一致性、当前可用金额、核销状态。"""
    return _guard(lambda: settlement_service.verify_for_rehab(receipt_no))


@router.get("/receipts/{receipt_no}/download")
def download_receipt(receipt_no: str) -> StreamingResponse:
    """按下载号取回同一份结算凭据 CSV（重试内容与范围必须对得上）。"""
    receipt = _guard(lambda: settlement_service.get_receipt_detail(receipt_no))
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        [
            "下载号",
            "回执类型",
            "结算链",
            "资金来源",
            "恢复阶段",
            "经费台账编号",
            "付款凭条编号",
            "归档金额",
            "当前可用金额",
            "付款依据",
            "拨付日期",
            "内容指纹",
        ]
    )
    for item in receipt["items"]:
        writer.writerow(
            [
                receipt["receipt_no"],
                receipt["kind_label"],
                receipt["chain_id"],
                receipt["fund_source"],
                receipt["phase_name"],
                item["fund_id"],
                item["voucher_no"],
                item["archived_amount"],
                item["amount"],
                item["payment_basis"],
                item["pay_date"],
                receipt["content_hash"],
            ]
        )
    filename = f"settlement-{receipt_no}.csv"
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/writeoffs")
def claim_writeoff(payload: WriteoffPayload) -> dict[str, Any]:
    """恢复页凭下载号办理阶段核销，反馈实际签收凭条编号与金额；重复领取不二次核销。"""
    return _guard(
        lambda: settlement_service.claim_writeoff(
            payload.receipt_no,
            [item.model_dump() for item in payload.actual_vouchers],
        )
    )


@router.get("/writeoffs")
def list_writeoffs() -> dict[str, Any]:
    return {"items": settlement_service.list_writeoffs()}


@router.get("/writeoffs/{writeoff_no}")
def writeoff_detail(writeoff_no: str) -> dict[str, Any]:
    """回查核销回执：当时引用的付款凭条、冻结金额与实际签收金额。"""
    return _guard(lambda: settlement_service.get_writeoff_detail(writeoff_no))
