"""请求/响应模型。金额一律整数分。"""
from __future__ import annotations

import datetime as dt
from pydantic import BaseModel, Field, field_validator


# ---------- 通用 ----------
class LoginIn(BaseModel):
    username: str


class UserOut(BaseModel):
    id: int
    username: str
    display_name: str
    role: str


class ProjectOut(BaseModel):
    id: int
    name: str
    status: str


# ---------- 捐赠 ----------
class CommitmentIn(BaseModel):
    project_id: int
    amount_cents: int = Field(gt=0)
    currency: str = "CNY"
    purpose_codes: list[str]
    valid_from: dt.date
    valid_to: dt.date
    note: str = ""

    @field_validator("valid_to")
    @classmethod
    def _check_date(cls, v, info):
        start = info.data.get("valid_from")
        if start and v < start:
            raise ValueError("有效支出截止日不得早于起始日")
        return v


class CommitmentOut(BaseModel):
    id: int
    donor_id: int
    project_id: int
    amount_cents: int
    currency: str
    purpose_codes: list[str]
    valid_from: dt.date
    valid_to: dt.date
    note: str


class ArrivalIn(BaseModel):
    commitment_id: int
    external_ref: str
    notified_amount_cents: int = Field(gt=0)
    notified_currency: str = "CNY"
    arrived_at: dt.date


class ArrivalOut(BaseModel):
    id: int
    commitment_id: int
    donor_id: int
    external_ref: str
    notified_amount_cents: int
    notified_currency: str
    status: str
    reject_reason: str
    duplicated: bool
    arrived_at: dt.date


class FundOut(BaseModel):
    id: int
    donor_id: int | None = None
    project_id: int
    arrival_notice_id: int | None = None
    currency: str
    purpose_codes: list[str]
    valid_from: dt.date
    valid_to: dt.date
    original_amount_cents: int
    usable_cents: int
    frozen_cents: int
    reserved_cents: int
    paid_cents: int
    refunded_cents: int
    frozen_reason: str = ""
    fund_kind: str = "donation"
    corp_activity_id: int | None = None


class PurposeCorrectionIn(BaseModel):
    fund_id: int
    purpose_codes: list[str]
    valid_from: dt.date | None = None
    valid_to: dt.date | None = None


class FreezeFundIn(BaseModel):
    fund_id: int
    reason: str


# ---------- 支出 ----------
class ExpenseIn(BaseModel):
    project_id: int
    purpose_code: str
    reason: str
    service_date: dt.date
    payee: str
    amount_cents: int = Field(gt=0)
    currency: str = "CNY"


class ReviewIn(BaseModel):
    expense_id: int
    approved: bool
    approved_amount_cents: int | None = Field(default=None, gt=0)
    review_note: str = ""
    public: bool = False


class ExpenseOut(BaseModel):
    id: int
    project_id: int
    applicant_id: int
    reviewer_id: int | None
    purpose_code: str
    reason: str
    service_date: dt.date
    payee: str
    amount_cents: int
    approved_amount_cents: int | None
    currency: str
    status: str
    review_note: str
    public: bool


class FundCandidate(BaseModel):
    fund_id: int
    usable_cents: int
    purpose_codes: list[str]
    valid_from: dt.date
    valid_to: dt.date
    eligible: bool
    ineligible_reason: str = ""


class AllocationPreviewOut(BaseModel):
    expense_id: int
    needed_cents: int
    eligible_total_cents: int
    fundable_cents: int
    shortfall_cents: int
    can_pay: bool
    single_fund_capable: bool = False
    single_fund_fund_id: int | None = None
    candidates: list[FundCandidate]
    planned_shares: list["ShareItem"]
    reason: str


class ShareItem(BaseModel):
    fund_id: int
    amount_cents: int


class PayIn(BaseModel):
    expense_id: int
    # 允许财务手工调整承接份额（默认按预览的 greedy 方案一次锁齐）
    shares: list[ShareItem] | None = None
    sim_outcome: str = "unknown"   # success / failed / unknown，模拟端预置结果
    payee: str | None = None


class PaymentOut(BaseModel):
    id: int
    payment_no: str
    expense_id: int
    amount_cents: int
    currency: str
    payee: str
    status: str
    fail_reason: str
    poll_count: int


class ShareOut(BaseModel):
    id: int
    expense_id: int
    payment_id: int
    fund_id: int
    amount_cents: int
    refunded_cents: int
    status: str


class PollIn(BaseModel):
    payment_no: str
    # 模拟银行端当前声明：success / failed / unknown；为空则读取银行端预置记录
    outcome: str | None = None


class SimBankIn(BaseModel):
    ref_no: str
    record_type: str = "payment"
    amount_cents: int = Field(gt=0)
    declared_outcome: str  # success / failed / unknown
    note: str = ""


class SimBankOut(BaseModel):
    id: int
    ref_no: str
    record_type: str
    amount_cents: int
    declared_outcome: str
    note: str


# ---------- 退回 ----------
class RefundIn(BaseModel):
    payment_no: str
    amount_cents: int = Field(gt=0)
    reason: str = ""


class RefundOut(BaseModel):
    id: int
    payment_id: int
    expense_id: int
    amount_cents: int
    reason: str
    created_at: dt.datetime


# ---------- 守恒核对 ----------
class FundConservation(BaseModel):
    fund_id: int
    original_amount_cents: int
    usable_cents: int
    frozen_cents: int
    reserved_cents: int
    paid_cents: int
    refunded_cents: int
    balanced: bool
    detail: str


class ConservationReport(BaseModel):
    all_balanced: bool
    funds: list[FundConservation]
    totals: dict[str, int]
    blockers: list[str]


AllocationPreviewOut.model_rebuild()
