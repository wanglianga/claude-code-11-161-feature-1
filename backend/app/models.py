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
    Boolean, Date, DateTime, ForeignKey, Integer, String, Text,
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
    """经核实到账形成的限定用途基金。一只基金对应一笔已核实到账及其捐方条件。"""
    __tablename__ = "funds"
    id: Mapped[int] = mapped_column(primary_key=True)
    donor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    commitment_id: Mapped[int] = mapped_column(ForeignKey("commitments.id"))
    arrival_notice_id: Mapped[int] = mapped_column(ForeignKey("arrival_notices.id"), unique=True)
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
