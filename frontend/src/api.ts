// API 封装：演练平台用 X-User-Id 切换身份，金额均为整数分
import React from 'react'

export type Role =
  | 'donor' | 'project_owner' | 'reviewer' | 'finance' | 'bank_operator' | 'admin'
  | 'enterprise_hr' | 'enterprise_finance'

export interface User { id: number; username: string; display_name: string; role: Role }
export interface Fund {
  id: number; donor_id: number | null; project_id: number; arrival_notice_id: number | null
  currency: string; purpose_codes: string[]; valid_from: string; valid_to: string
  original_amount_cents: number; usable_cents: number; frozen_cents: number
  reserved_cents: number; paid_cents: number; refunded_cents: number; frozen_reason: string
  fund_kind?: string; corp_activity_id?: number | null
}
export interface Expense {
  id: number; project_id: number; applicant_id: number; reviewer_id: number | null
  purpose_code: string; reason: string; service_date: string; payee: string
  amount_cents: number; approved_amount_cents: number | null; currency: string
  status: string; review_note: string; public: boolean
}
export interface Payment {
  id: number; payment_no: string; expense_id: number; amount_cents: number
  currency: string; payee: string; status: string; fail_reason: string; poll_count: number
}
export interface Share {
  id: number; expense_id: number; payment_id: number; fund_id: number
  amount_cents: number; refunded_cents: number; status: string
}
export interface Arrival {
  id: number; commitment_id: number; donor_id: number; external_ref: string
  notified_amount_cents: number; notified_currency: string; status: string
  reject_reason: string; duplicated: boolean; arrived_at: string
}
export interface Commitment {
  id: number; donor_id: number; project_id: number; amount_cents: number
  currency: string; purpose_codes: string[]; valid_from: string; valid_to: string; note: string
}
export interface Candidate {
  fund_id: number; usable_cents: number; purpose_codes: string[]
  valid_from: string; valid_to: string; eligible: boolean; ineligible_reason: string
}
export interface AllocationPreview {
  expense_id: number; needed_cents: number; eligible_total_cents: number
  fundable_cents: number; shortfall_cents: number; can_pay: boolean
  single_fund_capable: boolean; single_fund_fund_id: number | null
  candidates: Candidate[]; planned_shares: { fund_id: number; amount_cents: number }[]
  reason: string
}
export interface ConservationReport {
  all_balanced: boolean
  funds: {
    fund_id: number; original_amount_cents: number; usable_cents: number
    frozen_cents: number; reserved_cents: number; paid_cents: number
    refunded_cents: number; balanced: boolean; detail: string
  }[]
  totals: Record<string, number>
  blockers: string[]
}

const TOKEN_KEY = 'grant.user_id'
export const getUserId = () => localStorage.getItem(TOKEN_KEY)
export const setUserId = (id: string | null) =>
  id ? localStorage.setItem(TOKEN_KEY, id) : localStorage.removeItem(TOKEN_KEY)

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const uid = getUserId()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(options.headers as Record<string, string> | undefined),
  }
  if (uid) headers['X-User-Id'] = uid
  const res = await fetch(path, { ...options, headers })
  const text = await res.text()
  const data = text ? JSON.parse(text) : null
  if (!res.ok) {
    throw new Error(data?.detail ?? `请求失败 ${res.status}`)
  }
  return data as T
}

export const api = {
  get: <T,>(p: string) => request<T>(p),
  post: <T,>(p: string, body?: unknown) =>
    request<T>(p, { method: 'POST', body: body ? JSON.stringify(body) : undefined }),
}

export const PURPOSE_LABEL: Record<string, string> = {
  meal: '餐食', transport: '交通', medicine: '药品', tuition: '学费',
}
export const PURPOSES = ['meal', 'transport', 'medicine', 'tuition']

export const yuan = (cents: number | null | undefined): string =>
  cents == null ? '—' : `¥${(cents / 100).toLocaleString('zh-CN', { minimumFractionDigits: 2 })}`

export const STATUS_LABEL: Record<string, string> = {
  submitted: '待审核', approved: '已批准待付', partially_paid: '部分已付',
  paid: '已付清', rejected: '已驳回', closed: '已关闭',
  processing: '处理中', unknown: '暂未知', success: '成功', failed: '失败',
  reserved: '已占用', released: '已释放',
  pending: '待核实', verified: '已核实',
  active: '进行中', terminating: '结项待办', terminated: '已终止',
  // 企业配捐状态（活动 closed 的中文在页面按“已截止”单独渲染，避免与支出 closed=已关闭冲突）
  open: '进行中',
  granted: '已授权', withdrawn: '已撤回',
  requested: '待回复', replied_qualified: '断言合格', replied_not: '断言不合格',
  qualified: '合格', not_qualified: '不合格', none: '未核验',
  effective: '有效获配', fully_revoked: '已全额核减',
  committed: '已承诺', handled: '自动处置完成', recovered: '追回结清',
  pending_recovery: '待人工追回',
}

export const CORP_QUAL_LABEL: Record<string, string> = {
  none: '未核验（待同意/计入）', pending: '待资格核实', qualified: '资格合格',
  not_qualified: '资格不合格', withdrawn: '同意已撤回·不采用',
  requested: '已发企业·待回复', unknown: '企业未知·保待核',
  replied_qualified: '企业断言合格', replied_not: '企业断言不合格',
}

export function useRefresh() {
  const [tick, setTick] = React.useState(0)
  return { tick, refresh: () => setTick((t) => t + 1) }
}
