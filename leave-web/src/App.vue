<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import {
  abortAll,
  ApiError,
  chatWithAgent,
  confirmDraft,
  getBalance,
  getMe,
  getStats,
  identities,
  listRequests,
  previewLeave,
  reviewRequest,
  submitLeave,
  type AgentCard,
  type Balance,
  type Me,
  type PreviewPayload,
  type PreviewResult,
  type RequestItem,
  type RequestList,
  type StatsRow,
} from './api'

const identityId = ref(2)
const identity = computed(() => identities.find((item) => item.id === identityId.value)!)
const me = ref<Me | null>(null)
const balance = ref<Balance | null>(null)
const roleReady = ref(false)

const form = reactive<PreviewPayload & { reason: string }>({
  type: 'ANNUAL',
  startDate: '2026-10-09',
  startHalf: 'PM',
  endDate: '2026-10-12',
  endHalf: 'AM',
  reason: '',
})

const preview = ref<PreviewResult | null>(null)
const previewLoading = ref(false)
const previewError = ref('')
const previewSeq = ref(0)
let previewTimer: number | undefined
let previewController: AbortController | undefined

const submitting = ref(false)
const submitSuccess = ref<number | null>(null)
const submitError = ref('')
let idemKey = ''

const GREETING = '你好，我是请假助手。你可以查年假余额、生成请假预览、汇总待审批；也可以直接点下方示例。'
const messages = ref<Array<{ role: string; text: string }>>([])
const agentInput = ref('')
const agentToolCalls = ref<Array<{ name: string; args: Record<string, unknown> }>>([])
const agentCard = ref<AgentCard | null>(null)
const cardStatus = ref<'待确认' | '不可提交' | '提交中' | '已提交' | '提交失败'>('待确认')
const cardError = ref('')
const agentBusy = ref(false)
const agentModelUsed = ref(false)

const reasonLabels: Record<string, string> = {
  OVERLAP: '日期与已有申请重叠',
  CROSS_YEAR: '年假不能跨年',
  INSUFFICIENT_BALANCE: '年假余额不足',
  NO_WORKDAY: '所选日期没有工作日',
}

const quickPrompts = [
  { testId: 'agent-quick-balance', label: '查年假余额', text: '我的年假还剩几天' },
  { testId: 'agent-quick-leave', label: '生成请假预览', text: '下周三下午到周五请年假' },
  { testId: 'agent-quick-summary', label: '汇总待审批', text: '汇总一下待我审批的请假' },
]

function cardReasonText(): string {
  const reasons = agentCard.value?.reasons || []
  if (!reasons.length) return '当前预览暂不可提交'
  return reasons.map((reason) => reasonLabels[reason] || reason).join('；')
}

function formatToolArgs(args: Record<string, unknown>): string {
  return JSON.stringify(args)
}

function onDateEnter(event: Event, field: 'startDate' | 'endDate'): void {
  const value = (event.target as HTMLInputElement).value
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    form[field] = value
  }
  schedulePreview()
}

function fillRetryPrompt(): void {
  agentInput.value = '下周四上午到下周五下午请事假'
}

type View = 'apply' | 'mine' | 'approvals' | 'stats'
type FilterKey = 'all' | 'pending' | 'approved' | 'rejected'

const view = ref<View>('apply')
const mineFilter = ref<FilterKey>('all')
const minePage = ref(1)
const mineList = ref<RequestList>({ total: 0, items: [] })
const mineLoading = ref(false)
const mineError = ref('')

const approvalsPage = ref(1)
const approvalsList = ref<RequestList>({ total: 0, items: [] })
const approvalsLoading = ref(false)
const approvalsError = ref('')

const approvalTarget = ref<RequestItem | null>(null)
const approvalAction = ref<'approve' | 'reject'>('approve')
const approvalComment = ref('')
const approvalError = ref('')
const approvalBusy = ref(false)

const statsMonth = ref('2026-10')
const statsGroup = ref<'department' | 'employee'>('department')
const statsRows = ref<StatsRow[]>([])
const statsLoading = ref(false)
const statsError = ref('')

const statusQuery: Record<FilterKey, string> = {
  all: '',
  pending: 'PENDING',
  approved: 'APPROVED',
  rejected: 'REJECTED',
}

