"""ORM 模型。

金额约定：全部以整数分（cent）存储，应用层禁止浮点金额。
基金守恒（每只基金任意时刻）：
    original_amount = usable + frozen + reserved + paid
其中 refunded_cents 是累计流量（已退回复原的金额），不参与上式余额恒等。
"""
from __future__ import annotations

import datetime as dt
import json
from sqlalchemy import (
    Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from .database import Base

# 角色
ROLE_DONOR = "donor"            # 捐赠人
ROLE_OWNER = "project_owner"    # 项目负责人（申请人）
ROLE_REVIEWER = "reviewer"      # 支出审核人
ROLE_FINANCE = "finance"        # 财务操作人
ROLE_BANK = "bank_operator"     # 虚构银行操作端
ROLE_ADMIN = "admin"
# 企业配捐迭代新增：企业模拟端（外部企业系统的本地模拟）
ROLE_ENT_HR = "enterprise_hr"          # 企业人力资源模拟端（名册/资格断言）
ROLE_ENT_FIN = "enterprise_finance"   # 企业财务模拟端（付款承诺/到账）

# 配捐资格取证协议（本题允许两种，平台按活动选择其一完整实现）
CORP_PROTOCOL_ASSERTION = "assertion"  # 逐笔资格断言：个人同意后逐笔向企业请求
CORP_PROTOCOL_ROSTER = "roster"       # 完整合格名册+历史在职区间：核验后本地查

# 配捐基金种类
FUND_KIND_DONATION = "donation"        # 员工个人原捐形成的普通基金
FUND_KIND_CORP_MATCH = "corp_match"    # 企业配捐真实到账形成的受限基金

# 用途代码（虚构项目约定）
PURPOSES = {
    "meal": "餐食",
    "transport": "交通",
    "medicine": "药品",
    "tuition": "学费",
}


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(32))


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    # active / terminating / terminated
    status: Mapped[str] = mapped_column(String(32), default="active")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


