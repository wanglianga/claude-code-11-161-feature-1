import React, { useEffect, useState } from 'react'
import { api, yuan, useRefresh, CORP_QUAL_LABEL } from '../api'
import { Badge, Card, ErrorLine, Field, Table } from '../components/ui'

/* ================================================================ 共用 */
export function ProtocolTag({ protocol }: { protocol: string }) {
  return protocol === 'roster'
    ? <Badge tone="ok">完整名册·本地查</Badge>
    : <Badge tone="warn">逐笔断言·1日回复</Badge>
}

export function QualBadge({ status }: { status: string }) {
  const okStates = ['qualified', 'replied_qualified', 'granted', 'effective', 'verified',
    'handled', 'recovered', 'active', 'success']
  const badStates = ['not_qualified', 'replied_not', 'withdrawn', 'fully_revoked',
    'rejected', 'failed', 'bad']
  const tone = okStates.includes(status) ? 'ok' : badStates.includes(status) ? 'bad' : 'warn'
  return <Badge tone={tone as any}>{CORP_QUAL_LABEL[status] ?? status}</Badge>
}

function ClockPill({ today }: { today?: string }) {
  return <span className="pill">演练时钟：{today ?? '—'}（第 {(new Date(today || '2026-03-01').getTime() - new Date('2026-03-01').getTime()) / 86400000 + 1} 日）</span>
}