const previewState = computed(() => {
  if (previewLoading.value) return 'loading'
  if (previewError.value) return 'error'
  if (!preview.value) return 'empty'
  return preview.value.reasons.length ? 'blocked' : 'ok'
})
const formComplete = computed(() => Boolean(form.startDate && form.endDate && form.startHalf && form.endHalf))
const canSubmit = computed(() =>
  formComplete.value && !!preview.value?.submittable && form.reason.trim().length > 0 && !submitting.value)

function payload(): PreviewPayload {
  return {
    type: form.type,
    startDate: form.startDate,
    startHalf: form.startHalf,
    endDate: form.endDate,
    endHalf: form.endHalf,
  }
}

function resetForm(): void {
  form.type = 'ANNUAL'
  form.startDate = '2026-10-09'
  form.startHalf = 'PM'
  form.endDate = '2026-10-12'
  form.endHalf = 'AM'
  form.reason = ''
}

async function loadIdentityData(): Promise<void> {
  const uid = identityId.value
  roleReady.value = false
  try {
    const [nextMe, nextBalance] = await Promise.all([getMe(uid), getBalance(uid, 2026)])
    if (uid !== identityId.value) return
    me.value = nextMe
    balance.value = nextBalance
    view.value = nextMe.isManager ? 'approvals' : 'apply'
  } catch (error) {
    if (uid !== identityId.value) return
    me.value = null
    balance.value = null
    view.value = 'apply'
  } finally {
    if (uid === identityId.value) roleReady.value = true
  }
}

function schedulePreview(): void {
  if (previewTimer) window.clearTimeout(previewTimer)
  previewController?.abort()
  const seq = ++previewSeq.value
  const uid = identityId.value
  preview.value = null
  previewError.value = ''
  previewLoading.value = true
  previewController = new AbortController()

  previewTimer = window.setTimeout(async () => {
    try {
      const result = await previewLeave(uid, payload(), previewController!.signal)
      if (seq !== previewSeq.value || uid !== identityId.value) return
      preview.value = result
    } catch (error) {
      if ((error as Error).name === 'AbortError') return
      if (seq !== previewSeq.value || uid !== identityId.value) return
      previewError.value = error instanceof ApiError ? error.code : 'NETWORK_ERROR'
    } finally {
      if (seq === previewSeq.value && uid === identityId.value) previewLoading.value = false
    }
  }, 300)
}

function clearAgent(): void {
  abortAll()
  messages.value = []
  agentToolCalls.value = []
  agentCard.value = null
  cardStatus.value = '待确认'
  cardError.value = ''
  agentBusy.value = false
  agentModelUsed.value = false
  agentInput.value = ''
}

async function switchIdentity(event: Event): Promise<void> {
  const uid = Number((event.target as HTMLSelectElement).value)
  abortAll()
  previewSeq.value++
  previewController?.abort()
  if (previewTimer) window.clearTimeout(previewTimer)
  identityId.value = uid
  roleReady.value = false
  me.value = null
  balance.value = null
  preview.value = null
  previewError.value = ''
  previewLoading.value = false
  submitSuccess.value = null
  submitError.value = ''
  submitting.value = false
  idemKey = ''
  clearAgent()
  approvalTarget.value = null
  approvalError.value = ''
  mineList.value = { total: 0, items: [] }
  mineError.value = ''
  minePage.value = 1
  approvalsList.value = { total: 0, items: [] }
  approvalsError.value = ''
  approvalsPage.value = 1
  statsRows.value = []
  statsError.value = ''
  statsLoading.value = false
  statsMonth.value = '2026-10'
  statsGroup.value = 'department'
  resetForm()
  await loadIdentityData()
  schedulePreview()
  loadCurrentList()
}

async function submit(): Promise<void> {
  if (!canSubmit.value) return
  const uid = identityId.value
  submitting.value = true
  submitSuccess.value = null
  submitError.value = ''
  if (!idemKey) idemKey = crypto.randomUUID()
  try {
    const result = await submitLeave(uid, { ...payload(), reason: form.reason.trim() }, idemKey)
    if (uid !== identityId.value) return
    submitSuccess.value = result.id
    idemKey = ''
    await loadIdentityData()
  } catch (error) {
    if (uid !== identityId.value) return
    submitError.value = error instanceof ApiError ? error.code : 'NETWORK_ERROR'
  } finally {
    if (uid === identityId.value) submitting.value = false
  }
}