class Commitment(Base):
    """捐赠承诺：捐方声明项目、允许用途、有效支出日期与币种金额。承诺本身不形成余额。"""
    __tablename__ = "commitments"
    id: Mapped[int] = mapped_column(primary_key=True)
    donor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    purpose_codes_json: Mapped[str] = mapped_column(Text, default="[]")
    valid_from: Mapped[dt.date] = mapped_column(Date)
    valid_to: Mapped[dt.date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    donor = relationship("User")
    project = relationship("Project")

    @property
    def purpose_codes(self) -> list[str]:
        return json.loads(self.purpose_codes_json)

    @purpose_codes.setter
    def purpose_codes(self, values: list[str]) -> None:
        self.purpose_codes_json = json.dumps(values, ensure_ascii=False)


class ArrivalNotice(Base):
    """实际到账通知。金额币种核实通过后才形成基金余额；外部流水号唯一，重复通知只计一笔。"""
    __tablename__ = "arrival_notices"
    id: Mapped[int] = mapped_column(primary_key=True)
    commitment_id: Mapped[int] = mapped_column(ForeignKey("commitments.id"))
    donor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    external_ref: Mapped[str] = mapped_column(String(64), unique=True)
    notified_amount_cents: Mapped[int] = mapped_column(Integer)
    notified_currency: Mapped[str] = mapped_column(String(8))
    # pending / verified / rejected
    status: Mapped[str] = mapped_column(String(16), default="pending")
    reject_reason: Mapped[str] = mapped_column(Text, default="")
    duplicated: Mapped[bool] = mapped_column(Boolean, default=False)
    arrived_at: Mapped[dt.date] = mapped_column(Date)
    verified_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    commitment = relationship("Commitment")


class Fund(Base):
    """经核实到账形成的限定用途基金。一只基金对应一笔已核实到账及其捐方条件。

    企业配捐受限基金（fund_kind='corp_match'）没有个人捐方/主任务承诺/到账通知，
    故 donor_id / commitment_id / arrival_notice_id 对该类基金可为空。
    """
    __tablename__ = "funds"
    id: Mapped[int] = mapped_column(primary_key=True)
    donor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    commitment_id: Mapped[int | None] = mapped_column(ForeignKey("commitments.id"), nullable=True)
    arrival_notice_id: Mapped[int | None] = mapped_column(
        ForeignKey("arrival_notices.id"), unique=True, nullable=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    purpose_codes_json: Mapped[str] = mapped_column(Text, default="[]")
    valid_from: Mapped[dt.date] = mapped_column(Date)
    valid_to: Mapped[dt.date] = mapped_column(Date)

    original_amount_cents: Mapped[int] = mapped_column(Integer)
    usable_cents: Mapped[int] = mapped_column(Integer, default=0)      # 核可用
    frozen_cents: Mapped[int] = mapped_column(Integer, default=0)      # 捐方改意冻结（未用余额转人工协商）
    reserved_cents: Mapped[int] = mapped_column(Integer, default=0)    # 已占：处理中/未知付款
    paid_cents: Mapped[int] = mapped_column(Integer, default=0)        # 已付：成功付款净额（退回已复原）
    refunded_cents: Mapped[int] = mapped_column(Integer, default=0)    # 已退：累计退回流量

    frozen_reason: Mapped[str] = mapped_column(Text, default="")
    # 企业配捐迭代：基金种类（个人原捐 / 企业配捐受限基金）与所属配捐活动
    fund_kind: Mapped[str] = mapped_column(String(16), default=FUND_KIND_DONATION)
    corp_activity_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_activities.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    donor = relationship("User")
    project = relationship("Project")

    @property
    def purpose_codes(self) -> list[str]:
        return json.loads(self.purpose_codes_json)

    @purpose_codes.setter
    def purpose_codes(self, values: list[str]) -> None:
        self.purpose_codes_json = json.dumps(values, ensure_ascii=False)


class Expense(Base):
    """项目负责人提交的费用支出申请。"""
    __tablename__ = "expenses"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    applicant_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    purpose_code: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    service_date: Mapped[dt.date] = mapped_column(Date)
    payee: Mapped[str] = mapped_column(String(128))   # 收款主体
    amount_cents: Mapped[int] = mapped_column(Integer)
    approved_amount_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    # submitted / approved / rejected / paid / partially_paid / closed
    status: Mapped[str] = mapped_column(String(32), default="submitted")
    review_note: Mapped[str] = mapped_column(Text, default="")
    public: Mapped[bool] = mapped_column(Boolean, default=False)  # 获准公开用途（捐方可见）
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)

    project = relationship("Project")
    applicant = relationship("User", foreign_keys=[applicant_id])
    reviewer = relationship("User", foreign_keys=[reviewer_id])


class Payment(Base):
    """财务付款单。未知期间继续占用原份额，只能凭原付款号查询，不得重发。"""
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    payment_no: Mapped[str] = mapped_column(String(64), unique=True)
    expense_id: Mapped[int] = mapped_column(ForeignKey("expenses.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8))
    payee: Mapped[str] = mapped_column(String(128))
    # processing / unknown / success / failed
    status: Mapped[str] = mapped_column(String(16), default="processing")
    fail_reason: Mapped[str] = mapped_column(Text, default="")
    poll_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())
    resolved_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)

    expense = relationship("Expense")


class FundShare(Base):
    """承接协议行：一笔付款由若干基金份额合付，每份额独立满足全部用途条件。

    状态：reserved（已锁份额）/ paid（已付）/ released（付款失败已释放）/
          退回通过 refunded_cents 累计表达，paid 份额部分或全部退回后复原为可用。
    """
    __tablename__ = "fund_shares"
    id: Mapped[int] = mapped_column(primary_key=True)
    expense_id: Mapped[int] = mapped_column(ForeignKey("expenses.id"))
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"))
    fund_id: Mapped[int] = mapped_column(ForeignKey("funds.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    refunded_cents: Mapped[int] = mapped_column(Integer, default=0)
    # reserved / paid / released
    status: Mapped[str] = mapped_column(String(16), default="reserved")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    fund = relationship("Fund")
    payment = relationship("Payment")


class Refund(Base):
    """真实退回：按原付款归属逐份申请恢复，每份累计退回不超过原份额。"""
    __tablename__ = "refunds"
    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id"))
    expense_id: Mapped[int] = mapped_column(ForeignKey("expenses.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")
    operator_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    payment = relationship("Payment")


class SimBankRecord(Base):
    """虚构银行端记录：对每个付款号预置 success / failed / unknown 的演练结果。"""
    __tablename__ = "sim_bank_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    ref_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    record_type: Mapped[str] = mapped_column(String(16), default="payment")  # payment / refund
    amount_cents: Mapped[int] = mapped_column(Integer)
    # 操作员声明的结果：success / failed / unknown
    declared_outcome: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now(),
                                                    onupdate=func.now())


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def detail(self) -> dict:
        return json.loads(self.detail_json)

    @detail.setter
    def detail(self, value: dict) -> None:
        self.detail_json = json.dumps(value, ensure_ascii=False)


# ==================================================================
# 企业员工配捐（迭代任务）
#
# 红线与不变量：
# 1. “我在职”勾选不是资格证明；资格必须由企业接口（名册或断言）按【捐赠发生日】
#    与稳定自然人、活动号、证据号绑定证明；企业返回的“现在在职”不得用于历史捐赠。
# 2. 报名/承诺/占额度时点都不是开放决定；只有证据齐备的获配按服务端核定顺序原子占额度，
#    待资格不占；企业付款承诺、正式获配、企业实际到账三者分开，只有真实到账才建受限基金。
# 3. 金额全部整数分；配捐 = floor(个人累计净合格本金 * 配比)，再受个人上限与活动余量约束，
#    然后减已生效获配；多账号按稳定自然人合并；原捐退款减少净本金。
# 4. 平台侧表只保存协议取得的数据：断言路线平台仅持有被查询人的断言证据，
#    名册路线才持有全量关系；企业模拟端表（Ent*）代表外部企业系统，含身份证号等明细。
# ==================================================================

class CorpEnterprise(Base):
    """参与配捐的企业（模拟）。"""
    __tablename__ = "corp_enterprises"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)   # 企业稳定编码
    name: Mapped[str] = mapped_column(String(128))
    mock_note: Mapped[str] = mapped_column(Text, default="本地虚构企业，接口为模拟实现")


class CorpSimClock(Base):
    """演练模拟时钟：所有“第 N 日 / 请求后 1 日回复 / 捐赠日在职”均按此日期推进，保证可复现。"""
    __tablename__ = "corp_sim_clock"
    id: Mapped[int] = mapped_column(primary_key=True)          # 固定 id=1
    today: Mapped[dt.date] = mapped_column(Date)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now())


class CorpDonorBinding(Base):
    """平台捐方账号与企业稳定自然人的绑定（捐方本人身份；不等于企业劳动关系证明）。

    同一稳定自然人可绑定多个平台账号（同人多账号合并累计）。
    """
    __tablename__ = "corp_donor_bindings"
    id: Mapped[int] = mapped_column(primary_key=True)
    donor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    enterprise_id: Mapped[int] = mapped_column(ForeignKey("corp_enterprises.id"))
    person_key: Mapped[str] = mapped_column(String(64))       # 企业内稳定员工号
    claimed_name: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


class CorpActivity(Base):
    """企业配捐活动：企业明确项目、允许用途、捐赠发生时在职资格、配比、个人上限、活动总额。"""
    __tablename__ = "corp_activities"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_no: Mapped[str] = mapped_column(String(64), unique=True)  # 活动号（证据绑定）
    enterprise_id: Mapped[int] = mapped_column(ForeignKey("corp_enterprises.id"))
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"))
    name: Mapped[str] = mapped_column(String(128))
    allowed_purpose_json: Mapped[str] = mapped_column(Text, default="[]")
    ratio_num: Mapped[int] = mapped_column(Integer, default=1)  # 配比分子（1:1 -> 1/1）
    ratio_den: Mapped[int] = mapped_column(Integer, default=1)
    per_person_cap_cents: Mapped[int] = mapped_column(Integer)  # 每位自然人累计配捐上限（分）
    total_cap_cents: Mapped[int] = mapped_column(Integer)      # 活动配捐总额上限（分）
    protocol: Mapped[str] = mapped_column(String(16), default=CORP_PROTOCOL_ASSERTION)
    # open（可进入新原捐/新查询） / closed（截止：停新原捐，既有待查继续核实）
    status: Mapped[str] = mapped_column(String(16), default="open")
    start_date: Mapped[dt.date] = mapped_column(Date)
    deadline_date: Mapped[dt.date] = mapped_column(Date)
    quota_used_cents: Mapped[int] = mapped_column(Integer, default=0)  # 当前有效获配占用合计
    seq_counter: Mapped[int] = mapped_column(Integer, default=0)      # 服务端核定顺序发号
    roster_verified_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    closed_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    remark: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def allowed_purposes(self) -> list[str]:
        return json.loads(self.allowed_purpose_json)

    @allowed_purposes.setter
    def allowed_purposes(self, values: list[str]) -> None:
        self.allowed_purpose_json = json.dumps(values, ensure_ascii=False)


class CorpConsent(Base):
    """捐方对【本企业本活动】资格查证的明示同意；撤回后停止新查询。"""
    __tablename__ = "corp_consents"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    donor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    scope_text: Mapped[str] = mapped_column(Text)
    consent_evidence_no: Mapped[str] = mapped_column(String(64), unique=True)
    # granted / withdrawn
    status: Mapped[str] = mapped_column(String(16), default="granted")
    granted_date: Mapped[dt.date] = mapped_column(Date)
    withdrawn_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        # 同一捐方账号在同一活动只有一条当前同意记录（撤回后仍保留历史行，状态翻转）
        UniqueConstraint("activity_id", "donor_user_id",
                         name="uq_corp_consent_activity_user"),
    )


