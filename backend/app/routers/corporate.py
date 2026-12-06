"""平台侧企业配捐 API（/api/corp）。

角色边界：
- 捐方（donor）：本人同意/撤回、报名、本人配捐与获配查询；只能看本人绑定自然人的数据，
  不能按姓名搜索他人、看不到身份证号与他人劳动关系细节。
- 核查员（reviewer）：证据解释与证据链（脱敏，无身份证号/完整人事明细）。
- 财务/管理员（finance/admin）：活动管理、模拟时钟、企业到账核实、原捐退款、
  名册核验、调整追回登记、全量配捐台账与一键演练。
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import corp_services as cs
from ..database import get_db
from ..deps import current_user, require_roles
from ..models import CorpActivity, User
from ..services import BizError

router = APIRouter(prefix="/api/corp", tags=["corporate-match"])


def _biz(e: BizError) -> HTTPException:
    return HTTPException(409, e.message)


# ---------------------------------------------------------------- 请求模型
class ClockAdvanceIn(BaseModel):
    days: int = Field(ge=0, le=30)


class ClockSetIn(BaseModel):
    today: dt.date


class ActivityCreateIn(BaseModel):
    activity_no: str
    enterprise_code: str = "ENT-XL"
    project_id: int = 1
    name: str
    allowed_purpose_codes: list[str] = Field(min_length=1)
    ratio_num: int = 1
    ratio_den: int = 1
    per_person_cap_cents: int = Field(gt=0)
    total_cap_cents: int = Field(gt=0)
    protocol: str = "assertion"   # assertion / roster
    start_date: dt.date
    deadline_date: dt.date
    remark: str = ""


class ConsentIn(BaseModel):
    activity_id: int
    granted: bool = True
    scope_text: str | None = None


class ActivityIdIn(BaseModel):
    activity_id: int


class IntakeIn(BaseModel):
    activity_id: int
    fund_id: int


class CheckIn(BaseModel):
    activity_id: int | None = None


class ArrivalReportIn(BaseModel):
    activity_id: int
    external_ref: str
    amount_cents: int = Field(gt=0)
    currency: str = "CNY"
    arrived_at: dt.date
    commitment_id: int | None = None


class CommitmentIn(BaseModel):
    activity_id: int
    amount_cents: int = Field(gt=0)
    note: str = ""
    commitment_no: str | None = None


class DonationRefundIn(BaseModel):
    amount_cents: int = Field(gt=0)
    reason: str = ""


class RecoveryResolveIn(BaseModel):
    note: str = ""


# ---------------------------------------------------------------- 时钟与活动
@router.get("/clock")
def get_clock(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"today": cs.sim_today(db).isoformat(),
            "day_index": (cs.sim_today(db) - dt.date(2026, 3, 1)).days + 1}


@router.post("/clock/advance")
def advance_clock(body: ClockAdvanceIn, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    day = cs.advance_clock(db, body.days)
    db.commit()
    return {"today": day.isoformat(),
            "day_index": (day - dt.date(2026, 3, 1)).days + 1}


@router.post("/clock/set")
def set_clock(body: ClockSetIn, db: Session = Depends(get_db),
              user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    day = cs.set_clock(db, body.today)
    db.commit()
    return {"today": day.isoformat()}


@router.get("/activities")
def list_activities(db: Session = Depends(get_db), user: User = Depends(current_user)):
    activities = list(db.scalars(select(CorpActivity).order_by(CorpActivity.id)))
    return [cs.activity_stats(db, a) for a in activities]


@router.post("/activities")
def create_activity(body: ActivityCreateIn, db: Session = Depends(get_db),
                    user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    try:
        a = cs.create_activity(
            db, activity_no=body.activity_no, enterprise_code=body.enterprise_code,
            project_id=body.project_id, name=body.name,
            allowed_purposes=body.allowed_purpose_codes, ratio_num=body.ratio_num,
            ratio_den=body.ratio_den, per_person_cap_cents=body.per_person_cap_cents,
            total_cap_cents=body.total_cap_cents, protocol=body.protocol,
            start_date=body.start_date, deadline_date=body.deadline_date,
            actor=user, remark=body.remark)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return cs.activity_stats(db, a)


@router.post("/activities/{activity_id}/close")
def close_activity(activity_id: int, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    a = db.get(CorpActivity, activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        cs.close_activity(db, a, user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return cs.activity_stats(db, a)


@router.post("/roster/{activity_id}/verify")
def verify_roster(activity_id: int, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    """平台核验企业名册包（人数/证据/区间）后本地可查。"""
    require_roles(user, ("finance", "admin"))
    a = db.get(CorpActivity, activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        count = cs.verify_roster_package(db, a, user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"activity_id": activity_id, "verified_rows": count,
            "stats": cs.activity_stats(db, a)}


@router.post("/recalculate")
def recalculate_all(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """财务手动重新核定：推动所有有原捐的自然人流程并补配剩余额度（幂等）。"""
    require_roles(user, ("finance", "admin"))
    from ..models import CorpDonation
    activities = list(db.scalars(select(CorpActivity).order_by(CorpActivity.id)))
    report = []
    for a in activities:
        keys = {d.person_key for d in db.scalars(
            select(CorpDonation).where(CorpDonation.activity_id == a.id)).all()}
        for pk in sorted(keys):
            cs.process_person(db, a, pk)
        swept = cs.sweep_unmet(db, a)
        report.append({"activity_no": a.activity_no, "persons": len(keys),
                       "swept": swept, "stats": cs.activity_stats(db, a)})
    db.commit()
    return {"report": report}


# ---------------------------------------------------------------- 捐方端
@router.get("/donor/overview")
def donor_overview(db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_roles(user, ("donor",))
    return cs.donor_overview(db, user)


@router.get("/donor/funds")
def donor_funds(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """捐方名下已核实个人原捐基金（用于显式计入配捐活动）。"""
    require_roles(user, ("donor",))
    return cs.donor_verified_funds(db, user)


@router.post("/donor/intake")
def donor_intake(body: IntakeIn, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    """把一笔已核实原捐基金显式计入某企业活动（须先有本活动明示同意），随即推动资格。"""
    require_roles(user, ("donor",))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        d = cs.intake_fund_to_activity(db, a, user, body.fund_id)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"donation_id": d.id, "external_ref": d.external_ref,
            "person_key": d.person_key, "qual_status": d.qual_status,
            "overview": cs.donor_overview(db, user)}


@router.post("/donor/consent")
def donor_consent(body: ConsentIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    require_roles(user, ("donor",))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        c = cs.grant_consent(db, a, user, body.granted, body.scope_text)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"status": c.status, "consent_evidence_no": c.consent_evidence_no,
            "withdrawn_date": c.withdrawn_date.isoformat() if c.withdrawn_date else None,
            "overview": cs.donor_overview(db, user)}


@router.post("/donor/join")
def donor_join(body: ActivityIdIn, db: Session = Depends(get_db),
               user: User = Depends(current_user)):
    require_roles(user, ("donor",))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        p = cs.join_activity(db, a, user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"participation_id": p.id, "joined_date": p.joined_date.isoformat()}


@router.post("/donor/check")
def donor_check(body: CheckIn, db: Session = Depends(get_db),
                user: User = Depends(current_user)):
    """捐方主动申请/刷新资格核验（须已有明示同意；断言路线会向企业发请求）。"""
    require_roles(user, ("donor",))
    try:
        if body.activity_id is not None:
            a = db.get(CorpActivity, body.activity_id)
            if a is None:
                raise BizError("配捐活动不存在")
            bindings = cs.list_bindings(db, user.id)
            out = [cs.process_person(db, a, b.person_key) for b in bindings
                   if b.enterprise_id == a.enterprise_id]
        else:
            out = cs.process_user(db, user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"results": out, "overview": cs.donor_overview(db, user)}


@router.post("/donor/requery")
def donor_requery(body: ActivityIdIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    require_roles(user, ("donor",))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        r = cs.requery_unknown(db, user, a)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return r


# ---------------------------------------------------------------- 核查员证据解释
@router.get("/review/evidence")
def review_evidence(db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_roles(user, ("reviewer", "finance", "admin"))
    return cs.reviewer_evidence_list(db)


@router.get("/review/evidence/{evidence_id}/explain")
def review_evidence_explain(evidence_id: int, db: Session = Depends(get_db),
                            user: User = Depends(current_user)):
    require_roles(user, ("reviewer", "finance", "admin"))
    try:
        return cs.evidence_explain(db, evidence_id)
    except BizError as e:
        raise _biz(e)


@router.get("/review/cases")
def review_cases(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """核查员只读：调整/纠正案件与受影响获配清单（证据解释之外的来源链）。"""
    require_roles(user, ("reviewer", "finance", "admin"))
    ov = cs.finance_overview(db)
    return {"cases": ov["cases"], "adjustment_lines": ov["adjustment_lines"]}


# ---------------------------------------------------------------- 财务配捐实到页
@router.get("/finance/overview")
def finance_overview(db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    return cs.finance_overview(db)


@router.post("/commitments")
def register_commitment(body: CommitmentIn, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    """平台财务侧登记企业付款承诺（企业财务模拟端也可经 /api/enterprise/commitments）。"""
    require_roles(user, ("finance", "admin"))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        c = cs.register_commitment(db, a, body.amount_cents, body.note, user,
                                   body.commitment_no)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"id": c.id, "commitment_no": c.commitment_no,
            "amount_cents": c.amount_cents, "status": c.status}


@router.post("/arrivals/report")
def report_corp_arrival(body: ArrivalReportIn, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    """财务端代登记企业到账通知（企业财务模拟端也可经 /api/enterprise/arrivals 登记）。"""
    require_roles(user, ("finance", "admin"))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        ar = cs.report_enterprise_arrival(
            db, a, external_ref=body.external_ref, amount_cents=body.amount_cents,
            currency=body.currency, arrived_at=body.arrived_at,
            commitment_id=body.commitment_id, actor=user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"id": ar.id, "external_ref": ar.external_ref, "status": ar.status,
            "duplicated": ar.duplicated}


@router.post("/arrivals/{arrival_id}/verify")
def verify_corp_arrival(arrival_id: int, db: Session = Depends(get_db),
                        user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    from ..models import CorpEnterpriseArrival
    ar = db.get(CorpEnterpriseArrival, arrival_id)
    if ar is None:
        raise HTTPException(404, "企业到账通知不存在")
    try:
        fund = cs.verify_enterprise_arrival(db, ar, user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"arrival_id": ar.id, "status": ar.status, "fund_id": fund.id,
            "fund_kind": fund.fund_kind}


@router.post("/donations/{donation_id}/refund")
def refund_donation(donation_id: int, body: DonationRefundIn,
                    db: Session = Depends(get_db), user: User = Depends(current_user)):
    """原捐退款：减少净合格本金并重算应配，生成调整案件与三类处置。"""
    require_roles(user, ("finance", "admin"))
    try:
        r = cs.refund_original_donation(
            db, donation_id, body.amount_cents, body.reason, user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"refund_no": r.refund_no, "amount_cents": r.amount_cents,
            "overview": cs.finance_overview(db)}


@router.post("/adjustment-lines/{line_id}/recover")
def resolve_recovery(line_id: int, body: RecoveryResolveIn,
                     db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    try:
        line = cs.resolve_recovery_line(db, line_id, body.note or "人工追回已到账（演练登记）", user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"line_id": line.id, "recovery_status": line.recovery_status}


# ---------------------------------------------------------------- 一键演练脚本
@router.post("/demo/script")
def run_demo_script(db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_roles(user, ("finance", "admin"))
    from ..corp_demo import run_full_demo
    try:
        result = run_full_demo(db, user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    except Exception as e:  # 演练脚本失败时回滚并返回明确错误，便于自测定位
        db.rollback()
        raise HTTPException(500, f"演练脚本执行失败：{type(e).__name__}: {e}")
    return result