async function sendAgentText(text: string): Promise<void> {
  const clean = text.trim()
  if (!clean || agentBusy.value) return
  const uid = identityId.value
  messages.value.push({ role: 'user', text: clean })
  agentInput.value = ''
  agentBusy.value = true
  try {
    const result = await chatWithAgent(uid, `session-${uid}`, clean)
    if (uid !== identityId.value) return
    messages.value.push({ role: 'assistant', text: result.reply })
    agentToolCalls.value = result.toolCalls
    agentModelUsed.value = Boolean(result.modelUsed)
    if (result.card) {
      agentCard.value = result.card
      cardStatus.value = result.card.submittable ? '待确认' : '不可提交'
      cardError.value = result.card.submittable ? '' : (result.card.reasons?.join('、') || '当前预览不可提交')
    } else {
      agentCard.value = null
      cardStatus.value = '待确认'
      cardError.value = ''
    }
  } catch (error) {
    if (uid !== identityId.value) return
    messages.value.push({
      role: 'assistant',
      text: `助手请求失败：${error instanceof ApiError ? error.code : 'NETWORK_ERROR'}`,
    })
  } finally {
    if (uid === identityId.value) agentBusy.value = false
  }
}

async function sendAgent(): Promise<void> {
  await sendAgentText(agentInput.value)
}

async function confirmCard(): Promise<void> {
  const card = agentCard.value
  if (!card || !card.submittable || agentBusy.value) return
  if (cardStatus.value !== '待确认' && cardStatus.value !== '提交失败') return
  const uid = identityId.value
  cardStatus.value = '提交中'
  cardError.value = ''
  agentBusy.value = true
  try {
    const result = await confirmDraft(uid, card.draftId)
    if (uid !== identityId.value) return
    cardStatus.value = '已提交'
    submitSuccess.value = result.id
    idemKey = ''
    await loadIdentityData()
  } catch (error) {
    if (uid !== identityId.value) return
    cardStatus.value = '提交失败'
    cardError.value = error instanceof ApiError ? error.code : 'NETWORK_ERROR'
  } finally {
    if (uid === identityId.value) agentBusy.value = false
  }
}

async function loadMine(): Promise<void> {
  const uid = identityId.value
  mineLoading.value = true
  mineError.value = ''
  try {
    const result = await listRequests(uid, {
      scope: 'mine',
      status: statusQuery[mineFilter.value],
      page: minePage.value,
      size: 5,
    })
    if (uid !== identityId.value) return
    mineList.value = result
  } catch (error) {
    if (uid !== identityId.value) return
    mineError.value = error instanceof ApiError ? error.code : 'NETWORK_ERROR'
  } finally {
    if (uid === identityId.value) mineLoading.value = false
  }
}

async function loadApprovals(): Promise<void> {
  const uid = identityId.value
  approvalsLoading.value = true
  approvalsError.value = ''
  try {
    const result = await listRequests(uid, { scope: 'team', status: 'PENDING', page: approvalsPage.value, size: 5 })
    if (uid !== identityId.value) return
    approvalsList.value = result
  } catch (error) {
    if (uid !== identityId.value) return
    approvalsError.value = error instanceof ApiError ? error.code : 'NETWORK_ERROR'
  } finally {
    if (uid === identityId.value) approvalsLoading.value = false
  }
}

async function loadStats(): Promise<void> {
  if (!me.value?.isManager) return
  const uid = identityId.value
  statsLoading.value = true
  statsError.value = ''
  try {
    const rows = await getStats(uid, statsMonth.value, statsGroup.value)
    if (uid !== identityId.value) return
    statsRows.value = rows
  } catch (error) {
    if (uid !== identityId.value) return
    statsRows.value = []
    statsError.value = error instanceof ApiError ? error.code : 'NETWORK_ERROR'
  } finally {
    if (uid === identityId.value) statsLoading.value = false
  }
}

function loadCurrentList(): void {
  if (view.value === 'mine') void loadMine()
  if (view.value === 'approvals' && me.value?.isManager) void loadApprovals()
  if (view.value === 'stats' && me.value?.isManager) void loadStats()
}

function setView(next: View): void {
  if ((next === 'approvals' || next === 'stats') && !me.value?.isManager) return
  view.value = next
  loadCurrentList()
}

function setStatsGroup(group: 'department' | 'employee'): void {
  statsGroup.value = group
  void loadStats()
}

function setMineFilter(filter: FilterKey): void {
  mineFilter.value = filter
  minePage.value = 1
  void loadMine()
}