class CorpParticipation(Base):
    """报名/参加意向：不是资格证明、不占额度、不产生资金；“曾报名”不能参与均分。"""
    __tablename__ = "corp_participations"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    donor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    joined_date: Mapped[dt.date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("activity_id", "donor_user_id",
                         name="uq_corp_participation"),
    )


# ---------------- 企业模拟端（外部系统侧数据，含敏感明细） ----------------
class EntEmployee(Base):
    """企业模拟端的 20 名员工稳定自然人目录（平台不默认持有，断言路线只被逐笔请求触达）。"""
    __tablename__ = "ent_employees"
    id: Mapped[int] = mapped_column(primary_key=True)
    enterprise_id: Mapped[int] = mapped_column(ForeignKey("corp_enterprises.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64))
    id_number: Mapped[str] = mapped_column(String(32), default="")   # 身份证号：仅企业模拟端可见
    note: Mapped[str] = mapped_column(Text, default="")

    __table_args__ = (
        UniqueConstraint("enterprise_id", "person_key",
                         name="uq_ent_employee_key"),
    )


class EntEmploymentInterval(Base):
    """企业持有的历史在职区间（可多段）。资格按捐赠发生日落入区间判定，而非“现在在职”。"""
    __tablename__ = "ent_employment_intervals"
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("ent_employees.id"))
    valid_from: Mapped[dt.date] = mapped_column(Date)
    valid_to: Mapped[dt.date | None] = mapped_column(Date, nullable=True)  # None=在职至今
    source_evidence_no: Mapped[str] = mapped_column(String(64), default="")


class EntRosterPackage(Base):
    """企业为某活动提供的完整合格名册包（名册协议的企业侧留档与版本）。"""
    __tablename__ = "ent_roster_packages"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    evidence_no: Mapped[str] = mapped_column(String(64), unique=True)  # 名册证据号
    version: Mapped[int] = mapped_column(Integer, default=1)
    entry_count: Mapped[int] = mapped_column(Integer, default=0)
    submitted_date: Mapped[dt.date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text, default="")


class EntAssertion(Base):
    """企业模拟端的资格断言收件/回复箱：平台逐笔请求落这里，按模拟时钟 1 日后可交付。"""
    __tablename__ = "ent_assertions"
    id: Mapped[int] = mapped_column(primary_key=True)
    assertion_no: Mapped[str] = mapped_column(String(64), unique=True)  # 企业证据号 ASSERT-EV-*
    request_id: Mapped[int] = mapped_column(ForeignKey("corp_qual_requests.id"))
    activity_no: Mapped[str] = mapped_column(String(64))
    person_key: Mapped[str] = mapped_column(String(64))
    person_name: Mapped[str] = mapped_column(String(64))
    donation_date: Mapped[dt.date] = mapped_column(Date)
    requested_date: Mapped[dt.date] = mapped_column(Date)
    due_date: Mapped[dt.date] = mapped_column(Date)          # 请求后 1 日
    # 演练脚本预置回复：qualified / not_qualified / unknown（企业接口持续未知时保待核）
    preset_outcome: Mapped[str] = mapped_column(String(16), default="qualified")
    employed_at_date: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    current_employed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # 现在在职，禁止用于历史日
    interval_from: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    interval_to: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    reply_note: Mapped[str] = mapped_column(Text, default="")
    delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    delivered_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    corrected_from_id: Mapped[int | None] = mapped_column(
        ForeignKey("ent_assertions.id"), nullable=True)  # 企业纠正时指向原断言


# ---------------- 平台侧：名册关系（仅名册协议持有全量） ----------------
class CorpRosterRelationship(Base):
    """平台核验后本地持有的名册关系行：一条 = 活动 × 稳定自然人 × 一段在职区间 × 证据版本。

    名册更正不删旧行：旧版本置 corrected，新增版本行，旧依据保留可追溯。
    """
    __tablename__ = "corp_roster_relationships"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    person_name: Mapped[str] = mapped_column(String(64))
    id_number_masked: Mapped[str] = mapped_column(String(32), default="")  # 仅存脱敏号
    evidence_no: Mapped[str] = mapped_column(String(64))   # 企业名册/更正证据号
    version: Mapped[int] = mapped_column(Integer, default=1)
    valid_from: Mapped[dt.date] = mapped_column(Date)
    valid_to: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    # active / corrected / superseded
    status: Mapped[str] = mapped_column(String(16), default="active")
    received_date: Mapped[dt.date] = mapped_column(Date)
    verified_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


class CorpRosterCorrection(Base):
    """企业名册更正登记：更正本身留痕，并驱动受影响获配清单与已付案件。"""
    __tablename__ = "corp_roster_corrections"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    evidence_no: Mapped[str] = mapped_column(String(64), unique=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    change_json: Mapped[str] = mapped_column(Text, default="{}")
    submitted_date: Mapped[dt.date] = mapped_column(Date)
    applied: Mapped[bool] = mapped_column(Boolean, default=False)
    affected_case_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_adjustment_cases.id"), nullable=True)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------- 平台侧：原捐行与退款 ----------------
class CorpDonation(Base):
    """计入企业配捐的原捐行：来源是主任务已核实实际到账的个人本金。

    同一稳定自然人的多个平台账号/多笔到账各有行，累计时按 person_key 合并；
    退款通过 CorpDonationRefund 累计减少 refunded_cents，净本金 = principal - refunded。
    承诺与重复通知不会建本行（只认 verified 到账且外部流水幂等后的那一笔）。
    """
    __tablename__ = "corp_donations"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    donor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    fund_id: Mapped[int | None] = mapped_column(ForeignKey("funds.id"), nullable=True)
    arrival_notice_id: Mapped[int] = mapped_column(ForeignKey("arrival_notices.id"))
    external_ref: Mapped[str] = mapped_column(String(64))
    donation_date: Mapped[dt.date] = mapped_column(Date)       # 捐赠发生日（资格绑定日）
    principal_cents: Mapped[int] = mapped_column(Integer)
    refunded_cents: Mapped[int] = mapped_column(Integer, default=0)
    matched_purposes_json: Mapped[str] = mapped_column(Text, default="[]")
    # none（未取得同意/未查询）/ pending（待查或企业未知保待核）/
    # qualified / not_qualified / withdrawn（同意撤回，停止采用）
    qual_status: Mapped[str] = mapped_column(String(16), default="none")
    qual_request_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_qual_requests.id"), nullable=True)
    evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_qual_evidence.id"), nullable=True)
    created_date: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def net_cents(self) -> int:
        return max(0, self.principal_cents - self.refunded_cents)

    @property
    def matched_purposes(self) -> list[str]:
        return json.loads(self.matched_purposes_json)

    @matched_purposes.setter
    def matched_purposes(self, values: list[str]) -> None:
        self.matched_purposes_json = json.dumps(values, ensure_ascii=False)


class CorpDonationRefund(Base):
    """原捐退款（捐方本金退回演练）：减少配捐净本金并触发应配重算。"""
    __tablename__ = "corp_donation_refunds"
    id: Mapped[int] = mapped_column(primary_key=True)
    refund_no: Mapped[str] = mapped_column(String(64), unique=True)
    donation_id: Mapped[int] = mapped_column(ForeignKey("corp_donations.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")
    operator_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    event_date: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------- 资格请求与证据 ----------------
class CorpQualificationRequest(Base):
    """平台发起的资格查询（断言路线为逐笔请求；名册路线也留本地核验记录）。

    四类绑定：活动号 activity_no、稳定自然人 person_key、捐赠发生日 donation_date、
    证据号 request_evidence_no（平台请求号）；企业回复另带 corp_evidence_no。
    """
    __tablename__ = "corp_qual_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    request_evidence_no: Mapped[str] = mapped_column(String(64), unique=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    activity_no: Mapped[str] = mapped_column(String(64))
    person_key: Mapped[str] = mapped_column(String(64))
    donor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    donation_date: Mapped[dt.date] = mapped_column(Date)
    donation_ids_json: Mapped[str] = mapped_column(Text, default="[]")  # 同日同人合并的原捐行
    consent_evidence_no: Mapped[str] = mapped_column(String(64), default="")
    protocol: Mapped[str] = mapped_column(String(16))
    # requested（已发待复/本地待核）/ replied_qualified / replied_not /
    # unknown（企业持续未知，保待核）/ withdrawn（同意撤回，不再采用）
    status: Mapped[str] = mapped_column(String(16), default="requested")
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    created_date: Mapped[dt.date] = mapped_column(Date)
    created_seq: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


class CorpQualificationEvidence(Base):
    """平台留存的资格证据与判定解释（核查员页面据此解释；旧证据不被更正抹除）。"""
    __tablename__ = "corp_qual_evidence"
    id: Mapped[int] = mapped_column(primary_key=True)
    evidence_no: Mapped[str] = mapped_column(String(64), unique=True)   # QUAL-EV-*
    request_evidence_no: Mapped[str] = mapped_column(String(64), default="")
    corp_evidence_no: Mapped[str] = mapped_column(String(64))          # 企业证据号
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    activity_no: Mapped[str] = mapped_column(String(64))
    person_key: Mapped[str] = mapped_column(String(64))
    person_name_masked: Mapped[str] = mapped_column(String(64), default="")
    donation_date: Mapped[dt.date] = mapped_column(Date)
    protocol: Mapped[str] = mapped_column(String(16))
    verdict: Mapped[str] = mapped_column(String(16))   # qualified / not_qualified
    basis_json: Mapped[str] = mapped_column(Text, default="{}")
    determined_date: Mapped[dt.date] = mapped_column(Date)
    correction_case_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_adjustment_cases.id"), nullable=True)
    superseded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_qual_evidence.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def basis(self) -> dict:
        return json.loads(self.basis_json)

    @basis.setter
    def basis(self, value: dict) -> None:
        self.basis_json = json.dumps(value, ensure_ascii=False)


# ---------------- 核定状态与正式获配 ----------------
class CorpPersonMatchState(Base):
    """每人每活动的累计配捐核定锚点：净合格本金 -> 应配（floor+个人上限）-> 已生效获配。"""
    __tablename__ = "corp_person_match_states"
    id: Mapped[int] = mapped_column(primary_key=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    net_principal_cents: Mapped[int] = mapped_column(Integer, default=0)
    qualified_principal_cents: Mapped[int] = mapped_column(Integer, default=0)
    due_total_cents: Mapped[int] = mapped_column(Integer, default=0)   # floor 配比并受个人上限
    awarded_effective_cents: Mapped[int] = mapped_column(Integer, default=0)  # 当前有效获配合计
    unmet_cents: Mapped[int] = mapped_column(Integer, default=0)       # 活动额度不足等未获部分
    updated_date: Mapped[dt.date] = mapped_column(Date)
    __table_args__ = (
        UniqueConstraint("activity_id", "person_key",
                         name="uq_corp_person_state"),
    )


class CorpAward(Base):
    """正式获配：证据齐备后按服务端核定顺序产生的增量授予，创建时即原子占用活动额度。

    获配是“应配承诺/额度占用”，不是企业到账；revoked_cents 记录经调整案件核减的部分，
    有效额 = granted_cents - revoked_cents；任何核减都通过案件留痕，不删除本记录。
    """
    __tablename__ = "corp_awards"
    id: Mapped[int] = mapped_column(primary_key=True)
    award_no: Mapped[str] = mapped_column(String(64), unique=True)     # AWARD-*
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    donor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    seq: Mapped[int] = mapped_column(Integer)                          # 服务端核定顺序
    granted_cents: Mapped[int] = mapped_column(Integer)                # 本次增量授予
    revoked_cents: Mapped[int] = mapped_column(Integer, default=0)     # 累计核减
    settled_cents: Mapped[int] = mapped_column(Integer, default=0)      # 已有真实到账兑现的金额
    # effective（仍有效占用） / fully_revoked（全部核减）
    status: Mapped[str] = mapped_column(String(16), default="effective")
    computation_json: Mapped[str] = mapped_column(Text, default="{}")
    created_date: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def effective_cents(self) -> int:
        return self.granted_cents - self.revoked_cents

    @property
    def computation(self) -> dict:
        return json.loads(self.computation_json)

    @computation.setter
    def computation(self, value: dict) -> None:
        self.computation_json = json.dumps(value, ensure_ascii=False)


# ---------------- 企业承诺 / 到账 / 受限基金结算 ----------------
class CorpEnterpriseCommitment(Base):
    """企业付款承诺：独立于正式获配与实际到账；承诺不建基金、不形成可用资金。"""
    __tablename__ = "corp_enterprise_commitments"
    id: Mapped[int] = mapped_column(primary_key=True)
    commitment_no: Mapped[str] = mapped_column(String(64), unique=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    enterprise_id: Mapped[int] = mapped_column(ForeignKey("corp_enterprises.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8), default="CNY")
    status: Mapped[str] = mapped_column(String(16), default="committed")
    note: Mapped[str] = mapped_column(Text, default="")
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    event_date: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


class CorpEnterpriseArrival(Base):
    """企业配捐实际到账通知；财务核实金额/币种/活动后才创建对应受限基金。

    external_ref 唯一：重复企业款通知只标记 duplicated，绝不重复建基金/重复结算。
    """
    __tablename__ = "corp_enterprise_arrivals"
    id: Mapped[int] = mapped_column(primary_key=True)
    arrival_no: Mapped[str] = mapped_column(String(64), unique=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    enterprise_id: Mapped[int] = mapped_column(ForeignKey("corp_enterprises.id"))
    commitment_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_enterprise_commitments.id"), nullable=True)
    external_ref: Mapped[str] = mapped_column(String(64), unique=True)
    notified_amount_cents: Mapped[int] = mapped_column(Integer)
    notified_currency: Mapped[str] = mapped_column(String(8), default="CNY")
    # pending / verified / rejected
    status: Mapped[str] = mapped_column(String(16), default="pending")
    reject_reason: Mapped[str] = mapped_column(Text, default="")
    duplicated: Mapped[bool] = mapped_column(Boolean, default=False)
    arrived_at: Mapped[dt.date] = mapped_column(Date)
    verified_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    verified_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    fund_id: Mapped[int | None] = mapped_column(ForeignKey("funds.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


class CorpSettlement(Base):
    """企业到账受限基金对正式获配的 FIFO 兑现归属（来源追溯链：到账 -> 受限基金 -> 获配）。

    不改动主基金余额（基金余额仍由主任务资金流与守恒规则管理）；returned_cents 记录已退回。
    """
    __tablename__ = "corp_settlements"
    id: Mapped[int] = mapped_column(primary_key=True)
    award_id: Mapped[int] = mapped_column(ForeignKey("corp_awards.id"))
    fund_id: Mapped[int] = mapped_column(ForeignKey("funds.id"))
    arrival_id: Mapped[int] = mapped_column(ForeignKey("corp_enterprise_arrivals.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    returned_cents: Mapped[int] = mapped_column(Integer, default=0)
    event_date: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


class CorpFundReturn(Base):
    """已实到未用配捐款退回企业：核减受限基金原始额与可用额（不把基金直接改负）。"""
    __tablename__ = "corp_fund_returns"
    id: Mapped[int] = mapped_column(primary_key=True)
    return_no: Mapped[str] = mapped_column(String(64), unique=True)
    fund_id: Mapped[int] = mapped_column(ForeignKey("funds.id"))
    arrival_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_enterprise_arrivals.id"), nullable=True)
    settlement_id: Mapped[int | None] = mapped_column(
        ForeignKey("corp_settlements.id"), nullable=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")
    operator_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    event_date: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())


# ---------------- 调整/纠正案件（受影响获配清单 + 三类处置） ----------------
class CorpAdjustmentCase(Base):
    """配捐调整案件：原捐退款重算或企业名册/断言纠正触发。

    处置三分：未实到 -> 撤未兑现承诺并释放额度；已实到未用 -> 办退回（核减受限基金）；
    已用 -> 转人工追回（不把基金改负）。旧依据与旧获配全部保留，案件列出受影响清单。
    """
    __tablename__ = "corp_adjustment_cases"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_no: Mapped[str] = mapped_column(String(64), unique=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("corp_activities.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    # donation_refund（原捐退款重算） / enterprise_correction（企业纠正）
    kind: Mapped[str] = mapped_column(String(32))
    source_ref: Mapped[str] = mapped_column(String(64))   # 原捐退款号 / 更正证据号
    reason: Mapped[str] = mapped_column(Text, default="")
    # open（尚有追回未结） / handled（自动处置完成，追回待人工） / recovered（追回结清）
    status: Mapped[str] = mapped_column(String(16), default="open")
    total_reduce_cents: Mapped[int] = mapped_column(Integer, default=0)
    cancel_unfunded_cents: Mapped[int] = mapped_column(Integer, default=0)
    return_unused_cents: Mapped[int] = mapped_column(Integer, default=0)
    recover_used_cents: Mapped[int] = mapped_column(Integer, default=0)
    event_date: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())
    handled_date: Mapped[dt.date | None] = mapped_column(Date, nullable=True)


class CorpAdjustmentLine(Base):
    """案件明细行：每条受影响获配的核减与处置拆分，可追来源到证据/基金/付款份额。"""
    __tablename__ = "corp_adjustment_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("corp_adjustment_cases.id"))
    award_id: Mapped[int] = mapped_column(ForeignKey("corp_awards.id"))
    person_key: Mapped[str] = mapped_column(String(64))
    reduce_cents: Mapped[int] = mapped_column(Integer)
    cancel_unfunded_cents: Mapped[int] = mapped_column(Integer, default=0)
    return_unused_cents: Mapped[int] = mapped_column(Integer, default=0)
    recover_used_cents: Mapped[int] = mapped_column(Integer, default=0)
    # pending（待人工追回） / resolved（已追回） / none（无需追回）
    recovery_status: Mapped[str] = mapped_column(String(16), default="none")
    recovery_note: Mapped[str] = mapped_column(Text, default="")
    detail_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def detail(self) -> dict:
        return json.loads(self.detail_json)

    @detail.setter
    def detail(self, value: dict) -> None:
        self.detail_json = json.dumps(value, ensure_ascii=False)
