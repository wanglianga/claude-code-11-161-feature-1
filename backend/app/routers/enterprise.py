"""企业活动与资格接口模拟端（/api/enterprise）。

这是题目要求交付的“企业侧接口模拟”，在同一演练进程内以独立角色暴露：
- enterprise_hr（企业人力资源模拟端）：员工目录、完整名册包上传与更正、
  逐笔资格断言收件箱、预置回复结果、按模拟时钟交付到期断言；
- enterprise_finance（企业财务模拟端）：企业配捐付款承诺登记、企业到账通知；
- admin 可代行全部企业端操作。

平台侧通过 app.corp_services 的适配函数以进程内调用方式使用这些“接口”，
所有往来都落证据号（REQ-EV / ASSERT-EV / ROSTER 证据号），可逐链追溯。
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
from ..models import CorpActivity, EntAssertion, User
from ..services import BizError

router = APIRouter(prefix="/api/enterprise", tags=["enterprise-mock"])


def _biz(e: BizError) -> HTTPException:
    return HTTPException(409, e.message)


class RosterEntryIn(BaseModel):
    person_key: str
    name: str
    id_number: str = ""
    valid_from: dt.date
    valid_to: dt.date | None = None


class RosterUploadIn(BaseModel):
    activity_id: int
    evidence_no: str | None = None
    note: str = ""
    entries: list[RosterEntryIn] = Field(min_length=1)


class RosterCorrectionIn(BaseModel):
    activity_id: int
    person_key: str
    valid_from: dt.date
    valid_to: dt.date | None = None
    reason: str = ""


class AssertionPresetIn(BaseModel):
    outcome: str  # qualified / not_qualified / unknown
    employed_at_date: bool | None = None
    current_employed: bool | None = None
    interval_from: dt.date | None = None
    interval_to: dt.date | None = None
    note: str = ""


class AssertionCorrectIn(BaseModel):
    outcome: str  # qualified / not_qualified / unknown
    reason: str = ""
    interval_from: dt.date | None = None
    interval_to: dt.date | None = None
    employed_at_date: bool | None = None


class CommitmentIn(BaseModel):
    activity_id: int
    amount_cents: int = Field(gt=0)
    note: str = ""
    commitment_no: str | None = None


class ArrivalIn(BaseModel):
    activity_id: int
    external_ref: str
    amount_cents: int = Field(gt=0)
    currency: str = "CNY"
    arrived_at: dt.date
    commitment_id: int | None = None


@router.get("/console")
def console(db: Session = Depends(get_db), user: User = Depends(current_user)):
    require_roles(user, ("enterprise_hr", "enterprise_finance", "admin"))
    return cs.enterprise_console(db)


# ------------------------------------------------------------ 名册协议
@router.post("/roster/upload")
def roster_upload(body: RosterUploadIn, db: Session = Depends(get_db),
                  user: User = Depends(current_user)):
    require_roles(user, ("enterprise_hr", "admin"))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        pkg = cs.submit_roster_package(
            db, a, [e.model_dump(mode="json") for e in body.entries],
            evidence_no=body.evidence_no, actor=user, note=body.note)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"package_id": pkg.id, "evidence_no": pkg.evidence_no,
            "entry_count": pkg.entry_count,
            "hint": "名册已提交平台，需平台财务核验后本地可查；平台仅保存脱敏证件号"}


@router.post("/roster/correction")
def roster_correction(body: RosterCorrectionIn, db: Session = Depends(get_db),
                      user: User = Depends(current_user)):
    require_roles(user, ("enterprise_hr", "admin"))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        result = cs.submit_roster_correction(
            db, a, body.person_key, body.valid_from, body.valid_to,
            body.reason or "企业名册更正", user)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return result


# ------------------------------------------------------------ 断言协议
@router.post("/assertions/{assertion_id}/preset")
def assertion_preset(assertion_id: int, body: AssertionPresetIn,
                    db: Session = Depends(get_db), user: User = Depends(current_user)):
    """HR 为某笔断言预置/修改模拟回复（演练脚本用；真实接口由企业系统生成）。"""
    require_roles(user, ("enterprise_hr", "admin"))
    if body.outcome not in ("qualified", "not_qualified", "unknown"):
        raise HTTPException(422, "预置结果只能是 qualified / not_qualified / unknown")
    asr = db.get(EntAssertion, assertion_id)
    if asr is None:
        raise HTTPException(404, "断言不存在")
    if asr.delivered:
        raise HTTPException(409, "该断言已交付，不能改预置；企业更正请走更正流程")
    asr.preset_outcome = body.outcome
    if body.employed_at_date is not None:
        asr.employed_at_date = body.employed_at_date
    if body.current_employed is not None:
        asr.current_employed = body.current_employed
    if body.interval_from is not None:
        asr.interval_from = body.interval_from
    if body.interval_to is not None:
        asr.interval_to = body.interval_to
    if body.note:
        asr.reply_note = body.note
    from ..services import write_log
    write_log(db, user.id, "corp_assertion_preset", {
        "assertion_no": asr.assertion_no, "outcome": body.outcome})
    db.commit()
    return {"id": asr.id, "assertion_no": asr.assertion_no,
            "preset_outcome": asr.preset_outcome, "due_date": asr.due_date.isoformat()}


@router.post("/assertions/sweep")
def assertions_sweep(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """交付所有已到回复日（模拟时钟）的断言；平台即时落证据并核定获配。"""
    require_roles(user, ("enterprise_hr", "admin"))
    delivered = cs.deliver_due_assertions(db, actor=user)
    db.commit()
    return {"delivered": delivered, "count": len(delivered),
            "sim_today": cs.sim_today(db).isoformat()}


@router.post("/assertions/{assertion_id}/correct")
def assertion_correct(assertion_id: int, body: AssertionCorrectIn,
                      db: Session = Depends(get_db), user: User = Depends(current_user)):
    """企业纠正已交付断言：新证据+重判+受影响获配案件（旧依据保留）。"""
    require_roles(user, ("enterprise_hr", "admin"))
    try:
        result = cs.correct_assertion(
            db, assertion_id, body.outcome, reason=body.reason or "企业断言纠正",
            actor=user, interval_from=body.interval_from, interval_to=body.interval_to,
            employed_at_date=body.employed_at_date)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return result


# ------------------------------------------------------------ 企业资金
@router.post("/commitments")
def commitment(body: CommitmentIn, db: Session = Depends(get_db),
               user: User = Depends(current_user)):
    require_roles(user, ("enterprise_finance", "admin"))
    a = db.get(CorpActivity, body.activity_id)
    if a is None:
        raise HTTPException(404, "配捐活动不存在")
    try:
        c = cs.register_commitment(
            db, a, body.amount_cents, body.note, user, body.commitment_no)
        db.commit()
    except BizError as e:
        db.rollback()
        raise _biz(e)
    return {"id": c.id, "commitment_no": c.commitment_no,
            "amount_cents": c.amount_cents, "status": c.status,
            "note": "付款承诺已登记：不形成平台余额，正式获配与实际到账分别记账"}


@router.post("/arrivals")
def arrival(body: ArrivalIn, db: Session = Depends(get_db),
            user: User = Depends(current_user)):
    require_roles(user, ("enterprise_finance", "admin"))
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
    return {"id": ar.id, "arrival_no": ar.arrival_no,
            "external_ref": ar.external_ref, "status": ar.status,
            "duplicated": ar.duplicated,
            "hint": "到账通知已提交平台财务核实；重复流水号幂等只计一笔"}