function changeMinePage(delta: number): void {
  minePage.value += delta
  void loadMine()
}

function changeApprovalsPage(delta: number): void {
  approvalsPage.value += delta
  void loadApprovals()
}

function openApproval(item: RequestItem, action: 'approve' | 'reject'): void {
  approvalTarget.value = item
  approvalAction.value = action
  approvalComment.value = ''
  approvalError.value = ''
}

async function submitApproval(): Promise<void> {
  const target = approvalTarget.value
  if (!target || approvalBusy.value) return
  const uid = identityId.value
  approvalBusy.value = true
  approvalError.value = ''
  try {
    await reviewRequest(uid, target.id, approvalAction.value, approvalComment.value.trim())
    if (uid !== identityId.value) return
    approvalTarget.value = null
    await loadApprovals()
  } catch (error) {
    if (uid !== identityId.value) return
    approvalError.value = error instanceof ApiError ? error.code : 'NETWORK_ERROR'
  } finally {
    if (uid === identityId.value) approvalBusy.value = false
  }
}

// N2 修复：请求正文（含事由）发生变化时重置幂等键——
// 这样「改内容后重试」会用新 key 正常提交，「同内容重试」才复用旧 key。
// 提交进行中(submitting)不重置，避免干扰在途请求。
watch(
  () => [form.type, form.startDate, form.startHalf, form.endDate, form.endHalf, form.reason],
  () => { if (!submitting.value) idemKey = '' },
)
// 预览只依赖日期/类型/半天；事由(reason)不参与预览，不重复触发。
watch(
  () => [form.type, form.startDate, form.startHalf, form.endDate, form.endHalf],
  () => schedulePreview(),
)

onMounted(async () => {
  await loadIdentityData()
  schedulePreview()
  loadCurrentList()
})
</script>

