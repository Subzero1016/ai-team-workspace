"use client";
import { useState } from "react";
import {
  Clock3,
  Settings2,
  MessageSquarePlus,
  ChevronDown,
} from "lucide-react";
import { Chat, Memory } from "./employees";
import {
  AgentSkills,
  BuiltinPanel,
  McpGuide,
  RunHistory,
  Overview,
} from "./agent-capabilities";
import { Artifacts } from "./tasks";
import { Dialog } from "./desktop-dialog";
import { Choices, Field, Row, useCall, useRows } from "./client";
import type { Go } from "./page-types";

export function Avatar({ agent }: { agent: Row }) {
  const colors = ["iris", "sage", "clay", "blue", "rose"];
  const index =
    Array.from(agent.name || agent.id).reduce(
      (n, c) => n + c.charCodeAt(0),
      0,
    ) % colors.length;
  return (
    <span className={"desk-avatar " + colors[index]}>
      {String(agent.avatar || agent.name?.slice(0, 1) || "✦")}
    </span>
  );
}

export function CreateEmployee({ close, go }: { close: () => void; go: Go }) {
  const models = useRows("/models");
  const { call, busy } = useCall();
  return (
    <Dialog title="新建员工" close={close} closeButton={false}>
      <form
        className="stack"
        onSubmit={async (e) => {
          e.preventDefault();
          const d = new FormData(e.currentTarget);
          const row = await call("/agents", "POST", {
            name: String(d.get("name")).trim(),
            connection: d.get("model"),
          });
          if (row) {
            close();
            go("chat", row.id);
          }
        }}
      >
        <Field label="名称">
          <input
            autoFocus
            name="name"
            required
            maxLength={120}
            placeholder="员工名称"
          />
        </Field>
        <Field label="模型">
          <Choices
            key={models.rows.map((r) => r.id).join()}
            rows={models.rows}
            name="model"
            required
            value={(models.rows.find((r) => r.default) || models.rows[0])?.id}
          />
        </Field>
        {models.error && <p role="alert">{models.error}</p>}
        {!models.loading && !models.rows.length && (
          <a href="#models" onClick={close}>
            前往模型服务添加连接
          </a>
        )}
        <footer>
          <button type="button" onClick={close}>
            取消
          </button>
          <button className="primary" disabled={busy || !models.rows.length}>
            创建
          </button>
        </footer>
      </form>
    </Dialog>
  );
}

