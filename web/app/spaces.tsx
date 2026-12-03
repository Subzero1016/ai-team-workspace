"use client";
import { useState } from "react";
import { Archive, Folder, Plus } from "lucide-react";
import { Field, Row, useCall, useResource, useRows } from "./client";
import { Dialog } from "./desktop-dialog";

export function Spaces({
  company,
  switchSpace,
}: {
  company: string;
  switchSpace: (id: string) => void;
}) {
  const { rows, error } = useRows("/workspaces?include_archived=true");
  const [id, select] = useState(company);
  const [action, act] = useState("");
  const [purge, setPurge] = useState(false);
  const [path, setPath] = useState("");
  const target = rows.find((r) => r.id === id);
  const info = useResource<{
    counts: Record<string, number>;
    runs: number;
    cache: number;
    cache_path: string;
    path: string;
  }>("/workspaces/" + id + "/impact", false, !!target);
  const { call, busy, report } = useCall();
  const counts = info.data?.counts || {};
  function choose(row: Row) {
    select(row.id);
    closeAction();
  }
  function closeAction() {
    act("");
    setPath("");
    setPurge(false);
  }
  async function mutate(kind: string, name: string) {
    if (kind === "delete" && !target) return;
    const base = "/workspaces/" + id;
    const result =
      kind === "new"
        ? await call("/workspaces", "POST", { name })
        : kind === "clean"
          ? await call(base + "/clean", "POST")
          : kind === "delete"
            ? await call(base, "DELETE", {
                name: target?.name,
                files_path: purge ? path : "",
              })
            : await call(
                base,
                "PATCH",
                kind === "rename" ? { name } : { archived: kind === "archive" },
              );
    if (!result) return;
    closeAction();
    if (kind === "new") switchSpace(result.id);
    else if (kind === "delete" || kind === "archive") {
      if (id === company) switchSpace("local");
      else select("local");
    } else if (kind === "clean")
      report("已清理 " + result.removed + " 个可重建索引标记");
  }
  return (
    <section className="space-management">
      <div className="panel-title">
        <h2>工作空间</h2>
        <button onClick={() => act("new")}>
          <Plus size={15} />
          新建空间
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      <div className="settings-split">
        <div className="choice-list">
          {rows.map((r) => (
            <button
              key={r.id}
              aria-pressed={id === r.id}
              onClick={() => choose(r)}
            >
              {r.archived ? <Archive size={16} /> : <Folder size={16} />}{" "}
              {r.name}
              {r.id === company && <small>当前</small>}
            </button>
          ))}
        </div>
        {target && (
          <div className="stack">
            <h3>{target.name}</h3>
            {info.error && <p role="alert">{info.error.message}</p>}
            {info.data && (
              <>
                <p>
                  员工 {counts.agent || 0} · 任务 {info.data.runs} · 会话{" "}
                  {counts.conversation || 0} · 知识{" "}
                  {(counts.knowledge || 0) + (counts.memory || 0)} · 文件{" "}
                  {counts.artifact || 0}
                </p>
                <small>成果存储目录</small>
                <code>{info.data.path}</code>
              </>
            )}
            <div className="toolbar">
              {!target.archived && target.id !== company && (
                <button onClick={() => switchSpace(id)}>切换至此空间</button>
              )}
              {target.id === company && id !== "local" && (
                <button onClick={() => switchSpace("local")}>
                  关闭当前空间
                </button>
              )}
              {id !== "local" && (
                <>
                  <button onClick={() => act("rename")}>重命名</button>
                  <button
                    onClick={() => act(target.archived ? "restore" : "archive")}
                  >
                    {target.archived ? "恢复" : "归档"}
                  </button>
                  <button className="danger" onClick={() => act("delete")}>
                    删除空间
                  </button>
                </>
              )}
              <button disabled={!info.data} onClick={() => act("clean")}>
                清理缓存
              </button>
            </div>
          </div>
        )}
      </div>
      {action && (
        <Dialog
          title={
            {
              new: "新建空间",
              clean: "预览缓存清理",
              rename: "重命名空间",
              delete: "删除空间",
              archive: "归档空间",
              restore: "恢复空间",
            }[action] || "工作空间"
          }
          close={closeAction}
        >
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault();
              void mutate(
                action,
                String(new FormData(e.currentTarget).get("name") || "").trim(),
              );
            }}
          >
            {["new", "rename"].includes(action) && (
              <Field label="空间名称">
                <input
                  name="name"
                  required
                  maxLength={120}
                  defaultValue={action === "rename" ? target?.name : ""}
                />
              </Field>
            )}
            {action === "clean" && (
              <p>
                将移除 {info.data?.cache ?? 0}{" "}
                个检索索引标记，下次使用时重建。已上传的文件会保留。
                <br />
                <code>{info.data?.cache_path}</code>
              </p>
            )}
            {action === "archive" && (
              <p>从切换列表隐藏此空间，可在此处恢复。</p>
            )}
            {action === "restore" && <p>此空间将重新出现在切换列表中。</p>}
            {action === "delete" && (
              <>
                <p>确认删除「{target?.name}」？</p>
                <p>
                  将移除 {counts.agent || 0} 位员工、{info.data?.runs || 0}{" "}
                  个任务、{counts.conversation || 0}{" "}
                  个会话及此空间的知识和文件记录。
                </p>
                <label>
                  <input
                    type="checkbox"
                    checked={purge}
                    onChange={(e) => setPurge(e.target.checked)}
                  />{" "}
                  同时永久删除已登记的成果文件
                </label>
                {purge && (
                  <>
                    <code>{info.data?.path}</code>
                    <Field label="再次输入上方完整目录">
                      <input
                        required
                        value={path}
                        onChange={(e) => setPath(e.target.value)}
                      />
                    </Field>
                  </>
                )}
              </>
            )}
            <footer>
              <button type="button" onClick={closeAction}>
                取消
              </button>
              <button
                className={action === "delete" ? "danger" : "primary"}
                disabled={busy || (action === "delete" && !target) || (purge && path !== info.data?.path)}
              >
                {action === "delete" ? "确认删除" : "确认"}
              </button>
            </footer>
          </form>
        </Dialog>
      )}
    </section>
  );
}
