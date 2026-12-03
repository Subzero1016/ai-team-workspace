"use client";
import { useOperations, stageName } from "./operations";
import { statusText } from "./client";
import {useResource} from "./client";
import { useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowRight,
  BookOpen,
  Bot,
  Check,
  ChevronsUpDown,
  Command,
  FolderKanban,
  GitFork,
  LayoutDashboard,
  ListTodo,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Settings2,
  SlidersHorizontal,
  Sun,
  Wrench,
} from "lucide-react";
import {
  date,
  Empty,
  Provider,
  Row,
  Status,
  Title,
  useCall,
  useRows,
} from "./client";
import { Button } from "../components/ui/button";
import { SkillLibrary } from "./agent-capabilities";
import { Employees, Models, ToolCenter } from "./employees";
import { Projects } from "./projects";
import { Tasks } from "./tasks";
import { Workflows } from "./workflows";
import { KnowledgeDesk, Monitor } from "./workspace-views";

const pages = [
  { id: "overview", label: "工作台", icon: LayoutDashboard },
  { id: "tasks", label: "任务工作台", icon: ListTodo },
  { id: "employees", label: "AI 员工", icon: Bot },
  { id: "projects", label: "项目与团队", icon: FolderKanban },
  { id: "workflows", label: "工作流", icon: GitFork },
  { id: "knowledge", label: "记忆与知识", icon: BookOpen },
  { id: "skills", label: "Skills 库", icon: BookOpen },
  { id: "tools", label: "工具中心", icon: Wrench },
  { id: "health", label: "系统状态", icon: Activity },
  { id: "models", label: "设置与模型", icon: Settings2 },
] as const;
type PageName = (typeof pages)[number]["id"];
const areas: {label:string; icon:typeof Bot; items:[PageName,string,string?][]}[] = [
  {label:"工作台", icon:LayoutDashboard, items:[["overview","工作台"]]},
  {label:"AI 团队", icon:Bot, items:[["employees","员工"],["projects","项目"]]},
  {label:"任务与工作流", icon:ListTodo, items:[["tasks","任务列表"],["workflows","工作流"],["tasks","审批","approvals"],["tasks","交付","delivered"]]},
  {label:"知识与能力", icon:BookOpen, items:[["knowledge","记忆与知识"],["skills","Skills 库"],["tools","工具与 MCP"]]},
  {label:"系统设置", icon:Settings2, items:[["models","模型与预算"],["health","运行状态"]]},
];
type Go = (page: PageName, key?: string) => void;
function locationState(): [PageName, string] {
  const [page, key] = window.location.hash.slice(1).split("/");
  return [pages.find((p) => p.id === page)?.id || "overview", key || ""];
}
export default function Home() {
  const [notice, setNotice] = useState("");
  return (
    <Provider report={setNotice}>
      <Workspace notice={notice} clear={() => setNotice("")} />
    </Provider>
  );
}
function Workspace({ notice, clear }: { notice: string; clear: () => void }) {
  const [[page, key], setLocation] = useState<[PageName, string]>([
    "overview",
    "",
  ]);
  const [dark, setDark] = useState(false),
    [compact, setCompact] = useState(false),
    [fold, setFold] = useState(false);
  const [search, setSearch] = useState(""),
    [company, setCompany] = useState("local");
  const [menuOpen,setMenuOpen]=useState(false);
  const area=areas.find(a=>a.items.some(([id])=>id===page)) || areas[0];
  const current=area.items.find(([id,,suffix])=>page===id && suffix===key.split("?")[0]) || area.items.find(([id])=>page===id)!;
  const palette = useRef<HTMLDialogElement>(null),
    switcher = useRef<HTMLDialogElement>(null);
  const agents = useRows("/agents"),
    runs = useRows("/runs?all_projects=true", true, 4000),
    projects = useRows("/projects");
  const spaces = useRows("/workspaces").rows;
  const { call } = useCall();
  useEffect(() => {
    const restore = () => {setLocation(locationState());setMenuOpen(false);};
    restore();
    setDark(localStorage.getItem("desk.theme") === "dark");
    setCompact(localStorage.getItem("desk.density") === "compact");
    setCompany(sessionStorage.getItem("desk.company") || "local");
    function shortcut(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearch("");
        palette.current?.showModal();
      }
    }
    window.addEventListener("hashchange", restore);
    window.addEventListener("keydown", shortcut);
    return () => {
      window.removeEventListener("hashchange", restore);
      window.removeEventListener("keydown", shortcut);
    };
  }, []);
  const go: Go = (target, id = "") => {
    setMenuOpen(false);
    location.hash = target + (id ? "/" + id : "");
    setLocation([target, id]);
    palette.current?.close();
  };
  function changeCompany(id: string) {
    sessionStorage.setItem("desk.company", id);
    location.hash = "overview";
    location.reload();
  }
  const companyName =
    spaces.find((s) => s.id === company)?.name || "本地工作空间";
  const destinations = [
    ...pages.map((p) => ({
      title: p.label,
      group: "页面",
      open: () => go(p.id),
    })),
    ...agents.rows.map((a) => ({
      title: a.name || "",
      group: "员工",
      open: () => go("employees", a.id),
    })),
    ...runs.rows.map((r) => ({
      title: r.title || "",
      group: "任务",
      open: () => go("tasks", r.id),
    })),
  ];
  return (
    <div
      className={"shell" + (fold ? " folded" : "")}
      data-theme={dark ? "dark" : "light"}
      data-density={compact ? "compact" : "comfortable"}
    >
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-symbol" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          <strong>协作台</strong>
        </div>
        <button
          className="space-switch"
          aria-label="切换公司工作空间"
          onClick={() => switcher.current?.showModal()}
        >
          <span className="space-letter">{companyName.slice(0, 1)}</span>
          <span>{companyName}</span>
          <ChevronsUpDown size={14} />
        </button>
        <button className="area-menu-toggle" aria-expanded={menuOpen} aria-controls="areas" onClick={()=>setMenuOpen(!menuOpen)}>工作区域 · {area.label}</button>
        <nav id="areas" aria-label="主导航" data-open={menuOpen}>
          {areas.map(item=><button key={item.label} title={item.label} aria-label={item.label}
            aria-current={area===item?"page":undefined} className={area===item?"nav-active":""}
            onClick={()=>go(item.items[0][0])}><item.icon size={18}/><span>{item.label}</span></button>)}
        </nav>
        <div className="sidebar-foot">
          <span className="avatar">管</span>
          <span>本地管理员</span>
          <button aria-label="折叠或展开导航" onClick={() => setFold(!fold)}>
            {fold ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
          </button>
        </div>
      </aside>
      <main className="main">
        <header className="topbar">
          <span>
            {companyName}
            <span className="slash">/</span>
            <strong>{area.label}{area.items.length>1 && " / "+current[1]}</strong>
          </span>
          <div className="top-right">
            <button
              className="search-launch"
              onClick={() => {
                setSearch("");
                palette.current?.showModal();
              }}
            >
              <Search size={15} />
              <span>搜索工作空间</span>
              <kbd>⌘ K</kbd>
            </button>
            <button
              aria-label="切换显示密度"
              aria-pressed={compact}
              onClick={() => {
                setCompact(!compact);
                localStorage.setItem(
                  "desk.density",
                  compact ? "comfortable" : "compact",
                );
              }}
            >
              <SlidersHorizontal size={16} />
            </button>
            <button
              aria-label="切换深浅主题"
              aria-pressed={dark}
              onClick={() => {
                setDark(!dark);
                localStorage.setItem("desk.theme", dark ? "light" : "dark");
              }}
            >
              {dark ? <Sun size={16} /> : <Moon size={16} />}
            </button>
          </div>
        </header>
        <div className="content">
          {area.items.length>1 && <nav className="area-tabs" aria-label={area.label+"子导航"}>{area.items.map(item=><button key={item[1]} aria-current={item===current?"page":undefined} onClick={()=>go(item[0],item[2])}>{item[1]}</button>)}</nav>}
          {notice && (
            <div role="alert" className="notice">
              {notice}
              <button onClick={clear}>关闭</button>
            </div>
          )}
          {page === "overview" && (
            <Overview
              go={go}
              agents={agents.rows}
              runs={runs.rows}
              projects={projects.rows}
              loading={runs.loading}
              error={runs.error || agents.error || projects.error}
            />
          )}
          {page === "employees" && (
            <Employees
              key={key}
              initial={key}
              onRun={(id) => go("tasks", id)}
            />
          )}
          {page === "projects" && <Projects key={key} initial={key}/>}
          {page === "tasks" && <Tasks key={key} initial={key} />}
          {page === "workflows" && (
            <Workflows onRun={(id) => go("tasks", id)} />
          )}
          {page === "tools" && <ToolCenter />}
          {page === "models" && <Models />}
          {page === "skills" && <SkillLibrary/>}
          {page === "knowledge" && <KnowledgeDesk />}
          {page === "health" && <Monitor />}
        </div>
      </main>
      <dialog ref={palette} aria-label="搜索工作空间">
        <div className="dialog-head">
          <Command size={18} />
          <input
            aria-label="搜索页面、员工或任务"
            placeholder="搜索页面、员工或任务"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <button onClick={() => palette.current?.close()}>关闭</button>
        </div>
        <div className="dialog-list">
          {destinations
            .filter((d) => d.title.toLowerCase().includes(search.toLowerCase()))
            .slice(0, 40)
            .map((d, i) => (
              <button key={i} className="item" onClick={d.open}>
                <div>{d.title}</div>
                <small>{d.group}</small>
              </button>
            ))}
          {!destinations.some((d) =>
            d.title.toLowerCase().includes(search.toLowerCase()),
          ) && <Empty>没有匹配项</Empty>}
        </div>
      </dialog>
      <dialog ref={switcher} aria-label="公司工作空间">
        <div className="panel-title">
          <h2>公司工作空间</h2>
          <button onClick={() => switcher.current?.close()}>关闭</button>
        </div>
        {spaces.map((s) => (
          <button
            key={s.id}
            className="item"
            onClick={() => changeCompany(s.id)}
          >
            <div>{s.name}</div>
            {company === s.id && <Check size={15} />}
          </button>
        ))}
        <form
          className="inline"
          onSubmit={async (e) => {
            e.preventDefault();
            const name = String(
              new FormData(e.currentTarget).get("name") || "",
            );
            const row = await call("/workspaces", "POST", { name });
            if (row) changeCompany(row.id);
          }}
        >
          <input
            name="name"
            aria-label="公司名称"
            placeholder="新公司名称"
            maxLength={120}
            required
          />
          <button>创建</button>
        </form>
      </dialog>
    </div>
  );
}
function attentionOrder(run: Row) {
  if (run.status === "approval" || (run.status === "paused" && run.verification_required)) return 0;
  if (run.status === "running") return 1;
  if (run.status === "failed") return 2;
  if (run.status === "queued" || run.status === "waiting") return 3;
  return 4;
}

function Overview({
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
    go("employees", params.size ? "?" + params : "");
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
