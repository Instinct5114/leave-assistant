export interface Identity {
  id: number
  name: string
  token: string
}

export const identities: Identity[] = [
  { id: 1, name: '王海', token: 'tok-wanghai' },
  { id: 2, name: '张三', token: 'tok-zhangsan' },
  { id: 3, name: '李四', token: 'tok-lisi' },
  { id: 4, name: '王五', token: 'tok-wangwu' },
  { id: 1001, name: '陈静', token: 'tok-chenjing' },
  { id: 1002, name: '赵六', token: 'tok-zhaoliu' },
  { id: 1003, name: '孙七', token: 'tok-sunqi' },
  { id: 1004, name: '周八', token: 'tok-zhouba' },
]

const active = new Set<AbortController>()

export function abortAll(): void {
  active.forEach((controller) => controller.abort())
  active.clear()
}

export class ApiError extends Error {
  code: string
  status: number

  constructor(message: string, code: string, status: number) {
    super(message)
    this.code = code
    this.status = status
  }
}

async function request<T>(identityId: number, path: string, init: RequestInit = {}): Promise<T> {
  const identity = identities.find((item) => item.id === identityId)
  if (!identity) throw new ApiError('未知身份', 'UNAUTHORIZED', 401)

  const controller = new AbortController()
  const outer = init.signal
  const relay = () => controller.abort()
  if (outer) {
    if (outer.aborted) controller.abort()
    else outer.addEventListener('abort', relay)
  }
  active.add(controller)

  try {
    const response = await fetch(path, {
      ...init,
      signal: controller.signal,
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${identity.token}`,
        ...(init.headers || {}),
      },
    })
    const text = await response.text()
    let body: any = null
    if (text) {
      try { body = JSON.parse(text) } catch { body = text }
    }
    if (!response.ok) {
      throw new ApiError(body?.message || `HTTP ${response.status}`, body?.code || 'NETWORK_ERROR', response.status)
    }
    return body as T
  } catch (error) {
    if (error instanceof ApiError) throw error
    if ((error as Error).name === 'AbortError') throw error
    throw new ApiError((error as Error).message || '网络错误', 'NETWORK_ERROR', 0)
  } finally {
    active.delete(controller)
    if (outer) outer.removeEventListener('abort', relay)
  }
}

export interface Me {
  id: number
  name: string
  isManager: boolean
}

export interface Balance {
  year: number
  total: number
  used: number
  frozen: number
  available: number
}

export interface PreviewPayload {
  type: 'ANNUAL' | 'PERSONAL'
  startDate: string
  startHalf: 'AM' | 'PM'
  endDate: string
  endHalf: 'AM' | 'PM'
}

export interface PreviewResult extends PreviewPayload {
  days: number
  workdays: Array<{ date: string; half: string }>
  available: number
  submittable: boolean
  reasons: string[]
}

export interface SubmitResult {
  id: number
  status: string
  days: number
}

export const getMe = (identityId: number) => request<Me>(identityId, '/api/me')
export const getBalance = (identityId: number, year = new Date().getFullYear()) =>
  request<Balance>(identityId, `/api/leave-balance?year=${year}`)
export const previewLeave = (identityId: number, payload: PreviewPayload, signal?: AbortSignal) =>
  request<PreviewResult>(identityId, '/api/leave-requests/preview', {
    method: 'POST',
    body: JSON.stringify(payload),
    signal,
  })
export const submitLeave = (identityId: number, payload: PreviewPayload & { reason: string }, idemKey: string) =>
  request<SubmitResult>(identityId, '/api/leave-requests', {
    method: 'POST',
    body: JSON.stringify(payload),
    headers: { 'Idempotency-Key': idemKey },
  })

export interface AgentCard {
  draftId: string
  type: 'ANNUAL' | 'PERSONAL'
  startDate: string
  startHalf: 'AM' | 'PM'
  endDate: string
  endHalf: 'AM' | 'PM'
  reason: string
  days: number
  submittable: boolean
  reasons: string[]
}

export interface ChatResponse {
  reply: string
  card: AgentCard | null
  toolCalls: Array<{ name: string; args: Record<string, unknown> }>
  modelUsed?: boolean
}

export const chatWithAgent = (identityId: number, sessionId: string, message: string) =>
  request<ChatResponse>(identityId, '/api/agent/chat', {
    method: 'POST',
    body: JSON.stringify({ sessionId, message }),
  })

export const confirmDraft = (identityId: number, draftId: string) =>
  request<SubmitResult>(identityId, `/api/agent/drafts/${draftId}/confirm`, { method: 'POST' })

export interface RequestItem {
  id: number
  employeeId: number
  employeeName: string
  type: 'ANNUAL' | 'PERSONAL'
  startDate: string
  startHalf: 'AM' | 'PM'
  endDate: string
  endHalf: 'AM' | 'PM'
  days: number
  status: 'PENDING' | 'APPROVED' | 'REJECTED'
  reason: string
  reviewComment?: string | null
  reviewedAt?: string | null
  createdAt: string
}

export interface RequestList {
  total: number
  items: RequestItem[]
}

export const listRequests = (
  identityId: number,
  params: { scope: 'mine' | 'team'; status?: string; page: number; size: number },
) => {
  const query = new URLSearchParams({
    scope: params.scope,
    page: String(params.page),
    size: String(params.size),
  })
  if (params.status) query.set('status', params.status)
  return request<RequestList>(identityId, `/api/leave-requests?${query.toString()}`)
}

export const reviewRequest = (
  identityId: number,
  id: number,
  action: 'approve' | 'reject',
  comment: string,
) => request<{ id: number; status: string }>(identityId, `/api/leave-requests/${id}/${action}`, {
  method: 'POST',
  body: JSON.stringify({ comment }),
})

export interface StatsRow {
  key: string
  name: string
  annualDays: number
  personalDays: number
  remainingAnnual: number
}

export const getStats = (identityId: number, month: string, groupBy: 'department' | 'employee') =>
  request<StatsRow[]>(identityId, `/api/leave-stats?month=${month}&groupBy=${groupBy}`)