function EmployeeSettings({
  agent,
  project,
  go,
  close,
}: {
  agent: Row;
  project: string;
  go: Go;
  close: () => void;
}) {
  const [tab, setTab] = useState("基本信息");
  const { call, busy } = useCall();
  const models = useRows("/models").rows;
  const members = useRows("/projects/" + project + "/members", !!project).rows;
  const canRead = members.some((m) => m.agent === agent.id && m.knowledge);
  async function save(changes: object) {
    return call("/agents/" + agent.id, "PUT", { ...agent, ...changes });
  }
  return (
    <Dialog wide title={agent.name + "的设置"} close={close}>
      <nav className="desk-tabs">
        {["基本信息", "模型", "能力", "记忆", "管理"].map((t) => (
          <button key={t} aria-pressed={t === tab} onClick={() => setTab(t)}>
            {t}
          </button>
        ))}
      </nav>
      {["基本信息", "模型", "记忆"].includes(tab) && (
        <form
          className="stack"
          key={tab + agent.id}
          onSubmit={async (e) => {
            e.preventDefault();
            const d = new FormData(e.currentTarget);
            const changes = Object.fromEntries(d);
            if (
              await save(
                tab === "记忆"
                  ? {
                      memory: d.has("memory"),
                      auto_memory: d.has("auto_memory"),
                      memory_connection: d.get("memory_connection"),
                    }
                  : changes,
              )
            )
              close();
          }}
        >
          {tab === "基本信息" && (
            <>
              <div className="form-grid">
                <Field label="名称">
                  <input
                    name="name"
                    required
                    maxLength={120}
                    defaultValue={agent.name}
                  />
                </Field>
                <Field label="头像文字或表情">
                  <input
                    name="avatar"
                    maxLength={6}
                    defaultValue={String(agent.avatar || "")}
                  />
                </Field>
              </div>
              <Field label="角色">
                <input name="role" required defaultValue={agent.role} />
              </Field>
              {[
                ["goal", "工作目标"],
                ["boundaries", "职责边界"],
                ["prompt", "系统提示词"],
                ["skills", "已有技能描述"],
              ].map(([k, l]) => (
                <Field key={k} label={l}>
                  <textarea name={k} defaultValue={String(agent[k] || "")} />
                </Field>
              ))}
            </>
          )}
          {tab === "模型" && (
            <>
              <Field label="模型连接">
                <Choices
                  name="connection"
                  value={String(agent.connection || "")}
                  rows={models}
                  empty="稍后指定"
                />
              </Field>
              <p>模型参数可在系统设置中的模型服务调整。</p>
            </>
          )}
          {tab === "记忆" && (
            <>
              <label>
                <input
                  name="memory"
                  type="checkbox"
                  defaultChecked={!!agent.memory}
                />{" "}
                检索私有记忆
              </label>
              <label>
                <input
                  name="auto_memory"
                  type="checkbox"
                  defaultChecked={!!agent.auto_memory}
                />{" "}
                自动保存运行结果
              </label>
              <Field label="记忆分析模型">
                <Choices
                  name="memory_connection"
                  rows={models}
                  value={String(agent.memory_connection || "")}
                  empty="使用原交付结果"
                />
              </Field>
            </>
          )}
          <footer>
            <button disabled={busy} className="primary">
              保存
            </button>
          </footer>
        </form>
      )}
      {tab === "能力" && (
        <div className="stack">
          <BuiltinPanel agent={agent} project={project} />
          <AgentSkills agent={agent} project={project} />
          <McpGuide employee={agent} project={project} />
        </div>
      )}
      {tab === "记忆" && (
        <>
          <Memory agent={agent.id} project={project} />
          {project && canRead && (
            <details>
              <summary>项目共享知识</summary>
              <Memory project={project} />
            </details>
          )}
        </>
      )}
      {tab === "管理" && (
        <div className="stack">
          <div className="toolbar">
            <button
              disabled={busy}
              onClick={() => save({ enabled: agent.enabled === false })}
            >
              {agent.enabled === false ? "启用员工" : "停用员工"}
            </button>
            <button
              onClick={async () => {
                const r = await call(
                  "/agents/" + agent.id + "/duplicate",
                  "POST",
                );
                if (r) {
                  close();
                  go("chat", r.id);
                }
              }}
            >
              复制员工
            </button>
            <button
              className="danger"
              disabled={busy}
              onClick={async () => {
                if (
                  confirm(
                    "删除 " +
                      agent.name +
                      " 并撤销项目成员关系？历史任务与审计记录保留。未结束的任务须先处理。",
                  ) &&
                  (await call("/agents/" + agent.id, "DELETE"))
                ) {
                  close();
                  go("chat");
                }
              }}
            >
              删除员工
            </button>
          </div>
          <Overview agent={agent} project={project} />
          <RunHistory
            agent={agent}
            project={project}
            onRun={(id) => {
              close();
              go("tasks", id);
            }}
          />
          <details>
            <summary>员工文件</summary>
            <Artifacts agent={agent.id} project={project} />
          </details>
        </div>
      )}
    </Dialog>
  );
}

