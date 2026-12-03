"use client";
import { useEffect, useState, type CSSProperties } from "react";
import {
  ArrowUpRight,
  AudioLines,
  Check,
  ChevronsUpDown,
  FolderKanban,
  ListTodo,
  MessageCircle,
  Plus,
  Search,
  Settings2,
  Users,
} from "lucide-react";
import { Provider, useRows } from "./client";
import { Avatar, CreateEmployee, EmployeeDesk } from "./employee-desk";
import { DesktopNotice, Dialog } from "./desktop-dialog";
import { Employees, Models, ToolCenter } from "./employees";
import { SkillsArea, StageArea } from "./professional";
import { Spaces } from "./spaces";
import type { PageName, Go } from "./page-types";

const work = [
  "projects",
  "tasks",
  "workflows",
  "knowledge",
  "overview",
] as const;
const settings = [
  "models",
  "tools",
  "skills",
  "spaces",
  "appearance",
  "health",
] as const;
const labels: Record<PageName, string> = {
  chat: "对话",
  overview: "概览",
  employees: "员工目录",
  projects: "项目",
  tasks: "任务",
  workflows: "工作流",
  knowledge: "记忆与知识",
  models: "模型服务",
  tools: "工具与能力",
  skills: "Skills 库",
  spaces: "工作空间",
  appearance: "外观",
  health: "系统与用量",
};
function route(): [PageName, string] {
  const hash = window.location.hash.slice(1),
    split = hash.indexOf("/");
  const key = split < 0 ? "" : hash.slice(split + 1),
    page = split < 0 ? hash : hash.slice(0, split);
  if (page === "employees" && !key.startsWith("?")) return ["chat", key];
  return [page in labels ? (page as PageName) : "chat", key];
}
export default function Home() {
  const [notice, setNotice] = useState("");
  return (
    <Provider report={setNotice}>
      <DesktopNotice.Provider value={notice}>
        <Desktop notice={notice} clear={() => setNotice("")} />
      </DesktopNotice.Provider>
    </Provider>
  );
}
function Desktop({ notice, clear }: { notice: string; clear: () => void }) {
  const [[page, key], setRoute] = useState<[PageName, string]>(["chat", ""]);
  const [company, setCompany] = useState("local"),
    [panel, setPanel] = useState(""),
    [search, setSearch] = useState("");
  const [width, setWidth] = useState(258),
    [theme, setTheme] = useState("system"),
    [systemDark, setSystemDark] = useState(false),
    [font, setFont] = useState("normal");
  const [ready, setReady] = useState(false);
  useEffect(() => {
    function restore() {
      setRoute(route());
      setPanel("");
    }
    restore();
    setCompany(sessionStorage.getItem("desk.company") || "local");
    setTheme(localStorage.getItem("desk.theme") || "system");
    setFont(localStorage.getItem("desk.font") || "normal");
    setWidth(
      Math.max(
        220,
        Math.min(360, Number(localStorage.getItem("desk.width")) || 258),
      ),
    );
    const media = matchMedia("(prefers-color-scheme: dark)");
    const sync = () => setSystemDark(media.matches);
    sync();
    media.addEventListener("change", sync);
    function shortcut(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPanel("search");
      }
    }
    addEventListener("hashchange", restore);
    addEventListener("keydown", shortcut);
    setReady(true);
    return () => {
      removeEventListener("hashchange", restore);
      removeEventListener("keydown", shortcut);
      media.removeEventListener("change", sync);
    };
  }, []);
  const go: Go = (p, k = "") => {
    setPanel("");
    location.hash = p + (k ? "/" + k : "");
    setRoute([p, k]);
  };
  function switchSpace(id: string) {
    sessionStorage.setItem("desk.company", id);
    location.hash = "chat";
    location.reload();
  }
  const employees = useRows("/agents", ready),
    spaces = useRows("/workspaces", ready);
  useEffect(() => {
    if (
      ready &&
      spaces.rows.length &&
      !spaces.rows.some((s) => s.id === company)
    )
      switchSpace("local");
  }, [ready, spaces.rows, company]);
  const currentSpace =
    spaces.rows.find((s) => s.id === company)?.name || "本地工作空间";
  const searchRuns = useRows(
    "/runs?all_projects=true&q=" + encodeURIComponent(search),
    panel === "search" && search.trim().length > 0,
  );
  const running = useRows(
    "/runs?all_projects=true&state=running",
    ready,
    4000,
  ).rows;
  const active =
    employees.rows.find(
      (a) =>
        a.id ===
        (key.split("?")[0] || sessionStorageSafe("desk.last." + company)),
    ) || employees.rows[0];
  function select(id: string) {
    sessionStorage.setItem("desk.last." + company, id);
    go("chat", id);
  }
  const isSettings = settings.some((p) => p === page);
  function resize(value: number) {
    const n = Math.max(220, Math.min(360, value));
    setWidth(n);
    localStorage.setItem("desk.width", String(n));
  }
  return (
    <div
      className="shell desktop-shell"
      data-theme={
        (theme === "system" ? systemDark : theme === "dark") ? "dark" : "light"
      }
      data-font={font}
      style={{ "--desk-width": width + "px" } as CSSProperties}
    >
      <aside className="desk-rail">
        <div className="rail-top">
          <div className="wordmark">
            <AudioLines size={21} />
            <strong>协作台</strong>
          </div>
          <button
            className="icon"
            aria-label="搜索工作空间"
            title="搜索（⌘ / Ctrl K）"
            onClick={() => setPanel("search")}
          >
            <Search size={16} />
          </button>
        </div>
        <button className="rail-space" onClick={() => setPanel("switch")}>
          <span className="space-symbol">
            <FolderKanban size={17} />
          </span>
          <span>{currentSpace}</span>
          <ChevronsUpDown size={14} />
        </button>
        <div className="rail-caption">
          <h2>AI 员工</h2>
          <button
            className="icon"
            aria-label="新建员工"
            onClick={() => setPanel("create")}
          >
            <Plus size={18} />
          </button>
        </div>
        <nav className="rail-agents" aria-label="AI 员工">
          {employees.rows.map((a) => (
            <button
              key={a.id}
              className="agent-entry"
              aria-current={
                active?.id === a.id && page === "chat" ? "page" : undefined
              }
              onClick={() => select(a.id)}
            >
              <Avatar agent={a} />
              <span>{a.name}</span>
              {running.some((r) => r.agent === a.id) ? (
                <i className="working-dot" title="执行中" />
              ) : a.enabled === false ? (
                <small>停用</small>
              ) : null}
            </button>
          ))}
          {employees.error && <p role="alert">{employees.error}</p>}
          {!employees.rows.length && !employees.loading && (
            <small>尚无员工</small>
          )}
        </nav>
        <nav className="rail-bottom" aria-label="工作区域">
          {(
            [
              ["projects", "项目", FolderKanban],
              ["tasks", "任务与工作流", ListTodo],
              ["models", "系统设置", Settings2],
            ] as const
          ).map(([p, t, Icon]) => (
            <button
              key={p}
              aria-current={
                page === p || (p === "models" && isSettings)
                  ? "page"
                  : undefined
              }
              onClick={() => go(p)}
            >
              <Icon size={17} />
              {t}
            </button>
          ))}
        </nav>
        <div
          role="separator"
          tabIndex={0}
          aria-label="调整员工栏宽度"
          aria-orientation="vertical"
          aria-valuemin={220}
          aria-valuemax={360}
          aria-valuenow={width}
          className="rail-resize"
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture(e.pointerId);
          }}
          onPointerMove={(e) => {
            if (e.currentTarget.hasPointerCapture(e.pointerId))
              resize(e.clientX);
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
              e.preventDefault();
              resize(width + (e.key === "ArrowRight" ? 8 : -8));
            }
          }}
        />
      </aside>
      <main
        className={
          "desk-main " + (page === "chat" ? "chat-page" : "section-page")
        }
      >
        {notice && !panel && (
          <div className="desk-notice" role="alert">
            {notice}
            <button onClick={clear}>关闭</button>
          </div>
        )}
        {page === "chat" ? (
          active ? (
            <EmployeeDesk
              initialProject={new URLSearchParams(key.split("?")[1]).get(
                "project",
              )}
              key={company + active.id}
              agent={active}
              company={company}
              go={go}
            />
          ) : (
            <>
              <header className="chat-head">
                <h1>对话</h1>
              </header>
              <div className="welcome-space">
                <span className="welcome-avatar">
                  <MessageCircle size={34} />
                </span>
                <h2>
                  {employees.loading ? "正在读取员工" : "创建第一位 AI 员工"}
                </h2>
                <p>为员工起个名字，选择模型，即可开始对话。</p>
                <button className="primary" onClick={() => setPanel("create")}>
                  <Plus size={16} />
                  新建员工
                </button>
              </div>
            </>
          )
        ) : (
          <>
            <header className="section-head">
              <small>{currentSpace}</small>
              <h1>
                {isSettings
                  ? "系统设置"
                  : page === "employees"
                    ? "员工目录"
                    : "项目与任务"}
              </h1>
            </header>
            <nav className="desk-tabs area-nav" aria-label="页面导航">
              {(isSettings ? settings : work).map((p) => (
                <button
                  key={p}
                  aria-current={page === p ? "page" : undefined}
                  onClick={() => go(p)}
                >
                  {p === "tasks" ? "任务列表" : labels[p]}
                </button>
              ))}
            </nav>
            <div className="section-body">
              {page === "spaces" ? (
                <Spaces company={company} switchSpace={switchSpace} />
              ) : page === "appearance" ? (
                <section className="stack">
                  <h2>外观</h2>
                  <label>
                    主题{" "}
                    <select
                      value={theme}
                      onChange={(e) => {
                        setTheme(e.target.value);
                        localStorage.setItem("desk.theme", e.target.value);
                      }}
                    >
                      <option value="system">跟随系统</option>
                      <option value="light">浅色</option>
                      <option value="dark">深色</option>
                    </select>
                  </label>
                  <label>
                    字号{" "}
                    <select
                      value={font}
                      onChange={(e) => {
                        setFont(e.target.value);
                        localStorage.setItem("desk.font", e.target.value);
                      }}
                    >
                      <option value="normal">标准</option>
                      <option value="large">大号</option>
                    </select>
                  </label>
                </section>
              ) : page === "models" ? (
                <Models />
              ) : page === "tools" ? (
                <ToolCenter />
              ) : page === "skills" ? (
                <SkillsArea />
              ) : page === "employees" ? (
                <Employees initial={key} />
              ) : (
                <StageArea key={page + key} page={page} initial={key} go={go} />
              )}
            </div>
          </>
        )}
      </main>
      {panel === "create" && (
        <CreateEmployee
          close={() => setPanel("")}
          go={(p, k) => {
            if (p === "chat" && k) select(k);
            else go(p, k);
          }}
        />
      )}
      {panel === "switch" && (
        <Dialog title="切换工作空间" close={() => setPanel("")}>
          <div className="choice-list">
            {spaces.rows.map((s) => (
              <button
                key={s.id}
                onClick={() =>
                  s.id === company ? setPanel("") : switchSpace(s.id)
                }
              >
                <FolderKanban size={16} />
                {s.name}
                {s.id === company && <Check size={16} />}
              </button>
            ))}
          </div>
          <footer>
            {company !== "local" && (
              <button onClick={() => switchSpace("local")}>关闭当前空间</button>
            )}
            <button onClick={() => go("spaces")}>
              管理工作空间 <ArrowUpRight size={15} />
            </button>
          </footer>
        </Dialog>
      )}
      {panel === "search" && (
        <Dialog title="搜索工作空间" close={() => setPanel("")}>
          <input
            autoFocus
            placeholder="查找员工、任务或页面"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <div className="choice-list">
            {employees.rows
              .filter((r) => r.name?.includes(search))
              .map((r) => (
                <button key={r.id} onClick={() => select(r.id)}>
                  <Users size={15} />
                  {r.name}
                </button>
              ))}
            {search.trim() &&
              searchRuns.rows.slice(0, 20).map((r) => (
                <button key={r.id} onClick={() => go("tasks", r.id)}>
                  <ListTodo size={15} />
                  {r.title}
                </button>
              ))}
            {[...work, ...settings]
              .filter((p) => labels[p].includes(search))
              .map((p) => (
                <button key={p} onClick={() => go(p)}>
                  {labels[p]}
                </button>
              ))}
          </div>
        </Dialog>
      )}
    </div>
  );
}
function sessionStorageSafe(key: string) {
  return typeof window === "undefined" ? "" : sessionStorage.getItem(key);
}
