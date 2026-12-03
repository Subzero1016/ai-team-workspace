"use client";
import { Button } from "../components/ui/button";
import { useEffect, useRef, useState } from "react";
import { stageName } from "./operations";
import { EventInfo } from "./workspace-views";
import { workspaceHeaders, statusText } from "./client";
import { Download, FileText, Plus, Upload } from "lucide-react";
import { Choices, date, planVersion, metric, validMetric, decimal, Empty, Field, fields, list, limits, Limits, request, useResource, Row, Status, string, Title, useCall, useRows } from "./client";

async function streamBatch(id: string, after: number, signal: AbortSignal, read: (row: Row) => void, includeDeltas: boolean) {
  // Abort a pending connection, but close an established stream through its reader.
  const connecting = new AbortController();
  const stopConnecting = () => connecting.abort();
  signal.addEventListener("abort", stopConnecting, { once: true });
  let response: Response;
  try {
    response = await fetch(`/api/runs/${id}/stream?after=${after}&include_deltas=${includeDeltas}`, { signal: connecting.signal, headers: workspaceHeaders() });
  } finally {
    signal.removeEventListener("abort", stopConnecting);
  }
  if (!response.ok || !response.body) throw new Error("无法订阅任务事件");
  const stream = response.body.getReader();
  const stopReading = () => { void stream.cancel().catch(() => {}); };
  signal.addEventListener("abort", stopReading, { once: true });
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    if (signal.aborted) { stopReading(); return; }
    for (;;) {
      const result = await stream.read();
      if (result.done) break;
      buffer += decoder.decode(result.value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      for (const frame of frames) {
        const data = frame.split("\n").find(line => line.startsWith("data: "));
        if (data) read(JSON.parse(data.slice(6)) as Row);
      }
    }
  } finally {
    signal.removeEventListener("abort", stopReading);
    stream.releaseLock();
  }
}

export async function readStream(id: string, signal: AbortSignal, read: (row: Row) => void, {cursor = 0, includeDeltas = true} = {}) {
  // React development mode can dispose a subscription immediately after mounting it.
  await Promise.resolve();
  while (!signal.aborted) {
    try {
      await streamBatch(id, cursor, signal, row => {
        const sequence = Number(row.id);
        if (!signal.aborted && sequence > cursor) { cursor = sequence; read(row); }
      }, includeDeltas);
      if (signal.aborted) return;
      const run = await request<Row>("/runs/" + id);
      if (["success", "failed", "cancelled", "paused", "approval"].includes(run.status || "")) return;
    } catch (error) {
      if (signal.aborted) return;
      if (!(error instanceof TypeError) && navigator.onLine) throw error;
    }
    await new Promise(done => setTimeout(done, 900));
  }
}

