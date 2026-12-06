"""企业员工配捐迭代的端到端业务测试（通过 FastAPI TestClient 演练全部规定场景）。

运行：cd backend && .venv/bin/python -m pytest tests/test_corporate.py -q
每个测试由 autouse fixture 重置到同一份种子基线（20 员工 / 3 活动 / 9 员工账号）。
金额一律整数分；模拟时钟从 2026-03-01（第 1 日）开始，用 /api/corp/clock 推进。
"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.NamedTemporaryFile(suffix=".corp.db", delete=False)
_tmp.close()
os.environ["GRANT_DB_PATH"] = _tmp.name

from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import reset_database  # noqa: E402

client = TestClient(app)

# 种子身份 ID（reset 后顺序固定）
DONOR_A = 1
OWNER, REVIEWER, FINANCE, BANK, ADMIN = 3, 4, 5, 6, 7
CHEN, LIN, ZHAO, LIN_ALT = 8, 9, 10, 11
HR, CORP_FIN = 12, 13
LI, ZHANG, WU, ZHOU, ZHENG = 14, 15, 16, 17, 18
MAIN, ROSTER, EDGE = 1, 2, 3
DAY1, DAY2, DAY3 = "2026-03-01", "2026-03-02", "2026-03-03"


@pytest.fixture(autouse=True)
def reset():
    db = SessionLocal()
    reset_database(db)
    db.close()
    yield


def h(uid: int) -> dict:
    return {"X-User-Id": str(uid)}


def ok(r, msg: str = ""):
    assert r.status_code == 200, f"{msg}: {r.status_code} {r.text}"
    return r.json()


def advance(days: int, uid: int = FINANCE) -> str:
    return ok(client.post("/api/corp/clock/advance", headers=h(uid), json={"days": days}))["today"]


def set_clock(day: str, uid: int = FINANCE):
    return ok(client.post("/api/corp/clock/set", headers=h(uid), json={"today": day}))["today"]


def consent(uid: int, activity_id: int, granted: bool = True):
    return ok(client.post("/api/corp/donor/consent", headers=h(uid), json={
        "activity_id": activity_id, "granted": granted}))


def donate_verify_intake(uid: int, activity_id: int, amount: int, ref: str,
                         arrived: str = DAY1, purposes=None) -> dict:
    """员工捐方走主任务承诺/到账/财务核实，再显式计入企业活动。"""
    r = client.post("/api/donor/commitments", headers=h(uid), json={
        "project_id": 1, "amount_cents": amount, "currency": "CNY",
        "purpose_codes": purposes or ["meal"],
        "valid_from": "2026-01-01", "valid_to": "2026-12-31", "note": ref})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    r = client.post("/api/donor/arrivals", headers=h(uid), json={
        "commitment_id": cid, "external_ref": ref,
        "notified_amount_cents": amount, "notified_currency": "CNY", "arrived_at": arrived})
    assert r.status_code == 200, r.text
    nid = r.json()["id"]
    r = client.post(f"/api/finance/arrivals/{nid}/verify", headers=h(FINANCE))
    assert r.status_code == 200, r.text
    fund_id = r.json()["fund_id"]
    r = client.post("/api/corp/donor/intake", headers=h(uid),
                    json={"activity_id": activity_id, "fund_id": fund_id})
    assert r.status_code == 200, r.text
    return {"fund_id": fund_id, "intake": r.json()}


def stats(activity_id: int) -> dict:
    rows = ok(client.get("/api/corp/activities", headers=h(FINANCE)))
    return next(a for a in rows if a["id"] == activity_id)


def fin_overview() -> dict:
    return ok(client.get("/api/corp/finance/overview", headers=h(FINANCE)))


def sweep(uid: int = HR) -> list:
    return ok(client.post("/api/enterprise/assertions/sweep", headers=h(uid)))["delivered"]


def hr_console() -> dict:
    return ok(client.get("/api/enterprise/console", headers=h(HR)))


def donor_overview(uid: int) -> dict:
    return ok(client.get("/api/corp/donor/overview", headers=h(uid)))


def pay_corp_fund(fund_id: int, amount: int, service_date: str = DAY3):
    eid = ok(client.post("/api/expenses", headers=h(OWNER), json={
        "project_id": 1, "purpose_code": "meal", "reason": f"配捐基金支付 {fund_id}",
        "service_date": service_date, "payee": "山乡食堂", "amount_cents": amount}))["id"]
    ok(client.post("/api/expenses/review", headers=h(REVIEWER), json={
        "expense_id": eid, "approved": True, "approved_amount_cents": amount,
        "public": True, "review_note": "测试批准"}))
    p = ok(client.post("/api/finance/payments", headers=h(FINANCE), json={
        "expense_id": eid, "sim_outcome": "success",
        "shares": [{"fund_id": fund_id, "amount_cents": amount}]}))
    pno = p["payment_no"]
    polled = ok(client.post("/api/finance/payments/poll", headers=h(FINANCE),
                            json={"payment_no": pno}))
    assert polled["status"] == "success", polled
    return eid, pno


def create_roster_activity(no: str, total_cap: int, person_cap: int,
                            ratio_num: int = 1, ratio_den: int = 1,
                            deadline: str = "2026-03-31") -> int:
    r = client.post("/api/corp/activities", headers=h(FINANCE), json={
        "activity_no": no, "enterprise_code": "ENT-XL", "project_id": 1,
        "name": no, "allowed_purpose_codes": ["meal"],
        "ratio_num": ratio_num, "ratio_den": ratio_den,
        "per_person_cap_cents": person_cap, "total_cap_cents": total_cap,
        "protocol": "roster", "start_date": DAY1, "deadline_date": deadline})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def upload_and_verify_roster(activity_id: int, entries: list[dict]):
    r = client.post("/api/enterprise/roster/upload", headers=h(HR),
                    json={"activity_id": activity_id, "entries": entries})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/corp/roster/{activity_id}/verify", headers=h(FINANCE))
    assert r.status_code == 200, r.text
    return r.json()


def roster_entry(key: str, name: str, vf: str = "2024-01-01", vt: str | None = None,
                 idno: str = "310101199001010000") -> dict:
    return {"person_key": key, "name": name, "id_number": idno,
            "valid_from": vf, "valid_to": vt}


# ================================================================ 1. 种子世界
def test_corp_seed_world_20_employees_and_three_activities():
    con = hr_console()
    assert len(con["employees"]) == 20
    by_key = {e["person_key"]: e for e in con["employees"]}
    # 同名不同员工：两个“张伟”稳定号/证件/区间都不同
    assert by_key["EMP-007"]["name"] == "张伟" and by_key["EMP-013"]["name"] == "张伟"
    assert by_key["EMP-007"]["id_number"] != by_key["EMP-013"]["id_number"]
    assert by_key["EMP-007"]["person_key"] != by_key["EMP-013"]["person_key"]
    # 李娜第 1 日捐、第 2 日离职：区间止 2026-03-02
    li_iv = by_key["EMP-004"]["intervals"][0]
    assert li_iv["valid_from"] == "2025-06-01" and li_iv["valid_to"] == DAY2
    # 名册活动活动前已核验 20 条关系
    rs = stats(ROSTER)
    assert rs["protocol"] == "roster" and rs["roster_persons_held"] == 20
    assert rs["roster_relationship_rows"] == 20
    assert rs["roster_verified_date"] == "2026-02-26"
    # 主演练为断言协议，平台不持有名册关系
    ms = stats(MAIN)
    assert ms["protocol"] == "assertion" and ms["roster_relationship_rows"] == 0
    # 种子不产生配捐基金：主任务基金仍只有 A/B 两只
    funds = ok(client.get("/api/finance/funds", headers=h(FINANCE)))
    assert len(funds) == 2 and all(f["fund_kind"] == "donation" for f in funds)
    # 新身份可登录
    me = ok(client.get("/api/me", headers=h(ZHANG)))
    assert me["role"] == "donor" and me["username"] == "emp_zhang"
    # 时钟固定第 1 日
    assert ok(client.get("/api/corp/clock", headers=h(CHEN)))["today"] == DAY1


# ================================================================ 2. 断言路线 20/3/3 与等待/隐私
def test_assertion_route_three_requests_one_day_wait_and_privacy():
    for uid in (CHEN, LIN, LIN_ALT, ZHAO):
        consent(uid, MAIN)
    donate_verify_intake(CHEN, MAIN, 10000, "T-C1")
    donate_verify_intake(LIN, MAIN, 12000, "T-L1")
    donate_verify_intake(LIN_ALT, MAIN, 8000, "T-L2")   # 同人第二个账号
    donate_verify_intake(ZHAO, MAIN, 25000, "T-Z1")

    # 到账核实后：3 份断言（林晓同日两账号合并为一份），全部待回复，尚无获配
    ms = stats(MAIN)
    assert ms["assertion_request_count"] == 3
    assert ms["assertion_pending_count"] == 3
    assert ms["award_count"] == 0
    # 企业目录 20 人，但平台断言活动未持有任何名册关系；捐方不能访问企业模拟端
    assert len(hr_console()["employees"]) == 20
    r = client.get("/api/enterprise/console", headers=h(CHEN))
    assert r.status_code == 403
    # 普通项目人员/捐方看不到证据解释接口
    assert client.get("/api/corp/review/evidence", headers=h(OWNER)).status_code == 403
    assert client.get("/api/corp/review/evidence", headers=h(CHEN)).status_code == 403

    # 推进 1 日并交付：每份断言请求后 1 日回复
    assert advance(1) == DAY2
    delivered = sweep()
    assert len(delivered) == 3
    assert all(d["result"] == "qualified" for d in delivered)
    assert sum(d["waited_days"] for d in delivered) == 3  # 每份等待 1 天

    ms = stats(MAIN)
    assert ms["assertion_replied_count"] == 3 and ms["evidence_count"] == 3
    assert ms["quota_used_cents"] == 40000  # 活动总额 400 元被原子占满

    ov = fin_overview()
    main_awards = [a for a in ov["awards"] if a["activity_id"] == MAIN]
    by_person = {a["person_key"]: a for a in main_awards}
    # 服务端核定顺序：陈一 seq1 100；林晓合并净本金 200 -> seq2 200；赵琪应 250 但余量 100 -> seq3 100
    seq = sorted(main_awards, key=lambda a: a["seq"])
    assert [(a["person_key"], a["granted_cents"], a["seq"]) for a in seq] == [
        ("EMP-001", 10000, 1), ("EMP-002", 20000, 2), ("EMP-003", 10000, 3)]
    # 林晓两个账号合并累计，只有一笔获配且未被分账号突破
    assert by_person["EMP-002"]["granted_cents"] == 20000
    # 赵琪未获部分 150 如实记录
    zhao_view = donor_overview(ZHAO)
    zhao_state = next(a["state"] for a in zhao_view["activities"] if a["activity"]["id"] == MAIN)
    assert zhao_state["qualified_principal_cents"] == 25000
    assert zhao_state["due_total_cents"] == 25000
    assert zhao_state["awarded_effective_cents"] == 10000
    assert zhao_state["unmet_cents"] == 15000

    # 核查员证据解释：脱敏、四要素绑定、等待时间、不返回身份证号
    evs = ok(client.get("/api/corp/review/evidence", headers=h(REVIEWER)))
    assert len(evs) == 3
    for ev in evs:
        assert "id_number" not in ev and "id_number_masked" not in ev
        assert ev["activity_no"] == "CORP-MAIN"
        assert ev["request_evidence_no"].startswith("REQ-EV-")
        assert ev["corp_evidence_no"].startswith("ASSERT-EV-")
        assert ev["donation_date"] == DAY1
        assert ev["person_name_masked"].endswith("*") or ev["person_name_masked"][0] != "*"
    li_ev = next(e for e in evs if e["person_key"] == "EMP-001")
    explain = ok(client.get(f"/api/corp/review/evidence/{li_ev['id']}/explain",
                            headers=h(REVIEWER)))
    assert "捐赠发生日" in explain["explanation"]
    assert explain["chain"]["activity_no"] == "CORP-MAIN"
    assert explain["chain"]["platform_evidence_no"] == li_ev["evidence_no"]
    assert explain["evidence"]["basis"]["waited_days"] == 1


# ================================================================ 3. floor 取整 / 累计不重复取整 / 个人上限
def test_floor_cumulative_and_person_cap():
    aid = create_roster_activity("TEST-CALC", total_cap=1000000, person_cap=50,
                                 ratio_num=1, ratio_den=3)  # 1/3 配比
    upload_and_verify_roster(aid, [roster_entry("EMP-001", "陈一")])
    consent(CHEN, aid)
    # 第一笔 100 分：floor(100/3)=33
    donate_verify_intake(CHEN, aid, 100, "TC-F1")
    ov = fin_overview()
    aw1 = [a for a in ov["awards"] if a["activity_id"] == aid]
    assert len(aw1) == 1 and aw1[0]["granted_cents"] == 33
    # 第二笔 200 分：累计本金 300 -> 累计应配 floor(300/3)=100，已生效 33 -> 增量 67
    # （若按分笔各自 floor 会是 33+66=99；本实现累计口径得 100）
    donate_verify_intake(CHEN, aid, 200, "TC-F2")
    ov = fin_overview()
    aw = sorted([a for a in ov["awards"] if a["activity_id"] == aid], key=lambda a: a["seq"])
    assert [a["granted_cents"] for a in aw] == [33, 17]  # 个人上限 50 分把累计压到 50
    st = stats(aid)
    assert st["award_effective_total_cents"] == 50


# ================================================================ 4. 活动总额原子顺序与部分授予
def test_activity_cap_atomic_order_partial_grant():
    aid = create_roster_activity("TEST-QUOTA", total_cap=15000, person_cap=100000)
    upload_and_verify_roster(aid, [roster_entry("EMP-001", "陈一"),
                                   roster_entry("EMP-002", "林晓", idno="310101199007224567")])
    consent(CHEN, aid); consent(LIN, aid)
    donate_verify_intake(CHEN, aid, 10000, "TQ-C")
    donate_verify_intake(LIN, aid, 10000, "TQ-L")
    st = stats(aid)
    assert st["quota_used_cents"] == 15000 and st["quota_remaining_cents"] == 0
    ov = fin_overview()
    aw = sorted([a for a in ov["awards"] if a["activity_id"] == aid], key=lambda a: a["seq"])
    assert [(a["person_key"], a["granted_cents"]) for a in aw] == [
        ("EMP-001", 10000), ("EMP-002", 5000)]
    lin_view = donor_overview(LIN)
    lin_state = next(a["state"] for a in lin_view["activities"] if a["activity"]["id"] == aid)
    assert lin_state["unmet_cents"] == 5000  # 活动额不足如实说明，不保证全配


# ================================================================ 5. 同名不同员工 + 不能按姓名搜他人
def test_same_name_distinct_persons_and_no_name_search():
    consent(ZHANG, ROSTER)
    donate_verify_intake(ZHANG, ROSTER, 5000, "TN-ZHANG")
    ov = fin_overview()
    zhang_award = [a for a in ov["awards"] if a["activity_id"] == ROSTER and a["person_key"] == "EMP-007"]
    assert len(zhang_award) == 1 and zhang_award[0]["granted_cents"] == 5000
    # 同名的 EMP-013 从未被平台查询/获配
    assert not [a for a in ov["awards"] if a["person_key"] == "EMP-013"]
    zview = donor_overview(ZHANG)
    mine = next(a for a in zview["activities"] if a["activity"]["id"] == ROSTER)
    assert mine["person_key"] == "EMP-007"
    assert all(d["external_ref"] != "TN-ZHANG-OTHER" for d in mine["donations"])
    # 核查员证据按稳定工号绑定，展示脱敏名
    evs = ok(client.get("/api/corp/review/evidence", headers=h(REVIEWER)))
    zhevs = [e for e in evs if e["person_key"] == "EMP-007" and e["activity_no"] == "CORP-ROSTER"]
    assert zhevs and zhevs[0]["verdict"] == "qualified"
    assert zhevs[0]["person_name_masked"] == "张*"
    # 不存在按姓名查员工的接口；捐方访问企业目录 403
    assert client.get("/api/enterprise/console", headers=h(ZHANG)).status_code == 403


# ================================================================ 6. 第1日捐第2日离职：两路线都按捐赠日判定
def test_resignation_after_donation_qualified_on_both_protocols():
    # 名册路线：种子名册 EMP-004 区间止于 2026-03-02；第 3 日核查
    set_clock(DAY3)
    consent(LI, ROSTER)
    donate_verify_intake(LI, ROSTER, 10000, "TR-LI-R", arrived=DAY1)
    evs = ok(client.get("/api/corp/review/evidence", headers=h(REVIEWER)))
    li_roster = next(e for e in evs if e["activity_no"] == "CORP-ROSTER" and e["person_key"] == "EMP-004")
    assert li_roster["verdict"] == "qualified"
    assert li_roster["basis"]["coverage"] is True
    assert li_roster["basis"]["interval_to"] == DAY2
    ov = fin_overview()
    assert [a for a in ov["awards"] if a["activity_id"] == ROSTER and a["person_key"] == "EMP-004"
            and a["effective_cents"] > 0]

    # 断言路线：新建活动，EMP-004 断言在第 3 日才交付（模拟第 3 日核查）
    aid = client.post("/api/corp/activities", headers=h(FINANCE), json={
        "activity_no": "TEST-RESIGN", "enterprise_code": "ENT-XL", "project_id": 1,
        "name": "离职判定", "allowed_purpose_codes": ["meal"], "ratio_num": 1, "ratio_den": 1,
        "per_person_cap_cents": 50000, "total_cap_cents": 100000,
        "protocol": "assertion", "start_date": DAY1, "deadline_date": "2026-03-31"}).json()["id"]
    set_clock(DAY1)  # 重新从第 1 日走请求时序
    consent(LI, aid)
    donate_verify_intake(LI, aid, 10000, "TR-LI-A", arrived=DAY1)
    assert advance(2) == DAY3  # 第 3 日交付（请求后 1 日已到期，延迟到第 3 日）
    delivered = sweep()
    mine = [d for d in delivered if d["result"] == "qualified"]
    assert mine, delivered
    evs = ok(client.get("/api/corp/review/evidence", headers=h(REVIEWER)))
    li_assert = next(e for e in evs if e["activity_no"] == "TEST-RESIGN" and e["person_key"] == "EMP-004")
    assert li_assert["verdict"] == "qualified"
    # 企业回传 current_employed=False（第 3 日已离职），但判定仍合格——历史区间覆盖捐赠日
    assert li_assert["basis"]["current_employed_ignored"] is False
    assert li_assert["basis"]["coverage"] is True
    ov = fin_overview()
    assert [a for a in ov["awards"] if a["activity_id"] == aid and a["person_key"] == "EMP-004"
            and a["effective_cents"] == 10000]


# ================================================================ 7. 同意撤回停止新查询
def test_consent_withdrawal_stops_new_queries():
    consent(WU, EDGE)
    donate_verify_intake(WU, EDGE, 6000, "TW-WU")
    # 撤回
    r = client.post("/api/corp/donor/consent", headers=h(WU),
                   json={"activity_id": EDGE, "granted": False})
    assert r.status_code == 200 and r.json()["status"] == "withdrawn"
    # 撤回后第二笔已核实到账不能计入（同意前置），因此不会产生新查询
    r = client.post("/api/donor/commitments", headers=h(WU), json={
        "project_id": 1, "amount_cents": 4000, "purpose_codes": ["meal"],
        "valid_from": "2026-01-01", "valid_to": "2026-12-31", "note": "TW-WU2"})
    cid = r.json()["id"]
    nid = client.post("/api/donor/arrivals", headers=h(WU), json={
        "commitment_id": cid, "external_ref": "TW-WU2", "notified_amount_cents": 4000,
        "notified_currency": "CNY", "arrived_at": DAY1}).json()["id"]
    fund2 = client.post(f"/api/finance/arrivals/{nid}/verify", headers=h(FINANCE)).json()["fund_id"]
    r = client.post("/api/corp/donor/intake", headers=h(WU),
                    json={"activity_id": EDGE, "fund_id": fund2})
    assert r.status_code == 409 and "明示同意" in r.json()["detail"]
    # 捐方主动检查也不会为撤回者新建请求
    client.post("/api/corp/donor/check", headers=h(WU), json={"activity_id": EDGE})

    assert advance(1) == DAY2
    delivered = sweep()
    wu_deliver = [d for d in delivered if d.get("result") == "withdrawn_not_used"]
    assert wu_deliver  # 在途断言回复到达但不采用
    con = hr_console()
    wu_assertions = [a for a in con["assertions"] if a["person_key"] == "EMP-005"]
    assert len(wu_assertions) == 1  # 始终只有撤回前那一份请求，没有新查询
    wview = donor_overview(WU)
    we = next(a for a in wview["activities"] if a["activity"]["id"] == EDGE)
    assert we["awards"] == []
    assert all(d["qual_status"] == "withdrawn" for d in we["donations"])


# ================================================================ 8. 证据迟到：截止后仍核实并竞争剩余额度
def test_late_evidence_after_close_still_competes():
    consent(ZHOU, EDGE)
    donate_verify_intake(ZHOU, EDGE, 8000, "TL-ZHOU")
    set_clock(DAY3)
    r = client.post(f"/api/corp/activities/{EDGE}/close", headers=h(FINANCE))
    assert r.status_code == 200 and r.json()["status"] == "closed"
    # 截止后新原捐不能计入
    r = client.post("/api/donor/commitments", headers=h(ZHOU), json={
        "project_id": 1, "amount_cents": 100, "purpose_codes": ["meal"],
        "valid_from": "2026-01-01", "valid_to": "2026-12-31", "note": "late-new"})
    cid = r.json()["id"]
    nid = client.post("/api/donor/arrivals", headers=h(ZHOU), json={
        "commitment_id": cid, "external_ref": "TL-ZHOU-NEW", "notified_amount_cents": 100,
        "notified_currency": "CNY", "arrived_at": DAY1}).json()["id"]
    fund_new = client.post(f"/api/finance/arrivals/{nid}/verify",
                           headers=h(FINANCE)).json()["fund_id"]
    r = client.post("/api/corp/donor/intake", headers=h(ZHOU),
                    json={"activity_id": EDGE, "fund_id": fund_new})
    assert r.status_code == 409 and "已截止" in r.json()["detail"]
    # 既有待查继续：交付迟到断言 -> 合格获配，占剩余额度
    delivered = sweep()
    assert any(d["result"] == "qualified" for d in delivered)
    ov = fin_overview()
    zhou_awards = [a for a in ov["awards"] if a["activity_id"] == EDGE and a["person_key"] == "EMP-006"]
    assert len(zhou_awards) == 1 and zhou_awards[0]["effective_cents"] == 8000
    assert stats(EDGE)["quota_used_cents"] == 8000


# ================================================================ 9. 企业持续未知保待核，重新查询后合格
def test_persistent_unknown_keeps_pending_then_requery():
    consent(ZHENG, EDGE)
    donate_verify_intake(ZHENG, EDGE, 3000, "TU-ZHENG")
    con = hr_console()
    asr = next(a for a in con["assertions"] if a["person_key"] == "EMP-009" and not a["delivered"])
    r = client.post(f"/api/enterprise/assertions/{asr['id']}/preset", headers=h(HR),
                    json={"outcome": "unknown", "note": "企业系统暂时查不到"})
    assert r.status_code == 200
    assert advance(1) == DAY2
    sweep()
    zview = donor_overview(ZHENG)
    ze = next(a for a in zview["activities"] if a["activity"]["id"] == EDGE)
    assert ze["awards"] == []
    assert all(d["qual_status"] == "pending" for d in ze["donations"])
    assert stats(EDGE)["assertion_pending_count"] >= 1
    # 重新查询（新请求/新证据号/再等 1 日）
    r = client.post("/api/corp/donor/requery", headers=h(ZHENG), json={"activity_id": EDGE})
    assert r.status_code == 200 and r.json()["requery_dates"] == [DAY1]
    assert advance(1) == DAY3
    sweep()
    ov = fin_overview()
    zheng_awards = [a for a in ov["awards"] if a["activity_id"] == EDGE and a["person_key"] == "EMP-009"]
    assert len(zheng_awards) == 1 and zheng_awards[0]["effective_cents"] == 3000
    con = hr_console()
    zheng_reqs = [a for a in con["assertions"] if a["person_key"] == "EMP-009"]
    assert len(zheng_reqs) == 2  # 两次断言


# ================================================================ 10. 承诺/获配/到账分离 + 重复企业款 + 受限基金
def test_commitment_award_arrival_separation_duplicate_corp_payment():
    consent(CHEN, ROSTER)
    donate_verify_intake(CHEN, ROSTER, 10000, "TP-C")
    # 企业付款承诺：不建基金
    r = client.post("/api/enterprise/commitments", headers=h(CORP_FIN), json={
        "activity_id": ROSTER, "amount_cents": 10000, "note": "企业承诺配捐 100 元"})
    assert r.status_code == 200 and r.json()["commitment_no"].startswith("EC-")
    funds_before = len(client.get("/api/finance/funds", headers=h(FINANCE)).json())
    # 企业到账通知 + 重复流水
    payload = {"activity_id": ROSTER, "external_ref": "REF-CORP-SEP-1",
               "amount_cents": 10000, "currency": "CNY", "arrived_at": DAY3}
    a1 = ok(client.post("/api/enterprise/arrivals", headers=h(CORP_FIN), json=payload))
    a2 = ok(client.post("/api/enterprise/arrivals", headers=h(CORP_FIN), json=payload))
    assert a1["id"] == a2["id"] and a2["duplicated"] is True
    # 财务核实 -> 受限基金 + FIFO 结算到陈一获配
    v = ok(client.post(f"/api/corp/arrivals/{a1['id']}/verify", headers=h(FINANCE)))
    fund_id = v["fund_id"]
    assert v["fund_kind"] == "corp_match"
    funds = client.get("/api/finance/funds", headers=h(FINANCE)).json()
    cf = next(f for f in funds if f["id"] == fund_id)
    assert cf["fund_kind"] == "corp_match" and cf["donor_id"] is None
    assert cf["original_amount_cents"] == 10000 and cf["usable_cents"] == 10000
    assert len(funds) == funds_before + 1
    ov = fin_overview()
    arr = [a for a in ov["arrivals"] if a["external_ref"] == "REF-CORP-SEP-1"]
    assert len(arr) == 1 and arr[0]["status"] == "verified" and arr[0]["fund_id"] == fund_id
    aw = next(a for a in ov["awards"] if a["activity_id"] == ROSTER and a["person_key"] == "EMP-001"
              and a["seq"] == 1)
    assert aw["settled_cents"] == 10000
    # 守恒仍平衡
    rep = ok(client.get("/api/finance/conservation", headers=h(FINANCE)))
    assert rep["all_balanced"] is True


# ================================================================ 11. 原捐退款交错：三类处置 + 追回登记 + 守恒
def test_refund_recalc_three_dispositions_and_recovery():
    aid = create_roster_activity("TEST-ADJ", total_cap=1000000, person_cap=1000000)
    upload_and_verify_roster(aid, [
        roster_entry("EMP-001", "陈一"),
        roster_entry("EMP-002", "林晓", idno="310101199007224567"),
        roster_entry("EMP-003", "赵琪", idno="310101198811056789")])
    consent(CHEN, aid); consent(LIN, aid); consent(ZHAO, aid)
    c = donate_verify_intake(CHEN, aid, 10000, "RA-C")
    l = donate_verify_intake(LIN, aid, 10000, "RA-L")
    z = donate_verify_intake(ZHAO, aid, 10000, "RA-Z")
    ov = fin_overview()
    d_c = next(d for d in ov["donations"] if d["external_ref"] == "RA-C")
    d_l = next(d for d in ov["donations"] if d["external_ref"] == "RA-L")
    d_z = next(d for d in ov["donations"] if d["external_ref"] == "RA-Z")

    # 陈一：企业到账 100 -> 受限基金 F1 -> 全部付项目支出（已用）
    a1 = ok(client.post("/api/enterprise/arrivals", headers=h(CORP_FIN), json={
        "activity_id": aid, "external_ref": "RA-P1", "amount_cents": 10000,
        "arrived_at": DAY3}))
    f1 = ok(client.post(f"/api/corp/arrivals/{a1['id']}/verify", headers=h(FINANCE)))["fund_id"]
    pay_corp_fund(f1, 10000, DAY3)
    # 陈一原捐退款 -> 已用转人工追回
    r = client.post(f"/api/corp/donations/{d_c['id']}/refund", headers=h(FINANCE),
                    json={"amount_cents": 10000, "reason": "陈一原捐退回"})
    assert r.status_code == 200, r.text
    ov = fin_overview()
    case_c = next(c for c in ov["cases"] if c["source_ref"].startswith("DREF-")
                  and c["person_key"] == "EMP-001" and c["activity_id"] == aid)
    assert case_c["kind"] == "donation_refund"
    assert case_c["recover_used_cents"] == 10000 and case_c["cancel_unfunded_cents"] == 0
    line = next(l for l in ov["adjustment_lines"] if l["case_id"] == case_c["id"])
    assert line["recovery_status"] == "pending" and line["recover_used_cents"] == 10000
    # 财务登记追回结清
    rr = client.post(f"/api/corp/adjustment-lines/{line['id']}/recover", headers=h(FINANCE),
                     json={"note": "企业已向捐方/项目追回 100 元（演练）"})
    assert rr.status_code == 200 and rr.json()["recovery_status"] == "resolved"

    # 林晓：获配未实到 -> 退款后撤销未兑现承诺、释放额度
    r = client.post(f"/api/corp/donations/{d_l['id']}/refund", headers=h(FINANCE),
                    json={"amount_cents": 10000, "reason": "林晓原捐退回"})
    assert r.status_code == 200, r.text
    ov = fin_overview()
    case_l = next(c for c in ov["cases"] if c["person_key"] == "EMP-002" and c["activity_id"] == aid
                  and c["kind"] == "donation_refund")
    assert case_l["cancel_unfunded_cents"] == 10000 and case_l["return_unused_cents"] == 0
    assert case_l["recover_used_cents"] == 0

    # 赵琪：企业到账 100 -> F2，未支出 -> 退款后已实到未用办退回，基金核减不为负
    a2 = ok(client.post("/api/enterprise/arrivals", headers=h(CORP_FIN), json={
        "activity_id": aid, "external_ref": "RA-P2", "amount_cents": 10000,
        "arrived_at": DAY3}))
    f2 = ok(client.post(f"/api/corp/arrivals/{a2['id']}/verify", headers=h(FINANCE)))["fund_id"]
    r = client.post(f"/api/corp/donations/{d_z['id']}/refund", headers=h(FINANCE),
                    json={"amount_cents": 10000, "reason": "赵琪原捐退回"})
    assert r.status_code == 200, r.text
    ov = fin_overview()
    case_z = next(c for c in ov["cases"] if c["person_key"] == "EMP-003" and c["activity_id"] == aid
                  and c["kind"] == "donation_refund")
    assert case_z["return_unused_cents"] == 10000
    f2_after = next(f for f in client.get("/api/finance/funds", headers=h(FINANCE)).json()
                     if f["id"] == f2)
    assert f2_after["original_amount_cents"] == 0 and f2_after["usable_cents"] == 0
    # 旧获配记录保留但全部核减
    aw_z = [a for a in ov["awards"] if a["activity_id"] == aid and a["person_key"] == "EMP-003"]
    assert aw_z[0]["status"] == "fully_revoked" and aw_z[0]["effective_cents"] == 0
    # 原捐退款超过净本金被拒
    r = client.post(f"/api/corp/donations/{d_z['id']}/refund", headers=h(FINANCE),
                    json={"amount_cents": 1, "reason": "超额"})
    assert r.status_code == 409
    # 全局守恒
    rep = ok(client.get("/api/finance/conservation", headers=h(FINANCE)))
    assert rep["all_balanced"] is True, rep["blockers"]


# ================================================================ 12. 企业名册更正形成受影响清单与已付案件
def test_roster_correction_creates_affected_paid_case_and_keeps_history():
    consent(ZHAO, ROSTER)
    donate_verify_intake(ZHAO, ROSTER, 10000, "RC-Z")
    a1 = ok(client.post("/api/enterprise/arrivals", headers=h(CORP_FIN), json={
        "activity_id": ROSTER, "external_ref": "REF-RC-P", "amount_cents": 10000,
        "arrived_at": DAY3}))
    fund = ok(client.post(f"/api/corp/arrivals/{a1['id']}/verify",
                          headers=h(FINANCE)))["fund_id"]
    pay_corp_fund(fund, 10000, DAY3)
    # 企业更正：赵琪在捐赠日前已离职
    r = client.post("/api/enterprise/roster/correction", headers=h(HR), json={
        "activity_id": ROSTER, "person_key": "EMP-003",
        "valid_from": "2025-09-01", "valid_to": "2026-02-28",
        "reason": "赵琪实际离职日更正为 2026-02-28"})
    assert r.status_code == 200, r.text
    corr = r.json()
    assert corr["changed_dates"] == [{"date": DAY1, "old": "qualified", "new": "not_qualified"}]
    assert corr["case_id"] is not None
    ov = fin_overview()
    case = next(c for c in ov["cases"] if c["id"] == corr["case_id"])
    assert case["kind"] == "enterprise_correction"
    assert case["source_ref"].startswith("ROSTER-CORR-")
    assert case["recover_used_cents"] == 10000  # 获配款已通过受限基金付出 -> 人工追回
    line = next(l for l in ov["adjustment_lines"] if l["case_id"] == case["id"])
    assert line["recover_used_cents"] == 10000 and line["recovery_status"] == "pending"
    # 新证据不合格；旧合格证据保留并被标记替代
    evs = ok(client.get("/api/corp/review/evidence", headers=h(REVIEWER)))
    zevs = [e for e in evs if e["activity_no"] == "CORP-ROSTER" and e["person_key"] == "EMP-003"]
    verdicts = {e["verdict"] for e in zevs}
    assert "qualified" in verdicts and "not_qualified" in verdicts
    new_ev = next(e for e in zevs if e["verdict"] == "not_qualified")
    assert new_ev["correction_case_id"] == case["id"]
    old_ev = next(e for e in zevs if e["verdict"] == "qualified")
    assert old_ev["superseded_by_id"] == new_ev["id"]
    # 名册版本追加：20 -> 21（赵琪旧版 corrected + 新版）
    con = hr_console()
    zrel = [r for r in con["roster_relationships"] if r["activity_id"] == ROSTER
            and r["person_key"] == "EMP-003"]
    assert len(zrel) == 2 and {r["status"] for r in zrel} == {"active", "corrected"}
    # 无害更正（区间不变）不产生案件
    r2 = client.post("/api/enterprise/roster/correction", headers=h(HR), json={
        "activity_id": ROSTER, "person_key": "EMP-001",
        "valid_from": "2024-01-01", "valid_to": None, "reason": "联系方式更正"})
    assert r2.status_code == 200
    assert r2.json()["changed_dates"] == [] and r2.json()["case_id"] is None


# ================================================================ 13. 角色与鉴权边界
def test_role_boundaries_and_auth():
    assert client.get("/api/corp/finance/overview").status_code == 401
    assert client.get("/api/corp/finance/overview", headers=h(CHEN)).status_code == 403
    assert client.get("/api/corp/finance/overview", headers=h(REVIEWER)).status_code == 403
    assert client.get("/api/corp/donor/overview", headers=h(FINANCE)).status_code == 403
    assert client.get("/api/enterprise/console", headers=h(BANK)).status_code == 403
    # 企业 HR 不能核实企业到账（平台财务动作）
    r = client.post(f"/api/corp/arrivals/1/verify", headers=h(HR))
    assert r.status_code == 403
    # 财务不能上传名册（企业端动作）
    r = client.post("/api/enterprise/roster/upload", headers=h(FINANCE),
                    json={"activity_id": ROSTER, "entries": [roster_entry("EMP-001", "陈一")]})
    assert r.status_code == 403


# ================================================================ 14. 一键演练脚本端到端
def test_demo_script_endpoint_full_narrative_and_idempotent_guard():
    r = client.post("/api/corp/demo/script", headers=h(FINANCE))
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["already_run"] is False and len(res["steps"]) >= 10
    acts = {a["activity_no"]: a for a in res["summary"]["activities"]}
    main, roster, edge = acts["CORP-MAIN"], acts["CORP-ROSTER"], acts["CORP-EDGE"]
    # 主演练关键结果
    assert main["assertion_request_count"] == 3
    assert main["evidence_count"] == 3
    assert main["quota_used_cents"] == 20000          # 两轮退款后只剩林晓 200
    assert main["arrival_total_cents"] == 40000        # 250 + 150 均真实到账核实
    assert main["commitment_total_cents"] == 40000
    assert main["adjustment_recover_cents"] == 10000  # 陈一已用追回待结
    # 名册演练：20 关系、更正案件追回 100
    assert roster["roster_persons_held"] == 20
    assert roster["adjustment_recover_cents"] == 10000
    # 边界：周杰迟到 + 郑凯重查合格，共 11000 获配
    assert edge["award_effective_total_cents"] == 11000
    assert edge["status"] == "closed"
    # 全局守恒
    rep = ok(client.get("/api/finance/conservation", headers=h(FINANCE)))
    assert rep["all_balanced"] is True and rep["blockers"] == []
    # 重复运行被守卫拦截（需重置后才能再跑）
    r2 = client.post("/api/corp/demo/script", headers=h(FINANCE))
    assert r2.status_code == 200 and r2.json()["already_run"] is True


# ================================================================ 15. 断言纠正同样形成受影响已付案件
def test_assertion_correction_creates_affected_paid_case():
    aid = client.post("/api/corp/activities", headers=h(FINANCE), json={
        "activity_no": "TEST-ACORR", "enterprise_code": "ENT-XL", "project_id": 1,
        "name": "断言纠正", "allowed_purpose_codes": ["meal"], "ratio_num": 1, "ratio_den": 1,
        "per_person_cap_cents": 100000, "total_cap_cents": 100000,
        "protocol": "assertion", "start_date": DAY1, "deadline_date": "2026-03-31"}).json()["id"]
    consent(CHEN, aid)
    donate_verify_intake(CHEN, aid, 10000, "AC-C")
    assert advance(1) == DAY2
    sweep()  # 原断言合格 -> 获配 10000
    ov = fin_overview()
    award = next(a for a in ov["awards"] if a["activity_id"] == aid and a["person_key"] == "EMP-001")
    assert award["effective_cents"] == 10000
    # 企业到账并已付出
    a1 = ok(client.post("/api/enterprise/arrivals", headers=h(CORP_FIN), json={
        "activity_id": aid, "external_ref": "AC-P1", "amount_cents": 10000, "arrived_at": DAY3}))
    fund = ok(client.post(f"/api/corp/arrivals/{a1['id']}/verify", headers=h(FINANCE)))["fund_id"]
    pay_corp_fund(fund, 10000, DAY3)
    # HR 找到已交付断言并纠正为“捐赠日不在职”（区间截止 2026-02-28）
    con = hr_console()
    asr = next(a for a in con["assertions"] if a["activity_no"] == "TEST-ACORR"
               and a["person_key"] == "EMP-001" and a["delivered"])
    r = client.post(f"/api/enterprise/assertions/{asr['id']}/correct", headers=h(HR), json={
        "outcome": "not_qualified", "reason": "复核发现入职日期晚于捐赠日",
        "interval_from": "2025-09-01", "interval_to": "2026-02-28"})
    assert r.status_code == 200, r.text
    corr = r.json()
    assert corr["verdict"] == "not_qualified" and corr["case_id"] is not None
    ov = fin_overview()
    case = next(c for c in ov["cases"] if c["id"] == corr["case_id"])
    assert case["kind"] == "enterprise_correction"
    assert case["source_ref"].startswith("ASSERT-CORR-")
    assert case["recover_used_cents"] == 10000  # 已付 -> 人工追回
    line = next(l for l in ov["adjustment_lines"] if l["case_id"] == case["id"])
    assert line["recovery_status"] == "pending"
    aw = next(a for a in ov["awards"] if a["id"] == award["id"])
    assert aw["status"] == "fully_revoked" and aw["effective_cents"] == 0
    # 新旧证据都在，旧证据被替代
    evs = ok(client.get("/api/corp/review/evidence", headers=h(REVIEWER)))
    cevs = [e for e in evs if e["activity_no"] == "TEST-ACORR" and e["person_key"] == "EMP-001"]
    assert len(cevs) == 2
    assert any(e["verdict"] == "qualified" and e["superseded_by_id"] for e in cevs)
    assert any(e["verdict"] == "not_qualified" and e["correction_case_id"] == case["id"] for e in cevs)
    rep = ok(client.get("/api/finance/conservation", headers=h(FINANCE)))
    assert rep["all_balanced"] is True
