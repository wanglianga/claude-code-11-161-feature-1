"""种子数据与重置：保证本地演练可反复从同一基线开始。"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import Base, engine
from .models import (
    ArrivalNotice, Commitment, Fund, Project, User,
)

SEED_DATE = dt.date(2026, 1, 1)
SEED_END = dt.date(2026, 12, 31)


def reset_database(db: Session) -> dict:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    # ---- 用户（四个业务操作端 + 银行模拟端 + 管理员）----
    users = [
        User(username="donor_a", display_name="捐赠人方敏", role=models.ROLE_DONOR),
        User(username="donor_b", display_name="捐赠人陈澜", role=models.ROLE_DONOR),
        User(username="owner_li", display_name="项目负责人李主任", role=models.ROLE_OWNER),
        User(username="reviewer_zhao", display_name="审核人赵会计", role=models.ROLE_REVIEWER),
        User(username="finance_sun", display_name="财务孙出纳", role=models.ROLE_FINANCE),
        User(username="bank_op", display_name="虚构银行操作端", role=models.ROLE_BANK),
        User(username="admin", display_name="平台管理员", role=models.ROLE_ADMIN),
    ]
    db.add_all(users)
    db.flush()
    donor_a, donor_b = users[0], users[1]

    project = Project(id=1, name="山区儿童午餐与通学公益项目（虚构演练）")
    db.add(project)
    db.flush()

    # ---- 承诺 + 到账 + 基金 ----
    def add_fund(donor: User, amount: int, purposes: list[str], ref: str,
                 valid_from=SEED_DATE, valid_to=SEED_END) -> Fund:
        commitment = Commitment(
            donor_id=donor.id, project_id=project.id,
            amount_cents=amount, currency="CNY",
            valid_from=valid_from, valid_to=valid_to,
            note=f"{donor.display_name}定向捐赠承诺",
        )
        commitment.purpose_codes = purposes
        db.add(commitment)
        db.flush()
        notice = ArrivalNotice(
            commitment_id=commitment.id, donor_id=donor.id,
            external_ref=ref, notified_amount_cents=amount,
            notified_currency="CNY", status="verified",
            arrived_at=dt.date(2026, 1, 10),
            verified_at=dt.datetime(2026, 1, 10, 10, 0, 0),
        )
        db.add(notice)
        db.flush()
        fund = Fund(
            donor_id=donor.id, commitment_id=commitment.id,
            arrival_notice_id=notice.id, project_id=project.id,
            currency="CNY", valid_from=valid_from, valid_to=valid_to,
            original_amount_cents=amount, usable_cents=amount,
        )
        fund.purpose_codes = purposes
        db.add(fund)
        db.flush()
        return fund

    # 题目示例基线：A、B 各 80 元且都允许餐食（单位：分）
    fund_a = add_fund(donor_a, 8000, ["meal"], "ARR-A-001")
    fund_b = add_fund(donor_b, 8000, ["meal"], "ARR-B-001")

    # 第二组示例备用：A 仅餐食、B 仅交通（重置后可在演练界面自行构造）
    db.commit()
    return {
        "project_id": project.id,
        "users": [{"id": u.id, "username": u.username,
                   "display_name": u.display_name, "role": u.role} for u in users],
        "funds": [{"id": fund_a.id, "donor": donor_a.display_name},
                  {"id": fund_b.id, "donor": donor_b.display_name}],
    }


def ensure_seeded(db: Session) -> None:
    if db.scalar(select(User).limit(1)) is None:
        reset_database(db)
