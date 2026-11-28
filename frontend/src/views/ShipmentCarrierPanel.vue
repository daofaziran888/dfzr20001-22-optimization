<template>
  <section class="carrier-panel" data-testid="carrier-panel">
    <header class="carrier-head">
      <h4>承运回执恢复台（运输回执迟到 / 双终端并发）</h4>
      <p class="carrier-hint">
        货已离库：承运换单只更正实际受理的物流单号，原出货对象与已装车码段保持不变；
        一次货始终只有一张可继续跟进的承运单，旧单号仍可定位本票发运。
      </p>
    </header>

    <div class="carrier-toolbar">
      <label class="carrier-field">
        <span>发运单 ID</span>
        <input v-model.number="shipmentId" data-testid="carrier-shipment-id" type="number" min="1" />
      </label>
      <button class="btn primary" type="button" data-testid="carrier-reload" @click="loadDetail">
        重新进入发运页核对
      </button>
      <label class="carrier-field">
        <span>按单号反查发运</span>
        <input v-model="lookupNo" data-testid="carrier-lookup-no" placeholder="输入当前/历史物流单号" />
      </label>
      <button class="btn" type="button" data-testid="carrier-lookup" @click="lookupTracking">
        定位本票发运
      </button>
    </div>

    <p v-if="message" class="carrier-message" :class="messageKind">{{ message }}</p>

    <template v-if="detail">
      <div class="carrier-summary">
        <div class="summary-item">
          <span class="summary-label">原始物流单号</span>
          <strong>{{ detail.原始物流单号 || '—' }}</strong>
        </div>
        <div class="summary-item">
          <span class="summary-label">当前承运单（可继续跟进）</span>
          <strong class="current-no">{{ detail.当前物流单号 }}</strong>
        </div>
        <div class="summary-item">
          <span class="summary-label">承运状态</span>
          <strong :class="statusClass">{{ detail.承运状态 }}</strong>
        </div>
        <div class="summary-item">
          <span class="summary-label">实际签收单号</span>
          <strong>{{ detail.实际签收单号 || '尚未签收' }}</strong>
        </div>
      </div>

      <div class="carrier-cols">
        <div class="carrier-box">
          <h5>旧单能否继续交接</h5>
          <div class="inline-form">
            <input v-model="oldNo" data-testid="old-no-input" placeholder="输入待核对的旧物流单号" />
            <button class="btn" type="button" data-testid="old-no-check" @click="checkUsable">核对</button>
          </div>
          <p v-if="usable" class="carrier-message" :class="usable.usable ? 'ok' : 'warn'">
            {{ usable.usable ? '✅' : '⛔' }} {{ usable.reason }}
          </p>
        </div>

        <div class="carrier-box">
          <h5>值班员换单申请（两台终端可同时到达）</h5>
          <div class="inline-form">
            <input v-model="newNo" data-testid="new-no-input" placeholder="新物流单号 W2" />
            <input v-model="terminal" class="terminal-input" placeholder="办理终端" />
            <button class="btn primary" type="button" data-testid="replace-apply" @click="onApplyReplace">
              提交承运换单申请
            </button>
          </div>
        </div>

        <div class="carrier-box">
          <h5>承运方回执写入</h5>
          <div class="inline-form">
            <input v-model="carrierNo" data-testid="carrier-no-input" placeholder="承运回执物流单号" />
            <button class="btn" type="button" data-testid="carrier-confirm" @click="onCarrierConfirm">
              承运确认
            </button>
            <button class="btn primary" type="button" data-testid="carrier-replace" @click="onCarrierReplace">
              承运换单
            </button>
          </div>
        </div>

        <div class="carrier-box">
          <h5>收货签收入口（从原码段进入）</h5>
          <p class="code-hint">
            本单已装车码段 {{ detail.关联码段.length }} 个：
            <template v-if="detail.关联码段.length">
              <span v-for="code in detail.关联码段" :key="code.id" class="code-tag">
                {{ code.登记编号 }}（{{ code.起始码号 }}~{{ code.结束码号 }}）
              </span>
            </template>
            <template v-else>暂无关联码段</template>
          </p>
          <div class="inline-form">
            <input v-model="deliveryNo" data-testid="delivery-no-input" placeholder="提交收货回执的物流单号（W1 或 W2）" />
            <button class="btn primary" type="button" data-testid="delivery-submit" @click="onDelivery">
              提交收货回执
            </button>
          </div>
        </div>
      </div>

      <div class="carrier-tables">
        <div class="carrier-box">
          <h5>历史物流单号（旧单仍可定位，但不再跟进）</h5>
          <table v-if="detail.历史物流单号.length" class="mini-table">
            <thead>
              <tr><th>物流单号</th><th>状态</th><th>换单时间</th><th>替换为</th></tr>
            </thead>
            <tbody>
              <tr v-for="h in detail.历史物流单号" :key="h.物流单号">
                <td>{{ h.物流单号 }}</td>
                <td>{{ h.承运状态 }}</td>
                <td>{{ h.换单时间 }}</td>
                <td>{{ h.换新单号 }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else class="empty">暂无历史单号</p>
        </div>

        <div class="carrier-box">
          <h5>在途换单申请（待承运方回执）</h5>
          <table v-if="detail.换单申请.length" class="mini-table">
            <thead>
              <tr><th>新单号</th><th>原单号</th><th>状态</th><th>终端</th><th>申请时间</th></tr>
            </thead>
            <tbody>
              <tr v-for="a in detail.换单申请" :key="a.新物流单号 + a.申请时间">
                <td>{{ a.新物流单号 }}</td>
                <td>{{ a.原物流单号 }}</td>
                <td>{{ a.状态 }}</td>
                <td>{{ a.来源终端 || '—' }}</td>
                <td>{{ a.申请时间 }}</td>
              </tr>
            </tbody>
          </table>
          <p v-else class="empty">暂无在途申请</p>
        </div>
      </div>

      <div class="carrier-box">
        <h5>请求办理追踪（每次 W1/W2 请求：已办 / 未办 / 待追回）</h5>
        <table v-if="detail.承运请求记录.length" class="mini-table" data-testid="request-table">
          <thead>
            <tr><th>时间</th><th>物流单号</th><th>回执类型</th><th>办理结论</th><th>终端</th><th>备注</th></tr>
          </thead>
          <tbody>
            <tr v-for="(r, idx) in detail.承运请求记录" :key="idx">
              <td>{{ r.时间 }}</td>
              <td>{{ r.物流单号 }}</td>
              <td>{{ r.回执类型 }}</td>
              <td><span class="conclusion" :class="conclusionClass(r.办理结论)">{{ r.办理结论 }}</span></td>
              <td>{{ r.来源终端 || '—' }}</td>
              <td>{{ r.备注 }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="empty">暂无承运请求记录</p>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

import {
  applyCarrierReplace,
  checkOldNumberUsable,
  fetchCarrierDetail,
  findShipmentByTracking,
  submitCarrierReceipt,
  submitDeliveryReceipt,
  type CarrierDetail,
  type OldNumberUsable,
} from '@/api/shipment-client'

const props = defineProps<{ defaultShipmentId?: number | null }>()

const shipmentId = ref<number | null>(props.defaultShipmentId ?? null)
const detail = ref<CarrierDetail | null>(null)
const message = ref('')
const messageKind = ref<'ok' | 'warn' | 'error'>('ok')
const lookupNo = ref('')
const oldNo = ref('')
const usable = ref<OldNumberUsable | null>(null)
const newNo = ref('')
const terminal = ref('发运页终端')
const carrierNo = ref('')
const deliveryNo = ref('')

const statusClass = computed(() => {
  const s = detail.value?.承运状态 ?? ''
  if (s === '已签收') return 'status-signed'
  if (s === '承运受理中') return 'status-active'
  return 'status-pending'
})

function flash(text: string, kind: 'ok' | 'warn' | 'error' = 'ok') {
  message.value = text
  messageKind.value = kind
}

function requireId(): number | null {
  if (!shipmentId.value) {
    flash('请先填写发运单 ID 并重新进入核对', 'error')
    return null
  }
  return shipmentId.value
}

async function loadDetail() {
  const id = requireId()
  if (id === null) return
  try {
    detail.value = await fetchCarrierDetail(id)
    oldNo.value = detail.value.原始物流单号 || ''
    carrierNo.value = detail.value.当前物流单号
    deliveryNo.value = detail.value.当前物流单号
    flash(
      `已核对：实际受理物流单为 ${detail.value.当前物流单号}（承运状态：${detail.value.承运状态}）`,
      'ok',
    )
  } catch (error) {
    detail.value = null
    flash(error instanceof Error ? error.message : '核对失败', 'error')
  }
}

async function lookupTracking() {
  if (!lookupNo.value.trim()) {
    flash('请输入要反查的物流单号', 'warn')
    return
  }
  try {
    const entry = await findShipmentByTracking(lookupNo.value.trim())
    shipmentId.value = Number(entry.id)
    flash(`单号 ${lookupNo.value} 定位到发运单 ${entry.id}，正在载入承运明细…`, 'ok')
    await loadDetail()
  } catch (error) {
    flash(error instanceof Error ? error.message : '定位失败', 'error')
  }
}

async function checkUsable() {
  const id = requireId()
  if (id === null || !oldNo.value.trim()) return
  try {
    usable.value = await checkOldNumberUsable(id, oldNo.value.trim())
    flash(usable.value.reason, usable.value.usable ? 'ok' : 'warn')
  } catch (error) {
    flash(error instanceof Error ? error.message : '核对失败', 'error')
  }
}

async function onApplyReplace() {
  const id = requireId()
  if (id === null || !newNo.value.trim()) return
  try {
    const result = await applyCarrierReplace(id, newNo.value.trim(), terminal.value)
    flash(result.message, 'ok')
    await loadDetail()
  } catch (error) {
    flash(error instanceof Error ? error.message : '换单申请失败', 'error')
  }
}

async function onCarrierConfirm() {
  const id = requireId()
  if (id === null || !carrierNo.value.trim()) return
  try {
    const result = await submitCarrierReceipt(id, carrierNo.value.trim(), '承运确认', terminal.value)
    flash(`${result.message}（本次结论：${result.request.办理结论}）`, 'ok')
    await loadDetail()
  } catch (error) {
    flash(error instanceof Error ? error.message : '承运确认写入失败', 'error')
  }
}

async function onCarrierReplace() {
  const id = requireId()
  if (id === null || !carrierNo.value.trim()) return
  try {
    const result = await submitCarrierReceipt(id, carrierNo.value.trim(), '承运换单', terminal.value)
    flash(`${result.message}（本次结论：${result.request.办理结论}）`, 'ok')
    await loadDetail()
  } catch (error) {
    flash(error instanceof Error ? error.message : '承运换单写入失败', 'error')
  }
}

async function onDelivery() {
  const id = requireId()
  if (id === null || !deliveryNo.value.trim()) return
  try {
    const result = await submitDeliveryReceipt(id, deliveryNo.value.trim(), terminal.value)
    flash(`${result.message}（本次结论：${result.request.办理结论}）`,
      result.request.办理结论 === '待追回' ? 'warn' : 'ok')
    await loadDetail()
  } catch (error) {
    flash(error instanceof Error ? error.message : '收货回执失败', 'error')
  }
}

function conclusionClass(c: string): string {
  if (c === '已办') return 'conclusion-done'
  if (c === '待追回') return 'conclusion-recover'
  return 'conclusion-notdone'
}

defineExpose({ loadDetail })
</script>

<style scoped>
.carrier-panel {
  margin: 12px 0 18px;
  padding: 14px 16px;
  background: #f8fbff;
  border: 1px solid #d6e4f5;
  border-left: 4px solid #2f6fdb;
  border-radius: 8px;
}
.carrier-head h4 {
  margin: 0 0 4px;
  font-size: 15px;
  color: #1f3a68;
}
.carrier-hint {
  margin: 0 0 10px;
  font-size: 12px;
  color: #5a6b85;
}
.carrier-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-end;
  margin-bottom: 10px;
}
.carrier-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: #44566f;
}
.carrier-field input {
  min-width: 180px;
  padding: 6px 8px;
  border: 1px solid #c7d4e6;
  border-radius: 4px;
}
.carrier-message {
  margin: 6px 0;
  padding: 6px 10px;
  border-radius: 4px;
  font-size: 12px;
}
.carrier-message.ok {
  background: #e6f6ec;
  color: #1d6b35;
}
.carrier-message.warn {
  background: #fff5e0;
  color: #9a6400;
}
.carrier-message.error {
  background: #fde8e8;
  color: #b3261e;
}
.carrier-summary {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}
.summary-item {
  background: white;
  border: 1px solid #e0e8f3;
  border-radius: 6px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.summary-label {
  font-size: 11px;
  color: #7a8aa3;
}
.current-no {
  color: #2f6fdb;
}
.status-pending { color: #9a6400; }
.status-active { color: #1d6b35; }
.status-signed { color: #6d28d9; }
.carrier-cols {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 10px;
  margin-bottom: 10px;
}
.carrier-tables {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 10px;
  margin-bottom: 10px;
}
.carrier-box {
  background: white;
  border: 1px solid #e0e8f3;
  border-radius: 6px;
  padding: 10px 12px;
}
.carrier-box h5 {
  margin: 0 0 8px;
  font-size: 13px;
  color: #1f3a68;
}
.inline-form {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.inline-form input {
  flex: 1 1 140px;
  min-width: 120px;
  padding: 6px 8px;
  border: 1px solid #c7d4e6;
  border-radius: 4px;
}
.terminal-input {
  flex: 0 1 110px !important;
}
.code-hint {
  font-size: 12px;
  color: #5a6b85;
  margin: 0 0 8px;
}
.code-tag {
  display: inline-block;
  background: #eef3fb;
  border: 1px solid #d6e4f5;
  border-radius: 3px;
  padding: 1px 6px;
  margin: 2px 4px 2px 0;
  font-size: 11px;
}
.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11px;
}
.mini-table th,
.mini-table td {
  border: 1px solid #e3e9f2;
  padding: 4px 6px;
  text-align: left;
}
.mini-table th {
  background: #f2f6fc;
  color: #44566f;
}
.empty {
  font-size: 12px;
  color: #8a98ad;
  margin: 4px 0;
}
.conclusion {
  padding: 1px 8px;
  border-radius: 10px;
  font-weight: 600;
}
.conclusion-done {
  background: #d8f3e1;
  color: #1d6b35;
}
.conclusion-notdone {
  background: #eceff3;
  color: #5a6b85;
}
.conclusion-recover {
  background: #ffe7c2;
  color: #9a5b00;
}
</style>
