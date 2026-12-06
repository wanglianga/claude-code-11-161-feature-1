"""种子数据与重置：保证本地演练可反复从同一基线开始。

重置基线包含两部分：
1. 主任务基线：核心业务用户、项目 #1、donor_a/donor_b 各 80 元餐食基金（既有测试依赖）。
2. 企业配捐迭代基线（只放“外部世界与活动配置”，不产生配捐业务数据/基金）：
   - 企业模拟端用户（企业 HR、企业财务）与 9 个员工捐方账号；
   - 星澜制造 20 名稳定自然人（含同名不同员工的两个“张伟”、第 1 日捐第 2 日离职的李娜）
     及历史在职区间（完整身份证号只存在企业模拟端 EntEmployee）；
   - 三个配捐活动：CORP-MAIN（断言逐查，主演练 20 人/3 参与）、
     CORP-ROSTER（完整名册协议，活动前已核验 20 条关系）、CORP-EDGE（边界场景）；
   - 模拟时钟固定在 2026-03-01（演练第 1 日）。
   同意、报名、原捐、断言、获配、企业到账等均由演练操作/测试/一键脚本产生，
   因此重置后 /api/finance/funds 仍只有核心 2 只，既有测试基线不受影响。
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import Base, engine
from .models import (
    ArrivalNotice, CorpActivity, CorpDonorBinding, CorpEnterprise, CorpRosterRelationship,
    CorpSimClock, EntEmployee, EntEmploymentInterval, EntRosterPackage, Fund, Project, User,
)

SEED_DATE = dt.date(2026, 1, 1)
SEED_END = dt.date(2026, 12, 31)

CORP_DAY1 = dt.date(2026, 3, 1)     # 企业配捐演练第 1 日


def _mask_id(value: str) -> str:
    if not value:
        return ""
    return value[:6] + "*" * (len(value) - 10) + value[-4:] if len(value) >= 10 else "*" * len(value)


def reset_database(db: Session) -> dict:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    # ---- 用户（四个业务操作端 + 银行模拟端 + 管理员 + 企业配捐新增身份）----
    users = [
        User(username="donor_a", display_name="捐赠人方敏", role=models.ROLE_DONOR),
        User(username="donor_b", display_name="捐赠人陈澜", role=models.ROLE_DONOR),
        User(username="owner_li", display_name="项目负责人李主任", role=models.ROLE_OWNER),
        User(username="reviewer_zhao", display_name="审核人赵会计", role=models.ROLE_REVIEWER),
        User(username="finance_sun", display_name="财务孙出纳", role=models.ROLE_FINANCE),
        User(username="bank_op", display_name="虚构银行操作端", role=models.ROLE_BANK),
        User(username="admin", display_name="平台管理员", role=models.ROLE_ADMIN),
        # 企业员工捐方账号（与企业稳定自然人绑定；林晓有两个平台账号用于多账号合并）
        User(username="emp_chen", display_name="员工陈一", role=models.ROLE_DONOR),
        User(username="emp_lin", display_name="员工林晓", role=models.ROLE_DONOR),
        User(username="emp_zhao", display_name="员工赵琪", role=models.ROLE_DONOR),
        User(username="emp_lin_alt", display_name="员工林晓（备用账号）", role=models.ROLE_DONOR),
        User(username="corp_hr", display_name="企业人力模拟端周HR", role=models.ROLE_ENT_HR),
        User(username="corp_fin", display_name="企业财务模拟端钱会计", role=models.ROLE_ENT_FIN),
        User(username="emp_li", display_name="员工李娜", role=models.ROLE_DONOR),
        User(username="emp_zhang", display_name="员工张伟（EMP-007）", role=models.ROLE_DONOR),
        User(username="emp_wu", display_name="员工吴敏", role=models.ROLE_DONOR),
        User(username="emp_zhou", display_name="员工周杰", role=models.ROLE_DONOR),
        User(username="emp_zheng", display_name="员工郑凯", role=models.ROLE_DONOR),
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
        commitment = models.Commitment(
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

    corp_info = _seed_corp_reference(db, users)

    db.commit()
    return {
        "project_id": project.id,
        "users": [{"id": u.id, "username": u.username,
                   "display_name": u.display_name, "role": u.role} for u in users],
        "funds": [{"id": fund_a.id, "donor": donor_a.display_name},
                  {"id": fund_b.id, "donor": donor_b.display_name}],
        "corporate": corp_info,
    }


# ---------------------------------------------------------------- 企业配捐基线
# 20 名员工：(person_key, 姓名, 身份证号, 在职区间[(起, 止或None)], 备注)
# 同名不同员工：EMP-007 与 EMP-013 都叫“张伟”，身份证号/区间/工号均不同。
# EMP-004 李娜：第 1 日(2026-03-01)捐赠、第 2 日(03-02)离职，区间止 03-02。
_EMPLOYEES: list[tuple[str, str, str, list[tuple[dt.date, dt.date | None]], str]] = [
    ("EMP-001", "陈一", "310101199203151234", [(dt.date(2024, 1, 1), None)], "主演练三捐方之一"),
    ("EMP-002", "林晓", "310101199007224567", [(dt.date(2023, 5, 1), None)], "主演练三捐方之一；两个平台账号"),
    ("EMP-003", "赵琪", "310101198811056789", [(dt.date(2025, 9, 1), None)], "主演练三捐方之一；名册更正对象"),
    ("EMP-004", "李娜", "310101199501102345", [(dt.date(2025, 6, 1), dt.date(2026, 3, 2))], "第1日捐、第2日离职"),
    ("EMP-005", "吴敏", "310101199302183456", [(dt.date(2024, 6, 1), None)], "同意撤回场景"),
    ("EMP-006", "周杰", "310101198912014567", [(dt.date(2022, 3, 1), None)], "证据迟到场景"),
    ("EMP-007", "张伟", "310101199001011111", [(dt.date(2021, 2, 1), None)], "同名员工 A（平台捐方 emp_zhang）"),
    ("EMP-008", "王芳", "310101199104125678", [(dt.date(2020, 7, 1), None)], ""),
    ("EMP-009", "郑凯", "310101198709306789", [(dt.date(2020, 8, 1), None)], "企业持续未知场景"),
    ("EMP-010", "刘洋", "310101199405207890", [(dt.date(2023, 10, 1), None)], ""),
    ("EMP-011", "陈静", "310101199608118901", [(dt.date(2024, 2, 1), None)], ""),
    ("EMP-012", "杨磊", "310101198503039012", [(dt.date(2018, 5, 1), dt.date(2024, 12, 31)),
                                              (dt.date(2025, 2, 1), None)], "两段在职区间"),
    ("EMP-013", "张伟", "310101199001012222", [(dt.date(2019, 11, 1), None)], "同名员工 B（无平台账号）"),
    ("EMP-014", "赵敏", "310101199212253456", [(dt.date(2021, 9, 1), None)], ""),
    ("EMP-015", "黄强", "310101198807074567", [(dt.date(2017, 4, 1), None)], ""),
    ("EMP-016", "周婷", "310101199701155678", [(dt.date(2025, 1, 1), None)], ""),
    ("EMP-017", "吴刚", "310101198311206789", [(dt.date(2016, 6, 1), None)], ""),
    ("EMP-018", "徐丽", "310101199506307890", [(dt.date(2022, 12, 1), None)], ""),
    ("EMP-019", "孙鹏", "310101199009098901", [(dt.date(2019, 3, 1), dt.date(2025, 8, 31))], "已离职"),
    ("EMP-020", "马琳", "310101199804049012", [(dt.date(2024, 8, 1), None)], ""),
]

# 平台捐方账号 -> (员工号, 绑定显示名)
_BINDINGS: list[tuple[str, str, str]] = [
    ("emp_chen", "EMP-001", "陈一"),
    ("emp_lin", "EMP-002", "林晓"),
    ("emp_zhao", "EMP-003", "赵琪"),
    ("emp_lin_alt", "EMP-002", "林晓"),
    ("emp_li", "EMP-004", "李娜"),
    ("emp_zhang", "EMP-007", "张伟"),
    ("emp_wu", "EMP-005", "吴敏"),
    ("emp_zhou", "EMP-006", "周杰"),
    ("emp_zheng", "EMP-009", "郑凯"),
]


def _seed_corp_reference(db: Session, users: list[User]) -> dict:
    clock = CorpSimClock(id=1, today=CORP_DAY1)
    db.add(clock)

    ent = CorpEnterprise(code="ENT-XL", name="星澜制造有限公司（虚构模拟企业）",
                          mock_note="企业活动与资格接口均为本平台内置模拟；所有人员/证件均为虚构")
    db.add(ent)
    db.flush()

    user_by_name = {u.username: u for u in users}

    # 企业模拟端：20 名稳定自然人 + 历史在职区间（完整证件号仅在此表）
    employee_by_key: dict[str, EntEmployee] = {}
    for key, name, idno, intervals, note in _EMPLOYEES:
        emp = EntEmployee(enterprise_id=ent.id, person_key=key, name=name,
                           id_number=idno, note=note)
        db.add(emp)
        db.flush()
        employee_by_key[key] = emp
        for vf, vt in intervals:
            db.add(EntEmploymentInterval(
                employee_id=emp.id, valid_from=vf, valid_to=vt,
                source_evidence_no="HR-MASTER-2026Q1"))

    # 平台账号与稳定自然人绑定（本人身份绑定，不是企业资格证明）
    for username, key, claimed in _BINDINGS:
        u = user_by_name[username]
        db.add(CorpDonorBinding(donor_user_id=u.id, enterprise_id=ent.id,
                                person_key=key, claimed_name=claimed))

    # ---- 活动 1：断言逐查协议（主演练：20 人员工目录，仅 3 人参与捐款）----
    main = CorpActivity(
        activity_no="CORP-MAIN", enterprise_id=ent.id, project_id=1,
        name="星澜制造·员工餐食配捐（断言逐查协议·主演练）",
        ratio_num=1, ratio_den=1,
        per_person_cap_cents=50000,   # 每人累计配捐上限 500 元
        total_cap_cents=40000,        # 活动配捐总额 400 元（制造额度竞争）
        protocol=models.CORP_PROTOCOL_ASSERTION, status="open",
        start_date=CORP_DAY1, deadline_date=dt.date(2026, 3, 10),
        remark="仅 EMP-001/002/003 三人参与；逐查只取 3 份断言、请求后 1 日回复；"
               "EMP-002 有两个平台账号需合并；总额 400 元小于三人合格本金合计 550 元")
    main.allowed_purposes = ["meal"]
    db.add(main)

    # ---- 活动 2：完整名册协议（活动前传 20 条关系，已核验）----
    roster_ev = "ROSTER-CORP-ROSTER-v1"
    roster = CorpActivity(
        activity_no="CORP-ROSTER", enterprise_id=ent.id, project_id=1,
        name="星澜制造·员工午餐配捐（完整名册协议·名册演练）",
        ratio_num=1, ratio_den=1,
        per_person_cap_cents=30000,   # 每人 300 元
        total_cap_cents=50000,        # 活动总额 500 元
        protocol=models.CORP_PROTOCOL_ROSTER, status="open",
        start_date=CORP_DAY1, deadline_date=dt.date(2026, 3, 10),
        roster_verified_date=dt.date(2026, 2, 26),
        remark="活动前企业提供 20 条完整名册关系与历史区间，平台 2026-02-26 核验；"
               "含同名张伟两人与第1日捐第2日离职的 EMP-004；含名册更正演示")
    roster.allowed_purposes = ["meal"]
    db.add(roster)
    db.flush()
    db.add(EntRosterPackage(
        activity_id=roster.id, evidence_no=roster_ev, version=1, entry_count=20,
        submitted_date=dt.date(2026, 2, 25),
        note="企业活动前提交的本活动完整合格名册（含历史在职区间）"))
    finance_user = user_by_name["finance_sun"]
    for key, name, idno, intervals, _note in _EMPLOYEES:
        vf, vt = intervals[0]
        db.add(CorpRosterRelationship(
            activity_id=roster.id, person_key=key, person_name=name,
            id_number_masked=_mask_id(idno), evidence_no=roster_ev, version=1,
            valid_from=vf, valid_to=vt, status="active",
            received_date=dt.date(2026, 2, 25),
            verified_date=dt.date(2026, 2, 26), verified_by=finance_user.id))

    # ---- 活动 3：边界场景（撤回/迟到/未知；截止日设为第 2 日）----
    edge = CorpActivity(
        activity_no="CORP-EDGE", enterprise_id=ent.id, project_id=1,
        name="星澜制造·配捐边界场景演练（断言协议）",
        ratio_num=1, ratio_den=1,
        per_person_cap_cents=100000, total_cap_cents=200000,
        protocol=models.CORP_PROTOCOL_ASSERTION, status="open",
        start_date=CORP_DAY1, deadline_date=dt.date(2026, 3, 2),
        remark="本人撤回停止新查询（EMP-005）、证据迟到仍竞争剩余额度（EMP-006）、"
               "企业持续未知保待核（EMP-009）")
    edge.allowed_purposes = ["meal"]
    db.add(edge)

    db.flush()
    return {
        "enterprise": {"id": ent.id, "code": ent.code, "name": ent.name},
        "employee_count": len(_EMPLOYEES),
        "donor_bindings": len(_BINDINGS),
        "activities": [
            {"id": main.id, "activity_no": main.activity_no, "protocol": main.protocol},
            {"id": roster.id, "activity_no": roster.activity_no, "protocol": roster.protocol,
             "roster_relationships": 20},
            {"id": edge.id, "activity_no": edge.activity_no, "protocol": edge.protocol},
        ],
        "sim_start": CORP_DAY1.isoformat(),
        "new_users": [u.username for u in users[7:]],
    }


def ensure_seeded(db: Session) -> None:
    if db.scalar(select(User).limit(1)) is None:
        reset_database(db)
