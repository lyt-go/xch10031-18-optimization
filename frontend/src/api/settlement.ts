import { request } from './client'

/** 结算导出与恢复阶段核销相关契约，与后端 app/routers/settlement.py 对齐。 */

export type SettlementPhase = {
  phase_id: number
  phase_name: string
  rehab_status: string
  sources: string[]
  evidence_count: number
}

export type ReceiptItem = {
  fund_id: number
  fund_item: string
  fund_source: string
  phase_id: number
  voucher_no: string
  voucher_origin_no: string
  amount: number
  archived_amount: number
  payment_basis: string
  pay_date: string
}

export type ActualVoucher = {
  fund_id: number
  voucher_no: string
  actual_amount: number
  receipt_amount?: number
  payment_basis?: string
}

export type Verification = {
  content_intact: boolean
  frozen_hash: string
  current_hash: string
  already_claimed: boolean
  writeoff_no: string | null
  latest_receipt_no: string
  writeoff_feedback: ActualVoucher[] | null
  current_available_items: ReceiptItem[]
}

export type Receipt = {
  receipt_no: string
  download_no: string
  replayed: boolean
  kind: 'original' | 'amended' | 'corrected' | string
  kind_label: string
  version: number
  chain_id: number
  superseded_no: string | null
  reason: string
  fund_source: string
  phase_id: number
  phase_name: string
  scope: { fund_source: string; phase_id: number; phase_name: string; archived_only: boolean }
  content_hash: string
  claimed: boolean
  writeoff_no: string | null
  items: ReceiptItem[]
  total_amount: number
  item_count: number
  created_at: string
  writeoff_feedback: ActualVoucher[] | null
  verification?: Verification
}

export type Writeoff = {
  writeoff_no: string
  reused: boolean
  message: string
  receipt_no: string
  chain_id: number
  scope_key: string
  phase_id: number
  phase_name: string
  fund_source: string
  actual_vouchers: ActualVoucher[]
  actual_total: number
  receipt_total: number
  receipt_content_hash: string
  frozen_items: ReceiptItem[]
  created_at: string
  receipt_status: string | null
}

export type CorrectionInput = { fund_id: number; voucher_no: string; amount: number }

async function asJson<T>(response: Response): Promise<T> {
  const payload = await response.json()
  if (!response.ok) {
    throw new Error(payload?.detail ?? `接口返回 ${response.status}`)
  }
  return payload as T
}

export async function listSettlementPhases(): Promise<SettlementPhase[]> {
  const response = await request('/api/settlement/phases')
  const payload = await asJson<{ items: SettlementPhase[] }>(response)
  return payload.items
}

export async function issueSettlementReceipt(
  fundSource: string,
  phaseId: number,
): Promise<Receipt> {
  const response = await request('/api/settlement/receipts', {
    method: 'POST',
    body: JSON.stringify({ fund_source: fundSource, phase_id: phaseId }),
  })
  return asJson<Receipt>(response)
}

export async function correctSettlementReceipt(
  originalNo: string,
  reason: string,
  corrections: CorrectionInput[],
): Promise<Receipt> {
  const response = await request('/api/settlement/receipts/correct', {
    method: 'POST',
    body: JSON.stringify({ original_no: originalNo, reason, corrections }),
  })
  return asJson<Receipt>(response)
}

export async function listReceipts(): Promise<Receipt[]> {
  const response = await request('/api/settlement/receipts')
  const payload = await asJson<{ items: Receipt[] }>(response)
  return payload.items
}

export async function getReceipt(receiptNo: string): Promise<Receipt> {
  const response = await request(`/api/settlement/receipts/${encodeURIComponent(receiptNo)}`)
  return asJson<Receipt>(response)
}

export async function verifyReceipt(receiptNo: string): Promise<Receipt> {
  const response = await request(
    `/api/settlement/receipts/${encodeURIComponent(receiptNo)}/verify`,
  )
  return asJson<Receipt>(response)
}

export async function claimWriteoff(
  receiptNo: string,
  actualVouchers: { fund_id: number; voucher_no: string; actual_amount: number }[],
): Promise<Writeoff> {
  const response = await request('/api/settlement/writeoffs', {
    method: 'POST',
    body: JSON.stringify({ receipt_no: receiptNo, actual_vouchers: actualVouchers }),
  })
  return asJson<Writeoff>(response)
}

export async function listWriteoffs(): Promise<Writeoff[]> {
  const response = await request('/api/settlement/writeoffs')
  const payload = await asJson<{ items: Writeoff[] }>(response)
  return payload.items
}

export async function getWriteoff(writeoffNo: string): Promise<Writeoff> {
  const response = await request(`/api/settlement/writeoffs/${encodeURIComponent(writeoffNo)}`)
  return asJson<Writeoff>(response)
}

/** 凭下载号取回同一份结算凭据 CSV；同号重试内容与范围一致。 */
export async function downloadReceiptCsv(receiptNo: string): Promise<void> {
  const response = await request(
    `/api/settlement/receipts/${encodeURIComponent(receiptNo)}/download`,
  )
  if (!response.ok) throw new Error('结算凭据取回失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `settlement-${receiptNo}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}
