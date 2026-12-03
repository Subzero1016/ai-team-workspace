"use client";
import {useState} from "react";
import {Button} from "../components/ui/button";
import {Activity, ListTodo, ArrowRight} from "lucide-react";
import {useOperations,stageName} from "./operations";
import {Row, useRows, useResource, Status, statusText, date, Empty, Title} from "./client";
import type {Go} from "./page-types";
function attentionOrder(run: Row) {
  if (run.status === "approval" || (run.status === "paused" && run.verification_required)) return 0;
  if (run.status === "running") return 1;
  if (run.status === "failed") return 2;
  if (run.status === "queued" || run.status === "waiting") return 3;
  return 4;
}

export function Overview({
  go,
  agents,
  runs,
  projects,
  loading,
  error,
}: {
  go: Go;
  agents: Row[];
  runs: Row[];
  projects: Row[];
  loading: boolean;
  error?: string;
}) {
  const [filter, setFilter] = useState("全部");
  const [projectId,setProjectId]=useState("*");
  const scopedRuns=useRows("/runs?project="+projectId,projectId!=="*",4000);
  const members=useRows("/projects/"+projectId+"/members",projectId!=="*");
  if(projectId!=="*"){runs=scopedRuns.rows;agents=agents.filter(a=>members.rows.some(m=>m.agent===a.id));}
  const taskScope=projectId==="*"?"":"?project="+encodeURIComponent(projectId);
  function openDirectory(working = false) {
    const params = new URLSearchParams();
    if (projectId !== "*") params.set("project", projectId);
    if (working) params.set("state", "running");
    go("employees", "?" + params);
  }
  const active = runs.filter((r) =>
    ["running", "waiting", "queued"].includes(r.status || ""),
  );
  const approvals = runs.filter((r) => r.status === "approval");
  const executing = active.filter(run => run.status === "running");
  const workingAgents = new Set(executing.map(run => run.agent).filter(Boolean));
  const teamPreview = [...agents].sort((a, b) => Number(workingAgents.has(b.id)) - Number(workingAgents.has(a.id))).slice(0, 6);
  const filtered = filter === "待审批" ? approvals : filter === "进行中" ? active
    : [...runs].sort((a, b) => attentionOrder(a) - attentionOrder(b));
  const summary=useResource<{days:{label:string;count:number}[];states:Record<string,number>}>("/workspace-summary", 4000);
  const {data: ops, error: metricsError} = useOperations();
  const logs=useRows("/telemetry?limit=8",true,4000);
  const days=summary.data?.days||[];
  const states=summary.data?.states||{};
  const maximum = Math.max(1, ...days.map((d) => d.count));
  const allProjects = projectId === "*";
  const projectReady = !scopedRuns.loading && !scopedRuns.error;
  const pending = allProjects ? summary.data && (states.approval || 0) : projectReady ? approvals.length : undefined;
  const working = allProjects ? ops?.working : projectReady ? workingAgents.size : undefined;
  const running = allProjects ? summary.data && (states.running || 0) : projectReady ? executing.length : undefined;
  const summaryItems = [
    { label: "团队员工", value: loading || members.loading ? undefined : agents.length, open: () => openDirectory() },
    { label: "工作中员工", value: working, open: () => openDirectory(true) },
    { label: "执行任务", value: running, open: () => go("tasks", "running" + taskScope) },
    { label: "待审批", value: pending, attention: pending !== undefined && pending > 0, open: () => go("tasks", "approvals" + taskScope) },
  ];
  return (
    <>
      <Title
        title="工作台"
        detail={new Intl.DateTimeFormat("zh-CN", {
          month: "long",
          day: "numeric",
          weekday: "long",
        }).format(new Date())}
      >
        <select aria-label="工作台项目" value={projectId} onChange={e=>setProjectId(e.target.value)}><option value="*">全部项目</option>{projects.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select>
        <Button onClick={() => go("tasks", projectId==="*"?"new":"new?project="+projectId)}>
          分派任务 <ArrowRight size={16} />
        </Button>
      </Title>
      {error && <div className="notice">{error}</div>}
      {metricsError && <p role="alert" className="notice">运行指标暂时无法读取</p>}
      <div className="metrics-strip home-summary" role="group" aria-label="团队运行摘要">
        {summaryItems.map(({label, value, open, attention}) => (
          <button type="button" key={label} onClick={open} className={attention ? "needs-attention" : undefined}>
            <span>{label}</span><strong>{value ?? "…"}</strong>
          </button>
        ))}
      </div>
      {projectId==="*" && !!ops?.unknown_usage && <small>{ops.unknown_usage} 次调用的实际用量待确认</small>}
      <div className="overview-grid">
        <section className="card panel">
          <div className="panel-title">
            <h2>任务动态</h2>
            <button className="link" onClick={() => go("tasks",taskScope)}>
              查看全部 <ArrowRight size={14} />
            </button>
          </div>
          <div className="segmented">
            {["全部", "进行中", "待审批"].map((f) => (
              <button
                aria-pressed={filter === f}
                key={f}
                onClick={() => setFilter(f)}
              >
                {f}
              </button>
            ))}
          </div>
          {filtered.slice(0, 7).map((r) => (
            <button
              className="item"
              key={r.id}
              onClick={() => go("tasks", r.id)}
            >
              <span className="run-glyph">
                <ListTodo size={16} />
              </span>
              <div>
                <strong>{r.title}</strong>
                <small>
                  {agents.find((a) => a.id === r.agent)?.name || "工作流"} ·{" "}
                  {date(r.created)}
                </small>
              </div>
              <Status status={r.verification_required?"verification":r.status} />
            </button>
          ))}
          {!filtered.length && (
            <Empty>
              {loading
                ? "正在读取任务…"
                : "当前没有" + (filter === "全部" ? "" : filter) + "任务"}
            </Empty>
          )}
        </section>
        <section className="card panel">
          <div className="panel-title">
            <h2>团队成员</h2>
            <button className="link" onClick={() => openDirectory()}>
              查看全部 <ArrowRight size={14} />
            </button>
          </div>
          {teamPreview.map((a) => (
            <button
              className="item"
              key={a.id}
              onClick={() => go("employees", a.id)}
            >
              <span className="row-avatar">{a.role?.slice(0, 1) || "员"}</span>
              <div>
                <strong>{a.name}</strong>
                <small>{a.role}</small>
              </div>
              <small>
                {workingAgents.has(a.id)
                  ? "执行中"
                  : a.enabled === false
                    ? "已停用"
                    : "待命"}
              </small>
            </button>
          ))}
          {!agents.length && <Empty>当前范围还没有员工。<button className="link" onClick={()=>go("employees")}>打开员工目录</button></Empty>}
        </section>
        <section className="card panel">          <h2>近期交付</h2>{runs.filter(r=>r.status==="success").slice(0,3).map(r=><button className="item" key={r.id} onClick={()=>go("tasks",r.id)}><div>{r.title}</div><ArrowRight size={14}/></button>)}
          {!runs.some(r=>r.status==="success")&&<Empty>暂无交付</Empty>}</section>
        <section className="card panel"><div className="panel-title"><h2>工作空间活动</h2><button className="link" onClick={()=>go("health")}>系统状态</button></div>
          {logs.rows.map(e=><button className="item" key={e.id} onClick={()=>go("tasks",String(e.run_id))}><div><strong>{stageName[String(e.kind)]||statusText[String(e.kind)]||"运行更新"}</strong><small>{runs.find(r=>r.id===e.run_id)?.title||String(e.run_id).slice(0,8)}</small></div><small>{date(String(e.timestamp))}</small></button>)}
          {!logs.rows.length&&<Empty>{logs.error||"暂无活动"}</Empty>}</section>
        <section className="card panel"><div className="panel-title"><h2>工作空间进展</h2><button className="link" onClick={()=>go("projects")}>{projects.length} 个项目</button></div>
          <figure className="volume-chart"><figcaption>近 7 天新建任务</figcaption><div className="bar-chart">{days.map(d=><div key={d.label}><strong>{d.count}</strong><i style={{height:Math.max(2,50*d.count/maximum)}}/><small>{d.label}</small></div>)}</div></figure>
</section>
      </div>
      <details className="advanced"><summary>运行诊断</summary>      <div className="duty-line"><button onClick={()=>go("health")}><Activity size={15}/>Worker · {!ops?"…":ops.worker_recent?"在线":ops?.worker_seen?"心跳延迟":"尚无心跳"}</button>
        <button onClick={()=>go("tasks","failed")}>异常任务 {summary.data?states.failed||0:"…"}</button>
        <button onClick={()=>go("models")}>模型连接 {ops ? ops.connections.model||0 : "…"}</button>
        <button onClick={()=>go("tools")}>MCP 连接 {ops ? ops.connections.mcp||0 : "…"}</button></div>
</details>
    </>
  );
}