export function EmployeeDesk({
  agent,
  company,
  go,
  initialProject,
}: {
  agent: Row;
  company: string;
  go: Go;
  initialProject: string | null;
}) {
  const prefix = "desk.selection." + company + "." + agent.id;
  const [project, setProject] = useState(
    () => initialProject || sessionStorage.getItem(prefix) || "",
  );
  const [selected, pick] = useState(
    () => sessionStorage.getItem(prefix + "." + project) || "",
  );
  const [panel, setPanel] = useState("");
  const { call, busy } = useCall();
  const projects = useRows("/projects").rows;
  const team = useRows("/projects/" + project + "/members", !!project);
  const conversations = useRows(
    "/conversations?agent=" + agent.id + "&project=" + project,
  );
  const active =
    conversations.rows.find((c) => c.id === selected) ||
    conversations.rows.at(-1);
  function choose(id: string) {
    sessionStorage.setItem(prefix + "." + project, id);
    pick(id);
  }
  const goRun = (id: string) => go("tasks", id);
  return (
    <>
      <header className="chat-head">
        <div className="who">
          <Avatar agent={agent} />
          <div>
            <h1>{agent.name}</h1>
            <small>{agent.role || "AI 助手"}</small>
          </div>
        </div>
        <div className="toolbar">
          <button onClick={() => setPanel("history")}>
            <Clock3 size={16} />
            会话历史
          </button>
          <button aria-label="员工设置" onClick={() => setPanel("settings")}>
            <Settings2 size={16} />
            设置
          </button>
        </div>
      </header>
      <div className="scope-bar">
        <label>
          会话范围{" "}
          <select
            aria-label="会话范围"
            value={project}
            onChange={(e) => {
              const id = e.target.value;
              sessionStorage.setItem(prefix, id);
              setProject(id);
              pick(sessionStorage.getItem(prefix + "." + id) || "");
            }}
          >
            <option value="">个人工作区</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          <ChevronDown size={12} />
        </label>
        {active && <span>{active.name}</span>}
      </div>
      {conversations.error ? (
        <p role="alert">{conversations.error}</p>
      ) : conversations.loading ? (
        <p className="desk-empty">正在读取会话…</p>
      ) : agent.enabled === false ? (
        <p className="desk-empty">员工已停用。可在员工设置中重新启用。</p>
      ) : project && !team.rows.some((m) => m.agent === agent.id) ? (
        <p className="desk-empty">请先在项目的团队权限中添加这位员工。</p>
      ) : (
        <Chat
          key={project + ":" + (active?.id || "new")}
          current={active || { id: "", agent: agent.id, project }}
          employee={agent}
          onRun={goRun}
          onFork={choose}
        />
      )}
      {panel === "settings" && (
        <EmployeeSettings
          agent={agent}
          go={go}
          project={project}
          close={() => setPanel("")}
        />
      )}
      {panel === "history" && (
        <Dialog title="会话历史" close={() => setPanel("")}>
          <div className="history-list">
            {conversations.rows
              .slice()
              .reverse()
              .map((c) => (
                <div className="history-row" key={c.id}>
                  <button
                    onClick={() => {
                      choose(c.id);
                      setPanel("");
                    }}
                  >
                    {c.name}
                  </button>
                  <button
                    onClick={async () => {
                      const name = prompt("会话名称", c.name)?.trim();
                      if (name)
                        await call("/conversations/" + c.id, "PATCH", {
                          name,
                          agent: agent.id,
                          project,
                        });
                    }}
                  >
                    重命名
                  </button>
                  <button
                    className="danger"
                    onClick={async () => {
                      if (confirm("删除此会话及聊天记录？任务和交付记录保留。"))
                        await call("/conversations/" + c.id, "DELETE");
                    }}
                  >
                    删除
                  </button>
                </div>
              ))}
          </div>
          {!active && <p>还没有会话。</p>}
          <footer>
            <button
              className="primary"
              disabled={busy}
              onClick={async () => {
                const r = await call("/conversations", "POST", {
                  agent: agent.id,
                  project,
                  name: "新会话",
                });
                if (r) {
                  choose(r.id);
                  setPanel("");
                }
              }}
            >
              <MessageSquarePlus size={16} />
              新会话
            </button>
          </footer>
        </Dialog>
      )}
    </>
  );
}
