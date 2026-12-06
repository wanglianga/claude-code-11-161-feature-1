"""一键演练脚本：在同一份重置基线上按题目场景顺序驱动全部配捐剧情。

被 POST /api/corp/demo/script（finance/admin）调用，也被测试用于验证脚本可跑通。
所有步骤都走 corp_services 与主任务服务（到账核实/付款状态机），与 UI/API 手工操作同路径。
脚本不提交事务（由路由统一 commit），返回结构化步骤日志供页面与 README 核对。

剧情分三段：
A. CORP-MAIN（断言逐查）：20 员工目录、3 人参与（林晓双账号合并）、3 份断言各 1 日回复、
   首个获配等待、400 元总额与 550 元合格本金的额度竞争与服务端顺序原子占额、
   企业承诺/两笔到账（含重复企业款）/受限基金/FIFO 结算、配捐款付项目支出（已用）、
   陈一原捐退款 -> 已用转人工追回、赵琪原捐退款 -> 已实到未用退回 + 未实到撤销、
   额度释放后补配。
B. CORP-ROSTER（完整名册）：活动前 20 条已核验关系；3+1+1 人在第 3 日核查时仍按
   第 1 日捐赠区间判定（李娜第 2 日离职仍合格）；同名张伟按稳定号区分；
   企业更正赵琪名册区间 -> 受影响获配与已付案件（人工追回）；陈一名册无害更正。
C. CORP-EDGE（断言边界）：吴敏同意后撤回且第二笔不发新查询；周杰证据在活动截止后
   才交付仍竞争剩余额度；郑凯断言先未知保待核、重新查询后合格。
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import corp_services as cs
from .models import (
    ArrivalNotice, CorpActivity, CorpAward, CorpDonation, EntAssertion, Expense, Fund, User,
)
from .routers.finance import _verify_notice
from .services import create_payment, poll_payment

D1 = dt.date(2026, 3, 1)
D2 = dt.date(2026, 3, 2)
D3 = dt.date(2026, 3, 3)
D4 = dt.date(2026, 3, 4)
D5 = dt.date(2026, 3, 5)


def _u(db: Session, username: str) -> User:
    u = db.scalar(select(User).where(User.username == username))
    if u is None:
        raise RuntimeError(f"种子用户 {username} 不存在")
    return u


def _step(steps: list, title: str, detail: dict | str) -> None:
    steps.append({"step": len(steps) + 1, "title": title,
                  "detail": detail if isinstance(detail, dict) else {"text": detail}})


def _donate(db: Session, donor: User, activity: CorpActivity, amount: int,
            ref: str, day: dt.date, finance: User) -> object:
    """走主任务：承诺 -> 到账通知 -> 财务核实形成个人原捐基金。"""
    from .models import Commitment
    c = Commitment(donor_id=donor.id, project_id=activity.project_id,
                   amount_cents=amount, currency="CNY",
                   valid_from=dt.date(2026, 1, 1), valid_to=dt.date(2026, 12, 31),
                   note=f"配捐演练原捐承诺 {ref}")
    c.purpose_codes = ["meal"]
    db.add(c)
    db.flush()
    n = ArrivalNotice(commitment_id=c.id, donor_id=donor.id, external_ref=ref,
                      notified_amount_cents=amount, notified_currency="CNY",
                      status="pending", arrived_at=day)
    db.add(n)
    db.flush()
    fund = _verify_notice(db, n, finance)
    return fund


def _intake(db: Session, activity: CorpActivity, donor: User, fund) -> CorpDonation:
    return cs.intake_fund_to_activity(db, activity, donor, fund.id)


def _pay_from_fund(db: Session, finance: User, owner: User, reviewer: User,
                   fund, amount: int, day: dt.date, reason: str) -> dict:
    exp = Expense(project_id=fund.project_id, applicant_id=owner.id,
                  reviewer_id=reviewer.id, purpose_code="meal", reason=reason,
                  service_date=day, payee="山乡食堂（配捐演练收款主体）",
                  amount_cents=amount, approved_amount_cents=amount, currency="CNY",
                  status="approved", review_note="演练脚本：审核通过并公开用途", public=True,
                  reviewed_at=dt.datetime(2026, 3, day.day, 9, 0, 0))
    db.add(exp)
    db.flush()
    p = create_payment(db, exp, finance, "success",
                       shares_in=[{"fund_id": fund.id, "amount_cents": amount}])
    poll_payment(db, p.payment_no, finance)
    return {"expense_id": exp.id, "payment_no": p.payment_no, "status": p.status}


def _assertion_ids(db: Session, activity_no: str, person_keys: list[str]) -> list[int]:
    rows = list(db.scalars(select(EntAssertion).where(
        EntAssertion.activity_no == activity_no,
        EntAssertion.person_key.in_(person_keys))))
    return [a.id for a in rows]


def run_full_demo(db: Session, actor: User) -> dict:
    steps: list[dict] = []
    finance = _u(db, "finance_sun")
    owner = _u(db, "owner_li")
    reviewer = _u(db, "reviewer_zhao")
    hr = _u(db, "corp_hr")
    corpfin = _u(db, "corp_fin")

    main = db.scalar(select(CorpActivity).where(CorpActivity.activity_no == "CORP-MAIN"))
    roster = db.scalar(select(CorpActivity).where(CorpActivity.activity_no == "CORP-ROSTER"))
    edge = db.scalar(select(CorpActivity).where(CorpActivity.activity_no == "CORP-EDGE"))
    if main is None or roster is None or edge is None:
        raise RuntimeError("配捐种子活动缺失，请先重置演练数据")

    if db.scalar(select(CorpAward).where(CorpAward.activity_id == main.id).limit(1)) is not None:
        return {"already_run": True,
                "message": "配捐演练脚本已执行过；请在管理端「重置演练数据」后重新运行",
                "overview": cs.finance_overview(db)}

    cs.set_clock(db, D1)
    _step(steps, "基线：企业模拟端有 20 名稳定员工，平台主活动为断言协议",
          {"enterprise_employees": len(cs.enterprise_console(db)["employees"]),
           "main_protocol": main.protocol, "main_total_cap_cents": main.total_cap_cents,
           "main_person_cap_cents": main.per_person_cap_cents,
           "rule": "“我在职”勾选不是证明；资格按捐赠发生日绑定活动号/自然人/证据号"})

    # ============================ A. CORP-MAIN 断言逐查 ============================
    chen = _u(db, "emp_chen"); lin = _u(db, "emp_lin")
    linalt = _u(db, "emp_lin_alt"); zhao = _u(db, "emp_zhao")
    for u in (chen, lin, linalt, zhao):
        cs.grant_consent(db, main, u, True)
    _step(steps, "第1日：4 个捐方账号完成本活动明示同意（林晓有两个账号，同人合并）",
          {"consents": [{"user": u.username, "person": cs.list_bindings(db, u.id)[0].person_key}
                        for u in (chen, lin, linalt, zhao)]})

    f_c1 = _donate(db, chen, main, 10000, "ARR-CORP-C1", D1, finance)
    d_c1 = _intake(db, main, chen, f_c1)
    f_l1 = _donate(db, lin, main, 12000, "ARR-CORP-L1", D1, finance)
    d_l1 = _intake(db, main, lin, f_l1)
    f_l2 = _donate(db, linalt, main, 8000, "ARR-CORP-L2", D1, finance)
    d_l2 = _intake(db, main, linalt, f_l2)
    f_z1 = _donate(db, zhao, main, 25000, "ARR-CORP-Z1", D1, finance)
    d_z1 = _intake(db, main, zhao, f_z1)
    main_stats_d1 = cs.activity_stats(db, main)
    _step(steps, "第1日：三自然人四笔已核实到账计入（林晓两账号合并净本金 200 元）",
          {"donations": [{"ref": "ARR-CORP-C1", "person": "EMP-001", "cents": 10000},
                         {"ref": "ARR-CORP-L1+L2", "person": "EMP-002", "cents": 20000},
                         {"ref": "ARR-CORP-Z1", "person": "EMP-003", "cents": 25000}],
           "assertion_requests_created": main_stats_d1["assertion_request_count"],
           "assertion_pending": main_stats_d1["assertion_pending_count"],
           "platform_held_other_17_relations": False,
           "note": "断言路线只对 3 名参与员工发 3 份断言（同人同日合并）；平台不取得另 17 人关系"})

    cs.advance_clock(db, 1)  # -> D2
    delivered = cs.deliver_due_assertions(db, hr)
    main_stats_d2 = cs.activity_stats(db, main)
    _step(steps, "第2日：企业模拟端交付 3 份断言（请求后 1 日），首个获配已等待 1 天",
          {"delivered": delivered,
           "awards": [{"seq": a["seq"], "person": a["person_key"], "cents": a["granted_cents"]}
                      for a in cs.finance_overview(db)["awards"] if a["activity_id"] == main.id
                      and a["seq"] <= 3],
           "quota_used_cents": main_stats_d2["quota_used_cents"],
           "quota_remaining_cents": main_stats_d2["quota_remaining_cents"],
           "zhao_unmet_cents": 15000,
           "note": "服务端核定顺序：陈一100→林晓200→赵琪应250但活动余量仅100，原子占额授100；"
                   "活动总额400不足合格本金550，赵琪150如实记未获，不保证全配"})

    cs.advance_clock(db, 1)  # -> D3
    comm = cs.register_commitment(db, main, 40000, "企业承诺按活动总额 400 元拨付配捐（承诺，未到账）",
                                  corpfin, commitment_no="EC-CORP-MAIN-1")
    p1 = cs.report_enterprise_arrival(db, main, external_ref="REF-CORP-MAIN-P1",
                                      amount_cents=25000, currency="CNY", arrived_at=D3,
                                      actor=corpfin)
    p1_dup = cs.report_enterprise_arrival(db, main, external_ref="REF-CORP-MAIN-P1",
                                          amount_cents=25000, currency="CNY", arrived_at=D3,
                                          actor=corpfin)
    fund_p1 = cs.verify_enterprise_arrival(db, p1, finance)
    pay1 = _pay_from_fund(db, finance, owner, reviewer, fund_p1, 25000, D3,
                          "配捐受限基金支付：山区食堂午餐 250 元")
    _step(steps, "第3日：企业付款承诺 400 元登记；首笔企业到账 250 元核实建受限基金；"
                 "重复流水通知幂等；配捐款已付项目支出（已用）",
          {"commitment_no": comm.commitment_no, "commitment_cents": 40000,
           "arrival_p1": p1.external_ref, "duplicate_notice_id": p1_dup.id,
           "duplicate_flagged": p1_dup.duplicated,
           "restricted_fund_id": fund_p1.id, "fund_kind": fund_p1.fund_kind,
           "settlements": [{"award": s.award_id, "cents": s.amount_cents}
                           for s in db.scalars(select(cs.CorpSettlement).where(
                               cs.CorpSettlement.fund_id == fund_p1.id)).all()],
           "project_payment": pay1,
           "separation": "承诺≠获配≠到账；只有真实到账才建受限基金；重复企业款不重复建基金"})

    cs.advance_clock(db, 1)  # -> D4
    ref_chen = cs.refund_original_donation(
        db, d_c1.id, 10000, "陈一第4日撤回其 100 元原捐（演练退款）", finance)
    p2 = cs.report_enterprise_arrival(db, main, external_ref="REF-CORP-MAIN-P2",
                                      amount_cents=15000, currency="CNY", arrived_at=D4,
                                      actor=corpfin)
    fund_p2 = cs.verify_enterprise_arrival(db, p2, finance)
    fo_d4 = cs.finance_overview(db)
    chen_case = next(c for c in fo_d4["cases"] if c["source_ref"] == ref_chen.refund_no)
    zhao_a4 = [a for a in fo_d4["awards"] if a["activity_id"] == main.id and a["seq"] == 4]
    _step(steps, "第4日：陈一原捐全额退款触发重算——其获配 100 元对应受限基金已支付（已用），"
                 "转人工追回；释放额度按顺序补配赵琪 100 元；第二笔企业到账 150 元随即核实",
          {"refund_no": ref_chen.refund_no,
           "case": chen_case,
           "new_award_seq4": zhao_a4,
           "p2_fund_id": fund_p2.id,
           "note": "原捐退款与配捐到款交错：陈一退款发生在 P1 到账并使用之后、P2 到账之前"})

    cs.advance_clock(db, 1)  # -> D5
    ref_zhao = cs.refund_original_donation(
        db, d_z1.id, 25000, "赵琪第5日退回其 250 元原捐（演练退款）", finance)
    fo_d5 = cs.finance_overview(db)
    zhao_case = next(c for c in fo_d5["cases"] if c["source_ref"] == ref_zhao.refund_no)
    main_final = cs.activity_stats(db, main)
    f8 = db.get(Fund, fund_p2.id)
    _step(steps, "第5日：赵琪原捐全额退款重算——A3 的 100 元已实到未用办退回（受限基金核减），"
                 "补配产生的 A4 100 元未实到撤销；基金不为负",
          {"case": zhao_case,
           "p2_fund_after_return": {"id": f8.id, "original": f8.original_amount_cents,
                                    "usable": f8.usable_cents},
           "main_final": {"quota_used_cents": main_final["quota_used_cents"],
                          "award_effective_total_cents": main_final["award_effective_total_cents"],
                          "arrival_verified_total_cents": main_final["arrival_total_cents"],
                          "restricted_funds": main_final["restricted_funds"]},
           "trace": "资格证据/获配/结算/基金/案件均可按活动号与证据号回溯；旧依据未删除"})

    # ============================ B. CORP-ROSTER 完整名册 ============================
    cs.set_clock(db, D3)  # 演练核查日 = 第3日（李娜第2日已离职）
    li = _u(db, "emp_li"); zhang = _u(db, "emp_zhang")
    for u in (chen, lin, zhao, li, zhang):
        cs.grant_consent(db, roster, u, True)
    r_c1 = _donate(db, chen, roster, 10000, "ARR-R-C1", D1, finance)
    d_rc1 = _intake(db, roster, chen, r_c1)
    r_l1 = _donate(db, lin, roster, 10000, "ARR-R-L1", D1, finance)
    d_rl1 = _intake(db, roster, lin, r_l1)
    r_z1 = _donate(db, zhao, roster, 10000, "ARR-R-Z1", D1, finance)
    d_rz1 = _intake(db, roster, zhao, r_z1)
    r_ln = _donate(db, li, roster, 10000, "ARR-R-LN", D1, finance)
    d_rln = _intake(db, roster, li, r_ln)
    r_zh = _donate(db, zhang, roster, 5000, "ARR-R-ZH", D1, finance)
    d_rzh = _intake(db, roster, zhang, r_zh)
    roster_d3 = cs.activity_stats(db, roster)
    li_ev = next(e for e in cs.reviewer_evidence_list(db)
                 if e["activity_no"] == "CORP-ROSTER" and e["person_key"] == "EMP-004")
    same_name = [r for r in cs.enterprise_console(db)["roster_relationships"]
                 if r["activity_id"] == roster.id and r["person_name"] == "张伟"]
    _step(steps, "第3日核查（名册路线）：活动前 20 条关系已核验，5 笔捐赠到账后本地直查即得资格；"
                 "李娜第2日离职但第1日捐赠落在区间内仍合格；两个同名张伟按稳定工号区分",
          {"roster_relationships_held": roster_d3["roster_persons_held"],
           "awards": [{"seq": a["seq"], "person": a["person_key"], "cents": a["granted_cents"]}
                      for a in cs.finance_overview(db)["awards"]
                      if a["activity_id"] == roster.id and a["seq"] <= 5],
           "li_na_evidence": {"evidence_no": li_ev["evidence_no"], "verdict": li_ev["verdict"],
                              "basis": li_ev["basis"]},
           "same_name_zhangwei": [{"person_key": r["person_key"], "id_masked": r["id_number_masked"],
                                   "interval": [r["valid_from"], r["valid_to"]],
                                   "evidence": r["evidence_no"]} for r in same_name],
           "privacy": "普通项目人员页面只见脱敏姓名/工号与证据解释，不见身份证号与完整人事明细"})

    rp1 = cs.report_enterprise_arrival(db, roster, external_ref="REF-CORP-R-P1",
                                       amount_cents=30000, currency="CNY", arrived_at=D3,
                                       actor=corpfin)
    fund_r = cs.verify_enterprise_arrival(db, rp1, finance)
    pay_r = _pay_from_fund(db, finance, owner, reviewer, fund_r, 30000, D3,
                           "名册活动配捐受限基金支付：午餐 300 元（陈/林/赵各 100）")
    corr_zhao = cs.submit_roster_correction(
        db, roster, "EMP-003", dt.date(2025, 9, 1), dt.date(2026, 2, 28),
        "企业更正：赵琪实际离职日为 2026-02-28，其 2026-03-01 捐赠时已不在职", hr)
    corr_chen = cs.submit_roster_correction(
        db, roster, "EMP-001", dt.date(2024, 1, 1), None,
        "企业更正：陈一联系信息更新，在职区间不变（不影响资格）", hr)
    fo_r = cs.finance_overview(db)
    corr_case = next((c for c in fo_r["cases"] if c["id"] == corr_zhao["case_id"]), None)
    _step(steps, "名册更正：赵琪区间被更正为捐赠日前截止 -> 资格翻否、获配 100 元已成付（已用），"
                 "形成受影响获配清单与人工追回案件；陈一区间不变的更正不产生受影响获配；旧证据保留",
          {"roster_arrival_fund": fund_r.id, "project_payment": pay_r,
           "zhao_correction": {"evidence_no": corr_zhao["correction_no"],
                               "changed_dates": corr_zhao["changed_dates"],
                               "case": corr_case},
           "chen_benign_correction": {"evidence_no": corr_chen["correction_no"],
                                      "changed_dates": corr_chen["changed_dates"],
                                      "case_id": corr_chen["case_id"]},
           "affected_lines": [l for l in fo_r["adjustment_lines"]
                              if l["case_id"] == corr_zhao["case_id"]]})

    # ============================ C. CORP-EDGE 边界场景 ============================
    cs.set_clock(db, D1)
    wu = _u(db, "emp_wu"); zhou = _u(db, "emp_zhou"); zheng = _u(db, "emp_zheng")
    cs.grant_consent(db, edge, wu, True)
    w_f1 = _donate(db, wu, edge, 6000, "ARR-E-WU", D1, finance)
    d_wu1 = _intake(db, edge, wu, w_f1)
    cs.grant_consent(db, edge, wu, False)   # 本人撤回
    w_f2 = _donate(db, wu, edge, 4000, "ARR-E-WU2", D1, finance)
    # 撤回后再计入应被同意前置拒绝（不产生新查询）
    intake_after_withdraw = None
    try:
        cs.intake_fund_to_activity(db, edge, wu, w_f2.id)
    except cs.BizError as e:
        intake_after_withdraw = e.message
    cs.grant_consent(db, edge, zhou, True)
    z_f1 = _donate(db, zhou, edge, 8000, "ARR-E-ZHOU", D1, finance)
    d_zhou = _intake(db, edge, zhou, z_f1)
    cs.grant_consent(db, edge, zheng, True)
    zh_f1 = _donate(db, zheng, edge, 3000, "ARR-E-ZHENG", D1, finance)
    d_zheng = _intake(db, edge, zheng, zh_f1)
    # 把郑凯的首份断言预置为“企业接口持续未知”
    zheng_asr = db.scalar(select(EntAssertion).where(
        EntAssertion.activity_no == "CORP-EDGE", EntAssertion.person_key == "EMP-009",
        EntAssertion.delivered.is_(False)).order_by(EntAssertion.id))
    zheng_asr.preset_outcome = "unknown"
    db.flush()

    cs.advance_clock(db, 1)  # -> D2
    ids_d2 = _assertion_ids(db, "CORP-EDGE", ["EMP-005", "EMP-009"])
    d_d2 = cs.deliver_due_assertions(db, hr, only_ids=ids_d2)
    _step(steps, "第2日边界：吴敏撤回同意后其断言回复到达也不采用（不建证据/不获配），"
                 "第二笔 40 元在撤回后无法计入、不发新查询；郑凯断言返回未知，保待核不自动过",
          {"day2_delivery": d_d2,
           "wu_second_intake_blocked": intake_after_withdraw,
           "wu_donation_qual": [{"id": d_wu1.id, "status": d_wu1.qual_status}],
           "zheng_status": "unknown_pending",
           "note": "撤回只停止新查询与不采用在途回复；已发生历史记录保留"})

    cs.advance_clock(db, 1)  # -> D3
    cs.close_activity(db, edge, finance)
    zhou_id = _assertion_ids(db, "CORP-EDGE", ["EMP-006"])
    d_zhou_late = cs.deliver_due_assertions(db, hr, only_ids=zhou_id)
    _step(steps, "第3日：EDGE 活动截止（停新原捐）；周杰的断言证据迟到但既有待查继续核实，"
                 "合格获配 80 元原子竞争剩余额度",
          {"closed": edge.status, "late_delivery": d_zhou_late,
           "zhou_award": [a for a in cs.finance_overview(db)["awards"]
                          if a["activity_id"] == edge.id and a["person_key"] == "EMP-006"]})

    cs.requery_unknown(db, zheng, edge)  # 新断言 due = 今日+1
    cs.advance_clock(db, 1)  # -> D4
    d_d4 = cs.deliver_due_assertions(db, hr)
    edge_final = cs.activity_stats(db, edge)
    _step(steps, "第4日：郑凯重新查询的断言次日回复合格，获配 30 元；未知期间始终未占额度",
          {"day4_delivery": d_d4, "edge_final": {
              "award_effective_total_cents": edge_final["award_effective_total_cents"],
              "assertion_request_count": edge_final["assertion_request_count"],
              "evidence_count": edge_final["evidence_count"],
              "consent_withdrawn_count": edge_final["consent_withdrawn_count"]}})

    summary = {
        "sim_today": cs.sim_today(db).isoformat(),
        "activities": [cs.activity_stats(db, a) for a in (main, roster, edge)],
        "cases": len(cs.finance_overview(db)["cases"]),
        "recovery_pending_cents": sum(
            c["recover_used_cents"] for c in cs.finance_overview(db)["cases"]
            if c["status"] != "recovered"),
    }
    _step(steps, "脚本完成：资格、额度、可用基金、案件均可追来源", summary)
    return {"already_run": False, "steps": steps, "summary": summary}