export function Tasks({ initial }: { initial: string }) {
  const [route,queryString]=initial.split("?");
  const preset=new URLSearchParams(queryString);
  const [id, setId] = useState(["new","approvals","failed","running","delivered"].includes(route)?"":route);
  const [listOpen,setListOpen]=useState(!id && route!=="new");
  const [queued,setQueued]=useState("");
  const [project, setProject] = useState(preset.get("project") ?? "*");
  const [filtersOpen,setFiltersOpen]=useState(false);
  const [board,setBoard]=useState(false);
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(route==="new");
  const [filter,setFilter]=useState(route==="delivered"?"success":route==="approvals"?"approval":["failed","running"].includes(route)?route:"");
  const [query,setQuery]=useState("");
  const [priority,setPriority]=useState("");
  const [owner,setOwner]=useState("");
  const agents=useRows("/agents").rows;
  const projects = useRows("/projects").rows;
  const { rows, loading, error } = useRows(`/runs?${project === "*" ? "all_projects=true" : "project=" + project}&state=${filter}&agent=${owner}&offset=${offset}&q=${encodeURIComponent(query)}&priority=${priority}`, true, 1100);
  const listed = rows.find(row => row.id === id);
  const detail = useResource<Row>("/runs/" + id, 1100, !!id && !listed);
  const active = listed || (id ? detail.data : rows[0]);
  const ids = new Set(rows.map(row => row.id));
  const children = new Map<string, Row[]>();
  for (const row of rows) {
    const parent = row.parent || "";
    const siblings = children.get(parent);
    if (siblings) siblings.push(row);
    else children.set(parent, [row]);
  }
  function item(row: Row, depth = 0) {
    return <div key={row.id}><button style={{ marginInlineStart: depth * 14 }} className={`item run-item ${row.id === active?.id ? "selected" : ""}`} onClick={() => { setId(row.id); history.replaceState(null,"","#tasks/"+row.id); setCreating(false); }}>
      <div><strong>{row.title}</strong><small>{date(row.created)}</small></div><Status status={row.verification_required?"verification":row.status}/></button>
      {children.get(row.id)?.map(child => item(child, depth + 1))}</div>;
  }
  return <><Title title="任务工作台" detail="分派任务，追踪子任务、审批、日志和交付成果。">
    <Button onClick={() => {setCreating(true);setListOpen(false);setQueued("");}}><Plus size={17}/>分派任务</Button></Title>
    <div className="segmented"><button aria-expanded={listOpen} onClick={()=>setListOpen(!listOpen)}>{listOpen?"收起任务列表":"展开任务列表"}</button><button aria-pressed={!board} onClick={()=>setBoard(false)}>任务列表</button><button aria-pressed={board} onClick={()=>setBoard(true)}>状态看板</button></div>
    {board&&<section className="board">{["queued","waiting","running","approval","success","failed","paused","cancelled"].map(s=><div key={s}><h2><Status status={s}/> <small>{rows.filter(r=>r.status===s).length}</small></h2>{rows.filter(r=>r.status===s).slice(0,16).map(r=><button key={r.id} className="item" onClick={()=>{setId(r.id);setBoard(false);setCreating(false);history.replaceState(null,"","#tasks/"+r.id);}}><div><strong>{r.title}</strong><small>{agents.find(a=>a.id===r.agent)?.name||"工作流"} · {r.priority==="high"?"高":r.priority==="low"?"低":"普通"}优先级</small></div></button>)}</div>)}</section>}
    {queued && <p role="status" className="queue-notice">{queued} 已进入执行队列</p>}
    <div className={"split tasks-split"+(listOpen?"":" list-closed")}><aside hidden={!listOpen} className="card panel list-pane">
      <input aria-label="搜索任务" placeholder="搜索任务标题" value={query} maxLength={120} onChange={e=>{setQuery(e.target.value);setOffset(0);setId("");}}/>
      <button className="mobile-filters" aria-expanded={filtersOpen} onClick={()=>setFiltersOpen(!filtersOpen)}>筛选（{[priority,owner,filter,project!=="*"].filter(Boolean).length}）</button>
      <div className={"task-filters "+(filtersOpen?"expanded":"")}><Field label="优先级筛选"><select value={priority} onChange={e=>{setPriority(e.target.value);setOffset(0);setId("");}}><option value="">全部优先级</option><option value="high">高</option><option value="normal">普通</option><option value="low">低</option></select></Field>
      <Field label="项目过滤"><select value={project} onChange={e => { setId(""); setOffset(0); setProject(e.target.value); }}><option value="*">所有项目</option><option value="">个人工作区</option>
        {projects.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></Field>
      <div className="filter-row"><select aria-label="任务状态" value={filter} onChange={e=>{setFilter(e.target.value);setOffset(0);setId("");}}><option value="">全部状态</option>{["queued","waiting","running","approval","paused","success","failed","cancelled","skipped"].map(s=><option key={s} value={s}>{statusText[s]}</option>)}</select><select aria-label="负责人筛选" value={owner} onChange={e=>{setOwner(e.target.value);setOffset(0);setId("");}}><option value="">全部员工</option>{agents.map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select></div>
      </div>{error && <div className="notice">{error}</div>}
      {rows.filter(row => !ids.has(row.parent || "")).map(row => item(row))}
      {(offset > 0 || rows.length === 200) && <div className="toolbar">
        <button disabled={offset === 0} onClick={() => { setOffset(offset - 200); setId(""); }}>上一页</button>
        <button disabled={rows.length < 200} onClick={() => { setOffset(offset + 200); setId(""); }}>下一页</button>
      </div>}
      {!loading && !rows.length && <Empty>没有任务记录。</Empty>}
    </aside><section className="card panel min-panel">
      {creating ? <TaskForm startAgent={preset.get("agent")||""} startProject={preset.get("project") || (project === "*" ? "" : project)} onCreate={row => { setQueued(row.title||"任务");setOffset(0); setProject("*"); setId(row.id); history.replaceState(null,"","#tasks/"+row.id); setCreating(false); }}/> :
        active ? <RunDetail key={active.id} run={active} rows={rows}/> : <Empty>选择一项任务，或分派新任务。</Empty>}
    </section></div>
  </>;
}

function TaskForm({ startProject, startAgent, onCreate }: { startAgent:string; startProject: string; onCreate: (row: Row) => void }) {
  const [project, setProject] = useState(startProject);
  const [agent, setAgent] = useState(startAgent);
  const projects = useRows("/projects").rows;
  const agents = useRows("/agents").rows;
  const members = useRows(`/projects/${project}/members`, !!project).rows;
  const skillBindings=useRows("/agents/"+agent+"/skills?project="+project,!!agent).rows.filter(b=>b.effective).map(b=>({id:String(b.parent),name:String((b.index as Row).name)}));
  const attachments = useRows(`/artifacts?project=${project}`).rows;
  const runs = useRows(`/runs?project=${project}`).rows.filter(row => !row.workflow && (project || row.agent === agent));
  const messages = useRows(`/projects/${project}/messages`, !!project).rows.filter(row => (row.recipients as string[]).includes(agent))
    .map(row => ({ ...row, name: row.text?.slice(0, 60) }));
  const choices = agents.filter(row => row.enabled !== false && (!project || members.some(m => m.agent === row.id)));
  const { call, busy } = useCall();
  const submitting=useRef(false);
  const [mentions,setMentions]=useState<string[]>([]);
  return <><h2>分派任务</h2><form className="form-grid" onSubmit={async e => {
    const data = fields(e);
    if(submitting.current)return;
    submitting.current=true;
    const result = await call("/runs", "POST", {
      title: string(data, "title"), instruction: string(data, "instruction") + (project && mentions.length ? "\n建议协作对象："+choices.filter(a=>mentions.includes(a.id)&&a.id!==agent).map(a=>"@"+a.name).join("、"):""), project, agent,
      parent: string(data, "parent"), depends: list(data, "depends"), attachments: list(data, "attachments"),
      priority: string(data,"priority"),skill_ids:list(data,"skill_ids"), messages: list(data, "messages"), limits: limits(data),
    });
    submitting.current=false;
    if (result) onCreate(result);
  }}>
    <Field label="所属项目"><select value={project} onChange={e => { setAgent(""); setProject(e.target.value); }}><option value="">个人工作区</option>
      {projects.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></Field>
    <Field label="执行员工"><select value={agent} onChange={e => setAgent(e.target.value)} required><option value="">请选择员工</option>
      {choices.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></Field>
    <Field label="优先级"><select name="priority" defaultValue="normal"><option value="normal">普通</option><option value="high">高</option><option value="low">低</option></select></Field>
    <Field label="任务标题"><input name="title" required maxLength={120}/></Field>
    <Field label="任务说明"><textarea name="instruction" required maxLength={32000}/></Field>
    <details className="advanced"><summary>更多选项</summary><div className="form-grid">
    <Field label="父任务"><Choices name="parent" rows={runs} labelKey="title" empty="无" key={agent + project}/></Field>
    {!!skillBindings.length&&<Field label="指定 Skill（最多三项）"><Choices key={project+agent} name="skill_ids" rows={skillBindings} multiple/></Field>}
    {project&&<Field label="@ 提及项目成员"><select multiple value={mentions} onChange={e=>setMentions(Array.from(e.target.selectedOptions,o=>o.value))}>{choices.filter(a=>a.id!==agent).map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select></Field>}

    <TaskLinks name="depends" label="任务依赖" rows={runs} field="title"/>
    <TaskLinks name="attachments" label="授权附件" rows={attachments}/>
    <TaskLinks name="messages" label="授权通讯" rows={messages} field="text"/>
    <Limits/></div></details><Button disabled={busy || !agent}>加入执行队列</Button>
  </form></>;
}

function TaskLinks({name,label,rows,field="name"}:{name:string;label:string;rows:Row[];field?:string}){
  const [query,setQuery]=useState("");
  return <fieldset><legend>{label}</legend>{rows.length?<><input type="search" aria-label={"搜索"+label} value={query} onChange={e=>setQuery(e.target.value)}/>{rows.map(r=>{
    const title=String(r[field]||r.id);
    return <label key={r.id} hidden={!title.toLowerCase().includes(query.toLowerCase())}><input type="checkbox" name={name} value={r.id}/> {title}</label>;
  })}</>:<small>暂无可选项</small>}</fieldset>;
}

const controls: Record<string, [string, string][]> = {
  queued: [["pause", "暂停"], ["cancel", "取消"]],
  waiting: [["pause", "暂停"], ["cancel", "取消"]],
  running: [["pause", "暂停"], ["cancel", "取消"]],
  paused: [["resume", "继续"], ["cancel", "取消"]],
  approval: [["approve", "批准"], ["reject", "拒绝"], ["cancel", "取消"]],
  failed: [["retry", "重试"]], cancelled: [["retry", "重试"]],
};

type TaskPlan = {
  phase: string; reason?: string; plan_version: number; replan_count: number; active_step_id: string | null;
  steps: { id: string; description: string; expected_result?: string; depends_on?: number[]; status: string; result: string }[];
};

function PlanDetail({ run, events }: { run: Row; events: Row[] }) {
  const plan = run.task_plan as TaskPlan | undefined;
  const labels: Record<string, string> = {
    unplanned: "等待生成计划", executing: "执行步骤", replanning: "重新规划", finalizing: "汇总结果", done: "已汇总",
  };
  const calls = events.filter(e => e.kind === "usage" && ["unplanned", "planning", "replanning"].includes(String(e.phase)));
  if (!plan?.steps?.length) return <Empty>暂无计划步骤</Empty>;
  return <section className="record" aria-label="任务计划">
    <h3>任务计划</h3>
    <p>{labels[plan?.phase || "unplanned"] || plan.phase} · {planVersion(plan.plan_version)} · 重规划 {metric(plan?.replan_count)} · 模型调用 {metric(run.calls)} 次</p>
    {plan?.reason&&<p>重规划原因 · {plan.reason}</p>}
    {!!plan?.steps.length && <ol>{plan.steps.map(step =>
      <li key={step.id} aria-current={step.id === plan.active_step_id ? "step" : undefined}>
        <strong>{step.description}</strong> · {step.status === "completed" ? "已完成" : ["active","running"].includes(step.status) ? "执行中" : step.status === "failed" ? "失败" : step.status === "pending" ? "待执行" : step.status}
        {!!step.depends_on?.length && <small>依赖步骤 {step.depends_on.join("、")}</small>}
        {step.expected_result && <p>验收目标 · {step.expected_result}</p>}
        {step.result && <p>结果 · {step.result}</p>}
      </li>)}</ol>}
    {!!calls.length && <details><summary>规划调用明细（{calls.length}）</summary>
      {calls.map(e => <p key={e.id}>{e.phase === "replanning" ? "重规划" : "初始规划"} · {planVersion(e.version,e.version_state)}
        {" · "}{e.provider_usage === true ? `实际用量 · 输入 ${metric(e.input_tokens)} / 输出 ${metric(e.output_tokens)} Token · 费用 ${metric(e.cost)}` : "供应商未提供实际用量与费用"}
        {" · "}{validMetric(e.milliseconds) ? e.milliseconds + " ms" : "耗时未知"}</p>)}
    </details>}
  </section>;
}

function UsageDetail({ run, events }: {run: Row; events: Row[]}) {
  const usage = events.filter(e => e.kind === "usage");
  const budgetPath = "/runs/"+run.id+"/budget";
  const ledger = useResource<{calls:number;tokens:number;reserved_tokens:number;accounted_cost:number;limits:{max_calls?:number;max_tokens?:number;max_cost?:number}}>(budgetPath, run.status==="running"?2500:false);
  const budget = ledger.data?.limits;
  const stages: Record<string,string> = {
    direct:"执行", unplanned:"制定计划", planning:"制定计划", executing:"执行", execution:"执行",
    observation:"检查", replanning:"调整计划", finalizing:"汇总", synthesis:"汇总", unknown:"阶段未知",
  };
  const totals = new Map<string, {calls:number; input:number; output:number; ms:number; unknown:number; retries:number}>();
  const measured=(e:Row)=>e.provider_usage===true && validMetric(e.input_tokens)&&validMetric(e.output_tokens);
  for (const entry of usage) {
    const stage = stages[String(entry.phase)] || "阶段未知";
    const group = totals.get(stage) || {calls:0, input:0, output:0, ms:0, unknown:0, retries:0};
    group.calls++;
    group.ms += validMetric(entry.milliseconds)?entry.milliseconds:0;
    if(measured(entry)) {
      group.input += Number(entry.input_tokens);
      group.output += Number(entry.output_tokens);
    } else group.unknown++;
    if(entry.retry === true) group.retries++;
    totals.set(stage, group);
  }
  const known = usage.filter(measured);
  const actual = known.reduce((n,e)=>n+Number(e.input_tokens)+Number(e.output_tokens),0);
  const unknown = usage.length - known.length;
  return <div aria-label="调用用量">
    <p>模型调用 {metric(run.calls)} 次{budget?.max_calls ? ` / 上限 ${budget.max_calls} 次` : ""}</p>
    {ledger.data && <small>共享预算已计入 {metric(ledger.data.calls)} 次 · {unknown && !known.length?"供应商未提供实际 Token":"已知 "+metric(ledger.data.tokens)+" Token"} · 预留 {metric(ledger.data.reserved_tokens)} Token
      {budget?.max_tokens ? ` / 上限 ${budget.max_tokens} Token` : ""} · 配置费用含预留 {decimal(ledger.data.accounted_cost,6)}{budget?.max_cost ? ` / ${budget.max_cost}` : ""}</small>}
    {ledger.error && <small>共享预算暂时无法读取</small>}
    {!!usage.length && <section className="usage-summary" aria-label="分阶段用量">
      <strong>{known.length?"已知实际用量 "+actual.toLocaleString()+" Token":unknown?"供应商未提供实际用量":"暂无用量"}</strong>
      <small>各请求耗时合计 {(usage.reduce((n,e)=>n+(validMetric(e.milliseconds)?e.milliseconds:0),0)/1000).toFixed(2)} 秒{unknown ? ` · ${unknown} 次用量待核实` : ""}</small>
      <dl>{Array.from(totals).map(([stage,g])=><div key={stage}><dt>{stage} · {g.calls} 次</dt>
        <dd>{g.calls===g.unknown?"供应商未提供":`输入 ${g.input} / 输出 ${g.output}`} · {(g.ms/1000).toFixed(2)} 秒{g.retries ? ` · 修正重试 ${g.retries} 次` : ""}{g.unknown ? ` · ${g.unknown} 次未知` : ""}</dd></div>)}</dl>
    </section>}
    {usage.map(e => <article className="record" key={e.id}>
      <strong>{stages[String(e.phase)] || "模型调用"}</strong>
      {measured(e) ? <p>输入 {String(e.input_tokens)} / 输出 {String(e.output_tokens)} Token
        {validMetric(e.cached_tokens) && <> · 缓存 {e.cached_tokens} Token</>} · 配置计价 {metric(e.cost)}</p>
        : <p>供应商未提供实际用量与费用 · 保守预留 {validMetric(e.input_tokens)&&validMetric(e.output_tokens)?e.input_tokens+e.output_tokens:"未知"} Token{e.status==="unknown"?" · 请求结果待核实":""}</p>}
      {typeof e.request_id==="string" && <small>请求 {e.request_id.slice(0,12)}</small>}
    </article>)}
    {!usage.length && <Empty>暂无模型用量回执</Empty>}
  </div>;
}

function RunDetail({ run, rows }: { run: Row; rows: Row[] }) {
  const { call, busy } = useCall();
  const team=useRows("/projects/"+run.project+"/members",!!run.project).rows;
  const employees=useRows("/agents").rows;
  const confirmApproval=useRef<HTMLDialogElement>(null);
  const [requestedScope,setApprovalScope]=useState("once");
  const reusableScope=(run.pending as Row)?.action==="tool" && ["low","read"].includes(String(run.approval_risk));
  const approvalScope=reusableScope?requestedScope:"once";
  const riskLabel=({read:"只读",low:"低风险",write:"写入",high:"高风险"} as Record<string,string>)[String(run.approval_risk)] || "历史记录未标注";
  const [guidance,setGuidance]=useState("");
  const [inspecting,setInspecting]=useState(false);
  const projects=useRows("/projects").rows;
  const [pane,setPane]=useState("概览");
  const lastEvent = useRef(0);
  const [streamEvents, setEvents] = useState<Row[]>([]);
  const live = ["queued", "running", "waiting"].includes(run.status || "");
  useEffect(() => {
    if (!live) return;
    const controller = new AbortController();
    readStream(run.id, controller.signal, event => {
      lastEvent.current = Number(event.id);
      setEvents(previous => [...previous, event]);
    }, {cursor: lastEvent.current, includeDeltas: false}).catch(() => { /* Persisted event list remains available. */ });
    return () => controller.abort();
  }, [run.id, live]);
  const saved = useRows(`/runs/${run.id}/events?include_deltas=false`, true, 1700).rows;
  const savedIds = new Set(saved.map(row => row.id));
  const events = [...saved, ...streamEvents.filter(row => !savedIds.has(row.id))]
    .sort((a, b) => Number(a.id) - Number(b.id));
  const nodes = (run.nodes || {}) as Record<string, { status: string; run?: string; branch?: string; reason?:string; blocked_by?:string[]; acceptance?:{status:string; corrections:number; reason:string} }>;
  const messages = useRows(`/projects/${run.project}/messages`, !!run.project, 1700).rows.filter(row => row.parent === run.id);
  const ledger=useRows("/runs/"+run.id+"/verification",Boolean(run.verification_required||run.verification_state)).rows;
  const evidence=ledger.filter(r=>r.operation===run.verification_operation);
  const reportedAbsent=evidence.some(r=>r.finding==="confirmed_absent");
  const mayClose=evidence.some(r=>r.finding==="confirmed_written")&&!reportedAbsent;
  const graph = run.graph as { nodes?: { id: string; label: string }[] } | undefined;
  return <div className={"run-detail "+(inspecting?"":"inspector-closed")}><div className="stack run-main">
    <div className="panel-title"><div><h2>{run.title}</h2><small>{projects.find(p=>p.id===run.project)?.name || (run.project?"项目":"个人工作区")} · {employees.find(a=>a.id===run.agent)?.name || "工作流"} · {date(run.created)}</small></div><Status status={run.verification_required?"verification":run.status}/></div>
    <div className="toolbar">{(controls[run.status || ""] || []).filter(([key]) => (run.engine !== "legacy" || key === "cancel") && (key !== "retry" || !run.workflow))
      .map(([key, label]) => <button className={key === "approve" || key === "resume" ? "primary" : key === "cancel" || key === "reject" ? "danger" : ""}
        disabled={busy || (Boolean(run.verification_required) && key === "retry")} key={key} onClick={() => key==="approve"?confirmApproval.current?.showModal():call(`/runs/${run.id}/control/${key}`, "POST")}>{label}</button>)}</div>
    {run.status==="paused" && typeof run.verification_operation==="string" && String((run.pending as Row)?.tool||"").startsWith("mcp.") && <form className="record stack" onSubmit={async e=>{
      const form=e.currentTarget, d=fields(e);
      if(await call("/runs/"+run.id+"/verification","POST",{operation:run.verification_operation, finding:string(d,"finding"), reference:string(d,"reference")})) form.reset();
    }}><strong>人工核验</strong><small>操作 {run.verification_operation}。核验记录关联本次操作，提交后任务保持暂停。</small>
      <Field label="核验结果"><select name="finding"><option value="inconclusive">证据不足</option><option value="confirmed_written">已查到写入</option><option value="confirmed_absent">已核实无写入</option></select></Field>
      <Field label="外部证据位置或流水号"><input name="reference" minLength={3} maxLength={512} required/></Field>
      <button disabled={busy}>登记证据</button></form>}
    {!!ledger.length&&<details><summary>核验记录（{ledger.length}）</summary>{ledger.map(r=><article className="record" key={r.id}><strong>{{confirmed_written:"已查到写入",confirmed_absent:"已报告未写入",inconclusive:"证据不足",verified_receipt:"可信回执已核实"}[String(r.finding)]||"核验记录"}</strong><p>{String(r.reference||"服务端回执")} · {date(r.created)}</p><small>{String(r.actor)} · 操作 {String(r.operation)} · 审批 {String(r.approval)}</small></article>)}</details>}
    {!!run.verification_required&&!!run.verification_operation&&<div className="record"><p>{reportedAbsent?"已有未写入记录，请先核对外部操作状态。":"点击「继续」向原服务查询回执。核实后将继续剩余步骤。"}</p><button disabled={busy||!mayClose} onClick={()=>call("/runs/"+run.id+"/verification/close","POST",{operation:run.verification_operation})}>核实回执并结案</button></div>}
    <dialog ref={confirmApproval} aria-label="审批请求"><div className="panel-title"><h2>审批请求</h2><button onClick={()=>confirmApproval.current?.close()}>关闭</button></div><p>{employees.find(a=>a.id===run.agent)?.name} · {String(run.operation_label||(run.pending as Row)?.action||"操作")}</p><p>任务 · {run.title}</p><p>风险 · {riskLabel}</p><p>授权范围 · {approvalScope==="once"?"仅本次":approvalScope==="task"?"本任务内的相同参数":"本项目与员工下的相同参数，七天有效"}</p><p>参数字段 · {Object.entries(((run.pending as Row)?.argument_summary || {}) as Record<string,string>).map(([name,summary])=>name+"（"+summary+"）").join("、")||"无"}</p><button className="primary" disabled={busy||run.status!=="approval"} onClick={async()=>{if(await call("/runs/"+run.id+"/control/approve?scope="+approvalScope,"POST"))confirmApproval.current?.close();}}>确认批准</button></dialog>
    {run.status === "approval" && <div className="record"><strong>待审批操作</strong><p>{String(run.operation_label || (run.pending as Row)?.tool || (run.pending as Row)?.action || "授权请求")}</p>{reusableScope&&<Field label="审批有效范围"><select value={approvalScope} onChange={e=>setApprovalScope(e.target.value)}><option value="once">仅本次</option><option value="task">本任务内相同参数</option><option value="week">同一员工和项目下相同参数 · 7 天</option></select></Field>}</div>}
    {Boolean(run.verification_required) && <div className="notice" role="status"><strong>等待人工核验</strong><p>{String(run.error || "请核对执行记录与服务端回执。")}</p></div>}
    {!run.verification_required && ["queued","running","paused"].includes(run.status||"") && !Boolean(run.workflow) && !Boolean(run.pending) && <form className="inline" onSubmit={async e=>{e.preventDefault();if(await call("/runs/"+run.id+"/steer","POST",{text:guidance}))setGuidance("");}}><input required maxLength={4000} aria-label="补充指令" placeholder="向当前任务补充要求" value={guidance} onChange={e=>setGuidance(e.target.value)}/><button disabled={busy}>补充指令</button></form>}
    {!run.verification_required && ["failed","cancelled"].includes(run.status||"")&&!!run.project&&!run.parent&&!Boolean(run.conversation)&&!Boolean(run.workflow)&&<form className="inline" onSubmit={async e=>{const d=fields(e);const row=await call("/runs/"+run.id+"/reassign","POST",{agent:string(d,"agent")});if(row)location.hash="tasks/"+row.id;}}><select aria-label="重新分派给" name="agent" required><option value="">选择接手员工</option>{employees.filter(a=>a.id!==run.agent&&team.some(m=>m.agent===a.id)).map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select><button>重新分派</button></form>}
    {run.status==="waiting" && <p role="status">正在等待上游任务，请查看计划和依赖状态。</p>}
    {run.status==="paused" && !run.verification_required && <p role="status">任务已暂停。核对进度后可以继续或取消。</p>}
    {run.status==="failed" && <div className="notice">执行未完成，请查看失败节点或时间线。{!!run.error && <details><summary>错误详情</summary>{String(run.error)}</details>}</div>}
    {!!run.instruction && <article className="record"><strong>任务说明</strong><p>{String(run.instruction)}</p>{((run.guidance||[]) as string[]).map((v,i)=><p key={i}>补充 {i+1} · {v}</p>)}</article>}
    {Boolean((run.task_plan as {steps?: unknown[]}|undefined)?.steps?.length) && <PlanDetail run={run} events={events}/>}

    {graph?.nodes?.map(node => <div key={node.id} className="item"><div><strong>{node.label}</strong><small>{rows.find(row => row.id === nodes[node.id]?.run)?.title}</small></div>
      <div><Status status={nodes[node.id]?.status || "queued"}/>
      {nodes[node.id]?.acceptance && <small>{nodes[node.id].acceptance?.status==="accepted"?"验收通过":"验收失败"} · 修正 {nodes[node.id].acceptance?.corrections} 次</small>}
      {nodes[node.id]?.reason && <small>{nodes[node.id].reason}</small>}
      {!!nodes[node.id]?.blocked_by?.length && <small>上游未放行 · {nodes[node.id].blocked_by?.map(id=>graph.nodes?.find(n=>n.id===id)?.label||id).join("、")}</small>}</div>{nodes[node.id]?.branch && <span>分支 {nodes[node.id].branch === "yes" ? "是" : "否"}</span>}</div>)}
    {!!messages.length && <section><h2>任务通讯</h2>{messages.map(row => <article className="record" key={row.id}>
      <strong>{String(row.mode)} · {String(row.channel)}</strong><p>{row.text}</p><small>{date(row.created)} · 追踪 {String(row.trace_id)}</small>
    </article>)}</section>}
    <details className="task-history"><summary>执行时间线 · {events.length} 个事件</summary><EventList rows={events}/></details>
    {!!run.result && <article className="record"><strong>交付结果</strong><p>{String(run.result)}</p></article>}
    </div><section className="inspector"><div className="panel-title"><h2>任务检查器</h2><small>{events.length} 个事件</small><button aria-expanded={inspecting} onClick={()=>setInspecting(!inspecting)}>{inspecting?"收起":"展开检查器"}</button></div>{inspecting&&<><div className="segmented">{["概览","审批","工具","用量","上下文","历史","产物"].map(t=><button key={t} aria-pressed={pane===t} onClick={()=>setPane(t)}>{t}</button>)}</div>
    {pane==="用量"?<UsageDetail run={run} events={events}/>:pane==="概览"?<div className="stack">{graph?.nodes?.length?graph.nodes.map(n=><div className="item" key={n.id}><div>{n.label}</div><Status status={nodes[n.id]?.status||"queued"}/></div>):<><p>{String(run.instruction||run.title)}</p>{(run.depends as string[]||[]).map(id=><a key={id} href={"#tasks/"+id}>依赖任务 {id.slice(0,8)}</a>)}{rows.filter(r=>r.parent===run.id).map(r=><a key={r.id} href={"#tasks/"+r.id}>{r.title}</a>)}</>}</div>:pane==="产物"?<Artifacts project={run.project || ""} run={run.id} allowUpload={false}/>:<EventList rows={events.filter(e=>pane==="历史"||(pane==="审批"?(e.kind==="approval"||e.action==="approve"||e.action==="reject"):pane==="工具"?(!!e.tool||!!e.operation||e.kind==="approval"):["context_window","capability_selection"].includes(String(e.kind))))}/>}</>}</section>
  </div>;
}

export function Artifacts({ project, agent = "", run, allowUpload = true }: { project: string; agent?: string; run?: string; allowUpload?: boolean }) {
  const { call, report } = useCall();
  const { rows } = useRows(`/artifacts?project=${project}&agent=${agent}`, true, run ? 1400 : undefined);
  const filtered = rows.filter(row => !run || row.parent === run);
  const [preview,setPreview]=useState("");
  async function download(row: Row) {
    try {
      const data = await fetch(`/api/artifacts/${row.id}/download`, {headers:workspaceHeaders()});
      if (!data.ok) throw new Error("文件下载失败");
      const url = URL.createObjectURL(await data.blob());
      const link = document.createElement("a"); link.href = url; link.download = row.name || "文件";
      link.click(); setTimeout(() => URL.revokeObjectURL(url), 2000);
    } catch (error) { report(error instanceof Error ? error.message : "文件下载失败"); }
  }
  return <div className="stack">
    {allowUpload && <label className="attachment"><Upload size={16}/>上传文件<input type="file" onChange={async e => {
      const file = e.target.files?.[0]; if (!file) return;
      const data = new FormData(); data.set("file", file); await call(`/artifacts?project=${project}&agent=${agent}`, "POST", data);
    }}/></label>}
    {filtered.map(row => <div key={row.id} className="item"><span className="row-avatar"><FileText size={16}/></span><div><strong>{row.name}</strong>
      <small>{date(row.created)} · {Number(row.size)} 字节 · v{Number(row.version || 1)}</small></div><button onClick={()=>setPreview(row.id)}>审阅</button><button onClick={() => download(row)} title="下载文件"><Download size={16}/></button></div>)}
    {preview&&filtered.some(r=>r.id===preview)&&<ArtifactReview key={preview} row={filtered.find(r=>r.id===preview)!} close={()=>setPreview("")}/>}
    {!filtered.length && <Empty>当前范围没有文件。</Empty>}
  </div>;
}

const eventNames:Record<string,string>={...statusText,...stageName,native_step_started:"开始执行步骤",native_checkpoint:"已保存步骤",checkpoint_restored:"已恢复检查点",receipt_lookup:"只读查询服务端回执",network_dispatch:"派发已批准操作",native_observation:"原生步骤检查",native_replan:"原生计划已调整"};
function EventList({rows}:{rows:Row[]}){
 const [limit,setLimit]=useState(24);
 return <div className="timeline">{rows.slice(-limit).reverse().map(r=><details key={r.id}><summary><span>{eventNames[String(r.kind)]||"运行更新"}</span><small>{date(r.created)}</small></summary><EventInfo row={r}/></details>)}{rows.length>limit&&<button onClick={()=>setLimit(limit+24)}>显示较早事件</button>}{!rows.length&&<Empty>本次任务尚无此类记录</Empty>}</div>;
}

function ArtifactReview({row,close}:{row:Row;close:()=>void}){
 const {call,busy}=useCall();
 const data=useResource<{text:string|null;diff:string;table:string[][];comments:Row[];truncated:boolean}>("/artifacts/"+row.id+"/review");
 return <article className="record"><div className="panel-title"><h2>{row.name}</h2><button onClick={close}>关闭</button></div>{data.error&&<p role="alert">无法读取预览</p>}
 {data.data&&<>{data.data.table.length?<div className="sheet-preview"><table><tbody>{data.data.table.map((r,i)=><tr key={i}>{r.map((c,j)=><td key={j}>{c}</td>)}</tr>)}</tbody></table></div>:data.data.text===null?<small>此格式可下载查看。</small>:<pre>{data.data.text}</pre>}{data.data.truncated&&<small>仅展示前 24 KB。</small>}
 {data.data.diff&&<details><summary>与上一版比较</summary><pre>{data.data.diff}</pre></details>}{!!row.previous&&<button disabled={busy} onClick={()=>call("/artifacts/"+row.id+"/restore","POST")}>将前一版另存为新版本</button>}{data.data.comments.map(c=><p key={c.id}>管理员 · {date(c.created)}<br/>{c.text}</p>)}</>}
 <form className="inline" onSubmit={async e=>{const form=e.currentTarget;const d=fields(e);if(await call("/artifacts/"+row.id+"/comments","POST",{text:string(d,"comment")}))form.reset();}}><input name="comment" placeholder="添加审阅意见" aria-label="审阅意见" maxLength={2000} required/><button disabled={busy}>评论</button></form></article>
}
