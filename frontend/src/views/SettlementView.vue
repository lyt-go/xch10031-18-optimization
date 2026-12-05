<template>
  <section class="page settlement-page" data-testid="settlement-page">
    <header class="page-head">
      <div>
        <h2>结算导出与阶段核销</h2>
        <p class="page-desc">
          经费支出按「资金来源 + 恢复阶段」导出已归档拨付证据并生成下载号；灾后恢复凭下载号核验办理阶段核销，
          实际签收凭条与金额反馈回经费支出。下载号可重取、内容可核验、同一结算不重复核销。
        </p>
      </div>
    </header>

    <div class="tab-bar" role="tablist">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        class="tab-btn"
        :class="{ active: activeTab === tab.key }"
        :data-testid="`tab-${tab.key}`"
        @click="switchTab(tab.key)"
      >
        {{ tab.label }}
      </button>
    </div>

    <p v-if="errorMessage" class="error-text" data-testid="settle-error">{{ errorMessage }}</p>
    <p v-if="noticeMessage" class="notice-text" data-testid="settle-notice">{{ noticeMessage }}</p>

    <!-- ============ 页签一：财务导出 ============ -->
    <div v-if="activeTab === 'finance'" class="tab-panel">
      <form class="filter-bar" @submit.prevent="onIssue">
        <label class="filter-item">
          <span>恢复阶段</span>
          <select v-model.number="phaseId" data-testid="select-phase" required>
            <option v-for="phase in phases" :key="phase.phase_id" :value="phase.phase_id">
              {{ phase.phase_name }}（{{ phase.evidence_count }} 条已归档凭条）
            </option>
          </select>
        </label>
        <label class="filter-item">
          <span>资金来源</span>
          <select v-model="fundSource" data-testid="select-source" required>
            <option v-for="source in currentSources" :key="source" :value="source">{{ source }}</option>
          </select>
        </label>
        <button class="btn primary" type="submit" :disabled="busy" data-testid="btn-issue">
          {{ busy ? '处理中…' : '导出结算回执（下载号）' }}
        </button>
      </form>

      <article v-if="issued" class="receipt-card" data-testid="issued-receipt">
        <div class="receipt-head">
          <div>
            <strong class="receipt-no">{{ issued.receipt_no }}</strong>
            <span class="badge" :class="`kind-${issued.kind}`">{{ issued.kind_label }}</span>
            <span v-if="issued.replayed" class="badge replayed" data-testid="replayed-badge">网络重试·原号重取</span>
            <span v-if="issued.claimed" class="badge claimed">已用于核销 {{ issued.writeoff_no }}</span>
          </div>
          <div class="row-actions">
            <button class="btn" type="button" data-testid="btn-download" @click="onDownload(issued.receipt_no)">
              凭下载号取回 CSV
            </button>
            <button
              v-if="issued.kind !== 'corrected'"
              class="btn"
              type="button"
              data-testid="btn-open-correct"
              @click="openCorrect(issued)"
            >
              金额补正
            </button>
          </div>
        </div>
        <dl class="scope-grid">
          <div><dt>资金来源</dt><dd>{{ issued.fund_source }}</dd></div>
          <div><dt>恢复阶段</dt><dd>{{ issued.phase_name }}</dd></div>
          <div><dt>结算链</dt><dd>{{ issued.chain_id }}</dd></div>
          <div><dt>内容指纹</dt><dd class="mono hash">{{ issued.content_hash.slice(0, 18) }}…</dd></div>
          <div><dt>凭条数</dt><dd>{{ issued.item_count }}</dd></div>
          <div><dt>合计金额</dt><dd class="money">¥{{ formatMoney(issued.total_amount) }}</dd></div>
        </dl>
        <p v-if="issued.reason" class="amend-reason">补正原因：{{ issued.reason }}</p>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>台账</th><th>付款凭条编号</th><th>付款依据</th><th>拨付日期</th><th>归档金额</th><th>当前可用金额</th></tr>
            </thead>
            <tbody>
              <tr v-for="item in issued.items" :key="`${item.fund_id}-${item.voucher_no}`">
                <td>#{{ item.fund_id }} {{ item.fund_item }}</td>
                <td class="mono">{{ item.voucher_no }}</td>
                <td>{{ item.payment_basis }}</td>
                <td>{{ item.pay_date }}</td>
                <td class="money">¥{{ formatMoney(item.archived_amount) }}</td>
                <td class="money" :class="{ amended: item.amount !== item.archived_amount }">
                  ¥{{ formatMoney(item.amount) }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </article>

      <!-- 补正弹窗 -->
      <div v-if="correctOpen" class="modal-backdrop" data-testid="correct-modal">
        <form class="modal" @submit.prevent="onCorrect">
          <h3>金额补正（保留原件，另发补正件）</h3>
          <p class="page-desc">原下载号 {{ correctTarget?.receipt_no }} 仍可回查历史原件与原金额。</p>
          <label class="create-field">
            <span>更正原因</span>
            <input v-model="correctReason" data-testid="correct-reason" required placeholder="例如：审计核对后更正付款依据金额" />
          </label>
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th>凭条编号</th><th>归档金额</th><th>更正后金额</th></tr></thead>
              <tbody>
                <tr v-for="row in correctRows" :key="`${row.fund_id}-${row.voucher_no}`">
                  <td class="mono">{{ row.voucher_no }}</td>
                  <td class="money">¥{{ formatMoney(row.archived_amount) }}</td>
                  <td>
                    <input
                      v-model.number="row.amount"
                      type="number"
                      min="0"
                      step="0.01"
                      :data-testid="`correct-amount-${row.voucher_no}`"
                      required
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="page-actions">
            <button class="btn" type="button" @click="correctOpen = false">取消</button>
            <button class="btn primary" type="submit" :disabled="busy" data-testid="btn-submit-correct">
              生成补正件
            </button>
          </div>
        </form>
      </div>
    </div>

    <!-- ============ 页签二：恢复核验与阶段核销 ============ -->
    <div v-if="activeTab === 'rehab'" class="tab-panel">
      <form class="filter-bar" @submit.prevent="onVerify">
        <label class="filter-item grow">
          <span>下载号（恢复页核验）</span>
          <input v-model="verifyNo" data-testid="input-verify-no" required placeholder="粘贴财务给出的下载号，如 XZ-20261205-0001" />
        </label>
        <button class="btn primary" type="submit" :disabled="busy" data-testid="btn-verify">核验下载号</button>
      </form>

      <article v-if="verified" class="receipt-card" data-testid="verify-result">
        <div class="receipt-head">
          <div>
            <strong class="receipt-no">{{ verified.receipt_no }}</strong>
            <span class="badge" :class="`kind-${verified.kind}`">{{ verified.kind_label }}</span>
          </div>
          <div class="verify-flags">
            <span class="badge" :class="verified.verification?.content_intact ? 'ok' : 'warn'" data-testid="flag-intact">
              内容指纹{{ verified.verification?.content_intact ? '一致' : '不一致' }}
            </span>
            <span class="badge" :class="verified.verification?.already_claimed ? 'claimed' : 'ok'">
              {{ verified.verification?.already_claimed ? `已核销 ${verified.verification?.writeoff_no}` : '尚未核销' }}
            </span>
            <span v-if="verified.kind === 'corrected'" class="badge warn">
              已被补正件 {{ verified.verification?.latest_receipt_no }} 取代
            </span>
          </div>
        </div>
        <dl class="scope-grid">
          <div><dt>使用范围-资金来源</dt><dd>{{ verified.fund_source }}</dd></div>
          <div><dt>使用范围-恢复阶段</dt><dd>{{ verified.phase_name }}</dd></div>
          <div><dt>仅含已归档支出</dt><dd>{{ verified.scope.archived_only ? '是' : '否' }}</dd></div>
          <div><dt>当前可用合计</dt><dd class="money">¥{{ formatMoney(currentAvailableTotal) }}</dd></div>
        </dl>

        <form v-if="verified.kind !== 'corrected'" @submit.prevent="onClaim">
          <div class="table-scroll">
            <table class="data-table">
              <thead>
                <tr><th>付款凭条编号</th><th>付款依据</th><th>回执金额</th><th>实际签收金额</th></tr>
              </thead>
              <tbody>
                <tr v-for="row in claimRows" :key="`${row.fund_id}-${row.voucher_no}`">
                  <td class="mono">{{ row.voucher_no }}</td>
                  <td>{{ row.payment_basis }}</td>
                  <td class="money">¥{{ formatMoney(row.receipt_amount ?? 0) }}</td>
                  <td>
                    <input
                      v-model.number="row.actual_amount"
                      type="number"
                      min="0"
                      step="0.01"
                      :data-testid="`actual-${row.voucher_no}`"
                      required
                    />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="page-actions claim-actions">
            <button class="btn primary" type="submit" :disabled="busy" data-testid="btn-claim">
              办理阶段核销并反馈经费支出
            </button>
          </div>
        </form>
        <p v-else class="page-desc">该下载号为已被补正的历史原件，仅供回查；请改用补正件
          <strong>{{ verified.verification?.latest_receipt_no }}</strong> 办理核销。</p>
      </article>

      <article v-if="writeoff" class="receipt-card" data-testid="writeoff-result">
        <div class="receipt-head">
          <div>
            <strong class="receipt-no">{{ writeoff.writeoff_no }}</strong>
            <span class="badge" :class="writeoff.reused ? 'replayed' : 'ok'">
              {{ writeoff.reused ? '重复领取·未二次核销' : '阶段核销回执' }}
            </span>
          </div>
        </div>
        <p class="notice-text">{{ writeoff.message }}</p>
        <dl class="scope-grid">
          <div><dt>引用下载号</dt><dd class="mono">{{ writeoff.receipt_no }}</dd></div>
          <div><dt>恢复阶段</dt><dd>{{ writeoff.phase_name }}</dd></div>
          <div><dt>回执合计</dt><dd class="money">¥{{ formatMoney(writeoff.receipt_total) }}</dd></div>
          <div><dt>实际签收合计</dt><dd class="money strong">¥{{ formatMoney(writeoff.actual_total) }}</dd></div>
        </dl>
        <div class="table-scroll">
          <table class="data-table">
            <thead><tr><th>付款凭条编号</th><th>当时回执金额</th><th>实际签收金额</th><th>付款依据</th></tr></thead>
            <tbody>
              <tr v-for="v in writeoff.actual_vouchers" :key="v.voucher_no">
                <td class="mono">{{ v.voucher_no }}</td>
                <td class="money">¥{{ formatMoney(v.receipt_amount ?? 0) }}</td>
                <td class="money strong">¥{{ formatMoney(v.actual_amount) }}</td>
                <td>{{ v.payment_basis }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </article>
    </div>

    <!-- ============ 页签三：回执回查 ============ -->
    <div v-if="activeTab === 'lookup'" class="tab-panel">
      <div class="lookup-cols">
        <section>
          <h3>下载回执（含首件与补正件）</h3>
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th>下载号</th><th>类型</th><th>范围</th><th>合计</th><th>核销</th><th>操作</th></tr></thead>
              <tbody>
                <tr v-for="r in receiptList" :key="r.receipt_no" :data-testid="`receipt-row-${r.receipt_no}`">
                  <td class="mono">{{ r.receipt_no }}</td>
                  <td><span class="badge" :class="`kind-${r.kind}`">{{ r.kind_label }}</span></td>
                  <td>{{ r.phase_name }}<br /><small>{{ r.fund_source }}</small></td>
                  <td class="money">¥{{ formatMoney(r.total_amount) }}</td>
                  <td>{{ r.claimed ? r.writeoff_no : '—' }}</td>
                  <td class="row-actions">
                    <button class="link" type="button" @click="viewReceipt(r.receipt_no)">查看原件</button>
                    <button class="link" type="button" @click="onDownload(r.receipt_no)">取回CSV</button>
                  </td>
                </tr>
                <tr v-if="!receiptList.length"><td colspan="6" class="empty-state">暂无下载回执</td></tr>
              </tbody>
            </table>
          </div>
        </section>

        <section>
          <h3>阶段核销回执</h3>
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th>核销号</th><th>引用下载号</th><th>实际签收合计</th><th>操作</th></tr></thead>
              <tbody>
                <tr v-for="w in writeoffList" :key="w.writeoff_no" :data-testid="`writeoff-row-${w.writeoff_no}`">
                  <td class="mono">{{ w.writeoff_no }}</td>
                  <td class="mono">{{ w.receipt_no }}</td>
                  <td class="money">¥{{ formatMoney(w.actual_total) }}</td>
                  <td class="row-actions">
                    <button class="link" type="button" @click="viewWriteoff(w.writeoff_no)">回查凭条</button>
                  </td>
                </tr>
                <tr v-if="!writeoffList.length"><td colspan="4" class="empty-state">暂无核销回执</td></tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <article v-if="lookupReceipt" class="receipt-card detail-card" data-testid="lookup-receipt-detail">
        <div class="receipt-head">
          <strong class="receipt-no">{{ lookupReceipt.receipt_no }}（{{ lookupReceipt.kind_label }}）</strong>
          <span v-if="lookupReceipt.superseded_no" class="badge warn">补正自 {{ lookupReceipt.superseded_no }}</span>
        </div>
        <p class="page-desc">
          历史原件金额与当前可用金额并列展示；内容指纹 {{ lookupReceipt.content_hash.slice(0, 18) }}…
        </p>
        <div class="table-scroll">
          <table class="data-table">
            <thead><tr><th>凭条编号</th><th>付款依据</th><th>历史归档金额</th><th>当前可用金额</th></tr></thead>
            <tbody>
              <tr v-for="item in lookupReceipt.items" :key="`${item.fund_id}-${item.voucher_no}`">
                <td class="mono">{{ item.voucher_no }}</td>
                <td>{{ item.payment_basis }}</td>
                <td class="money">¥{{ formatMoney(item.archived_amount) }}</td>
                <td class="money">¥{{ formatMoney(item.amount) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </article>

      <article v-if="lookupWriteoff" class="receipt-card detail-card" data-testid="lookup-writeoff-detail">
        <div class="receipt-head">
          <strong class="receipt-no">{{ lookupWriteoff.writeoff_no }}</strong>
          <span class="badge ok">回查当时付款凭条与实际金额</span>
        </div>
        <div class="table-scroll">
          <table class="data-table">
            <thead><tr><th>付款凭条编号</th><th>当时付款依据</th><th>冻结回执金额</th><th>实际签收金额</th></tr></thead>
            <tbody>
              <tr v-for="v in lookupWriteoff.actual_vouchers" :key="v.voucher_no">
                <td class="mono">{{ v.voucher_no }}</td>
                <td>{{ v.payment_basis }}</td>
                <td class="money">¥{{ formatMoney(v.receipt_amount ?? 0) }}</td>
                <td class="money strong">¥{{ formatMoney(v.actual_amount) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </article>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  claimWriteoff,
  correctSettlementReceipt,
  downloadReceiptCsv,
  getReceipt,
  getWriteoff,
  issueSettlementReceipt,
  listReceipts,
  listSettlementPhases,
  listWriteoffs,
  verifyReceipt,
} from '@/api/settlement'
import type {
  ActualVoucher,
  CorrectionInput,
  Receipt,
  SettlementPhase,
  Writeoff,
} from '@/api/settlement'

const tabs = [
  { key: 'finance', label: '财务·结算导出' },
  { key: 'rehab', label: '灾后恢复·核验核销' },
  { key: 'lookup', label: '回执回查' },
] as const

type TabKey = (typeof tabs)[number]['key']

type CorrectRow = CorrectionInput & { archived_amount: number }

const activeTab = ref<TabKey>('finance')
const busy = ref(false)
const errorMessage = ref('')
const noticeMessage = ref('')

const phases = ref<SettlementPhase[]>([])
const phaseId = ref<number | null>(null)
const fundSource = ref('')
const issued = ref<Receipt | null>(null)

const verifyNo = ref('')
const verified = ref<Receipt | null>(null)
const writeoff = ref<Writeoff | null>(null)
const claimRows = ref<ActualVoucher[]>([])

const receiptList = ref<Receipt[]>([])
const writeoffList = ref<Writeoff[]>([])
const lookupReceipt = ref<Receipt | null>(null)
const lookupWriteoff = ref<Writeoff | null>(null)

const correctOpen = ref(false)
const correctTarget = ref<Receipt | null>(null)
const correctReason = ref('')
const correctRows = ref<CorrectRow[]>([])

const currentSources = computed<string[]>(() => {
  const phase = phases.value.find((item) => item.phase_id === phaseId.value)
  return phase?.sources ?? []
})

const currentAvailableTotal = computed(() =>
  (verified.value?.verification?.current_available_items ?? []).reduce(
    (sum, item) => sum + Number(item.amount),
    0,
  ),
)

function formatMoney(value: number): string {
  return Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function setError(error: unknown, fallback: string) {
  errorMessage.value = error instanceof Error ? error.message : fallback
  noticeMessage.value = ''
}

function setNotice(message: string) {
  noticeMessage.value = message
  errorMessage.value = ''
}

async function loadPhases() {
  try {
    phases.value = await listSettlementPhases()
    if (phases.value.length && phaseId.value === null) {
      phaseId.value = phases.value[0].phase_id
      fundSource.value = phases.value[0].sources[0] ?? ''
    }
  } catch (error) {
    setError(error, '恢复阶段读取失败')
  }
}

async function loadLookups() {
  try {
    const [receipts, writeoffs] = await Promise.all([listReceipts(), listWriteoffs()])
    receiptList.value = receipts
    writeoffList.value = writeoffs
  } catch (error) {
    setError(error, '回执列表读取失败')
  }
}

async function switchTab(key: TabKey) {
  activeTab.value = key
  errorMessage.value = ''
  if (key === 'lookup') await loadLookups()
}

async function onIssue() {
  if (phaseId.value === null || !fundSource.value) return
  busy.value = true
  errorMessage.value = ''
  try {
    issued.value = await issueSettlementReceipt(fundSource.value, phaseId.value)
    setNotice(
      issued.value.replayed
        ? `网络中断重试：已凭原下载号 ${issued.value.receipt_no} 取回同一份结算凭据`
        : `已生成下载号 ${issued.value.receipt_no}，可在恢复页凭此号核验`,
    )
  } catch (error) {
    setError(error, '结算回执导出失败')
  } finally {
    busy.value = false
  }
}

async function onDownload(receiptNo: string) {
  try {
    await downloadReceiptCsv(receiptNo)
    setNotice(`已凭下载号 ${receiptNo} 取回 CSV，内容与使用范围与该回执一致`)
  } catch (error) {
    setError(error, '结算凭据取回失败')
  }
}

function openCorrect(receipt: Receipt) {
  correctTarget.value = receipt
  correctReason.value = ''
  correctRows.value = receipt.items.map((item) => ({
    fund_id: item.fund_id,
    voucher_no: item.voucher_no,
    amount: item.amount,
    archived_amount: item.archived_amount,
  }))
  correctOpen.value = true
}

async function onCorrect() {
  if (!correctTarget.value) return
  busy.value = true
  try {
    const amended = await correctSettlementReceipt(
      correctTarget.value.receipt_no,
      correctReason.value,
      correctRows.value,
    )
    correctOpen.value = false
    issued.value = amended
    setNotice(`已生成补正件 ${amended.receipt_no}，原下载号 ${amended.superseded_no} 保留可回查`)
  } catch (error) {
    setError(error, '金额补正失败')
  } finally {
    busy.value = false
  }
}

async function onVerify() {
  if (!verifyNo.value.trim()) return
  busy.value = true
  writeoff.value = null
  try {
    verified.value = await verifyReceipt(verifyNo.value.trim())
    claimRows.value = verified.value.items.map((item) => ({
      fund_id: item.fund_id,
      voucher_no: item.voucher_no,
      actual_amount: item.amount,
      receipt_amount: item.amount,
      payment_basis: item.payment_basis,
    }))
    const flag = verified.value.verification
    setNotice(
      flag?.content_intact
        ? '下载号核验通过：内容指纹与使用范围一致'
        : '警告：当前内容与下载号冻结指纹不一致，存在补正或数据变动',
    )
  } catch (error) {
    verified.value = null
    setError(error, '下载号核验失败')
  } finally {
    busy.value = false
  }
}

async function onClaim() {
  if (!verified.value) return
  busy.value = true
  try {
    writeoff.value = await claimWriteoff(
      verified.value.receipt_no,
      claimRows.value.map((row) => ({
        fund_id: row.fund_id,
        voucher_no: row.voucher_no,
        actual_amount: Number(row.actual_amount),
      })),
    )
    setNotice(writeoff.value.message)
    await onVerifySilent()
  } catch (error) {
    setError(error, '阶段核销失败')
  } finally {
    busy.value = false
  }
}

async function onVerifySilent() {
  if (!verifyNo.value.trim()) return
  try {
    verified.value = await verifyReceipt(verifyNo.value.trim())
  } catch {
    // 核验刷新失败不阻断主流程结果展示
  }
}

async function viewReceipt(receiptNo: string) {
  try {
    lookupWriteoff.value = null
    lookupReceipt.value = await getReceipt(receiptNo)
  } catch (error) {
    setError(error, '下载回执回查失败')
  }
}

async function viewWriteoff(writeoffNo: string) {
  try {
    lookupReceipt.value = null
    lookupWriteoff.value = await getWriteoff(writeoffNo)
  } catch (error) {
    setError(error, '核销回执回查失败')
  }
}

onMounted(loadPhases)
</script>

<style scoped>
.settlement-page .tab-bar {
  display: flex;
  gap: 8px;
  margin: 8px 0 16px;
  border-bottom: 1px solid var(--border);
}
.tab-btn {
  border: none;
  background: none;
  padding: 10px 16px;
  font-size: 14px;
  color: var(--muted);
  cursor: pointer;
  border-bottom: 3px solid transparent;
}
.tab-btn.active {
  color: var(--brand);
  font-weight: 700;
  border-bottom-color: var(--brand);
}
.notice-text {
  color: #175849;
  background: #e6ede7;
  border: 1px solid #b9cdc0;
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 13px;
}
.receipt-card {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin-top: 14px;
}
.receipt-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.receipt-no {
  font-size: 18px;
  margin-right: 8px;
}
.badge {
  display: inline-block;
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  margin-right: 6px;
  white-space: nowrap;
}
.badge.kind-original { background: #e8f0fe; color: #1a4fa0; }
.badge.kind-amended { background: #fef3e2; color: #9a5b00; }
.badge.kind-corrected { background: #f1f3f5; color: #667085; }
.badge.replayed { background: #f3e8ff; color: #6b21a8; }
.badge.claimed { background: #fde8e8; color: #b42318; }
.badge.ok { background: #e7f6ec; color: #177245; }
.badge.warn { background: #fdecec; color: #b42318; }
.scope-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
  margin: 0 0 12px;
}
.scope-grid dt { font-size: 12px; color: var(--muted); }
.scope-grid dd { margin: 2px 0 0; font-size: 14px; }
.mono { font-family: 'IBM Plex Mono', monospace; }
.hash { font-size: 12px; word-break: break-all; }
.money { font-family: 'IBM Plex Mono', monospace; text-align: right; }
.money.amended, .strong { font-weight: 700; color: #9a5b00; }
.amend-reason { font-size: 13px; color: #9a5b00; background: #fef3e2; padding: 8px 10px; border-radius: 6px; }
.filter-item.grow { flex: 1; }
.filter-item select, .filter-item input {
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px;
  min-width: 220px;
}
.claim-actions { margin-top: 12px; }
.lookup-cols {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
  gap: 16px;
}
.lookup-cols h3 { margin: 4px 0 8px; font-size: 15px; }
.detail-card { margin-top: 16px; }
.modal .data-table input { width: 140px; }
</style>
