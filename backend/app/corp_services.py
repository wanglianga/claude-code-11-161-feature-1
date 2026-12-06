"""企业员工配捐领域服务。

本模块实现题目要求的完整配捐闭环，所有金额均为整数分：

1. 资格取证两条协议（平台按活动选择其一，均完整实现）：
   - roster（名册路线）：企业活动前传完整合格名册与历史在职区间，平台核验后本地按
     【捐赠发生日】覆盖区间判定；平台持有全量关系（演练种子为 20 条），并处理名册更正。
   - assertion（断言路线）：捐方明示同意后，仅对实际参与的捐赠逐笔向企业模拟端请求
     资格断言，断言按模拟时钟“请求后 1 日”回复；未知保待核，不自动通过；平台只取得
     被查询人的断言证据（主演练为 3 份），不持有其余员工关系。
   两种协议的证据都绑定：活动号 + 稳定自然人(person_key) + 捐赠发生日 + 证据号。
   企业返回的“现在在职”只作留档，资格一律以捐赠日落入历史在职区间（或企业按该日的断言）为准。

2. 配捐计算：个人累计【净合格本金】（多账号按 person_key 合并；原捐退款减少净本金；
   承诺/重复通知不计）× 配比，向下取整到分，再受个人累计上限与活动总额余量限制，
   减去已生效获配；分笔不各自取整、多账号不能突破。

3. 额度规则：证据齐备的获配按服务端核定顺序（seq）用条件 UPDATE 原子占用活动额度；
   待资格不占；活动额不足只授剩余部分并如实记 unmet。

4. 三分资金：企业付款承诺(CorpEnterpriseCommitment) / 正式获配(CorpAward) /
   企业实际到账(CorpEnterpriseArrival) 分开；到账核实通过才建 fund_kind=corp_match
   的受限基金，并按获配顺序 FIFO 建立结算归属。

5. 调整：原捐退款或企业更正触发重算与 CorpAdjustmentCase，每条受影响获配按
   未实到→撤承诺释放额度 / 已实到未用→退回企业核减基金 / 已用→人工追回 处置，
   不把基金改负，不删旧证据旧获配。
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import select, update as sa_update
from sqlalchemy.orm import Session

from . import models
from .models import (
    CorpActivity, CorpAdjustmentCase, CorpAdjustmentLine, CorpAward,
    CorpConsent, CorpDonation, CorpDonationRefund, CorpDonorBinding,
    CorpEnterprise, CorpEnterpriseArrival, CorpEnterpriseCommitment,
    CorpFundReturn, CorpParticipation, CorpPersonMatchState,
    CorpQualificationEvidence, CorpQualificationRequest, CorpRosterCorrection,
    CorpRosterRelationship, CorpSettlement, CorpSimClock, EntAssertion,
    EntEmployee, EntEmploymentInterval, EntRosterPackage, Fund, User,
)
from .services import BizError, write_log

SIM_START_DATE = dt.date(2026, 3, 1)   # 演练“第 1 日”


# ================================================================ 模拟时钟
def get_clock(db: Session) -> CorpSimClock:
    clock = db.get(CorpSimClock, 1)
    if clock is None:
        clock = CorpSimClock(id=1, today=SIM_START_DATE)
        db.add(clock)
        db.flush()
    return clock


def sim_today(db: Session) -> dt.date:
    return get_clock(db).today


def advance_clock(db: Session, days: int) -> dt.date:
    clock = get_clock(db)
    if days < 0:
        raise BizError("推进天数不能为负")
    clock.today = clock.today + dt.timedelta(days=days)
    write_log(db, None, "corp_clock_advance", {"today": clock.today.isoformat(), "days": days})
    db.flush()
    return clock.today


def set_clock(db: Session, day: dt.date) -> dt.date:
    clock = get_clock(db)
    clock.today = day
    write_log(db, None, "corp_clock_set", {"today": day.isoformat()})
    db.flush()
    return clock.today


# ================================================================ 编号与脱敏
def _no(prefix: str, day: dt.date) -> str:
    return f"{prefix}-{day:%Y%m%d}-{uuid.uuid4().hex[:8].upper()}"


def mask_id_number(value: str) -> str:
    if not value:
        return ""
    if len(value) >= 10:
        return value[:6] + "*" * (len(value) - 10) + value[-4:]
    return "*" * len(value)


def mask_name(name: str) -> str:
    if not name:
        return ""
    return name[0] + "*" * (len(name) - 1)


def intervals_cover(intervals: list[tuple[dt.date, dt.date | None]], day: dt.date) -> bool:
    for start, end in intervals:
        if start <= day and (end is None or day <= end):
            return True
    return False


def employee_intervals(db: Session, employee_id: int) -> list[tuple[dt.date, dt.date | None]]:
    rows = list(db.scalars(
        select(EntEmploymentInterval).where(EntEmploymentInterval.employee_id == employee_id)
        .order_by(EntEmploymentInterval.valid_from)))
    return [(r.valid_from, r.valid_to) for r in rows]


# ================================================================ 活动与同意
def create_activity(
    db: Session, *, activity_no: str, enterprise_code: str, project_id: int, name: str,
    allowed_purposes: list[str], ratio_num: int, ratio_den: int,
    per_person_cap_cents: int, total_cap_cents: int, protocol: str,
    start_date: dt.date, deadline_date: dt.date, actor: User | None = None,
    remark: str = "",
) -> CorpActivity:
    if protocol not in (models.CORP_PROTOCOL_ASSERTION, models.CORP_PROTOCOL_ROSTER):
        raise BizError("资格协议只能是 assertion / roster")
    if ratio_num <= 0 or ratio_den <= 0:
        raise BizError("配比分子分母必须为正")
    if per_person_cap_cents <= 0 or total_cap_cents <= 0:
        raise BizError("个人上限与活动总额必须为正整数分")
    if deadline_date < start_date:
        raise BizError("活动截止日不得早于开始日")
    ent = db.scalar(select(CorpEnterprise).where(CorpEnterprise.code == enterprise_code))
    if ent is None:
        raise BizError(f"企业编码 {enterprise_code} 不存在")
    if db.scalar(select(CorpActivity).where(CorpActivity.activity_no == activity_no)):
        raise BizError(f"活动号 {activity_no} 已存在")
    a = CorpActivity(
        activity_no=activity_no, enterprise_id=ent.id, project_id=project_id, name=name,
        ratio_num=ratio_num, ratio_den=ratio_den,
        per_person_cap_cents=per_person_cap_cents, total_cap_cents=total_cap_cents,
        protocol=protocol, start_date=start_date, deadline_date=deadline_date,
        remark=remark,
    )
    a.allowed_purposes = allowed_purposes
    db.add(a)
    db.flush()
    write_log(db, actor.id if actor else None, "corp_activity_create", {
        "activity_no": activity_no, "protocol": protocol,
        "total_cap_cents": total_cap_cents, "per_person_cap_cents": per_person_cap_cents})
    return a


def close_activity(db: Session, activity: CorpActivity, actor: User) -> CorpActivity:
    if activity.status == "closed":
        raise BizError("活动已截止，请勿重复操作")
    activity.status = "closed"
    activity.closed_date = sim_today(db)
    write_log(db, actor.id, "corp_activity_close", {
        "activity_no": activity.activity_no,
        "note": "截止后停新原捐进入；既有待查继续核实并只竞争剩余额度"})
    db.flush()
    return activity


def list_bindings(db: Session, donor_user_id: int) -> list[CorpDonorBinding]:
    return list(db.scalars(select(CorpDonorBinding)
                           .where(CorpDonorBinding.donor_user_id == donor_user_id)))


def get_consent(db: Session, activity_id: int, donor_user_id: int) -> CorpConsent | None:
    return db.scalar(select(CorpConsent).where(
        CorpConsent.activity_id == activity_id,
        CorpConsent.donor_user_id == donor_user_id))


def grant_consent(db: Session, activity: CorpActivity, user: User,
                  granted: bool, scope_text: str | None = None) -> CorpConsent:
    """明示同意/撤回。同意是发起任何资格查询（含名册本地查）的前置条件。"""
    binding = db.scalar(select(CorpDonorBinding).where(
        CorpDonorBinding.donor_user_id == user.id,
        CorpDonorBinding.enterprise_id == activity.enterprise_id))
    if binding is None:
        raise BizError("当前账号未绑定该企业的稳定自然人身份，不能就本企业活动授权")
    today = sim_today(db)
    consent = get_consent(db, activity.id, user.id)
    scope = scope_text or (
        f"本人 {user.display_name}（员工号 {binding.person_key}）明示同意：平台就活动 "
        f"{activity.activity_no} 向 {activity.name} 的企业模拟端核验本人在各笔捐赠发生日"
        "是否在职，用于企业配捐资格判定；可随时撤回，撤回后停止新查询。")
    if consent is None:
        consent = CorpConsent(
            activity_id=activity.id, donor_user_id=user.id, person_key=binding.person_key,
            scope_text=scope, consent_evidence_no=_no("CONSENT", today),
            status="granted", granted_date=today)
        db.add(consent)
    elif granted:
        if consent.status != "granted":
            consent.status = "granted"
            consent.granted_date = today
            consent.withdrawn_date = None
            consent.consent_evidence_no = _no("CONSENT", today)
        consent.scope_text = scope
    else:
        if consent.status == "withdrawn":
            raise BizError("同意已撤回；撤回后停止新查询，不能重复撤回")
        consent.status = "withdrawn"
        consent.withdrawn_date = today
    write_log(db, user.id, "corp_consent", {
        "activity_no": activity.activity_no, "person_key": binding.person_key,
        "granted": granted, "evidence_no": consent.consent_evidence_no})
    db.flush()
    if granted:
        # 授权后立即推动该账号在本活动的资格流程（名册可即查；断言发请求）
        process_person(db, activity, binding.person_key)
    return consent


def join_activity(db: Session, activity: CorpActivity, user: User) -> CorpParticipation:
    binding = db.scalar(select(CorpDonorBinding).where(
        CorpDonorBinding.donor_user_id == user.id,
        CorpDonorBinding.enterprise_id == activity.enterprise_id))
    if binding is None:
        raise BizError("当前账号未绑定该企业的稳定自然人身份")
    existing = db.scalar(select(CorpParticipation).where(
        CorpParticipation.activity_id == activity.id,
        CorpParticipation.donor_user_id == user.id))
    if existing:
        return existing
    p = CorpParticipation(
        activity_id=activity.id, donor_user_id=user.id, person_key=binding.person_key,
        joined_date=sim_today(db), note="仅报名参加意向；报名不是资格证明、不占额度")
    db.add(p)
    write_log(db, user.id, "corp_join", {"activity_no": activity.activity_no,
                                         "person_key": binding.person_key})
    db.flush()
    return p


# ================================================================ 原捐接入
def donor_verified_funds(db: Session, user: User) -> list[dict]:
    """捐方名下已核实到账形成的个人原捐基金（供“计入哪个配捐活动”选择）。"""
    funds = list(db.scalars(select(Fund).where(
        Fund.donor_id == user.id, Fund.fund_kind == models.FUND_KIND_DONATION
    ).order_by(Fund.id)))
    out = []
    for f in funds:
        notice = db.get(models.ArrivalNotice, f.arrival_notice_id) if f.arrival_notice_id else None
        attributed = list(db.scalars(select(CorpDonation).where(
            CorpDonation.arrival_notice_id == f.arrival_notice_id))) if f.arrival_notice_id else []
        out.append({
            "fund_id": f.id,
            "arrival_notice_id": f.arrival_notice_id,
            "external_ref": notice.external_ref if notice else "",
            "amount_cents": f.original_amount_cents,
            "purpose_codes": f.purpose_codes,
            "arrived_at": notice.arrived_at.isoformat() if notice else None,
            "verified": notice.status == "verified" if notice else False,
            "attributed_activity_ids": sorted({d.activity_id for d in attributed}),
        })
    return out


def intake_fund_to_activity(db: Session, activity: CorpActivity, user: User,
                             fund_id: int) -> CorpDonation:
    """把主任务中【已核实实际到账】的个人净本金基金明确计入某企业配捐活动。

    归属是显式动作（一笔原捐计入哪个活动可追溯，不会被自动均分到所有活动/报名人）；
    前置条件：捐方已就本企业本活动给出明示同意，且基金项目/允许用途/捐赠日期窗口匹配。
    同一到账通知对同一活动幂等。
    """
    binding = db.scalar(select(CorpDonorBinding).where(
        CorpDonorBinding.donor_user_id == user.id,
        CorpDonorBinding.enterprise_id == activity.enterprise_id))
    if binding is None:
        raise BizError("当前账号未绑定该企业的稳定自然人身份")
    consent = get_consent(db, activity.id, user.id)
    if consent is None or consent.status != "granted":
        raise BizError("请先完成对本企业本活动的明示同意，再将原捐计入配捐")
    fund = db.get(Fund, fund_id)
    if fund is None or fund.donor_id != user.id:
        raise BizError("基金不存在或不属于当前捐方")
    if fund.fund_kind != models.FUND_KIND_DONATION or not fund.arrival_notice_id:
        raise BizError("只能计入个人原捐形成的普通基金（企业配捐受限基金不能重复计入）")
    notice = db.get(models.ArrivalNotice, fund.arrival_notice_id)
    if notice is None or notice.status != "verified":
        raise BizError("该笔到账尚未经财务核实，不能作为配捐原捐本金")

    common = set(fund.purpose_codes) & set(activity.allowed_purposes)
    if fund.project_id != activity.project_id:
        raise BizError(f"基金项目与配捐活动项目不一致（基金 {fund.project_id} / 活动 {activity.project_id}）")
    if not common:
        raise BizError(f"基金用途 {fund.purpose_codes} 不在活动允许用途 {activity.allowed_purposes} 内")
    donation_date = notice.arrived_at
    if not (activity.start_date <= donation_date <= activity.deadline_date):
        raise BizError(f"捐赠发生日 {donation_date} 不在活动区间 "
                       f"{activity.start_date}~{activity.deadline_date} 内（活动截止后停新原捐进入）")
    if activity.status != "open":
        raise BizError("活动已截止，不再接受新原捐计入；既有待查资格继续核实")

    existing = db.scalar(select(CorpDonation).where(
        CorpDonation.activity_id == activity.id,
        CorpDonation.arrival_notice_id == notice.id))
    if existing is not None:
        return existing

    donation = CorpDonation(
        activity_id=activity.id, person_key=binding.person_key,
        donor_user_id=user.id, fund_id=fund.id,
        arrival_notice_id=notice.id, external_ref=notice.external_ref,
        donation_date=donation_date, principal_cents=notice.notified_amount_cents,
        matched_purposes=sorted(common), created_date=sim_today(db),
        qual_status="none")
    db.add(donation)
    db.flush()
    write_log(db, user.id, "corp_donation_intake", {
        "activity_no": activity.activity_no, "person_key": binding.person_key,
        "fund_id": fund.id, "external_ref": notice.external_ref,
        "principal_cents": donation.principal_cents,
        "note": "已核实实际到账个人净本金明确计入活动；承诺/重复通知/报名不计入"})
    process_person(db, activity, binding.person_key)
    db.flush()
    return donation


# ================================================================ 资格判定
def _group_donations(db: Session, activity_id: int, person_key: str,
                     day: dt.date) -> list[CorpDonation]:
    return list(db.scalars(select(CorpDonation).where(
        CorpDonation.activity_id == activity_id,
        CorpDonation.person_key == person_key,
        CorpDonation.donation_date == day).order_by(CorpDonation.id)))


def _latest_request(db: Session, activity_id: int, person_key: str,
                   day: dt.date) -> CorpQualificationRequest | None:
    return db.scalar(select(CorpQualificationRequest).where(
        CorpQualificationRequest.activity_id == activity_id,
        CorpQualificationRequest.person_key == person_key,
        CorpQualificationRequest.donation_date == day).order_by(
        CorpQualificationRequest.id.desc()).limit(1))


def _latest_evidence(db: Session, activity_id: int, person_key: str,
                      day: dt.date) -> CorpQualificationEvidence | None:
    return db.scalar(select(CorpQualificationEvidence).where(
        CorpQualificationEvidence.activity_id == activity_id,
        CorpQualificationEvidence.person_key == person_key,
        CorpQualificationEvidence.donation_date == day).order_by(
        CorpQualificationEvidence.id.desc()).limit(1))


def _make_evidence(db: Session, *, request: CorpQualificationRequest | None,
                   activity: CorpActivity, person_key: str, day: dt.date,
                   protocol: str, verdict: str, corp_evidence_no: str,
                   basis: dict, person_name_masked: str = "") -> CorpQualificationEvidence:
    ev = CorpQualificationEvidence(
        evidence_no=_no("QUAL-EV", sim_today(db)),
        request_evidence_no=request.request_evidence_no if request else "",
        corp_evidence_no=corp_evidence_no, activity_id=activity.id,
        activity_no=activity.activity_no, person_key=person_key,
        person_name_masked=mask_name(person_name_masked), donation_date=day,
        protocol=protocol, verdict=verdict, determined_date=sim_today(db))
    ev.basis = basis
    db.add(ev)
    db.flush()
    return ev


def _resolve_roster_group(db: Session, request: CorpQualificationRequest,
                         activity: CorpActivity, person_key: str,
                         day: dt.date) -> CorpQualificationEvidence:
    """名册协议：用平台已核验名册关系本地判定捐赠日是否在在职区间内。"""
    rels = list(db.scalars(select(CorpRosterRelationship).where(
        CorpRosterRelationship.activity_id == activity.id,
        CorpRosterRelationship.person_key == person_key,
        CorpRosterRelationship.status == "active",
        CorpRosterRelationship.verified_date.is_not(None)).order_by(
        CorpRosterRelationship.version.desc(), CorpRosterRelationship.id.desc())))
    covering = next((r for r in rels
                     if r.valid_from <= day and (r.valid_to is None or day <= r.valid_to)), None)
    name = covering.person_name if covering else ""
    if covering is not None:
        ev = _make_evidence(
            db, request=request, activity=activity, person_key=person_key, day=day,
            protocol=models.CORP_PROTOCOL_ROSTER, verdict="qualified",
            corp_evidence_no=f"{covering.evidence_no}#v{covering.version}",
            person_name_masked=name,
            basis={
                "rule": "捐赠发生日落在企业名册记载的历史在职区间内即合格；不使用核查日的现在在职状态",
                "roster_evidence_no": covering.evidence_no, "version": covering.version,
                "interval_from": covering.valid_from.isoformat(),
                "interval_to": covering.valid_to.isoformat() if covering.valid_to else None,
                "donation_date": day.isoformat(),
                "coverage": True,
                "verified_date": covering.verified_date.isoformat() if covering.verified_date else None,
            })
        request.status = "replied_qualified"
    else:
        ev = _make_evidence(
            db, request=request, activity=activity, person_key=person_key, day=day,
            protocol=models.CORP_PROTOCOL_ROSTER, verdict="not_qualified",
            corp_evidence_no="ROSTER-NOT-COVERED", person_name_masked=name,
            basis={
                "rule": "名册为企业提供的本活动完整合格名册；无覆盖捐赠日的在职区间即不合格",
                "donation_date": day.isoformat(), "coverage": False,
                "active_relationship_count": len(rels),
                "intervals": [{"from": r.valid_from.isoformat(),
                               "to": r.valid_to.isoformat() if r.valid_to else None,
                               "evidence": r.evidence_no} for r in rels],
            })
        request.status = "replied_not"
    return ev


def _create_assertion_request(db: Session, activity: CorpActivity, person_key: str,
                              day: dt.date, group: list[CorpDonation],
                              attempt: int = 1) -> CorpQualificationRequest:
    """断言协议：生成平台请求号，并在企业模拟端创建待回复断言（due=请求日+1）。"""
    today = sim_today(db)
    trigger = min(group, key=lambda d: d.id)
    req_seq = db.scalar(select(models.func.max(CorpQualificationRequest.created_seq))) or 0
    req = CorpQualificationRequest(
        request_evidence_no=_no("REQ-EV", today), activity_id=activity.id,
        activity_no=activity.activity_no, person_key=person_key,
        donor_user_id=trigger.donor_user_id, donation_date=day,
        donation_ids_json=__import__("json").dumps([d.id for d in group]),
        consent_evidence_no=(get_consent(db, activity.id, trigger.donor_user_id)
                             .consent_evidence_no if get_consent(db, activity.id, trigger.donor_user_id) else ""),
        protocol=models.CORP_PROTOCOL_ASSERTION, status="requested", attempt=attempt,
        created_date=today, created_seq=req_seq + 1,
        note=f"第 {attempt} 次逐笔资格断言；企业模拟端应于请求后 1 日回复")
    db.add(req)
    db.flush()

    ent_emp = db.scalar(select(EntEmployee).where(
        EntEmployee.enterprise_id == activity.enterprise_id,
        EntEmployee.person_key == person_key))
    intervals = employee_intervals(db, ent_emp.id) if ent_emp else []
    covering = next(((s, e) for s, e in intervals if s <= day and (e is None or day <= e)), None)
    assertion = EntAssertion(
        assertion_no=_no("ASSERT-EV", today), request_id=req.id,
        activity_no=activity.activity_no, person_key=person_key,
        person_name=ent_emp.name if ent_emp else "", donation_date=day,
        requested_date=today, due_date=today + dt.timedelta(days=1),
        preset_outcome="qualified",
        employed_at_date=True if covering else None,
        current_employed=any(e is None for _, e in intervals),
        interval_from=covering[0] if covering else (intervals[0][0] if intervals else None),
        interval_to=covering[1] if covering else (intervals[0][1] if intervals else None),
        reply_note="演练脚本预置：按历史在职区间判定")
    db.add(assertion)
    for d in group:
        d.qual_status = "pending"
        d.qual_request_id = req.id
    write_log(db, trigger.donor_user_id, "corp_qual_request", {
        "request_evidence_no": req.request_evidence_no, "activity_no": activity.activity_no,
        "person_key": person_key, "donation_date": day.isoformat(),
        "donation_ids": [d.id for d in group], "protocol": "assertion",
        "reply_due": assertion.due_date.isoformat()})
    db.flush()
    return req


def process_person(db: Session, activity: CorpActivity, person_key: str) -> dict:
    """推动某自然人在某活动下所有捐赠日分组的资格流程，并重算获配。幂等。"""
    donations = list(db.scalars(select(CorpDonation).where(
        CorpDonation.activity_id == activity.id,
        CorpDonation.person_key == person_key).order_by(CorpDonation.id)))
    if not donations:
        return {"person_key": person_key, "groups": 0}

    days = sorted({d.donation_date for d in donations})
    group_results = []
    for day in days:
        group = _group_donations(db, activity.id, person_key, day)
        statuses = {d.qual_status for d in group}
        # 已有终局资格（合格/不合格）：仅补挂证据，不重复查询
        if statuses <= {"qualified", "not_qualified"} and "pending" not in statuses:
            ev = _latest_evidence(db, activity.id, person_key, day)
            if ev is not None:
                for d in group:
                    d.evidence_id = ev.id
            group_results.append({"date": day.isoformat(), "state": "resolved"})
            continue
        if "withdrawn" in statuses:
            group_results.append({"date": day.isoformat(), "state": "withdrawn"})
            continue

        # 同意前置：组内每个捐方账号都须有本活动有效同意
        user_ids = sorted({d.donor_user_id for d in group})
        consents = {uid: get_consent(db, activity.id, uid) for uid in user_ids}
        withdrawn = [uid for uid, c in consents.items() if c is not None and c.status == "withdrawn"]
        missing = [uid for uid, c in consents.items() if c is None]
        if withdrawn:
            for d in group:
                if d.qual_status not in ("qualified", "not_qualified"):
                    d.qual_status = "withdrawn"
            group_results.append({"date": day.isoformat(), "state": "consent_withdrawn",
                                  "users": withdrawn})
            continue
        if missing:
            # 尚无明示同意：保持 none，不能发起查询（“我在职”勾选不算同意/证明）
            for d in group:
                if d.qual_status == "none":
                    d.qual_status = "none"
            group_results.append({"date": day.isoformat(), "state": "awaiting_consent",
                                  "users": missing})
            continue

        latest_req = _latest_request(db, activity.id, person_key, day)
        if latest_req is not None and latest_req.status in ("requested", "unknown"):
            for d in group:
                if d.qual_status not in ("qualified", "not_qualified"):
                    d.qual_status = "pending"
            group_results.append({"date": day.isoformat(),
                                  "state": "pending" if latest_req.status == "requested" else "unknown",
                                  "request_no": latest_req.request_evidence_no})
            continue

        if activity.protocol == models.CORP_PROTOCOL_ROSTER:
            req = CorpQualificationRequest(
                request_evidence_no=_no("REQ-EV", sim_today(db)),
                activity_id=activity.id, activity_no=activity.activity_no,
                person_key=person_key, donor_user_id=min(group, key=lambda d: d.id).donor_user_id,
                donation_date=day, donation_ids_json=__import__("json").dumps([d.id for d in group]),
                consent_evidence_no=consents[user_ids[0]].consent_evidence_no,
                protocol=models.CORP_PROTOCOL_ROSTER, status="requested",
                created_date=sim_today(db),
                created_seq=(db.scalar(select(models.func.max(CorpQualificationRequest.created_seq))) or 0) + 1)
            db.add(req)
            db.flush()
            ev = _resolve_roster_group(db, req, activity, person_key, day)
            for d in group:
                d.evidence_id = ev.id
                d.qual_status = ev.verdict
            group_results.append({"date": day.isoformat(), "state": ev.verdict,
                                  "evidence_no": ev.evidence_no})
        else:
            req = _create_assertion_request(db, activity, person_key, day, group)
            group_results.append({"date": day.isoformat(), "state": "assertion_requested",
                                  "request_no": req.request_evidence_no,
                                  "reply_due": (sim_today(db) + dt.timedelta(days=1)).isoformat()})

    db.flush()
    state = recompute_person(db, activity, person_key)
    return {"person_key": person_key, "groups": group_results, "state": state}


def process_user(db: Session, user: User) -> list[dict]:
    """捐方授权/手动查询时：推动其绑定自然人在所属企业全部活动中的流程。"""
    out = []
    for b in list_bindings(db, user.id):
        activities = list(db.scalars(select(CorpActivity).where(
            CorpActivity.enterprise_id == b.enterprise_id).order_by(CorpActivity.id)))
        for a in activities:
            out.append(process_person(db, a, b.person_key))
    return out


# ================================================================ 断言回复交付
def deliver_due_assertions(db: Session, actor: User | None = None,
                          only_ids: list[int] | None = None) -> list[dict]:
    """企业模拟端按模拟时钟交付到期断言；平台接收回复、落证据、驱动核定。

    交付是企业侧动作（企业 HR 控制台“处理到期断言”或演练脚本调用）。
    未到期不交付；preset=unknown 的回复保持待核；同意已撤回则不采用。
    only_ids 供演练脚本逐笔控制交付节奏（如“证据迟到”）。
    """
    today = sim_today(db)
    stmt = select(EntAssertion).where(
        EntAssertion.delivered.is_(False),
        EntAssertion.due_date <= today)
    if only_ids is not None:
        stmt = stmt.where(EntAssertion.id.in_(only_ids))
    assertions = list(db.scalars(stmt.order_by(EntAssertion.id)))
    delivered = []
    affected_activities: set[int] = set()
    for asr in assertions:
        asr.delivered = True
        asr.delivered_date = today
        req = db.get(CorpQualificationRequest, asr.request_id)
        if req is None:
            continue
        activity = db.get(CorpActivity, req.activity_id)
        group = _group_donations(db, activity.id, req.person_key, req.donation_date)
        user_ids = sorted({d.donor_user_id for d in group} | {req.donor_user_id})
        withdrawn = any((c := get_consent(db, activity.id, uid)) is not None
                        and c.status == "withdrawn" for uid in user_ids)
        write_log(db, actor.id if actor else None, "corp_assertion_deliver", {
            "assertion_no": asr.assertion_no, "request_no": req.request_evidence_no,
            "outcome": asr.preset_outcome, "delivered_date": today.isoformat()})

        if withdrawn:
            req.status = "withdrawn"
            req.note = "回复到达时捐方已撤回同意：不采用该断言，不建立资格证据，停止后续查询"
            for d in group:
                if d.qual_status != "qualified":
                    d.qual_status = "withdrawn"
            delivered.append({"assertion_no": asr.assertion_no, "result": "withdrawn_not_used"})
            affected_activities.add(activity.id)
            continue

        if asr.preset_outcome == "unknown":
            req.status = "unknown"
            req.note = "企业接口持续未知：保待核，不自动通过；可由捐方/核查员发起重新查询"
            for d in group:
                d.qual_status = "pending"
            delivered.append({"assertion_no": asr.assertion_no, "result": "unknown_still_pending"})
            affected_activities.add(activity.id)
            continue

        qualified = asr.preset_outcome == "qualified"
        # 纵深核对：即使企业断言称合格，也必须用其回传的历史区间复核捐赠日；
        # “现在在职”(current_employed) 不参与判定。
        coverage = False
        if asr.interval_from is not None:
            coverage = intervals_cover(
                [(asr.interval_from, asr.interval_to)], req.donation_date)
        if qualified and asr.employed_at_date is False:
            qualified = False
        if qualified and not coverage and asr.interval_from is not None:
            qualified = False  # 区间不覆盖捐赠日 -> 不能凭“现在在职/笼统合格”放行

        verdict = "qualified" if qualified else "not_qualified"
        ev = _make_evidence(
            db, request=req, activity=activity, person_key=req.person_key,
            day=req.donation_date, protocol=models.CORP_PROTOCOL_ASSERTION,
            verdict=verdict, corp_evidence_no=asr.assertion_no,
            person_name_masked=asr.person_name,
            basis={
                "rule": "以企业逐笔断言绑定的捐赠发生日与历史在职区间判定；current_employed_now 不用于历史捐赠",
                "assertion_no": asr.assertion_no, "request_evidence_no": req.request_evidence_no,
                "donation_date": req.donation_date.isoformat(),
                "employed_at_donation_date": asr.employed_at_date,
                "current_employed_ignored": asr.current_employed,
                "interval_from": asr.interval_from.isoformat() if asr.interval_from else None,
                "interval_to": asr.interval_to.isoformat() if asr.interval_to else None,
                "coverage": coverage,
                "reply_date": today.isoformat(),
                "requested_date": asr.requested_date.isoformat(),
                "waited_days": (today - asr.requested_date).days,
            })
        req.status = "replied_qualified" if qualified else "replied_not"
        for d in group:
            d.evidence_id = ev.id
            d.qual_status = verdict
        delivered.append({"assertion_no": asr.assertion_no, "result": verdict,
                          "evidence_no": ev.evidence_no,
                          "waited_days": (today - asr.requested_date).days})
        affected_activities.add(activity.id)
        process_person(db, activity, req.person_key)

    for aid in affected_activities:
        sweep_unmet(db, db.get(CorpActivity, aid))
    db.flush()
    return delivered


def requery_unknown(db: Session, user: User, activity: CorpActivity) -> dict:
    """对持续未知的分组发起新一次断言（新证据号、新企业断言、再等 1 日）。"""
    binding = db.scalar(select(CorpDonorBinding).where(
        CorpDonorBinding.donor_user_id == user.id,
        CorpDonorBinding.enterprise_id == activity.enterprise_id))
    if binding is None:
        raise BizError("未绑定该企业自然人")
    if get_consent(db, activity.id, user.id) is None or \
            get_consent(db, activity.id, user.id).status != "granted":
        raise BizError("同意已撤回或未授权，停止新查询")
    donations = list(db.scalars(select(CorpDonation).where(
        CorpDonation.activity_id == activity.id,
        CorpDonation.person_key == binding.person_key)))
    created = []
    for day in sorted({d.donation_date for d in donations}):
        latest = _latest_request(db, activity.id, binding.person_key, day)
        if latest is None or latest.status != "unknown":
            continue
        group = _group_donations(db, activity.id, binding.person_key, day)
        _create_assertion_request(db, activity, binding.person_key, day, group,
                                  attempt=latest.attempt + 1)
        created.append(day.isoformat())
    db.flush()
    return {"requery_dates": created}


def correct_assertion(db: Session, old_assertion_id: int, outcome: str, *,
                      reason: str, actor: User | None,
                      interval_from: dt.date | None = None,
                      interval_to: dt.date | None = None,
                      employed_at_date: bool | None = None) -> dict:
    """企业对【已交付】断言发起纠正：生成纠正断言与新证据（旧证据标记被替代、不删除），
    重判该捐赠日资格，并通过同一调整引擎生成 enterprise_correction 案件
    （受影响获配清单 + 撤承诺/退回/人工追回三类处置）。"""
    if outcome not in ("qualified", "not_qualified", "unknown"):
        raise BizError("纠正结果只能是 qualified / not_qualified / unknown")
    old = db.get(EntAssertion, old_assertion_id)
    if old is None:
        raise BizError("断言不存在")
    if not old.delivered:
        raise BizError("该断言尚未交付；修改预置回复即可，无需走纠正流程")
    today = sim_today(db)
    req = db.get(CorpQualificationRequest, old.request_id)
    if req is None:
        raise BizError("断言关联的平台请求不存在")
    activity = db.get(CorpActivity, req.activity_id)
    if activity is None:
        raise BizError("关联活动不存在")

    ivf = interval_from or old.interval_from
    ivt = old.interval_to if interval_to is None else interval_to
    new_asr = EntAssertion(
        assertion_no=_no("ASSERT-CORR", today), request_id=old.request_id,
        activity_no=old.activity_no, person_key=old.person_key,
        person_name=old.person_name, donation_date=old.donation_date,
        requested_date=today, due_date=today, preset_outcome=outcome,
        employed_at_date=employed_at_date if employed_at_date is not None else old.employed_at_date,
        current_employed=old.current_employed,
        interval_from=ivf, interval_to=ivt, reply_note=reason or "企业断言纠正",
        delivered=True, delivered_date=today, corrected_from_id=old.id)
    db.add(new_asr)
    db.flush()

    group = _group_donations(db, activity.id, old.person_key, old.donation_date)
    case_id = None
    verdict = outcome
    if outcome == "unknown":
        req.status = "unknown"
        req.note = "企业纠正为持续未知：保待核，不自动通过"
        for d in group:
            d.qual_status = "pending"
    else:
        qualified = outcome == "qualified"
        coverage = intervals_cover([(ivf, ivt)], old.donation_date) if ivf else False
        emp = new_asr.employed_at_date
        if qualified and emp is False:
            qualified = False
        if qualified and ivf is not None and not coverage:
            qualified = False
        verdict = "qualified" if qualified else "not_qualified"
        old_ev = _latest_evidence(db, activity.id, old.person_key, old.donation_date)
        ev = _make_evidence(
            db, request=req, activity=activity, person_key=old.person_key,
            day=old.donation_date, protocol=models.CORP_PROTOCOL_ASSERTION,
            verdict=verdict, corp_evidence_no=new_asr.assertion_no,
            person_name_masked=old.person_name,
            basis={
                "rule": "企业对原断言的纠正；仍按捐赠发生日与历史区间判定，旧证据保留并标记被替代",
                "correction_of_assertion": old.assertion_no,
                "assertion_no": new_asr.assertion_no,
                "request_evidence_no": req.request_evidence_no,
                "donation_date": old.donation_date.isoformat(),
                "employed_at_donation_date": new_asr.employed_at_date,
                "current_employed_ignored": new_asr.current_employed,
                "interval_from": ivf.isoformat() if ivf else None,
                "interval_to": ivt.isoformat() if ivt else None,
                "coverage": coverage,
                "reply_date": today.isoformat(),
                "correction_reason": reason,
            })
        if old_ev is not None and old_ev.id != ev.id:
            old_ev.superseded_by_id = ev.id
        req.status = "replied_qualified" if qualified else "replied_not"
        for d in group:
            d.evidence_id = ev.id
            d.qual_status = verdict
        db.flush()
        recalc = recompute_person(
            db, activity, old.person_key, adjustment_kind="enterprise_correction",
            source_ref=new_asr.assertion_no, reason=f"企业断言纠正：{reason}", actor=actor)
        case_id = recalc.get("case_id")
        if case_id:
            ev.correction_case_id = case_id
        sweep_unmet(db, activity)

    write_log(db, actor.id if actor else None, "corp_assertion_correct", {
        "old_assertion": old.assertion_no, "correction_no": new_asr.assertion_no,
        "person_key": old.person_key, "donation_date": old.donation_date.isoformat(),
        "outcome": outcome, "verdict": verdict, "case_id": case_id, "reason": reason})
    db.flush()
    return {"correction_no": new_asr.assertion_no, "verdict": verdict,
            "case_id": case_id, "outcome": outcome}


# ================================================================ 配捐计算与原子额度
def _get_state(db: Session, activity: CorpActivity, person_key: str,
               day: dt.date) -> CorpPersonMatchState:
    state = db.scalar(select(CorpPersonMatchState).where(
        CorpPersonMatchState.activity_id == activity.id,
        CorpPersonMatchState.person_key == person_key))
    if state is None:
        state = CorpPersonMatchState(activity_id=activity.id, person_key=person_key,
                                    updated_date=day)
        db.add(state)
        db.flush()
    return state


def _atomic_grant(db: Session, activity: CorpActivity, amount: int) -> tuple[int, int]:
    """条件 UPDATE 原子占用活动额度并取服务端顺序号。返回 (实际授予, 新seq)。"""
    if amount <= 0:
        return 0, activity.seq_counter
    stmt = sa_update(CorpActivity).where(
        CorpActivity.id == activity.id,
        CorpActivity.quota_used_cents + amount <= CorpActivity.total_cap_cents,
    ).values(quota_used_cents=CorpActivity.quota_used_cents + amount,
             seq_counter=CorpActivity.seq_counter + 1)
    result = db.execute(stmt)
    if result.rowcount == 1:
        db.flush()
        db.refresh(activity)
        return amount, activity.seq_counter
    # 余量不足：按当前剩余部分原子占用（可能为 0）
    db.refresh(activity)
    remaining = activity.total_cap_cents - activity.quota_used_cents
    if remaining <= 0:
        return 0, activity.seq_counter
    stmt2 = sa_update(CorpActivity).where(
        CorpActivity.id == activity.id,
        CorpActivity.quota_used_cents + remaining <= CorpActivity.total_cap_cents,
    ).values(quota_used_cents=CorpActivity.quota_used_cents + remaining,
             seq_counter=CorpActivity.seq_counter + 1)
    r2 = db.execute(stmt2)
    db.flush()
    db.refresh(activity)
    if r2.rowcount == 1:
        return remaining, activity.seq_counter
    return 0, activity.seq_counter


def _grant_award(db: Session, activity: CorpActivity, state: CorpPersonMatchState,
                 person_key: str, want: int, snapshot_extra: dict | None = None,
                 actor_id: int | None = None) -> CorpAward | None:
    if want <= 0:
        return None
    granted, seq = _atomic_grant(db, activity, want)
    if granted <= 0:
        return None
    donor = db.scalar(select(CorpDonation).where(
        CorpDonation.activity_id == activity.id,
        CorpDonation.person_key == person_key).order_by(CorpDonation.id))
    award = CorpAward(
        award_no=_no(f"AWARD-{activity.activity_no}", sim_today(db)),
        activity_id=activity.id, person_key=person_key,
        donor_user_id=donor.donor_user_id if donor else 0,
        seq=seq, granted_cents=granted, status="effective",
        created_date=sim_today(db))
    snap = {
        "want_increment_cents": want, "granted_cents": granted, "seq": seq,
        "activity_total_cap_cents": activity.total_cap_cents,
        "activity_quota_after_cents": activity.quota_used_cents,
        "rule": "证据齐备后按服务端核定顺序原子占额度；活动余量不足只授剩余，未获部分记 unmet",
    }
    if snapshot_extra:
        snap.update(snapshot_extra)
    award.computation = snap
    db.add(award)
    state.awarded_effective_cents += granted
    state.unmet_cents = max(0, state.due_total_cents - state.awarded_effective_cents)
    write_log(db, actor_id, "corp_award_grant", {
        "award_no": award.award_no, "activity_no": activity.activity_no,
        "person_key": person_key, "seq": seq, "granted_cents": granted,
        "want_cents": want, "quota_used": activity.quota_used_cents})
    db.flush()
    return award


def recompute_person(db: Session, activity: CorpActivity, person_key: str,
                     adjustment_kind: str | None = None, source_ref: str = "",
                     reason: str = "", actor: User | None = None) -> dict:
    """按累计净合格本金重算应配，并把有效获配调整到目标值。

    向上：增量原子占额度（分笔事件各自触发，但目标是累计值相减，不会分笔取整/突破）。
    向下：生成调整案件做三分处置（退款/更正场景）。
    """
    today = sim_today(db)
    donations = list(db.scalars(select(CorpDonation).where(
        CorpDonation.activity_id == activity.id,
        CorpDonation.person_key == person_key).order_by(CorpDonation.id)))
    qualified = [d for d in donations if d.qual_status == "qualified"]
    net_principal = sum(d.net_cents for d in donations)
    qualified_principal = sum(d.net_cents for d in qualified)
    raw_due = (qualified_principal * activity.ratio_num) // activity.ratio_den  # floor 到分
    due = min(raw_due, activity.per_person_cap_cents)
    state = _get_state(db, activity, person_key, today)
    state.net_principal_cents = net_principal
    state.qualified_principal_cents = qualified_principal
    state.due_total_cents = due
    state.updated_date = today

    effective = sum(a.effective_cents for a in db.scalars(select(CorpAward).where(
        CorpAward.activity_id == activity.id,
        CorpAward.person_key == person_key)).all())
    state.awarded_effective_cents = effective

    result = {"person_key": person_key, "net_principal_cents": net_principal,
              "qualified_principal_cents": qualified_principal, "raw_due_cents": raw_due,
              "due_total_cents": due, "effective_before_cents": effective,
              "granted": [], "reduced_cents": 0, "case_id": None, "unmet_cents": 0}

    if due > effective:
        want = due - effective
        award = _grant_award(db, activity, state, person_key, want, snapshot_extra={
            "net_qualified_principal_cents": qualified_principal,
            "ratio": f"{activity.ratio_num}/{activity.ratio_den}",
            "floor_raw_due_cents": raw_due,
            "per_person_cap_cents": activity.per_person_cap_cents,
            "personal_cap_applied": raw_due > activity.per_person_cap_cents,
            "already_effective_cents": effective,
        }, actor_id=actor.id if actor else None)
        if award is not None:
            result["granted"].append({"award_no": award.award_no, "amount_cents": award.granted_cents,
                                      "seq": award.seq})
        state.awarded_effective_cents = sum(a.effective_cents for a in db.scalars(
            select(CorpAward).where(CorpAward.activity_id == activity.id,
                                    CorpAward.person_key == person_key)).all())
    elif due < effective:
        reduce_cents = effective - due
        case = apply_reduction(
            db, activity, person_key, reduce_cents,
            kind=adjustment_kind or "donation_refund", source_ref=source_ref or "manual_recalc",
            reason=reason, actor=actor)
        result["reduced_cents"] = reduce_cents
        result["case_id"] = case.id
        state.awarded_effective_cents = sum(a.effective_cents for a in db.scalars(
            select(CorpAward).where(CorpAward.activity_id == activity.id,
                                    CorpAward.person_key == person_key)).all())
    state.unmet_cents = max(0, due - state.awarded_effective_cents)
    result["unmet_cents"] = state.unmet_cents
    db.flush()
    return result


def sweep_unmet(db: Session, activity: CorpActivity) -> list[dict]:
    """额度因调整释放后，按既有核定顺序为合格但未足额的自然人补配剩余额度。"""
    if activity is None:
        return []
    states = list(db.scalars(select(CorpPersonMatchState).where(
        CorpPersonMatchState.activity_id == activity.id,
        CorpPersonMatchState.unmet_cents > 0).order_by(CorpPersonMatchState.id)))
    out = []
    for st in states:
        if st.unmet_cents <= 0:
            continue
        award = _grant_award(db, activity, st, st.person_key, st.unmet_cents,
                             snapshot_extra={"reason": "额度释放后按核定顺序补配"})
        if award is not None:
            out.append({"person_key": st.person_key, "award_no": award.award_no,
                        "granted_cents": award.granted_cents, "seq": award.seq})
        st.unmet_cents = max(0, st.due_total_cents - st.awarded_effective_cents)
    db.flush()
    return out


# ================================================================ 调整与三类处置
def _settlement_used_map(db: Session, fund_id: int) -> dict[int, int]:
    """把受限基金的净已付额按结算行 id 顺序 FIFO 归属到各结算（演练级溯源）。"""
    settlements = list(db.scalars(select(CorpSettlement).where(
        CorpSettlement.fund_id == fund_id).order_by(CorpSettlement.id)))
    fund = db.get(Fund, fund_id)
    budget = max(0, fund.paid_cents if fund else 0)
    used: dict[int, int] = {}
    for s in settlements:
        live = s.amount_cents - s.returned_cents
        u = min(live, budget)
        used[s.id] = u
        budget -= u
    return used


def _fund_paid_evidence(db: Session, fund_id: int) -> list[dict]:
    from .models import FundShare
    shares = list(db.scalars(select(FundShare).where(
        FundShare.fund_id == fund_id, FundShare.status == "paid")))
    return [{"payment_id": s.payment_id, "expense_id": s.expense_id,
             "amount_cents": s.amount_cents, "refunded_cents": s.refunded_cents}
            for s in shares]


def apply_reduction(db: Session, activity: CorpActivity, person_key: str,
                    reduce_cents: int, *, kind: str, source_ref: str,
                    reason: str, actor: User | None) -> CorpAdjustmentCase:
    """核减某人当前有效获配 reduce_cents，并对每笔受影响获配做三分处置。"""
    if reduce_cents <= 0:
        raise BizError("核减金额必须为正")
    today = sim_today(db)
    case = CorpAdjustmentCase(
        case_no=_no("CASE", today), activity_id=activity.id, person_key=person_key,
        kind=kind, source_ref=source_ref, reason=reason or "重算应配核减",
        status="open", total_reduce_cents=reduce_cents, event_date=today)
    db.add(case)
    db.flush()

    awards = list(db.scalars(select(CorpAward).where(
        CorpAward.activity_id == activity.id,
        CorpAward.person_key == person_key,
        CorpAward.status == "effective").order_by(CorpAward.seq, CorpAward.id)))
    remaining = reduce_cents
    for award in awards:
        if remaining <= 0:
            break
        eff = award.effective_cents
        if eff <= 0:
            continue
        r = min(remaining, eff)
        line = CorpAdjustmentLine(case_id=case.id, award_id=award.id,
                                  person_key=person_key, reduce_cents=r,
                                  cancel_unfunded_cents=0, return_unused_cents=0,
                                  recover_used_cents=0, recovery_status="none")
        # 1) 未实到部分：撤销未兑现获配，原子释放活动额度
        unsettled = max(0, eff - award.settled_cents)
        cancel = min(r, unsettled)
        if cancel > 0:
            award.revoked_cents += cancel
            line.cancel_unfunded_cents = cancel
            db.execute(sa_update(CorpActivity).where(CorpActivity.id == activity.id).values(
                quota_used_cents=CorpActivity.quota_used_cents - cancel))
            case.cancel_unfunded_cents += cancel
        r2 = r - cancel
        return_detail: list[dict] = []
        recover_detail: list[dict] = []
        # 2)/3) 已实到部分：逐结算区分“未用可退”与“已用追回”
        if r2 > 0:
            settlements = list(db.scalars(select(CorpSettlement).where(
                CorpSettlement.award_id == award.id).order_by(CorpSettlement.id)))
            used_map: dict[int, int] = {}
            fund_ids = {s.fund_id for s in settlements}
            for fid in fund_ids:
                used_map.update(_settlement_used_map(db, fid))
            left = r2
            for s in settlements:
                if left <= 0:
                    break
                fund = db.get(Fund, s.fund_id)
                used_s = used_map.get(s.id, 0)
                unused_live = max(0, (s.amount_cents - s.returned_cents) - used_s)
                cash_in_fund = fund.usable_cents if fund else 0
                ret = min(left, unused_live, max(0, cash_in_fund))
                if ret > 0 and fund is not None:
                    # 已实到未用：办退回，核减受限基金原始与可用（守恒恒等仍成立），不改负
                    fret = CorpFundReturn(
                        return_no=_no("FRET", today), fund_id=fund.id,
                        arrival_id=s.arrival_id, settlement_id=s.id,
                        amount_cents=ret, reason=f"{case.case_no} 核减退回：{reason}",
                        operator_id=actor.id if actor else 0, event_date=today)
                    db.add(fret)
                    fund.original_amount_cents -= ret
                    fund.usable_cents -= ret
                    s.returned_cents += ret
                    award.settled_cents = max(0, award.settled_cents - ret)
                    line.return_unused_cents += ret
                    case.return_unused_cents += ret
                    return_detail.append({"settlement_id": s.id, "fund_id": fund.id,
                                          "return_cents": ret, "return_no": fret.return_no})
                    left -= ret
            if left > 0:
                # 已用（或资金在途/不足）：转人工追回，绝不把基金改负
                line.recover_used_cents = left
                line.recovery_status = "pending"
                case.recover_used_cents += left
                recover_detail.append({
                    "recover_cents": left,
                    "award_no": award.award_no,
                    "fund_usage_evidence": {fid: _fund_paid_evidence(db, fid) for fid in fund_ids},
                })
            # 剩余 r2 对应的获配额度全部核减释放
            award.revoked_cents += r2
            db.execute(sa_update(CorpActivity).where(CorpActivity.id == activity.id).values(
                quota_used_cents=CorpActivity.quota_used_cents - r2))
        if award.effective_cents <= 0:
            award.status = "fully_revoked"
        line.detail = {"award_no": award.award_no, "seq": award.seq,
                       "cancel_unfunded": line.cancel_unfunded_cents,
                       "returns": return_detail, "recoveries": recover_detail}
        db.add(line)
        db.flush()
        remaining -= r

    case.total_reduce_cents = reduce_cents
    case.status = "open" if case.recover_used_cents > 0 else "handled"
    case.handled_date = today if case.status == "handled" else None
    write_log(db, actor.id if actor else None, "corp_adjustment_case", {
        "case_no": case.case_no, "activity_no": activity.activity_no,
        "person_key": person_key, "kind": kind, "source_ref": source_ref,
        "reduce_cents": reduce_cents,
        "cancel": case.cancel_unfunded_cents, "return": case.return_unused_cents,
        "recover": case.recover_used_cents})
    db.flush()
    db.refresh(activity)
    return case


def resolve_recovery_line(db: Session, line_id: int, note: str, actor: User) -> CorpAdjustmentLine:
    """财务登记人工追回完成。"""
    line = db.get(CorpAdjustmentLine, line_id)
    if line is None:
        raise BizError("调整明细不存在")
    if line.recover_used_cents <= 0:
        raise BizError("该明细没有待追回金额")
    if line.recovery_status == "resolved":
        raise BizError("该追回已登记结清")
    line.recovery_status = "resolved"
    line.recovery_note = note
    case = db.get(CorpAdjustmentCase, line.case_id)
    pending = db.scalar(select(models.func.count(CorpAdjustmentLine.id)).where(
        CorpAdjustmentLine.case_id == case.id,
        CorpAdjustmentLine.recovery_status == "pending"))
    if pending == 0:
        case.status = "recovered"
    write_log(db, actor.id, "corp_recovery_resolve", {
        "line_id": line.id, "case_no": case.case_no, "note": note})
    db.flush()
    return line


# ================================================================ 原捐退款
def refund_original_donation(db: Session, donation_id: int, amount_cents: int,
                             reason: str, actor: User) -> CorpDonationRefund:
    d = db.get(CorpDonation, donation_id)
    if d is None:
        raise BizError("配捐原捐行不存在")
    if amount_cents <= 0:
        raise BizError("退款金额必须为正")
    if amount_cents > d.net_cents:
        raise BizError(f"原捐退款 {amount_cents} 分超过该笔净本金 {d.net_cents} 分"
                       "（退款累计不能超过已核实本金）")
    today = sim_today(db)
    refund = CorpDonationRefund(
        refund_no=_no("DREF", today), donation_id=d.id, amount_cents=amount_cents,
        reason=reason, operator_id=actor.id, event_date=today)
    db.add(refund)
    d.refunded_cents += amount_cents
    write_log(db, actor.id, "corp_donation_refund", {
        "refund_no": refund.refund_no, "donation_id": d.id,
        "activity_no": (db.get(CorpActivity, d.activity_id)).activity_no,
        "person_key": d.person_key, "amount_cents": amount_cents,
        "net_after": d.net_cents, "reason": reason})
    db.flush()
    activity = db.get(CorpActivity, d.activity_id)
    recompute_person(db, activity, d.person_key, adjustment_kind="donation_refund",
                     source_ref=refund.refund_no, reason=reason, actor=actor)
    sweep_unmet(db, activity)
    db.flush()
    return refund


# ================================================================ 名册上传/更正
def submit_roster_package(db: Session, activity: CorpActivity,
                          entries: list[dict], evidence_no: str | None,
                          actor: User | None, note: str = "") -> EntRosterPackage:
    """企业模拟端提交本活动完整名册包（企业侧留档 + 平台落待核验关系行）。

    entries: [{person_key, name, id_number?, valid_from(YYYY-MM-DD), valid_to?}]
    平台只保存脱敏身份证号；完整身份证号留在企业模拟端 EntEmployee。
    """
    if activity.protocol != models.CORP_PROTOCOL_ROSTER:
        raise BizError("该活动不是名册协议，不能上传名册")
    if not entries:
        raise BizError("名册不能为空（完整合格名册）")
    today = sim_today(db)
    ev_no = evidence_no or _no("ROSTER", today)
    if db.scalar(select(EntRosterPackage).where(EntRosterPackage.evidence_no == ev_no)):
        raise BizError(f"名册证据号 {ev_no} 已存在")
    pkg = EntRosterPackage(activity_id=activity.id, evidence_no=ev_no, version=1,
                           entry_count=len(entries), submitted_date=today, note=note)
    db.add(pkg)
    db.flush()
    for e in entries:
        try:
            vf = dt.date.fromisoformat(e["valid_from"])
            vt = dt.date.fromisoformat(e["valid_to"]) if e.get("valid_to") else None
        except (KeyError, ValueError) as exc:
            raise BizError(f"名册行日期格式错误：{e}") from exc
        if vt and vt < vf:
            raise BizError(f"名册行 {e.get('person_key')} 在职区间起止颠倒")
        # 企业模拟端目录同步（含完整证件号）
        emp = db.scalar(select(EntEmployee).where(
            EntEmployee.enterprise_id == activity.enterprise_id,
            EntEmployee.person_key == e["person_key"]))
        if emp is None:
            emp = EntEmployee(enterprise_id=activity.enterprise_id,
                              person_key=e["person_key"], name=e.get("name", ""),
                              id_number=e.get("id_number", ""))
            db.add(emp)
            db.flush()
        else:
            emp.name = e.get("name", emp.name)
            if e.get("id_number"):
                emp.id_number = e["id_number"]
        db.add(EntEmploymentInterval(
            employee_id=emp.id, valid_from=vf, valid_to=vt,
            source_evidence_no=ev_no))
        db.add(CorpRosterRelationship(
            activity_id=activity.id, person_key=e["person_key"],
            person_name=e.get("name", ""),
            id_number_masked=mask_id_number(e.get("id_number", "")),
            evidence_no=ev_no, version=1, valid_from=vf, valid_to=vt,
            # 上传后待平台核验（verified_date 为空）；核验通过后才允许本地判定
            status="active", received_date=today, verified_date=None))
    write_log(db, actor.id if actor else None, "corp_roster_upload", {
        "activity_no": activity.activity_no, "evidence_no": ev_no,
        "entries": len(entries)})
    db.flush()
    return pkg


def verify_roster_package(db: Session, activity: CorpActivity, actor: User) -> int:
    """平台核验名册包（人数、证据号、区间完整性）后本地可查。"""
    rows = list(db.scalars(select(CorpRosterRelationship).where(
        CorpRosterRelationship.activity_id == activity.id,
        CorpRosterRelationship.verified_date.is_(None))))
    today = sim_today(db)
    for r in rows:
        r.verified_date = today
        r.verified_by = actor.id
    activity.roster_verified_date = today
    write_log(db, actor.id, "corp_roster_verify", {
        "activity_no": activity.activity_no, "verified_rows": len(rows)})
    # 核验后推动所有已有原捐的人立即本地判定
    person_keys = {d.person_key for d in db.scalars(
        select(CorpDonation).where(CorpDonation.activity_id == activity.id)).all()}
    for pk in person_keys:
        process_person(db, activity, pk)
    db.flush()
    return len(rows)


def submit_roster_correction(db: Session, activity: CorpActivity, person_key: str,
                             new_valid_from: dt.date, new_valid_to: dt.date | None,
                             reason: str, actor: User | None) -> dict:
    """企业名册更正：旧关系保留为 corrected，新增版本；重判资格并生成受影响案件。"""
    today = sim_today(db)
    ev_no = _no("ROSTER-CORR", today)
    corr = CorpRosterCorrection(
        activity_id=activity.id, person_key=person_key, evidence_no=ev_no,
        reason=reason, change_json=__import__("json").dumps(
            {"valid_from": new_valid_from.isoformat(),
             "valid_to": new_valid_to.isoformat() if new_valid_to else None},
            ensure_ascii=False),
        submitted_date=today, applied=True, actor_user_id=actor.id if actor else None)
    db.add(corr)
    db.flush()

    old_rows = list(db.scalars(select(CorpRosterRelationship).where(
        CorpRosterRelationship.activity_id == activity.id,
        CorpRosterRelationship.person_key == person_key,
        CorpRosterRelationship.status == "active")))
    old_version = max((r.version for r in old_rows), default=0)
    name = old_rows[0].person_name if old_rows else ""
    masked = old_rows[0].id_number_masked if old_rows else ""
    for r in old_rows:
        r.status = "corrected"
    new_rel = CorpRosterRelationship(
        activity_id=activity.id, person_key=person_key, person_name=name,
        id_number_masked=masked, evidence_no=ev_no, version=old_version + 1,
        valid_from=new_valid_from, valid_to=new_valid_to, status="active",
        received_date=today, verified_date=today,
        verified_by=actor.id if actor else None)
    db.add(new_rel)
    # 企业侧区间也追加更正段
    emp = db.scalar(select(EntEmployee).where(
        EntEmployee.enterprise_id == activity.enterprise_id,
        EntEmployee.person_key == person_key))
    if emp:
        db.add(EntEmploymentInterval(employee_id=emp.id, valid_from=new_valid_from,
                                      valid_to=new_valid_to, source_evidence_no=ev_no))
    write_log(db, actor.id if actor else None, "corp_roster_correction", {
        "activity_no": activity.activity_no, "person_key": person_key,
        "evidence_no": ev_no, "reason": reason})
    db.flush()

    # 重判该人所有捐赠日分组（产生新证据，旧证据保留并标记被替代）
    changed_dates = []
    donations = list(db.scalars(select(CorpDonation).where(
        CorpDonation.activity_id == activity.id,
        CorpDonation.person_key == person_key)))
    for day in sorted({d.donation_date for d in donations}):
        old_ev = _latest_evidence(db, activity.id, person_key, day)
        req = _latest_request(db, activity.id, person_key, day)
        group = _group_donations(db, activity.id, person_key, day)
        new_ev = _resolve_roster_group(db, req if req is not None else CorpQualificationRequest(
            request_evidence_no="", activity_id=activity.id, activity_no=activity.activity_no,
            person_key=person_key, donor_user_id=0, donation_date=day,
            protocol=models.CORP_PROTOCOL_ROSTER, created_date=today),
            activity, person_key, day)
        if old_ev is not None and old_ev.verdict != new_ev.verdict:
            old_ev.superseded_by_id = new_ev.id
            changed_dates.append({"date": day.isoformat(),
                                  "old": old_ev.verdict, "new": new_ev.verdict})
        for d in group:
            d.evidence_id = new_ev.id
            d.qual_status = new_ev.verdict
        new_ev.correction_case_id = None
    db.flush()

    recalc = recompute_person(
        db, activity, person_key, adjustment_kind="enterprise_correction",
        source_ref=ev_no, reason=f"企业名册更正：{reason}", actor=actor)
    case_id = recalc.get("case_id")
    if case_id:
        corr.affected_case_id = case_id
        for ev in db.scalars(select(CorpQualificationEvidence).where(
                CorpQualificationEvidence.activity_id == activity.id,
                CorpQualificationEvidence.person_key == person_key,
                CorpQualificationEvidence.correction_case_id.is_(None))).all():
            if ev.verdict == "not_qualified" or ev.superseded_by_id is not None:
                ev.correction_case_id = case_id
    sweep_unmet(db, activity)
    db.flush()
    return {"correction_no": ev_no, "changed_dates": changed_dates,
            "recalc": recalc, "case_id": case_id}


# ================================================================ 企业承诺 / 到账 / 受限基金
def register_commitment(db: Session, activity: CorpActivity, amount_cents: int,
                        note: str, actor: User | None,
                        commitment_no: str | None = None) -> CorpEnterpriseCommitment:
    if amount_cents <= 0:
        raise BizError("承诺金额必须为正整数分")
    c = CorpEnterpriseCommitment(
        commitment_no=commitment_no or _no("EC", sim_today(db)),
        activity_id=activity.id, enterprise_id=activity.enterprise_id,
        amount_cents=amount_cents, note=note,
        actor_user_id=actor.id if actor else None, event_date=sim_today(db))
    db.add(c)
    write_log(db, actor.id if actor else None, "corp_commitment_create", {
        "commitment_no": c.commitment_no, "activity_no": activity.activity_no,
        "amount_cents": amount_cents, "note": note,
        "note_separation": "付款承诺不形成余额、不等于获配、不到账不建基金"})
    db.flush()
    return c


def report_enterprise_arrival(db: Session, activity: CorpActivity, *, external_ref: str,
                              amount_cents: int, currency: str, arrived_at: dt.date,
                              commitment_id: int | None = None,
                              actor: User | None) -> CorpEnterpriseArrival:
    """企业到账通知登记；相同外部流水号幂等（重复企业款只计一笔）。"""
    if amount_cents <= 0:
        raise BizError("到账金额必须为正")
    existing = db.scalar(select(CorpEnterpriseArrival).where(
        CorpEnterpriseArrival.external_ref == external_ref))
    if existing is not None:
        if not existing.duplicated:
            existing.duplicated = True
            write_log(db, actor.id if actor else None, "corp_arrival_duplicate", {
                "external_ref": external_ref,
                "note": "重复企业到账通知，只计第一笔，不重复建受限基金"})
            db.flush()
        return existing
    ar = CorpEnterpriseArrival(
        arrival_no=_no("EARR", sim_today(db)), activity_id=activity.id,
        enterprise_id=activity.enterprise_id, commitment_id=commitment_id,
        external_ref=external_ref, notified_amount_cents=amount_cents,
        notified_currency=currency or "CNY", arrived_at=arrived_at, status="pending")
    db.add(ar)
    write_log(db, actor.id if actor else None, "corp_arrival_report", {
        "external_ref": external_ref, "activity_no": activity.activity_no,
        "amount_cents": amount_cents, "arrived_at": arrived_at.isoformat()})
    db.flush()
    return ar


def verify_enterprise_arrival(db: Session, arrival: CorpEnterpriseArrival,
                              actor: User) -> Fund:
    """财务核实企业到账：币种/金额通过才创建配捐受限基金，并按获配顺序 FIFO 结算。"""
    if arrival.status != "pending":
        raise BizError(f"企业到账 {arrival.external_ref} 已处理（{arrival.status}）")
    activity = db.get(CorpActivity, arrival.activity_id)
    if arrival.notified_currency != "CNY":
        arrival.status = "rejected"
        arrival.reject_reason = f"币种不符：{arrival.notified_currency}"
        write_log(db, actor.id, "corp_arrival_reject", {
            "external_ref": arrival.external_ref, "reason": arrival.reject_reason})
        db.flush()
        raise BizError(arrival.reject_reason)
    arrival.status = "verified"
    arrival.verified_date = sim_today(db)
    arrival.verified_by = actor.id
    fund = Fund(
        donor_id=None, commitment_id=None, arrival_notice_id=None,
        project_id=activity.project_id, currency="CNY",
        valid_from=activity.start_date, valid_to=activity.deadline_date,
        original_amount_cents=arrival.notified_amount_cents,
        usable_cents=arrival.notified_amount_cents,
        fund_kind=models.FUND_KIND_CORP_MATCH, corp_activity_id=activity.id)
    fund.purpose_codes = activity.allowed_purposes
    db.add(fund)
    db.flush()
    arrival.fund_id = fund.id
    write_log(db, actor.id, "corp_arrival_verify", {
        "external_ref": arrival.external_ref, "fund_id": fund.id,
        "amount_cents": arrival.notified_amount_cents,
        "note": "真实企业到账才创建配捐受限基金；承诺/获配均不建基金"})
    _auto_settle(db, activity, arrival, fund)
    db.flush()
    return fund


def _auto_settle(db: Session, activity: CorpActivity, arrival: CorpEnterpriseArrival,
                 fund: Fund) -> list[CorpSettlement]:
    """到账受限基金按获配 seq 顺序 FIFO 兑现仍有未覆盖额的有效获配。"""
    cash = arrival.notified_amount_cents
    awards = list(db.scalars(select(CorpAward).where(
        CorpAward.activity_id == activity.id,
        CorpAward.status == "effective").order_by(CorpAward.seq, CorpAward.id)))
    settlements = []
    for aw in awards:
        if cash <= 0:
            break
        outstanding = max(0, aw.effective_cents - aw.settled_cents)
        take = min(cash, outstanding)
        if take <= 0:
            continue
        s = CorpSettlement(award_id=aw.id, fund_id=fund.id, arrival_id=arrival.id,
                           amount_cents=take, event_date=sim_today(db))
        db.add(s)
        aw.settled_cents += take
        cash -= take
        settlements.append(s)
    write_log(db, None, "corp_settle", {
        "arrival_ref": arrival.external_ref, "fund_id": fund.id,
        "settled_lines": len(settlements), "unallocated_cash_cents": cash,
        "note": "结算归属只作来源追溯；基金余额仍由主任务资金流管理"})
    db.flush()
    return settlements


# ================================================================ 汇总视图
def award_cash_state(db: Session, award: CorpAward) -> dict:
    settlements = list(db.scalars(select(CorpSettlement).where(
        CorpSettlement.award_id == award.id).order_by(CorpSettlement.id)))
    used_map: dict[int, int] = {}
    for fid in {s.fund_id for s in settlements}:
        used_map.update(_settlement_used_map(db, fid))
    settled_live = sum(s.amount_cents - s.returned_cents for s in settlements)
    returned = sum(s.returned_cents for s in settlements)
    used = sum(used_map.get(s.id, 0) for s in settlements)
    return {
        "settled_cents": award.settled_cents,
        "settled_live_cents": settled_live,
        "returned_cents": returned,
        "used_cents": used,
        "unused_settled_cents": max(0, settled_live - used),
        "settlements": [{
            "id": s.id, "fund_id": s.fund_id, "arrival_id": s.arrival_id,
            "amount_cents": s.amount_cents, "returned_cents": s.returned_cents,
            "used_cents": used_map.get(s.id, 0),
        } for s in settlements],
    }


def activity_stats(db: Session, a: CorpActivity) -> dict:
    roster_rows = list(db.scalars(select(CorpRosterRelationship).where(
        CorpRosterRelationship.activity_id == a.id)))
    roster_persons = {r.person_key for r in roster_rows if r.status == "active" and r.verified_date}
    reqs = list(db.scalars(select(CorpQualificationRequest).where(
        CorpQualificationRequest.activity_id == a.id)))
    evidences = list(db.scalars(select(CorpQualificationEvidence).where(
        CorpQualificationEvidence.activity_id == a.id)))
    consents = list(db.scalars(select(CorpConsent).where(
        CorpConsent.activity_id == a.id)))
    donations = list(db.scalars(select(CorpDonation).where(
        CorpDonation.activity_id == a.id)))
    awards = list(db.scalars(select(CorpAward).where(
        CorpAward.activity_id == a.id)))
    commitments = list(db.scalars(select(CorpEnterpriseCommitment).where(
        CorpEnterpriseCommitment.activity_id == a.id)))
    arrivals = list(db.scalars(select(CorpEnterpriseArrival).where(
        CorpEnterpriseArrival.activity_id == a.id)))
    funds = list(db.scalars(select(Fund).where(
        Fund.corp_activity_id == a.id)))
    cases = list(db.scalars(select(CorpAdjustmentCase).where(
        CorpAdjustmentCase.activity_id == a.id)))
    return {
        "id": a.id, "activity_no": a.activity_no, "name": a.name,
        "enterprise_id": a.enterprise_id, "project_id": a.project_id,
        "protocol": a.protocol, "status": a.status,
        "allowed_purpose_codes": a.allowed_purposes,
        "ratio": f"{a.ratio_num}:{a.ratio_den}",
        "ratio_num": a.ratio_num, "ratio_den": a.ratio_den,
        "per_person_cap_cents": a.per_person_cap_cents,
        "total_cap_cents": a.total_cap_cents,
        "start_date": a.start_date.isoformat(), "deadline_date": a.deadline_date.isoformat(),
        "roster_verified_date": a.roster_verified_date.isoformat() if a.roster_verified_date else None,
        "closed_date": a.closed_date.isoformat() if a.closed_date else None,
        "quota_used_cents": a.quota_used_cents,
        "quota_remaining_cents": max(0, a.total_cap_cents - a.quota_used_cents),
        # 隐私/工作量如实计数：
        "roster_relationship_rows": len(roster_rows),
        "roster_persons_held": len(roster_persons),
        "assertion_request_count": len(reqs),
        "assertion_pending_count": sum(1 for r in reqs if r.status in ("requested", "unknown")),
        "assertion_replied_count": sum(1 for r in reqs if r.status in ("replied_qualified", "replied_not")),
        "evidence_count": len(evidences),
        "consent_granted_count": sum(1 for c in consents if c.status == "granted"),
        "consent_withdrawn_count": sum(1 for c in consents if c.status == "withdrawn"),
        "donation_count": len(donations),
        "net_principal_total_cents": sum(d.net_cents for d in donations),
        "award_count": len(awards),
        "award_granted_total_cents": sum(x.granted_cents for x in awards),
        "award_effective_total_cents": sum(x.effective_cents for x in awards),
        "commitment_total_cents": sum(c.amount_cents for c in commitments),
        "arrival_total_cents": sum(x.notified_amount_cents for x in arrivals if x.status == "verified"),
        "arrival_pending_count": sum(1 for x in arrivals if x.status == "pending"),
        "restricted_funds": [{
            "fund_id": f.id, "original_amount_cents": f.original_amount_cents,
            "usable_cents": f.usable_cents, "reserved_cents": f.reserved_cents,
            "paid_cents": f.paid_cents, "refunded_cents": f.refunded_cents,
        } for f in funds],
        "adjustment_case_count": len(cases),
        "adjustment_recover_cents": sum(c.recover_used_cents for c in cases),
    }


def donor_overview(db: Session, user: User) -> dict:
    bindings = list_bindings(db, user.id)
    binding_by_ent = {b.enterprise_id: b for b in bindings}
    activities = list(db.scalars(select(CorpActivity).order_by(CorpActivity.id)))
    my_activities = []
    for a in activities:
        b = binding_by_ent.get(a.enterprise_id)
        if b is None:
            continue
        consent = get_consent(db, a.id, user.id)
        participation = db.scalar(select(CorpParticipation).where(
            CorpParticipation.activity_id == a.id,
            CorpParticipation.donor_user_id == user.id))
        donations = list(db.scalars(select(CorpDonation).where(
            CorpDonation.activity_id == a.id,
            CorpDonation.person_key == b.person_key).order_by(CorpDonation.id)))
        state = db.scalar(select(CorpPersonMatchState).where(
            CorpPersonMatchState.activity_id == a.id,
            CorpPersonMatchState.person_key == b.person_key))
        awards = list(db.scalars(select(CorpAward).where(
            CorpAward.activity_id == a.id,
            CorpAward.person_key == b.person_key).order_by(CorpAward.seq)))
        reqs = list(db.scalars(select(CorpQualificationRequest).where(
            CorpQualificationRequest.activity_id == a.id,
            CorpQualificationRequest.person_key == b.person_key).order_by(CorpQualificationRequest.id)))
        my_activities.append({
            "activity": activity_stats(db, a),
            "person_key": b.person_key, "claimed_name": b.claimed_name or user.display_name,
            "consent": None if consent is None else {
                "status": consent.status,
                "evidence_no": consent.consent_evidence_no,
                "granted_date": consent.granted_date.isoformat(),
                "withdrawn_date": consent.withdrawn_date.isoformat() if consent.withdrawn_date else None,
                "scope_text": consent.scope_text},
            "participated": participation is not None,
            "donations": [{
                "id": d.id, "external_ref": d.external_ref, "donation_date": d.donation_date.isoformat(),
                "principal_cents": d.principal_cents, "refunded_cents": d.refunded_cents,
                "net_cents": d.net_cents, "qual_status": d.qual_status,
                "evidence_no": (db.get(CorpQualificationEvidence, d.evidence_id).evidence_no
                                 if d.evidence_id else None),
            } for d in donations],
            "requests": [{
                "request_evidence_no": r.request_evidence_no, "donation_date": r.donation_date.isoformat(),
                "status": r.status, "attempt": r.attempt,
                "created_date": r.created_date.isoformat()} for r in reqs],
            "state": None if state is None else {
                "net_principal_cents": state.net_principal_cents,
                "qualified_principal_cents": state.qualified_principal_cents,
                "due_total_cents": state.due_total_cents,
                "awarded_effective_cents": state.awarded_effective_cents,
                "unmet_cents": state.unmet_cents},
            "awards": [{
                "id": aw.id, "award_no": aw.award_no, "seq": aw.seq,
                "granted_cents": aw.granted_cents, "revoked_cents": aw.revoked_cents,
                "effective_cents": aw.effective_cents, "status": aw.status,
                "created_date": aw.created_date.isoformat(),
                "cash": award_cash_state(db, aw),
                "computation": aw.computation,
            } for aw in awards],
        })
    return {"me": {"id": user.id, "display_name": user.display_name},
            "sim_today": sim_today(db).isoformat(),
            "bindings": [{"enterprise_id": b.enterprise_id, "person_key": b.person_key,
                          "claimed_name": b.claimed_name} for b in bindings],
            "verified_funds": donor_verified_funds(db, user),
            "activities": my_activities}


def reviewer_evidence_list(db: Session) -> list[dict]:
    evs = list(db.scalars(select(CorpQualificationEvidence).order_by(CorpQualificationEvidence.id.desc())))
    out = []
    for ev in evs:
        out.append({
            "id": ev.id, "evidence_no": ev.evidence_no,
            "request_evidence_no": ev.request_evidence_no,
            "corp_evidence_no": ev.corp_evidence_no,
            "activity_no": ev.activity_no, "protocol": ev.protocol,
            "person_key": ev.person_key, "person_name_masked": ev.person_name_masked,
            "donation_date": ev.donation_date.isoformat(), "verdict": ev.verdict,
            "determined_date": ev.determined_date.isoformat(),
            "basis": ev.basis,
            "superseded_by_id": ev.superseded_by_id,
            "correction_case_id": ev.correction_case_id,
        })
    return out


def evidence_explain(db: Session, evidence_id: int) -> dict:
    ev = db.get(CorpQualificationEvidence, evidence_id)
    if ev is None:
        raise BizError("证据不存在")
    req = db.scalar(select(CorpQualificationRequest).where(
        CorpQualificationRequest.request_evidence_no == ev.request_evidence_no)) \
        if ev.request_evidence_no else None
    donations = list(db.scalars(select(CorpDonation).where(
        CorpDonation.evidence_id == ev.id)))
    awards = list(db.scalars(select(CorpAward).where(
        CorpAward.activity_id == ev.activity_id,
        CorpAward.person_key == ev.person_key).order_by(CorpAward.seq)))
    # 解释文案（核查员视角：只讲证据链与判定规则，不展示身份证号/完整劳动关系明细）
    b = ev.basis
    if ev.verdict == "qualified":
        if ev.protocol == "roster":
            explanation = (
                f"名册证据 {ev.corp_evidence_no}（版本 {b.get('version')}）记载 "
                f"{ev.person_key} 在 {b.get('interval_from')} ~ "
                f"{b.get('interval_to') or '至今'} 期间在职；捐赠发生日 {ev.donation_date} "
                "落在该区间内，故按【捐赠发生时应在职】判定合格。平台未使用核查当天的在职状态。")
        else:
            explanation = (
                f"企业断言 {ev.corp_evidence_no} 应平台请求 {ev.request_evidence_no} 于 "
                f"{b.get('reply_date')} 回复（请求后等待 {b.get('waited_days')} 天）；"
                f"企业确认捐赠发生日 {ev.donation_date} 在职（employed_at_donation_date="
                f"{b.get('employed_at_donation_date')}），回传区间 {b.get('interval_from')} ~ "
                f"{b.get('interval_to') or '至今'} 覆盖该捐赠发生日；"
                f"“现在在职={b.get('current_employed_ignored')}”"
                "仅留档、未用于历史捐赠资格判定。")
    else:
        explanation = (
            f"证据 {ev.evidence_no} 判定不合格：{b.get('rule', '')}；"
            f"捐赠日 {ev.donation_date} 无覆盖的在职区间或企业断言为否。")
    return {
        "evidence": next((x for x in reviewer_evidence_list(db) if x["id"] == ev.id), None),
        "explanation": explanation,
        "chain": {
            "activity_no": ev.activity_no,
            "request_evidence_no": ev.request_evidence_no,
            "platform_evidence_no": ev.evidence_no,
            "enterprise_evidence_no": ev.corp_evidence_no,
            "person_key": ev.person_key,
            "donation_date": ev.donation_date.isoformat(),
            "protocol": ev.protocol,
        },
        "donations": [{"id": d.id, "external_ref": d.external_ref,
                       "amount_cents": d.principal_cents, "status": d.qual_status}
                      for d in donations],
        "awards": [{"award_no": a.award_no, "seq": a.seq,
                    "effective_cents": a.effective_cents, "status": a.status} for a in awards],
        "request": None if req is None else {
            "request_evidence_no": req.request_evidence_no, "status": req.status,
            "attempt": req.attempt, "created_date": req.created_date.isoformat()},
    }


def finance_overview(db: Session) -> dict:
    activities = list(db.scalars(select(CorpActivity).order_by(CorpActivity.id)))
    arrivals = list(db.scalars(select(CorpEnterpriseArrival).order_by(CorpEnterpriseArrival.id.desc())))
    commitments = list(db.scalars(select(CorpEnterpriseCommitment).order_by(
        CorpEnterpriseCommitment.id.desc())))
    awards = list(db.scalars(select(CorpAward).order_by(CorpAward.id.desc())))
    cases = list(db.scalars(select(CorpAdjustmentCase).order_by(CorpAdjustmentCase.id.desc())))
    lines = list(db.scalars(select(CorpAdjustmentLine).order_by(CorpAdjustmentLine.id.desc())))
    returns = list(db.scalars(select(CorpFundReturn).order_by(CorpFundReturn.id.desc())))
    refunds = list(db.scalars(select(CorpDonationRefund).order_by(CorpDonationRefund.id.desc())))
    donations = list(db.scalars(select(CorpDonation).order_by(CorpDonation.id.desc())))
    return {
        "sim_today": sim_today(db).isoformat(),
        "activities": [activity_stats(db, a) for a in activities],
        "donations": [{
            "id": d.id, "activity_id": d.activity_id, "person_key": d.person_key,
            "donor_user_id": d.donor_user_id, "external_ref": d.external_ref,
            "donation_date": d.donation_date.isoformat(),
            "principal_cents": d.principal_cents, "refunded_cents": d.refunded_cents,
            "net_cents": d.net_cents, "qual_status": d.qual_status,
            "fund_id": d.fund_id,
        } for d in donations],
        "commitments": [{
            "id": c.id, "commitment_no": c.commitment_no, "activity_id": c.activity_id,
            "amount_cents": c.amount_cents, "status": c.status, "note": c.note,
            "event_date": c.event_date.isoformat()} for c in commitments],
        "arrivals": [{
            "id": a.id, "arrival_no": a.arrival_no, "activity_id": a.activity_id,
            "external_ref": a.external_ref, "notified_amount_cents": a.notified_amount_cents,
            "notified_currency": a.notified_currency, "status": a.status,
            "reject_reason": a.reject_reason, "duplicated": a.duplicated,
            "arrived_at": a.arrived_at.isoformat(),
            "verified_date": a.verified_date.isoformat() if a.verified_date else None,
            "fund_id": a.fund_id} for a in arrivals],
        "awards": [{
            "id": aw.id, "award_no": aw.award_no, "activity_id": aw.activity_id,
            "person_key": aw.person_key, "seq": aw.seq,
            "granted_cents": aw.granted_cents, "revoked_cents": aw.revoked_cents,
            "effective_cents": aw.effective_cents, "settled_cents": aw.settled_cents,
            "status": aw.status, "created_date": aw.created_date.isoformat(),
            "cash": award_cash_state(db, aw), "computation": aw.computation,
        } for aw in awards],
        "cases": [{
            "id": c.id, "case_no": c.case_no, "activity_id": c.activity_id,
            "person_key": c.person_key, "kind": c.kind, "source_ref": c.source_ref,
            "reason": c.reason, "status": c.status,
            "total_reduce_cents": c.total_reduce_cents,
            "cancel_unfunded_cents": c.cancel_unfunded_cents,
            "return_unused_cents": c.return_unused_cents,
            "recover_used_cents": c.recover_used_cents,
            "event_date": c.event_date.isoformat()} for c in cases],
        "adjustment_lines": [{
            "id": l.id, "case_id": l.case_id, "award_id": l.award_id,
            "person_key": l.person_key, "reduce_cents": l.reduce_cents,
            "cancel_unfunded_cents": l.cancel_unfunded_cents,
            "return_unused_cents": l.return_unused_cents,
            "recover_used_cents": l.recover_used_cents,
            "recovery_status": l.recovery_status, "recovery_note": l.recovery_note,
            "detail": l.detail} for l in lines],
        "fund_returns": [{
            "id": r.id, "return_no": r.return_no, "fund_id": r.fund_id,
            "amount_cents": r.amount_cents, "reason": r.reason,
            "event_date": r.event_date.isoformat()} for r in returns],
        "donation_refunds": [{
            "id": r.id, "refund_no": r.refund_no, "donation_id": r.donation_id,
            "amount_cents": r.amount_cents, "reason": r.reason,
            "event_date": r.event_date.isoformat()} for r in refunds],
    }


def enterprise_console(db: Session) -> dict:
    """企业模拟端控制台数据：20 人员工目录（含完整证件号，仅企业端角色可见）、
    名册包/关系、断言箱、承诺与到账。"""
    enterprises = list(db.scalars(select(CorpEnterprise).order_by(CorpEnterprise.id)))
    employees = list(db.scalars(select(EntEmployee).order_by(EntEmployee.id)))
    intervals = list(db.scalars(select(EntEmploymentInterval).order_by(
        EntEmploymentInterval.id)))
    int_by_emp: dict[int, list] = {}
    for iv in intervals:
        int_by_emp.setdefault(iv.employee_id, []).append({
            "valid_from": iv.valid_from.isoformat(),
            "valid_to": iv.valid_to.isoformat() if iv.valid_to else None,
            "evidence_no": iv.source_evidence_no})
    assertions = list(db.scalars(select(EntAssertion).order_by(EntAssertion.id.desc())))
    packages = list(db.scalars(select(EntRosterPackage).order_by(EntRosterPackage.id.desc())))
    roster_rels = list(db.scalars(select(CorpRosterRelationship).order_by(
        CorpRosterRelationship.activity_id, CorpRosterRelationship.person_key,
        CorpRosterRelationship.version.desc())))
    return {
        "sim_today": sim_today(db).isoformat(),
        "enterprises": [{"id": e.id, "code": e.code, "name": e.name} for e in enterprises],
        "employees": [{
            "id": e.id, "enterprise_id": e.enterprise_id, "person_key": e.person_key,
            "name": e.name, "id_number": e.id_number, "note": e.note,
            "intervals": int_by_emp.get(e.id, [])} for e in employees],
        "roster_packages": [{
            "id": p.id, "activity_id": p.activity_id, "evidence_no": p.evidence_no,
            "version": p.version, "entry_count": p.entry_count,
            "submitted_date": p.submitted_date.isoformat(), "note": p.note}
            for p in packages],
        "roster_relationships": [{
            "id": r.id, "activity_id": r.activity_id, "person_key": r.person_key,
            "person_name": r.person_name, "id_number_masked": r.id_number_masked,
            "evidence_no": r.evidence_no, "version": r.version,
            "valid_from": r.valid_from.isoformat(),
            "valid_to": r.valid_to.isoformat() if r.valid_to else None,
            "status": r.status,
            "received_date": r.received_date.isoformat(),
            "verified_date": r.verified_date.isoformat() if r.verified_date else None,
        } for r in roster_rels],
        "assertions": [{
            "id": a.id, "assertion_no": a.assertion_no, "request_id": a.request_id,
            "activity_no": a.activity_no, "person_key": a.person_key,
            "person_name": a.person_name, "donation_date": a.donation_date.isoformat(),
            "requested_date": a.requested_date.isoformat(), "due_date": a.due_date.isoformat(),
            "preset_outcome": a.preset_outcome, "employed_at_date": a.employed_at_date,
            "current_employed": a.current_employed,
            "interval_from": a.interval_from.isoformat() if a.interval_from else None,
            "interval_to": a.interval_to.isoformat() if a.interval_to else None,
            "delivered": a.delivered,
            "delivered_date": a.delivered_date.isoformat() if a.delivered_date else None,
            "reply_note": a.reply_note,
        } for a in assertions],
        "commitments": [{
            "id": c.id, "commitment_no": c.commitment_no, "activity_id": c.activity_id,
            "amount_cents": c.amount_cents, "status": c.status, "note": c.note,
            "event_date": c.event_date.isoformat()}
            for c in list(db.scalars(select(CorpEnterpriseCommitment).order_by(
                CorpEnterpriseCommitment.id.desc())))],
        "arrivals": [{
            "id": a.id, "arrival_no": a.arrival_no, "activity_id": a.activity_id,
            "external_ref": a.external_ref, "notified_amount_cents": a.notified_amount_cents,
            "notified_currency": a.notified_currency, "status": a.status,
            "duplicated": a.duplicated, "arrived_at": a.arrived_at.isoformat(),
            "verified_date": a.verified_date.isoformat() if a.verified_date else None,
            "fund_id": a.fund_id}
            for a in list(db.scalars(select(CorpEnterpriseArrival).order_by(
                CorpEnterpriseArrival.id.desc())))],
    }