<template>
  <header class="topbar">
    <h1>智能请假助手</h1>
    <span class="tag">leave-web :5173</span>
    <nav class="nav">
      <button :class="{ active: view === 'apply' }" @click="setView('apply')">请假申请</button>
      <button :class="{ active: view === 'mine' }" @click="setView('mine')">我的申请</button>
      <button v-if="me?.isManager" :class="{ active: view === 'approvals' }" @click="setView('approvals')">待我审批</button>
      <button v-if="me?.isManager" :class="{ active: view === 'stats' }" @click="setView('stats')">请假统计</button>
    </nav>
    <label class="switcher">
      当前身份
      <select data-testid="identity-switcher" :value="identityId" @change="switchIdentity">
        <option
          v-for="item in identities"
          :key="item.id"
          :value="item.id"
          :data-testid="`identity-option-${item.id}`"
        >
          {{ item.name }}
        </option>
      </select>
    </label>
    <strong data-testid="current-user">{{ me?.name || identity.name }}</strong>
  </header>

  <main class="layout">
    <section class="card">
      <h2>年假余额</h2>
      <div class="balance">
        <div><label>总额度</label><b data-testid="balance-total">{{ balance?.total ?? '—' }}</b></div>
        <div><label>已用</label><b data-testid="balance-used">{{ balance?.used ?? '—' }}</b></div>
        <div><label>冻结</label><b data-testid="balance-frozen">{{ balance?.frozen ?? '—' }}</b></div>
        <div><label>可用</label><b data-testid="balance-available">{{ balance?.available ?? '—' }}</b></div>
      </div>
    </section>

    <template v-if="roleReady && view === 'apply'">
    <div class="columns">
      <section class="card">
        <h2>请假申请</h2>
        <div class="form-grid">
          <label>类型</label>
          <div class="type-row">
            <label><input data-testid="leave-type-ANNUAL" type="radio" value="ANNUAL" v-model="form.type" /> 年假</label>
            <label><input data-testid="leave-type-PERSONAL" type="radio" value="PERSONAL" v-model="form.type" /> 事假</label>
          </div>

          <label>开始</label>
          <div class="row">
            <input
              data-testid="leave-start-date"
              type="date"
              v-model="form.startDate"
              @keyup.enter.prevent="onDateEnter($event, 'startDate')"
            />
            <span class="half-seg" role="group" aria-label="开始半天">
              <button
                type="button"
                data-testid="leave-start-half-AM"
                :class="{ on: form.startHalf === 'AM' }"
                :aria-pressed="form.startHalf === 'AM'"
                @click="form.startHalf = 'AM'"
              >上午</button>
              <button
                type="button"
                data-testid="leave-start-half-PM"
                :class="{ on: form.startHalf === 'PM' }"
                :aria-pressed="form.startHalf === 'PM'"
                @click="form.startHalf = 'PM'"
              >下午</button>
            </span>
          </div>

          <label>结束</label>
          <div class="row">
            <input
              data-testid="leave-end-date"
              type="date"
              v-model="form.endDate"
              @keyup.enter.prevent="onDateEnter($event, 'endDate')"
            />
            <span class="half-seg" role="group" aria-label="结束半天">
              <button
                data-testid="leave-end-half-AM"
                :class="{ on: form.endHalf === 'AM' }"
                :aria-pressed="form.endHalf === 'AM'"
                @click="form.endHalf = 'AM'"
              >上午</button>
              <button
                data-testid="leave-end-half-PM"
                :class="{ on: form.endHalf === 'PM' }"
                :aria-pressed="form.endHalf === 'PM'"
                @click="form.endHalf = 'PM'"
              >下午</button>
            </span>
          </div>

          <label>事由</label>
          <textarea data-testid="leave-reason" v-model="form.reason" placeholder="请填写请假事由" />
        </div>

        <div class="preview" data-testid="preview-panel" :data-state="previewState">
          <template v-if="previewState === 'loading'">计算中…</template>
          <template v-else-if="previewState === 'empty'">未填完</template>
          <template v-else-if="previewState === 'error'">预览失败：{{ previewError }}</template>
          <template v-else>
            <div class="days"><span data-testid="preview-days">{{ preview?.days }}</span> 天</div>
            <div v-if="preview?.reasons.length" class="reasons">
              <span
                v-for="reason in preview?.reasons"
                :key="reason"
                data-testid="preview-reason"
                :data-code="reason"
              >{{ reason }}</span>
            </div>
          </template>
        </div>

        <button data-testid="leave-submit" :disabled="!canSubmit" @click="submit">
          {{ submitting ? '提交中…' : '提交申请' }}
        </button>
        <div v-if="submitSuccess" class="ok" data-testid="submit-success" :data-request-id="submitSuccess">
          提交成功，申请编号 {{ submitSuccess }}
        </div>
        <div v-if="submitError" class="err" data-testid="submit-error" :data-code="submitError">
          提交失败：{{ submitError }}
        </div>
      </section>

      <section class="card" data-testid="agent-panel">
        <div class="panel-head">
          <h2>智能助手</h2>
          <div class="panel-actions">
            <span class="model-badge" :class="{ on: agentModelUsed }">
              {{ agentModelUsed ? '模型决策已启用' : '规则决策模式' }}
            </span>
            <button class="ghost small" data-testid="agent-clear" @click="clearAgent">清空</button>
          </div>
        </div>
        <p class="panel-hint">可查询年假余额、生成请假预览、汇总待审批。输入后按 Enter 或点发送；助手不会直接提交。</p>
        <div class="quick-prompts">
          <button
            v-for="item in quickPrompts"
            :key="item.testId"
            :data-testid="item.testId"
            class="chip"
            :disabled="agentBusy || (item.testId === 'agent-quick-summary' && !me?.isManager)"
            @click="sendAgentText(item.text)"
          >{{ item.label }}</button>
        </div>

        <div class="messages">
          <div v-if="messages.length === 0" class="agent-empty">{{ GREETING }}</div>
          <template v-else>
            <div
              v-for="(message, index) in messages"
              :key="index"
              data-testid="agent-msg"
              :data-role="message.role"
              :class="['msg', message.role]"
            >{{ message.text }}</div>
          </template>
        </div>

        <div v-if="agentToolCalls.length" class="tool-calls">
          <div
            v-for="(call, index) in agentToolCalls"
            :key="index"
            class="tool-call"
            data-testid="agent-tool-call"
            :data-name="call.name"
          >
            <span class="tool-name">{{ call.name }}</span>
            <span class="tool-args">{{ formatToolArgs(call.args) }}</span>
          </div>
        </div>

        <div
          class="agent-card"
          data-testid="agent-card"
          :data-draft-id="agentCard?.draftId || ''"
          :data-state="agentCard ? cardStatus : 'empty'"
        >
          <template v-if="!agentCard">
            <div class="card-title">请假预览卡片</div>
            <div class="muted">输入请假内容后，这里会显示可确认的预览。</div>
            <span class="card-state" data-testid="agent-card-status" data-status="empty">未生成</span>
          </template>

          <template v-else>
            <div class="card-head">
              <span class="card-title">请假预览卡片</span>
              <span
                class="card-state"
                data-testid="agent-card-status"
                :data-status="cardStatus"
              >{{ cardStatus }}</span>
            </div>

            <div class="card-days"><span data-testid="agent-card-days">{{ agentCard.days }}</span> 天</div>
            <div class="card-meta">
              <span>{{ agentCard.type === 'ANNUAL' ? '年假' : '事假' }}</span>
              <span>{{ agentCard.startDate }} {{ agentCard.startHalf }} → {{ agentCard.endDate }} {{ agentCard.endHalf }}</span>
            </div>

            <div v-if="!agentCard.submittable" class="card-blocked">
              <div class="blocked-title">不可提交：{{ cardReasonText() }}</div>
              <div class="muted">请换一个日期或类型，重新生成预览后再确认。</div>
              <button class="ghost small" data-testid="agent-card-retry" @click="fillRetryPrompt">换日期重试</button>
            </div>

            <div v-else-if="cardStatus === '待确认'" class="card-actions">
              <button data-testid="agent-card-confirm" @click="confirmCard">确认提交</button>
              <button class="ghost" data-testid="agent-card-discard" @click="clearAgent">放弃</button>
            </div>

            <div v-else-if="cardStatus === '提交中'" class="muted">正在提交，请稍候…</div>

            <div v-else-if="cardStatus === '已提交'" class="ok" data-testid="agent-card-submitted">
              提交成功，申请编号 {{ submitSuccess }}
            </div>

            <div v-else-if="cardStatus === '提交失败'" class="card-failed">
              <span class="err">提交失败：{{ cardError }}</span>
              <button class="ghost small" data-testid="agent-card-retry-submit" @click="confirmCard">重试提交</button>
            </div>
          </template>
        </div>

        <div class="row">
          <input
            data-testid="agent-input"
            v-model="agentInput"
            placeholder="输入后按 Enter 或点发送：下周三下午到周五请年假 / 我的年假还剩几天"
            @keyup.enter.prevent="sendAgent"
          />
          <button data-testid="agent-send" :disabled="agentBusy" @click="sendAgent">发送 / Enter</button>
        </div>
        <p class="input-hint">输入内容不会自动请求；请按 Enter 或点“发送”。信息不足时助手会追问；天数与余额均来自后端工具。</p>
      </section>
    </div>
    </template>

    <template v-else-if="view === 'mine'">
      <section class="card">
        <h2>我的申请</h2>
        <div class="tabs">
          <button data-testid="requests-filter-all" :class="{ active: mineFilter === 'all' }" @click="setMineFilter('all')">全部</button>
          <button data-testid="requests-filter-pending" :class="{ active: mineFilter === 'pending' }" @click="setMineFilter('pending')">待审批</button>
          <button data-testid="requests-filter-approved" :class="{ active: mineFilter === 'approved' }" @click="setMineFilter('approved')">已通过</button>
          <button data-testid="requests-filter-rejected" :class="{ active: mineFilter === 'rejected' }" @click="setMineFilter('rejected')">已驳回</button>
        </div>
        <div v-if="mineError" class="err">加载失败：{{ mineError }}</div>
        <div v-else-if="mineLoading" class="muted">加载中…</div>
        <template v-else>
          <div v-if="mineList.items.length === 0" class="empty" data-testid="requests-empty">暂无申请</div>
          <div
            v-for="item in mineList.items"
            :key="item.id"
            class="request-row"
            data-testid="request-row"
            :data-request-id="item.id"
            :data-status="item.status"
          >
            <b>#{{ item.id }}</b>
            <span>{{ item.startDate }} {{ item.startHalf }} → {{ item.endDate }} {{ item.endHalf }}</span>
            <span>{{ item.type }}</span>
            <span>{{ item.days }} 天</span>
            <span class="status">{{ item.status }}</span>
            <span class="muted">
              {{ item.reason }}
              <em
                v-if="item.reviewComment"
                class="review-comment"
                data-testid="request-review-comment"
              >审批意见：{{ item.reviewComment }}</em>
            </span>
          </div>
        </template>
        <div class="pager">
          <button data-testid="pager-prev" :disabled="minePage <= 1" @click="changeMinePage(-1)">上一页</button>
          <span>第 {{ minePage }} 页 / 共 {{ Math.max(1, Math.ceil(mineList.total / 5)) }} 页</span>
          <button data-testid="pager-next" :disabled="minePage * 5 >= mineList.total" @click="changeMinePage(1)">下一页</button>
        </div>
      </section>
    </template>

    <template v-else-if="view === 'approvals' && me?.isManager">
      <section class="card">
        <h2>待我审批</h2>
        <div v-if="approvalsError" class="err">加载失败：{{ approvalsError }}</div>
        <div v-else-if="approvalsLoading" class="muted">加载中…</div>
        <div v-else-if="approvalsList.items.length === 0" class="empty" data-testid="approvals-empty">暂无待审批申请</div>
        <div
          v-for="item in approvalsList.items"
          :key="item.id"
          class="request-row"
          data-testid="approval-row"
          :data-request-id="item.id"
        >
          <b>#{{ item.id }}</b>
          <span>{{ item.employeeName }}</span>
          <span>{{ item.startDate }} {{ item.startHalf }} → {{ item.endDate }} {{ item.endHalf }}</span>
          <span>{{ item.days }} 天</span>
          <span class="approval-reason" data-testid="approval-reason" :title="item.reason">{{ item.reason }}</span>
          <button class="approve-btn" data-testid="approve-btn" @click="openApproval(item, 'approve')">通过</button>
          <button class="reject-btn" data-testid="reject-btn" @click="openApproval(item, 'reject')">驳回</button>
        </div>
        <div class="pager">
          <button data-testid="pager-prev" :disabled="approvalsPage <= 1" @click="changeApprovalsPage(-1)">上一页</button>
          <span>第 {{ approvalsPage }} 页 / 共 {{ Math.max(1, Math.ceil(approvalsList.total / 5)) }} 页</span>
          <button data-testid="pager-next" :disabled="approvalsPage * 5 >= approvalsList.total" @click="changeApprovalsPage(1)">下一页</button>
        </div>

        <div v-if="approvalTarget" class="modal">
          <h3>{{ approvalAction === 'approve' ? '审批通过' : '审批驳回' }}</h3>
          <textarea data-testid="approval-comment" v-model="approvalComment" placeholder="填写审批意见（可选）" />
          <div
            v-if="approvalError"
            class="err"
            data-testid="approval-error"
            :data-code="approvalError"
          >{{ approvalError === 'INVALID_STATE' ? '申请已被处理' : approvalError }}</div>
          <div class="row">
            <button
              :class="approvalAction === 'reject' ? 'reject-btn' : 'approve-btn'"
              data-testid="approval-confirm"
              :disabled="approvalBusy"
              @click="submitApproval"
            >确认</button>
            <button class="ghost" @click="approvalTarget = null">取消</button>
          </div>
        </div>
      </section>
    </template>

    <template v-else-if="view === 'stats' && me?.isManager">
      <section class="card">
        <h2>请假统计</h2>
        <div class="row">
          <input data-testid="stats-month" v-model="statsMonth" placeholder="2026-10" @keyup.enter="loadStats" />
          <button
            data-testid="stats-group-department"
            :class="{ active: statsGroup === 'department' }"
            @click="setStatsGroup('department')"
          >按部门</button>
          <button
            data-testid="stats-group-employee"
            :class="{ active: statsGroup === 'employee' }"
            @click="setStatsGroup('employee')"
          >按员工</button>
          <button class="ghost" @click="loadStats">查询</button>
        </div>
        <div v-if="statsError" class="err" data-state="error">加载失败：{{ statsError }}</div>
        <div v-else-if="statsLoading" class="muted">加载中…</div>
        <template v-else>
          <div v-if="statsRows.length === 0" class="empty">暂无数据</div>
          <div
            v-for="row in statsRows"
            :key="row.key"
            class="stats-row"
            data-testid="stats-row"
            :data-key="row.key"
          >
            <b>{{ row.name }}</b>
            <span>年假 <b data-testid="stats-annual">{{ row.annualDays }}</b> 天</span>
            <span>事假 <b data-testid="stats-personal">{{ row.personalDays }}</b> 天</span>
            <span>剩余 <b data-testid="stats-remaining">{{ row.remainingAnnual }}</b> 天</span>
          </div>
        </template>
      </section>
    </template>
  </main>
</template>