function useLoad<T>(path: string, tick: number) {
  const [data, setData] = useState<T | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const reload = () => api.get<T>(path).then(setData).catch((e) => setErr(e.message))
  useEffect(() => { reload() // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, tick])
  return { data, err, reload, setData }
}

function Msg({ ok, err }: { ok: string | null; err: string | null }) {
  return (<>
    {ok && <div className="ok-line">{ok}</div>}
    <ErrorLine message={err} />
  </>)
}

const ACTIVITY_LABEL = (a: any) => `${a.activity_no} · ${a.name}`

/* ================================================================ 捐方端：同意 + 计入 + 获配查询 */
export function CorporateDonorPanel() {
  const { tick, refresh } = useRefresh()
  const { data: ov, err } = useLoad<any>('/api/corp/donor/overview', tick)
  if (!ov) return <Card title="企业员工配捐：我的同意与获配查询"><ErrorLine message={err ?? '加载中…'} /></Card>
  return (
    <>
      <Card title="企业员工配捐 · 捐方授权与获配查询（同意是资格查询的前置；“我在职”勾选不是证明）"
        extra={<ClockPill today={ov.sim_today} />}>
        <div className="banner warn">
          规则：仅企业为<b>本企业本活动</b>取得你的明示同意后才会核验资格；你可随时撤回，撤回后停止新查询。
          资格按<b>每笔捐赠发生日</b>是否在职判定，不按核查当天状态；同人多个平台账号合并累计；
          配捐 = 累计净合格本金 × 配比（向下取整到分），受个人上限与活动总额约束。
          页面只展示你本人的数据，不能按姓名搜索其他员工，也看不到他人身份证号/劳动关系明细。
        </div>
        <div className="stat-row">
          {ov.bindings.map((b: any, i: number) => (
            <div key={i} className="stat-box">
              <div className="stat-title">我的企业稳定自然人</div>
              <div className="stat-num" style={{ fontSize: 16 }}>{b.claimed_name} · {b.person_key}</div>
              <div className="stat-sub">企业 {b.enterprise_id}（稳定工号绑定，同名不同人靠工号区分）</div>
            </div>
          ))}
        </div>
      </Card>
      {ov.activities.map((a: any) => (
        <DonorActivityCard key={a.activity.id} a={a} funds={ov.verified_funds} onDone={refresh} />
      ))}
    </>
  )
}

function DonorActivityCard({ a, funds, onDone }: { a: any; funds: any[]; onDone: () => void }) {
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [fundId, setFundId] = useState<number | ''>('')

  const eligibleFunds = (funds || []).filter((f) =>
    f.verified &&
    !(f.attributed_activity_ids || []).includes(a.activity.id) &&
    (f.purpose_codes || []).some((p: string) => a.activity.allowed_purpose_codes.includes(p)) &&
    f.arrived_at >= a.activity.start_date && f.arrived_at <= a.activity.deadline_date)

  async function act(fn: () => Promise<any>, okMsg: string) {
    setErr(null); setMsg(null); setBusy(true)
    try { await fn(); setMsg(okMsg); onDone() }
    catch (e: any) { setErr(e.message) }
    finally { setBusy(false) }
  }

  const consent = a.consent
  const state = a.state
  return (
    <Card title={<>配捐活动：{ACTIVITY_LABEL(a.activity)} <ProtocolTag protocol={a.activity.protocol} /></>}
      extra={<Badge tone={a.activity.status === 'open' ? 'ok' : 'muted'}>活动{a.activity.status === 'open' ? '进行中' : '已截止'}</Badge>}>
      <div className="stat-row">
        <div className="stat-box"><div className="stat-title">配比 / 个人上限</div>
          <div className="stat-num" style={{ fontSize: 16 }}>{a.activity.ratio} / {yuan(a.activity.per_person_cap_cents)}</div></div>
        <div className="stat-box"><div className="stat-title">活动总额 / 已占额度</div>
          <div className="stat-num" style={{ fontSize: 16 }}>{yuan(a.activity.total_cap_cents)} / {yuan(a.activity.quota_used_cents)}</div>
          <div className="stat-sub">剩余 {yuan(a.activity.quota_remaining_cents)}（待资格不占额度）</div></div>
        <div className="stat-box"><div className="stat-title">企业关系取得（如实计数）</div>
          <div className="stat-num" style={{ fontSize: 16 }}>
            {a.activity.protocol === 'roster'
              ? `名册 ${a.activity.roster_persons_held} 人 / ${a.activity.roster_relationship_rows} 条`
              : `断言 ${a.activity.assertion_replied_count} 份 / 待查 ${a.activity.assertion_pending_count}`}
          </div>
          <div className="stat-sub">
            {a.activity.protocol === 'roster'
              ? `名册核验时间 ${a.activity.roster_verified_date ?? '未核验'}`
              : `平台不持有其余 ${20 - a.activity.assertion_request_count} 名员工关系`}
          </div></div>
        {state && (
          <div className="stat-box"><div className="stat-title">我的累计核定</div>
            <div className="stat-num" style={{ fontSize: 16 }}>应配 {yuan(state.due_total_cents)}</div>
            <div className="stat-sub">净合格本金 {yuan(state.qualified_principal_cents)} · 已获配 {yuan(state.awarded_effective_cents)} · 未获 {yuan(state.unmet_cents)}</div></div>
        )}
      </div>

      {/* 同意 */}
      <div className="corp-consent">
        <b>资格查证同意：</b>
        {!consent && <Badge tone="warn">尚未授权（不能发起资格查询）</Badge>}
        {consent?.status === 'granted' && (
          <>
            <Badge tone="ok">已明示同意 {consent.evidence_no}</Badge>
            <span className="muted-text">授权日 {consent.granted_date}</span>
            <button className="btn small danger" disabled={busy}
              onClick={() => window.confirm('确认撤回对本企业本活动的资格查证同意？撤回后停止新查询。') &&
                act(() => api.post('/api/corp/donor/consent', { activity_id: a.activity.id, granted: false }),
                  '已撤回同意：停止新查询；在途断言回复将不被采用')}>
              本人撤回同意
            </button>
          </>
        )}
        {consent?.status === 'withdrawn' && (
          <>
            <Badge tone="bad">已撤回（{consent.withdrawn_date}）</Badge>
            <button className="btn small" disabled={busy}
              onClick={() => act(() => api.post('/api/corp/donor/consent', { activity_id: a.activity.id, granted: true }),
                '已重新授权，可继续核验')}>重新授权</button>
          </>
        )}
        {!consent && (
          <button className="btn primary small" disabled={busy}
            onClick={() => act(() => api.post('/api/corp/donor/consent', { activity_id: a.activity.id, granted: true }),
              '同意已登记（证据号留痕）；现在可计入已核实原捐并发起资格核验')}>
            签署明示同意
          </button>
        )}
        <div className="muted-text" style={{ fontSize: 12 }}>{consent?.scope_text ?? '同意文本将明确：仅就本企业本活动、按捐赠发生日核验在职资格，可随时撤回。'}</div>
      </div>

      {/* 计入原捐 */}
      {consent?.status === 'granted' && a.activity.status === 'open' && (
        <div className="action-box corp-intake">
          <Field label="把我已核实的个人原捐基金计入本活动（只认财务核实到账的净本金）">
            <select value={fundId} onChange={(e) => setFundId(e.target.value ? +e.target.value : '')}>
              <option value="">— 选择已核实基金 —</option>
              {eligibleFunds.map((f) => (
                <option key={f.fund_id} value={f.fund_id}>
                  基金#{f.fund_id} {f.external_ref} · {yuan(f.amount_cents)} · 到账 {f.arrived_at} · {f.purpose_codes.join('/')}
                </option>
              ))}
            </select>
          </Field>
          <button className="btn primary" disabled={busy || fundId === ''}
            onClick={() => act(() => api.post('/api/corp/donor/intake', { activity_id: a.activity.id, fund_id: fundId }),
              '原捐已计入并推动资格核验（断言路线将向企业发请求，约 1 个演练日回复）')}>
            计入本活动并核验资格
          </button>
          <button className="btn" disabled={busy}
            onClick={() => act(() => api.post('/api/corp/donor/check', { activity_id: a.activity.id }), '已刷新资格核验状态')}>
            刷新/申请核验
          </button>
          <button className="btn warn" disabled={busy}
            onClick={() => act(() => api.post('/api/corp/donor/requery', { activity_id: a.activity.id }), '已对持续未知项发起重新查询（新证据号，次日回复）')}>
            重新查询未知项
          </button>
        </div>
      )}

      <h4 className="mt16">我的原捐行（多账号按稳定自然人合并；退款减少净本金）</h4>
      <Table
        columns={[
          { key: 'external_ref', label: '到账流水' },
          { key: 'donation_date', label: '捐赠发生日' },
          { key: 'principal_cents', label: '核实本金', render: (r) => yuan(r.principal_cents) },
          { key: 'refunded_cents', label: '已退款', render: (r) => yuan(r.refunded_cents) },
          { key: 'net_cents', label: '净本金', render: (r) => <b>{yuan(r.net_cents)}</b> },
          { key: 'qual_status', label: '资格状态', render: (r) => <QualBadge status={r.qual_status} /> },
          { key: 'evidence_no', label: '资格证据号', render: (r) => <code style={{ fontSize: 11 }}>{r.evidence_no || '—'}</code> },
        ]}
        rows={a.donations}
      />

      <h4 className="mt16">资格查询/断言记录（活动号+自然人+捐赠日+证据号绑定）</h4>
      <Table
        columns={[
          { key: 'request_evidence_no', label: '平台请求证据号', render: (r) => <code style={{ fontSize: 11 }}>{r.request_evidence_no}</code> },
          { key: 'donation_date', label: '捐赠日' },
          { key: 'attempt', label: '第几次' },
          { key: 'status', label: '状态', render: (r) => <QualBadge status={r.status} /> },
          { key: 'created_date', label: '发起日' },
        ]}
        rows={a.requests}
      />

      <h4 className="mt16">我的正式获配（证据齐备后按服务端顺序原子占额度；≠企业到账）</h4>
      <Table
        columns={[
          { key: 'award_no', label: '获配号', render: (r) => <code style={{ fontSize: 11 }}>{r.award_no}</code> },
          { key: 'seq', label: '核定顺序' },
          { key: 'granted_cents', label: '授予', render: (r) => yuan(r.granted_cents) },
          { key: 'revoked_cents', label: '已核减', render: (r) => yuan(r.revoked_cents) },
          { key: 'effective_cents', label: '有效获配', render: (r) => <b className="ok-text">{yuan(r.effective_cents)}</b> },
          { key: 'status', label: '状态', render: (r) => <QualBadge status={r.status} /> },
          { key: 'cash', label: '企业到账兑现/已用', render: (r) => (
            <span className="muted-text" style={{ fontSize: 12 }}>
              已兑现 {yuan(r.cash.settled_cents)} · 已用 {yuan(r.cash.used_cents)} · 未用 {yuan(r.cash.unused_settled_cents)}
            </span>) },
        ]}
        rows={a.awards}
      />
      <Msg ok={msg} err={err} />
    </Card>
  )
}

/* ================================================================ 财务端：配捐实到页（FinancePage 新 Tab） */
export function CorporateFinanceTab({ tick, refresh }: { tick: number; refresh: () => void }) {
  const { data: ov, err, reload } = useLoad<any>('/api/corp/finance/overview', tick)
  const [script, setScript] = useState<any>(null)
  const [scriptErr, setScriptErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => { setScript(null) }, [tick])

  async function runScript() {
    setBusy(true); setScriptErr(null)
    try {
      const r = await api.post<any>('/api/corp/demo/script')
      setScript(r); refresh(); reload()
    } catch (e: any) { setScriptErr(e.message) } finally { setBusy(false) }
  }
  async function clock(days?: number, day?: string) {
    try {
      if (day) await api.post('/api/corp/clock/set', { today: day })
      else await api.post('/api/corp/clock/advance', { days: days ?? 1 })
      refresh(); reload()
    } catch (e: any) { setScriptErr(e.message) }
  }
  async function recalc() {
    try { await api.post('/api/corp/recalculate'); refresh(); reload() }
    catch (e: any) { setScriptErr(e.message) }
  }

  if (!ov) return <Card title="企业配捐财务实到"><ErrorLine message={err ?? '加载中…'} /></Card>
  return (
    <div className="page-grid">
      <Card title="配捐演练时钟与总控（所有“第 N 日 / 1 日回复”按此时钟推进，保证可复现）"
        extra={<ClockPill today={ov.sim_today} />}>
        <div className="btn-row">
          <button className="btn primary small" onClick={() => clock(1)}>推进 1 天</button>
          <button className="btn small" onClick={() => clock(2)}>推进 2 天</button>
          <input type="date" className="small-input" style={{ width: 150 }}
            onChange={(e) => e.target.value && clock(undefined, e.target.value)} />
          <button className="btn" onClick={recalc}>重新核定全部（幂等补配）</button>
          <button className="btn warn" disabled={busy} onClick={runScript}>
            {busy ? '脚本执行中…' : '▶ 一键演练全场景脚本（20员工/双协议/交错退款）'}
          </button>
        </div>
        <ErrorLine message={scriptErr} />
        {script && (
          <div className="corp-script">
            <div className={`banner ${script.already_run ? 'warn' : 'ok'}`}>
              {script.already_run ? script.message : `脚本完成：${script.steps.length} 个步骤；资格/额度/基金/案件均可追来源`}
            </div>
            {!script.already_run && (
              <ol className="corp-steps">
                {script.steps.map((s: any) => (
                  <li key={s.step}>
                    <b>{s.step}. {s.title}</b>
                    <pre>{JSON.stringify(s.detail, null, 1)}</pre>
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}
      </Card>

      <Card title="企业配捐活动与额度（证据齐备才原子占额；待资格不占；截止停新原捐、待查继续竞争剩余额度）">
        <Table
          columns={[
            { key: 'activity_no', label: '活动号', render: (r) => <><code>{r.activity_no}</code><div className="muted-text" style={{ fontSize: 11 }}>{r.name}</div></> },
            { key: 'protocol', label: '协议', render: (r) => <ProtocolTag protocol={r.protocol} /> },
            { key: 'status', label: '状态', render: (r) => <Badge tone={r.status === 'open' ? 'ok' : 'muted'}>{r.status === 'open' ? '进行中' : '已截止'}</Badge> },
            { key: 'ratio', label: '配比/上限', render: (r) => <span style={{ fontSize: 12 }}>{r.ratio} · 人 {yuan(r.per_person_cap_cents)}<br />总额 {yuan(r.total_cap_cents)}</span> },
            { key: 'quota', label: '额度占用/剩余', render: (r) => <span style={{ fontSize: 12 }}><b>{yuan(r.quota_used_cents)}</b> / 余 {yuan(r.quota_remaining_cents)}</span> },
            { key: 'privacy', label: '取得关系/待查', render: (r) => (
              <span style={{ fontSize: 12 }}>
                {r.protocol === 'roster' ? `名册 ${r.roster_persons_held} 人/${r.roster_relationship_rows} 行`
                  : `断言 ${r.assertion_replied_count} 份`}
                {' '}· 待查 {r.assertion_pending_count} · 证据 {r.evidence_count}
                <br />同意 授{r.consent_granted_count}/撤{r.consent_withdrawn_count} · 案件 {r.adjustment_case_count}（追回 {yuan(r.adjustment_recover_cents)}）
              </span>) },
            { key: 'money', label: '承诺/实到/受限基金', render: (r) => (
              <span style={{ fontSize: 12 }}>承诺 {yuan(r.commitment_total_cents)}<br />实到核实 {yuan(r.arrival_total_cents)}（待核 {r.arrival_pending_count}）<br />
                受限基金 {r.restricted_funds.length} 只
              </span>) },
            { key: 'op', label: '操作', render: (r) => (
              <div className="btn-row">
                {r.status === 'open' && <CloseActivityButton id={r.id} onDone={refresh} />}
                {r.protocol === 'roster' && <VerifyRosterButton id={r.id} onDone={refresh} />}
              </div>) },
          ]}
          rows={ov.activities}
        />
      </Card>

      <div className="page-grid" style={{ gap: 16 }}>
        <CommitmentForm activities={ov.activities} onDone={refresh} />
        <ArrivalForm activities={ov.activities} onDone={refresh} />
      </div>

      <Card title="企业付款承诺（独立记账：承诺不形成余额、不等于获配、不到账不建基金）">
        <Table
          columns={[
            { key: 'commitment_no', label: '承诺号', render: (r) => <code style={{ fontSize: 11 }}>{r.commitment_no}</code> },
            { key: 'activity_id', label: '活动#' },
            { key: 'amount_cents', label: '承诺金额', render: (r) => yuan(r.amount_cents) },
            { key: 'event_date', label: '登记日' },
            { key: 'status', label: '状态', render: (r) => <QualBadge status={r.status} /> },
            { key: 'note', label: '备注' },
          ]}
          rows={ov.commitments}
        />
      </Card>

      <Card title="企业配捐实际到账核实（金额/币种通过才建 fund_kind=corp_match 受限基金；重复流水幂等）">
        <Table
          columns={[
            { key: 'external_ref', label: '企业流水号', render: (r) => <code style={{ fontSize: 11 }}>{r.external_ref}</code> },
            { key: 'activity_id', label: '活动#' },
            { key: 'notified_amount_cents', label: '到账金额', render: (r) => yuan(r.notified_amount_cents) },
            { key: 'duplicated', label: '重复通知', render: (r) => (r.duplicated ? <Badge tone="warn">是·只计一笔</Badge> : '否') },
            { key: 'status', label: '核实状态', render: (r) => <QualBadge status={r.status} /> },
            { key: 'fund_id', label: '受限基金#', render: (r) => r.fund_id ?? '—' },
            { key: 'verified_date', label: '核实日' },
            { key: 'reject_reason', label: '不符原因' },
            { key: 'op', label: '操作', render: (r) => r.status === 'pending'
              ? <VerifyArrivalButton id={r.id} onDone={refresh} /> : <span className="muted-text">已处理</span> },
          ]}
          rows={ov.arrivals}
        />
      </Card>

      <Card title="正式获配台账（服务端核定顺序；计算快照可展开；现金状态：已兑现/已用/未用）">
        <Table
          columns={[
            { key: 'seq', label: '顺序' },
            { key: 'award_no', label: '获配号', render: (r) => <code style={{ fontSize: 11 }}>{r.award_no}</code> },
            { key: 'activity_id', label: '活动#' },
            { key: 'person_key', label: '稳定自然人' },
            { key: 'granted_cents', label: '授予', render: (r) => yuan(r.granted_cents) },
            { key: 'revoked_cents', label: '核减', render: (r) => yuan(r.revoked_cents) },
            { key: 'effective_cents', label: '有效占额', render: (r) => <b>{yuan(r.effective_cents)}</b> },
            { key: 'cash', label: '到账兑现/已用/未用', render: (r) => (
              <span style={{ fontSize: 12 }}>兑现 {yuan(r.settled_cents)}<br />已用 {yuan(r.cash.used_cents)} · 未用 {yuan(r.cash.unused_settled_cents)}</span>) },
            { key: 'status', label: '状态', render: (r) => <QualBadge status={r.status} /> },
            { key: 'comp', label: '计算快照', render: (r) => (
              <details><summary className="muted-text" style={{ cursor: 'pointer' }}>查看</summary>
                <pre className="corp-json">{JSON.stringify(r.computation, null, 1)}</pre></details>) },
          ]}
          rows={ov.awards}
        />
      </Card>

      <RefundDonationForm donations={ov.donations} onDone={refresh} />

      <Card title="配捐调整/纠正案件（原捐退款重算或企业更正；受影响获配清单 + 三类处置，旧依据不抹除）">
        <Table
          columns={[
            { key: 'case_no', label: '案件号', render: (r) => <code style={{ fontSize: 11 }}>{r.case_no}</code> },
            { key: 'kind', label: '触发', render: (r) => <Badge tone={r.kind === 'enterprise_correction' ? 'bad' : 'warn'}>{r.kind === 'enterprise_correction' ? '企业更正' : '原捐退款'}</Badge> },
            { key: 'activity_id', label: '活动#' },
            { key: 'person_key', label: '自然人' },
            { key: 'source_ref', label: '来源证据号', render: (r) => <code style={{ fontSize: 11 }}>{r.source_ref}</code> },
            { key: 'total_reduce_cents', label: '核减合计', render: (r) => yuan(r.total_reduce_cents) },
            { key: 'splits', label: '撤未兑现/退回未用/人工追回', render: (r) => (
              <span style={{ fontSize: 12 }}>
                <span className="ok-text">{yuan(r.cancel_unfunded_cents)}</span> /
                <span className="warn-text"> {yuan(r.return_unused_cents)}</span> /
                <span style={{ color: 'var(--bad)' }}> {yuan(r.recover_used_cents)}</span>
              </span>) },
            { key: 'status', label: '案件状态', render: (r) => <QualBadge status={r.status} /> },
            { key: 'reason', label: '原因' },
          ]}
          rows={ov.cases}
        />
        <h4 className="mt16">案件明细行（每条受影响获配的处置拆分；已用部分登记人工追回）</h4>
        <Table
          columns={[
            { key: 'id', label: '明细#' },
            { key: 'case_id', label: '案件#' },
            { key: 'award_id', label: '获配#' },
            { key: 'person_key', label: '自然人' },
            { key: 'reduce_cents', label: '核减', render: (r) => yuan(r.reduce_cents) },
            { key: 'cancel_unfunded_cents', label: '撤承诺释放额度', render: (r) => yuan(r.cancel_unfunded_cents) },
            { key: 'return_unused_cents', label: '退回企业', render: (r) => yuan(r.return_unused_cents) },
            { key: 'recover_used_cents', label: '已用转追回', render: (r) => yuan(r.recover_used_cents) },
            { key: 'recovery_status', label: '追回状态', render: (r) => (
              r.recovery_status === 'pending' ? <Badge tone="bad">待人工追回</Badge>
                : r.recovery_status === 'resolved' ? <Badge tone="ok">已追回结清</Badge> : <span className="muted-text">无需追回</span>) },
            { key: 'op', label: '操作', render: (r) => r.recovery_status === 'pending'
              ? <ResolveRecoveryButton lineId={r.id} onDone={refresh} /> : <span className="muted-text">{r.recovery_note || '—'}</span> },
          ]}
          rows={ov.adjustment_lines}
        />
      </Card>

      <Card title="配捐资金退回记录（已实到未用；核减受限基金原始/可用，不把基金改负）">
        <Table
          columns={[
            { key: 'return_no', label: '退回号', render: (r) => <code style={{ fontSize: 11 }}>{r.return_no}</code> },
            { key: 'fund_id', label: '受限基金#' },
            { key: 'amount_cents', label: '退回金额', render: (r) => yuan(r.amount_cents) },
            { key: 'event_date', label: '日期' },
            { key: 'reason', label: '原因' },
          ]}
          rows={ov.fund_returns}
        />
      </Card>
    </div>
  )
}

function CloseActivityButton({ id, onDone }: { id: number; onDone: () => void }) {
  const [err, setErr] = useState<string | null>(null)
  return (<>
    <button className="btn small danger" onClick={async () => {
      if (!window.confirm('确认截止该配捐活动？截止后停新原捐进入，既有待查继续核实并只竞争剩余额度。')) return
      setErr(null)
      try { await api.post(`/api/corp/activities/${id}/close`); onDone() } catch (e: any) { setErr(e.message) }
    }}>截止活动</button>
    {err && <div className="error-line" style={{ marginTop: 4 }}>{err}</div>}
  </>)
}

function VerifyRosterButton({ id, onDone }: { id: number; onDone: () => void }) {
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  return (<>
    <button className="btn small ok" onClick={async () => {
      setErr(null); setMsg(null)
      try { const r = await api.post<any>(`/api/corp/roster/${id}/verify`); setMsg(`核验 ${r.verified_rows} 条名册关系`); onDone() }
      catch (e: any) { setErr(e.message) }
    }}>核验名册包</button>
    {msg && <div className="ok-line" style={{ marginTop: 4 }}>{msg}</div>}
    {err && <div className="error-line" style={{ marginTop: 4 }}>{err}</div>}
  </>)
}

function VerifyArrivalButton({ id, onDone }: { id: number; onDone: () => void }) {
  const [err, setErr] = useState<string | null>(null)
  return (<>
    <button className="btn primary small" onClick={async () => {
      setErr(null)
      try { await api.post(`/api/corp/arrivals/${id}/verify`); onDone() } catch (e: any) { setErr(e.message) }
    }}>核实并建受限基金</button>
    {err && <div className="error-line" style={{ marginTop: 4 }}>{err}</div>}
  </>)
}

function ResolveRecoveryButton({ lineId, onDone }: { lineId: number; onDone: () => void }) {
  const [err, setErr] = useState<string | null>(null)
  return (<>
    <button className="btn small warn" onClick={async () => {
      const note = window.prompt('登记人工追回结果（可填追回说明）：', '人工追回已到账（演练登记）') ?? ''
      setErr(null)
      try { await api.post(`/api/corp/adjustment-lines/${lineId}/recover`, { note }); onDone() }
      catch (e: any) { setErr(e.message) }
    }}>登记追回结清</button>
    {err && <div className="error-line" style={{ marginTop: 4 }}>{err}</div>}
  </>)
}

function CommitmentForm({ activities, onDone }: { activities: any[]; onDone: () => void }) {
  const [form, setForm] = useState({ activity_id: activities[0]?.id ?? 1, amount_yuan: '400', note: '企业付款承诺（演练）' })
  const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null)
  return (
    <Card title="登记企业付款承诺（企业财务模拟端动作的平台财务侧入口）">
      <div className="form-grid">
        <Field label="活动"><select value={form.activity_id} onChange={(e) => setForm({ ...form, activity_id: +e.target.value })}>
          {activities.map((a) => <option key={a.id} value={a.id}>{ACTIVITY_LABEL(a)}</option>)}
        </select></Field>
        <Field label="承诺金额（元）"><input value={form.amount_yuan} onChange={(e) => setForm({ ...form, amount_yuan: e.target.value })} /></Field>
        <Field label="备注"><input value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
      </div>
      <button className="btn primary" onClick={async () => {
        setErr(null); setMsg(null)
        try {
          const r = await api.post<any>('/api/corp/commitments', {
            activity_id: form.activity_id, amount_cents: Math.round(parseFloat(form.amount_yuan) * 100), note: form.note })
          setMsg(`承诺 ${r.commitment_no} 已登记（不形成余额）`); onDone()
        } catch (e: any) { setErr(e.message) }
      }}>登记承诺</button>
      <Msg ok={msg} err={err} />
    </Card>
  )
}

function ArrivalForm({ activities, onDone }: { activities: any[]; onDone: () => void }) {
  const [form, setForm] = useState({
    activity_id: activities[0]?.id ?? 1, external_ref: `REF-CORP-${Date.now()}`,
    amount_yuan: '100', arrived_at: '2026-03-03' })
  const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null)
  return (
    <Card title="登记企业到账通知（相同流水号重复通知只计一笔）">
      <div className="form-grid">
        <Field label="活动"><select value={form.activity_id} onChange={(e) => setForm({ ...form, activity_id: +e.target.value })}>
          {activities.map((a) => <option key={a.id} value={a.id}>{ACTIVITY_LABEL(a)}</option>)}
        </select></Field>
        <Field label="企业银行流水号（唯一）"><input value={form.external_ref} onChange={(e) => setForm({ ...form, external_ref: e.target.value })} /></Field>
        <Field label="到账金额（元）"><input value={form.amount_yuan} onChange={(e) => setForm({ ...form, amount_yuan: e.target.value })} /></Field>
        <Field label="到账日期"><input type="date" value={form.arrived_at} onChange={(e) => setForm({ ...form, arrived_at: e.target.value })} /></Field>
      </div>
      <button className="btn primary" onClick={async () => {
        setErr(null); setMsg(null)
        try {
          const r = await api.post<any>('/api/corp/arrivals/report', {
            activity_id: form.activity_id, external_ref: form.external_ref,
            amount_cents: Math.round(parseFloat(form.amount_yuan) * 100),
            currency: 'CNY', arrived_at: form.arrived_at })
          setMsg(r.duplicated ? '重复流水号：已标记 duplicated，只计第一笔' : '到账通知已登记，待核实')
          onDone()
        } catch (e: any) { setErr(e.message) }
      }}>提报企业到账</button>
      <Msg ok={msg} err={err} />
    </Card>
  )
}

function RefundDonationForm({ donations, onDone }: { donations: any[]; onDone: () => void }) {
  const [did, setDid] = useState<number | ''>('')
  const [amount, setAmount] = useState('')
  const [reason, setReason] = useState('')
  const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null)
  const selected = donations.find((d) => d.id === did)
  return (
    <Card title="原捐退款与配捐重算（退款减少净合格本金；自动生成调整案件并按三类处置；不直接改负基金）">
      <div className="form-grid">
        <Field label="原捐行（活动/自然人/流水/净本金）">
          <select value={did} onChange={(e) => {
            const id = e.target.value ? +e.target.value : ''
            setDid(id)
            const d = donations.find((x) => x.id === id)
            setAmount(d ? String(d.net_cents / 100) : '')
          }}>
            <option value="">— 选择原捐行 —</option>
            {donations.map((d) => (
              <option key={d.id} value={d.id}>
                #{d.id} 活动{d.activity_id} {d.person_key} {d.external_ref} · 净 {yuan(d.net_cents)} · {CORP_QUAL_LABEL[d.qual_status] ?? d.qual_status}
              </option>
            ))}
          </select>
        </Field>
        <Field label="退款金额（元，不超过净本金）"><input value={amount} onChange={(e) => setAmount(e.target.value)} /></Field>
        <Field label="退款原因"><input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="如捐方撤回原捐" /></Field>
      </div>
      <button className="btn danger" disabled={did === ''} onClick={async () => {
        setErr(null); setMsg(null)
        try {
          await api.post(`/api/corp/donations/${did}/refund`, {
            amount_cents: Math.round(parseFloat(amount || '0') * 100), reason })
          setMsg('原捐退款已登记：应配已重算，受影响获配按 撤承诺/退回/追回 处置并生成案件')
          onDone()
        } catch (e: any) { setErr(e.message) }
      }}>办理原捐退款并重算配捐{selected ? `（净本金 ${yuan(selected.net_cents)}）` : ''}</button>
      <Msg ok={msg} err={err} />
    </Card>
  )
}

/* ================================================================ 核查员端：证据解释 */
export function CorporateReviewerPanel() {
  const { tick } = useRefresh()
  const { data: evs, err } = useLoad<any[]>('/api/corp/review/evidence', tick)
  const { data: cases } = useLoad<any>('/api/corp/review/cases', tick)
  const [selected, setSelected] = useState<number | null>(null)
  const [explain, setExplain] = useState<any>(null)
  const [exErr, setExErr] = useState<string | null>(null)

  useEffect(() => {
    if (selected == null) { setExplain(null); return }
    setExErr(null)
    api.get<any>(`/api/corp/review/evidence/${selected}/explain`).then(setExplain).catch((e) => setExErr(e.message))
  }, [selected, tick])

  return (
    <>
      <Card title="企业配捐核查 · 证据解释（脱敏：只见稳定工号/脱敏姓名与判定依据；不见身份证号与完整人事明细）">
        {err && <ErrorLine message={err} />}
        <Table
          columns={[
            { key: 'evidence_no', label: '平台证据号', render: (r) => <code style={{ fontSize: 11 }}>{r.evidence_no}</code> },
            { key: 'activity_no', label: '活动号' },
            { key: 'protocol', label: '协议', render: (r) => <ProtocolTag protocol={r.protocol} /> },
            { key: 'person_key', label: '稳定自然人' },
            { key: 'person_name_masked', label: '脱敏姓名' },
            { key: 'donation_date', label: '捐赠发生日' },
            { key: 'verdict', label: '判定', render: (r) => <QualBadge status={r.verdict} /> },
            { key: 'corp_evidence_no', label: '企业证据号', render: (r) => <code style={{ fontSize: 11 }}>{r.corp_evidence_no}</code> },
            { key: 'correction_case_id', label: '更正案件', render: (r) => r.correction_case_id ? <Badge tone="bad">案件#{r.correction_case_id}</Badge> : '—' },
            { key: 'op', label: '解释', render: (r) => <button className="btn small" onClick={() => setSelected(r.id)}>查看证据链</button> },
          ]}
          rows={evs || []}
        />
      </Card>
      {explain && (
        <Card title={`证据解释：${explain.evidence?.evidence_no ?? selected}`}
          extra={<button className="btn small ghost" style={{ color: 'var(--text)', borderColor: 'var(--line)' }} onClick={() => setSelected(null)}>关闭</button>}>
          <div className="banner ok">{explain.explanation}</div>
          <div className="corp-chain">
            <span>活动号：<code>{explain.chain.activity_no}</code></span>
            <span>平台请求号：<code>{explain.chain.request_evidence_no || '—'}</code></span>
            <span>平台证据号：<code>{explain.chain.platform_evidence_no}</code></span>
            <span>企业证据号：<code>{explain.chain.enterprise_evidence_no}</code></span>
            <span>稳定自然人：<code>{explain.chain.person_key}</code></span>
            <span>捐赠发生日：<code>{explain.chain.donation_date}</code></span>
          </div>
          <h4 className="mt16">判定依据（区间覆盖/等待时长/“现在在职”未采用）</h4>
          <pre className="corp-json">{JSON.stringify(explain.evidence?.basis ?? {}, null, 1)}</pre>
          {exErr && <ErrorLine message={exErr} />}
          <h4 className="mt16">关联原捐与获配</h4>
          <Table
            columns={[
              { key: 'id', label: '原捐#' }, { key: 'external_ref', label: '流水' },
              { key: 'amount_cents', label: '金额', render: (r) => yuan(r.amount_cents) },
              { key: 'status', label: '状态', render: (r) => <QualBadge status={r.status} /> },
            ]}
            rows={explain.donations}
          />
          <Table
            columns={[
              { key: 'award_no', label: '获配号' }, { key: 'seq', label: '顺序' },
              { key: 'effective_cents', label: '有效额', render: (r) => yuan(r.effective_cents) },
              { key: 'status', label: '状态', render: (r) => <QualBadge status={r.status} /> },
            ]}
            rows={explain.awards}
          />
        </Card>
      )}
      <Card title="调整/纠正案件与受影响获配清单（核查员只读；旧依据与旧获配保留）">
        <Table
          columns={[
            { key: 'case_no', label: '案件号', render: (r) => <code style={{ fontSize: 11 }}>{r.case_no}</code> },
            { key: 'kind', label: '触发', render: (r) => <Badge tone={r.kind === 'enterprise_correction' ? 'bad' : 'warn'}>{r.kind === 'enterprise_correction' ? '企业更正' : '原捐退款'}</Badge> },
            { key: 'activity_id', label: '活动#' }, { key: 'person_key', label: '自然人' },
            { key: 'source_ref', label: '来源证据', render: (r) => <code style={{ fontSize: 11 }}>{r.source_ref}</code> },
            { key: 'total_reduce_cents', label: '核减', render: (r) => yuan(r.total_reduce_cents) },
            { key: 'splits', label: '撤/退/追回', render: (r) => `${yuan(r.cancel_unfunded_cents)} / ${yuan(r.return_unused_cents)} / ${yuan(r.recover_used_cents)}` },
            { key: 'status', label: '状态', render: (r) => <QualBadge status={r.status} /> },
          ]}
          rows={cases?.cases ?? []}
        />
        <Table
          columns={[
            { key: 'id', label: '明细#' }, { key: 'case_id', label: '案件#' }, { key: 'award_id', label: '获配#' },
            { key: 'reduce_cents', label: '核减', render: (r) => yuan(r.reduce_cents) },
            { key: 'cancel_unfunded_cents', label: '撤承诺', render: (r) => yuan(r.cancel_unfunded_cents) },
            { key: 'return_unused_cents', label: '退回', render: (r) => yuan(r.return_unused_cents) },
            { key: 'recover_used_cents', label: '人工追回', render: (r) => yuan(r.recover_used_cents) },
            { key: 'recovery_status', label: '追回状态', render: (r) => <QualBadge status={r.recovery_status === 'none' ? 'effective' : r.recovery_status} /> },
          ]}
          rows={cases?.adjustment_lines ?? []}
        />
      </Card>
    </>
  )
}

/* ================================================================ 企业模拟端（HR / 企业财务登录） */
export function EnterprisePage() {
  const { tick, refresh } = useRefresh()
  const { data: me } = useLoad<any>('/api/me', tick)
  const { data: con, err, reload } = useLoad<any>('/api/enterprise/console', tick)
  const [tab, setTab] = useState('assertions')
  useEffect(() => { if (me?.role === 'enterprise_finance') setTab('money') }, [me?.role])

  if (!con) return <Card title="企业活动与资格接口模拟端"><ErrorLine message={err ?? '加载中…'} /></Card>
  const tabs = [
    ['assertions', '资格断言箱'],
    ['roster', '名册与更正'],
    ['directory', `员工目录（${con.employees.length}）`],
    ['money', '企业承诺与到账'],
  ] as const
  return (
    <div>
      <Card title="企业侧接口模拟端（星澜制造有限公司 · 本地虚构）"
        extra={<ClockPill today={con.sim_today} />}>
        <div className="banner warn">
          本端代表<b>外部企业系统</b>：持有 20 名员工完整身份与历史在职区间（含身份证号，仅本端角色可见）；
          平台按协议只取得名册关系或逐笔断言。断言按模拟时钟「请求后 1 日」到期交付；
          企业返回的“现在在职”不得用于历史捐赠资格判定。
        </div>
      </Card>
      <div className="tabs">
        {tabs.map(([k, label]) => (
          <button key={k} className={`tab ${tab === k ? 'active' : ''}`} onClick={() => setTab(k)}>{label}</button>
        ))}
      </div>
      {tab === 'assertions' && <AssertionTab con={con} onDone={() => { refresh(); reload() }} />}
      {tab === 'roster' && <RosterTab con={con} onDone={() => { refresh(); reload() }} />}
      {tab === 'directory' && <DirectoryTab con={con} />}
      {tab === 'money' && <EnterpriseMoneyTab con={con} onDone={() => { refresh(); reload() }} />}
    </div>
  )
}

function AssertionTab({ con, onDone }: { con: any; onDone: () => void }) {
  const [preset, setPreset] = useState<Record<number, string>>({})
  const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null)
  const [sweepOut, setSweepOut] = useState<any[] | null>(null)
  async function sweep() {
    setErr(null); setMsg(null)
    try { const r = await api.post<any>('/api/enterprise/assertions/sweep'); setSweepOut(r.delivered); setMsg(`已交付 ${r.count} 份到期断言`); onDone() }
    catch (e: any) { setErr(e.message) }
  }
  async function applyPreset(id: number) {
    setErr(null); setMsg(null)
    try {
      await api.post(`/api/enterprise/assertions/${id}/preset`, { outcome: preset[id] ?? 'qualified' })
      setMsg('预置回复已更新（交付时生效）'); onDone()
    } catch (e: any) { setErr(e.message) }
  }
  return (
    <div className="page-grid">
      <Card title="资格断言收件箱（平台逐笔请求；HR 可预置演练回复，按模拟时钟交付）">
        <div className="btn-row" style={{ marginBottom: 10 }}>
          <button className="btn primary" onClick={sweep}>按模拟时钟交付所有到期断言</button>
          {sweepOut && <span className="muted-text">本次交付：{sweepOut.map((d) => `${d.assertion_no?.slice(-6)}=${d.result}`).join('，')}</span>}
        </div>
        <Msg ok={msg} err={err} />
        <Table
          columns={[
            { key: 'assertion_no', label: '企业断言证据号', render: (r) => <code style={{ fontSize: 11 }}>{r.assertion_no}</code> },
            { key: 'activity_no', label: '活动号' },
            { key: 'person_key', label: '自然人', render: (r) => `${r.person_key} ${r.person_name}` },
            { key: 'donation_date', label: '捐赠发生日' },
            { key: 'due_date', label: '回复到期（请求+1日）' },
            { key: 'preset_outcome', label: '预置结果', render: (r) => (
              <select value={preset[r.id] ?? r.preset_outcome}
                onChange={(e) => setPreset({ ...preset, [r.id]: e.target.value })}>
                <option value="qualified">qualified 合格</option>
                <option value="not_qualified">not_qualified 不合格</option>
                <option value="unknown">unknown 持续未知</option>
              </select>) },
            { key: 'interval', label: '回传在职区间', render: (r) => <span style={{ fontSize: 12 }}>{r.interval_from} ~ {r.interval_to ?? '至今'}（现在在职={String(r.current_employed)}）</span> },
            { key: 'delivered', label: '交付状态', render: (r) => r.delivered
              ? <Badge tone="ok">已交付 {r.delivered_date}</Badge> : <Badge tone="warn">待交付</Badge> },
            { key: 'op', label: '操作', render: (r) => r.delivered ? <span className="muted-text">已终态</span>
              : <button className="btn small" onClick={() => applyPreset(r.id)}>保存预置</button> },
          ]}
          rows={con.assertions}
        />
      </Card>
      <CorrectAssertionCard con={con} onDone={onDone} />
    </div>
  )
}

function CorrectAssertionCard({ con, onDone }: { con: any; onDone: () => void }) {
  const delivered = (con.assertions || []).filter((a: any) => a.delivered)
  const [id, setId] = useState<number | ''>(delivered[0]?.id ?? '')
  const [outcome, setOutcome] = useState('not_qualified')
  const [reason, setReason] = useState('企业复核更正：捐赠日不在职')
  const [ivFrom, setIvFrom] = useState('2025-09-01')
  const [ivTo, setIvTo] = useState('2026-02-28')
  const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null)
  return (
    <Card title="已交付断言的企业纠正（生成纠正断言/新证据，重判并形成受影响获配案件；旧依据保留）">
      <div className="form-grid">
        <Field label="选择已交付断言">
          <select value={id} onChange={(e) => setId(e.target.value ? +e.target.value : '')}>
            <option value="">— 选择 —</option>
            {delivered.map((a: any) => (
              <option key={a.id} value={a.id}>{a.assertion_no} · {a.activity_no} · {a.person_key} · {a.donation_date}</option>
            ))}
          </select>
        </Field>
        <Field label="纠正结论">
          <select value={outcome} onChange={(e) => setOutcome(e.target.value)}>
            <option value="not_qualified">not_qualified 纠正为不合格</option>
            <option value="qualified">qualified 纠正为合格</option>
            <option value="unknown">unknown 改为持续未知</option>
          </select>
        </Field>
        <Field label="纠正后区间起"><input type="date" value={ivFrom} onChange={(e) => setIvFrom(e.target.value)} /></Field>
        <Field label="纠正后区间止（空=至今）"><input type="date" value={ivTo} onChange={(e) => setIvTo(e.target.value)} /></Field>
        <Field label="纠正原因"><input value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </div>
      <button className="btn danger" disabled={id === ''} onClick={async () => {
        setErr(null); setMsg(null)
        try {
          const r = await api.post<any>(`/api/enterprise/assertions/${id}/correct`, {
            outcome, reason, interval_from: ivFrom || null, interval_to: ivTo || null })
          setMsg(`纠正已应用：新证据判定 ${r.verdict}；受影响案件 ${r.case_id ?? '无（无获配影响）'}`)
          onDone()
        } catch (e: any) { setErr(e.message) }
      }}>提交断言纠正</button>
      <Msg ok={msg} err={err} />
    </Card>
  )
}

function RosterTab({ con, onDone }: { con: any; onDone: () => void }) {
  const activities: any[] = (con.roster_relationships || []).reduce((acc: any[], r: any) => {
    if (!acc.find((a) => a.id === r.activity_id)) acc.push({ id: r.activity_id })
    return acc
  }, [])
  const [corr, setCorr] = useState({ activity_id: activities[0]?.id ?? 2, person_key: 'EMP-003', valid_from: '2025-09-01', valid_to: '2026-02-28', reason: '' })
  const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null)
  const [uploadText, setUploadText] = useState('')
  const [upMsg, setUpMsg] = useState<string | null>(null); const [upErr, setUpErr] = useState<string | null>(null)

  async function submitCorrection() {
    setErr(null); setMsg(null)
    try {
      const r = await api.post<any>('/api/enterprise/roster/correction', {
        ...corr, valid_to: corr.valid_to || null, reason: corr.reason || '企业名册更正' })
      setMsg(`更正 ${r.correction_no} 已应用；资格翻转 ${r.changed_dates.length} 个捐赠日；受影响案件 ${r.case_id ?? '无'}`)
      onDone()
    } catch (e: any) { setErr(e.message) }
  }
  async function upload() {
    setUpErr(null); setUpMsg(null)
    try {
      const entries = JSON.parse(uploadText)
      const r = await api.post<any>('/api/enterprise/roster/upload', {
        activity_id: Number((document.getElementById('roster-upload-activity') as HTMLSelectElement)?.value ?? corr.activity_id),
        entries })
      setUpMsg(`名册包 ${r.evidence_no} 已提交（${r.entry_count} 条），待平台核验`)
      onDone()
    } catch (e: any) { setUpErr(e.message || 'JSON 解析失败') }
  }
  function fillTemplate() {
    setUploadText(JSON.stringify([
      { person_key: 'EMP-101', name: '示例员工', id_number: '310101199001010000', valid_from: '2024-01-01', valid_to: null },
    ], null, 2))
  }
  return (
    <div className="page-grid">
      <Card title="名册关系（平台持有的版本化关系；更正不删旧行，旧版置 corrected）">
        <Table
          columns={[
            { key: 'activity_id', label: '活动#' },
            { key: 'person_key', label: '稳定自然人' },
            { key: 'person_name', label: '姓名' },
            { key: 'id_number_masked', label: '脱敏证件号' },
            { key: 'evidence_no', label: '名册证据号', render: (r) => <code style={{ fontSize: 11 }}>{r.evidence_no}#v{r.version}</code> },
            { key: 'interval', label: '在职区间', render: (r) => `${r.valid_from} ~ ${r.valid_to ?? '至今'}` },
            { key: 'status', label: '版本状态', render: (r) => <Badge tone={r.status === 'active' ? 'ok' : 'muted'}>{r.status}</Badge> },
            { key: 'verified_date', label: '平台核验日' },
          ]}
          rows={con.roster_relationships}
        />
      </Card>
      <Card title="提交名册更正（驱动平台重判 + 受影响获配清单/已付案件）">
        <div className="form-grid">
          <Field label="活动"><select value={corr.activity_id} onChange={(e) => setCorr({ ...corr, activity_id: +e.target.value })}>
            {activities.map((a) => <option key={a.id} value={a.id}>活动#{a.id}</option>)}
          </select></Field>
          <Field label="稳定员工号"><input value={corr.person_key} onChange={(e) => setCorr({ ...corr, person_key: e.target.value })} /></Field>
          <Field label="新区间起"><input type="date" value={corr.valid_from} onChange={(e) => setCorr({ ...corr, valid_from: e.target.value })} /></Field>
          <Field label="新区间止（空=至今）"><input type="date" value={corr.valid_to} onChange={(e) => setCorr({ ...corr, valid_to: e.target.value })} /></Field>
          <Field label="更正原因"><input value={corr.reason} onChange={(e) => setCorr({ ...corr, reason: e.target.value })} /></Field>
        </div>
        <button className="btn danger" onClick={submitCorrection}>提交名册更正并触发重判</button>
        <Msg ok={msg} err={err} />
      </Card>
      <Card title="上传完整名册包（JSON 数组；平台核验后本地可查，平台只存脱敏证件号）">
        <div className="action-box" style={{ marginBottom: 8 }}>
          <select id="roster-upload-activity" defaultValue={2}>
            <option value={2}>CORP-ROSTER（活动#2）</option>
            <option value={1}>CORP-MAIN（活动#1）</option>
          </select>
          <button className="btn small" onClick={fillTemplate}>插入示例行模板</button>
        </div>
        <textarea className="corp-json-input" rows={6} placeholder='[{"person_key":"EMP-101","name":"示例","id_number":"...","valid_from":"2024-01-01","valid_to":null}]'
          value={uploadText} onChange={(e) => setUploadText(e.target.value)} />
        <div style={{ marginTop: 8 }}><button className="btn primary" onClick={upload}>提交名册包</button></div>
        <Msg ok={upMsg} err={upErr} />
      </Card>
    </div>
  )
}

function DirectoryTab({ con }: { con: any }) {
  return (
    <Card title={`企业员工稳定自然人目录（${con.employees.length} 人 · 含完整证件号与历史区间；仅企业模拟端角色可见）`}>
      <div className="banner bad">隐私红线演练：同名的 EMP-007 与 EMP-013 都叫「张伟」，但工号/身份证/区间不同；平台断言路线不会取得本目录，名册路线也只收到活动所需关系且证件号脱敏存储。</div>
      <Table
        columns={[
          { key: 'person_key', label: '稳定员工号' },
          { key: 'name', label: '姓名' },
          { key: 'id_number', label: '身份证号（企业端可见）', render: (r) => <code style={{ fontSize: 12 }}>{r.id_number}</code> },
          { key: 'intervals', label: '历史在职区间', render: (r) => (
            <span style={{ fontSize: 12 }}>{r.intervals.map((i: any) => `${i.valid_from}~${i.valid_to ?? '至今'}`).join('；')}</span>) },
          { key: 'note', label: '备注' },
        ]}
        rows={con.employees}
      />
    </Card>
  )
}

function EnterpriseMoneyTab({ con, onDone }: { con: any; onDone: () => void }) {
  const [cForm, setCForm] = useState({ activity_id: 1, amount_yuan: '400', note: '企业配捐付款承诺' })
  const [aForm, setAForm] = useState({ activity_id: 1, external_ref: `REF-ENT-${Date.now()}`, amount_yuan: '250', arrived_at: '2026-03-03' })
  const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null)
  async function post(path: string, body: any, okMsg: string) {
    setErr(null); setMsg(null)
    try { await api.post(path, body); setMsg(okMsg); onDone() } catch (e: any) { setErr(e.message) }
  }
  return (
    <div className="page-grid">
      <Card title="企业付款承诺登记（承诺与正式获配、实际到账分开）">
        <div className="form-grid">
          <Field label="活动"><select value={cForm.activity_id} onChange={(e) => setCForm({ ...cForm, activity_id: +e.target.value })}>
            <option value={1}>CORP-MAIN</option><option value={2}>CORP-ROSTER</option><option value={3}>CORP-EDGE</option>
          </select></Field>
          <Field label="承诺金额（元）"><input value={cForm.amount_yuan} onChange={(e) => setCForm({ ...cForm, amount_yuan: e.target.value })} /></Field>
          <Field label="备注"><input value={cForm.note} onChange={(e) => setCForm({ ...cForm, note: e.target.value })} /></Field>
        </div>
        <button className="btn primary" onClick={() => post('/api/enterprise/commitments', {
          activity_id: cForm.activity_id, amount_cents: Math.round(parseFloat(cForm.amount_yuan) * 100), note: cForm.note }, '承诺已登记（不形成平台余额）')}>登记付款承诺</button>
      </Card>
      <Card title="企业配捐到账通知（提交平台财务核实；一笔到账不得均分给报名人）">
        <div className="form-grid">
          <Field label="活动"><select value={aForm.activity_id} onChange={(e) => setAForm({ ...aForm, activity_id: +e.target.value })}>
            <option value={1}>CORP-MAIN</option><option value={2}>CORP-ROSTER</option><option value={3}>CORP-EDGE</option>
          </select></Field>
          <Field label="企业流水号"><input value={aForm.external_ref} onChange={(e) => setAForm({ ...aForm, external_ref: e.target.value })} /></Field>
          <Field label="到账金额（元）"><input value={aForm.amount_yuan} onChange={(e) => setAForm({ ...aForm, amount_yuan: e.target.value })} /></Field>
          <Field label="到账日期"><input type="date" value={aForm.arrived_at} onChange={(e) => setAForm({ ...aForm, arrived_at: e.target.value })} /></Field>
        </div>
        <button className="btn primary" onClick={() => post('/api/enterprise/arrivals', {
          activity_id: aForm.activity_id, external_ref: aForm.external_ref,
          amount_cents: Math.round(parseFloat(aForm.amount_yuan) * 100), currency: 'CNY', arrived_at: aForm.arrived_at },
          '到账通知已提交；重复流水号幂等')}>提报到账</button>
        <Msg ok={msg} err={err} />
      </Card>
      <Card title="企业承诺记录">
        <Table columns={[
          { key: 'commitment_no', label: '承诺号', render: (r) => <code style={{ fontSize: 11 }}>{r.commitment_no}</code> },
          { key: 'activity_id', label: '活动#' }, { key: 'amount_cents', label: '金额', render: (r) => yuan(r.amount_cents) },
          { key: 'event_date', label: '日期' }, { key: 'note', label: '备注' },
        ]} rows={con.commitments || []} />
      </Card>
      <Card title="企业到账记录（平台核实状态）">
        <Table columns={[
          { key: 'external_ref', label: '流水号', render: (r) => <code style={{ fontSize: 11 }}>{r.external_ref}</code> },
          { key: 'activity_id', label: '活动#' }, { key: 'notified_amount_cents', label: '金额', render: (r) => yuan(r.notified_amount_cents) },
          { key: 'duplicated', label: '重复', render: (r) => r.duplicated ? '是' : '否' },
          { key: 'status', label: '平台核实', render: (r) => <QualBadge status={r.status} /> },
          { key: 'fund_id', label: '受限基金#' },
        ]} rows={con.arrivals || []} />
      </Card>
    </div>
  )
}
