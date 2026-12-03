"use client";
import {decimal,metric} from "./client";
import { useState } from "react";
import { useOperations, stageName } from "./operations";
import {
  Activity,
} from "lucide-react";
import {
  date,
  Empty,
  Field,
  fields,
  useResource,
  Row,
  Status,
  string,
  Title,
  useCall,
  useRows,
} from "./client";
import { Memory } from "./employees";
import { Knowledge } from "./projects";

export function KnowledgeDesk() {
  const [project, setProject] = useState(""),
    [agent, setAgent] = useState(""),
    [scope, setScope] = useState("shared");
  const projects = useRows("/projects").rows,
    agents = useRows("/agents").rows;
  const members = useRows("/projects/" + project + "/members", !!project).rows;
  return (
    <>
      <Title
        title="记忆与知识"
        detail="按公司、项目和员工查看知识来源与发布记录。"
      />
      <section className="card panel">
        <div className="toolbar">
          <select
            aria-label="知识所属项目"
            value={project}
            onChange={(e) => {
              setProject(e.target.value);
              setAgent("");
            }}
          >
            <option value="">公司工作区</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          <div className="segmented">
            {[
              ["mine", "我的笔记"],
              ["shared", "共享知识"],
              ["private", "员工私有记忆"],
            ].map(([k, t]) => (
              <button
                key={k}
                aria-pressed={scope === k}
                onClick={() => setScope(k)}
              >
                {t}
              </button>
            ))}
          </div>
        </div>
        {scope === "mine" ? <OperatorNotes/> : scope === "shared" ? (
          <Knowledge key={project} project={project} />
        ) : (
          <>
            <Field label="记忆所有者">
              <select value={agent} onChange={(e) => setAgent(e.target.value)}>
                <option value="">选择员工</option>
                {agents
                  .filter(
                    (a) => !project || members.some((m) => m.agent === a.id),
                  )
                  .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
              </select>
            </Field>
            {agent && (
              <Memory key={project + agent} project={project} agent={agent} />
            )}
          </>
        )}
      </section>
    </>
  );
}
function OperatorNotes(){
 const {rows}=useRows("/my-notes");const {call}=useCall();
 return <div className="stack"><p>此公司的管理员笔记仅供自己查阅。</p><form className="inline" onSubmit={async e=>{const form=e.currentTarget;const d=fields(e);if(await call("/my-notes","POST",{text:string(d,"text")}))form.reset();}}><input name="text" aria-label="私人笔记" required maxLength={8000} placeholder="记录新的笔记"/><button>保存笔记</button></form>{rows.map(r=><div className="record" key={r.id}><p>{r.text}</p><small>{date(r.created)} · v{metric(r.version)}</small><div className="toolbar"><button onClick={()=>{const text=prompt("修订笔记",r.text);if(text)call("/my-notes/"+r.id,"PUT",{text,version:r.version});}}>修订</button><button onClick={()=>{if(confirm("删除此笔记？"))call("/my-notes/"+r.id,"DELETE");}}>删除</button></div></div>)}</div>
}
export function Monitor() {
  const {data:ops}=useOperations();
  const [before,setBefore]=useState(0);
  const logs=useRows("/telemetry?limit=25&before="+before,true,before?undefined:5000);

  const info = useResource<{
        states: Record<string, number>;
        calls: number;
        known_tokens: number;
        known_cost: number;
        unknown_usage: number;
      }>("/workspace-summary", 5000);
  const health = useResource<{
        database: string; api_build?:string; worker_build?:string;
        queue: { available: boolean; mode: string };
      }>("/health", 5000);
  const unmetered=!!info.data && info.data.calls>0 && info.data.calls===info.data.unknown_usage;
  const runs = useRows("/runs?all_projects=true&state=failed", true, 5000);
  return (
    <>
      <Title
        title="系统状态"
        detail="当前公司的运行用量与服务健康，每五秒更新。"
      />
      {(info.error || health.error) && (
        <div className="notice">服务状态读取失败</div>
      )}
      <div className="stat-grid">
        {[
          ["模型调用", info.data?.calls],
          ["累计已知 Token", unmetered?"供应商未提供":info.data && metric(info.data.known_tokens)],
          ["累计费用（按配置计价）", unmetered?"供应商未提供":info.data && decimal(info.data.known_cost,6)],
          ["失败任务", info.data ? info.data.states.failed || 0 : undefined],
        ].map(([t, v]) => (
          <div key={t} className="card stat">
            <Activity size={16} />
            <span>{t}</span>
            <strong>{v ?? "…"}</strong>
          </div>
        ))}
      </div>
      <div className="overview-grid">
        <div className="card panel">
          <h2>服务健康</h2>
          <dl className="cap-facts">{Object.entries({Web:process.env.NEXT_PUBLIC_PLATFORM_BUILD,API:health.data?.api_build,Worker:health.data?.worker_build}).map(([k,v])=><div key={k}><dt>{k} 构建</dt><dd>{v||"未报告"}</dd></div>)}</dl>
          <p role="status">{health.data?.api_build && health.data.api_build!=="unidentified" && health.data.api_build===health.data.worker_build && health.data.api_build===process.env.NEXT_PUBLIC_PLATFORM_BUILD?"三个服务版本一致":"服务版本不一致或尚未核实"}</p>
          <div className="item">
            <div>数据库</div>
            {health.data?.database || "读取中"}
          </div>
          <div className="item">
            <div>任务队列 · {health.data?.queue.mode}</div>
            {health.data
              ? health.data.queue.available
                ? "可用"
                : "连接失败"
              : "读取中"}
          </div>
          {[
            ["累计用量待确认",info.data?.unknown_usage],
            ["Worker 心跳",!ops?"…":ops.worker_seen?date(ops.worker_seen):"尚无记录"],
            ["主机 1 分钟负载",decimal(ops?.load_1m,2)],["API 内存峰值",ops?.api_peak_rss_mb!=null?ops.api_peak_rss_mb+" MB":undefined],
            ["今日模型成功 / 失败",ops?ops.model_completed+" / "+ops.model_failed:undefined],
            ["今日工具成功 / 失败",ops?(ops.outcomes.tool_completed||0)+" / "+(ops.outcomes.tool_failed||0):undefined],
            ["今日恢复次数",ops ? ops.outcomes.recovered||0 : undefined],["今日用量待确认",ops?.unknown_usage]
          ].map(([k,v])=><div className="item" key={k}><div>{k}</div>{v??"…"}</div>)}
          {Object.entries(info.data?.states || {}).map(([s, n]) => (
            <div className="item" key={s}>
              <div>
                <Status status={s} />
              </div>
              {n}
            </div>
          ))}
        </div>
        <div className="card panel">
          <h2>最近失败</h2>
          {runs.rows.slice(0, 8).map((r) => (
            <a className="item" key={r.id} href={"#tasks/" + r.id}>
              <div>
                <strong>{r.title}</strong>
                <small>{date(r.created)}</small>
              </div>
              查看
            </a>
          ))}
          {!runs.rows.length && <Empty>当前没有失败任务</Empty>}
        </div>
      </div>
      <section className="card panel audit"><div className="panel-title"><h2>运行日志</h2><div className="toolbar">
        <button disabled={!before} onClick={()=>setBefore(0)}>最新</button><button disabled={logs.rows.length<25} onClick={()=>setBefore(Number(logs.rows.at(-1)?.id))}>较早记录</button></div></div>
        {logs.rows.map(e=><details key={e.id}><summary>{date(String(e.timestamp))} · {stageName[String(e.kind)]||String(e.kind)}</summary><pre>{JSON.stringify(e,null,2)}</pre></details>)}
        {!logs.rows.length&&<Empty>{logs.error||"暂无日志"}</Empty>}</section>
    </>
  );
}
export function EventInfo({ row }: { row: Row }) {
  const sources = (row.memory_sources || []) as {
    id: string;
    version: number;
    private: boolean;
  }[];
  return (
    <div className="event-info">
      {Object.entries({
        约束来源: Array.isArray(row.constraint_sources) ? row.constraint_sources.join(" · ") || undefined : undefined,
        引用早期摘录: Array.isArray(row.excerpt_ids) ? row.excerpt_ids.length : undefined,
        授权附件: Array.isArray(row.attachments) ? row.attachments.join(" · ") || undefined : undefined,
        授权通讯: Array.isArray(row.shared_messages) ? row.shared_messages.join(" · ") || undefined : undefined,
        执行次数: row.attempt,
        输入Token: row.input_tokens,
        输出Token: row.output_tokens,
        窗口: row.window,
        命中方法: Array.isArray(row.skills)?row.skills.map(s=>s.name+" v"+s.version+(s.missing?.length?"（缺少授权）":"")).join("、"):undefined,
        本轮工具:Array.isArray(row.tools)?row.tools.map(t=>t.name).join("、"):undefined,
        缓存Token:row.cached_tokens,
        Token构成: row.component_tokens?Object.entries(row.component_tokens).map(([k,v])=>(({skills:"方法",tools:"工具",retrieval:"记忆",history:"会话",steps:"步骤",excerpts:"摘录"} as Record<string,string>)[k]||k)+" "+v).join(" · "):undefined,
        移除历史条数: row.history_removed,
        移除记忆条数: row.memories_removed,
        工具: row.tool || row.operation,
        耗时毫秒: row.duration_ms ?? row.milliseconds,
        核验人: row.actor,
        外部证据: row.reference,
        核验结论: ({confirmed_written:"已查到写入",confirmed_absent:"已核实无写入",inconclusive:"证据不足"} as Record<string,string>)[String(row.finding)],
        交付修正次数: row.corrections,
        动作: row.action,
        原因: row.error || row.reason,
      })
        .filter(([, v]) => typeof v === "number" || typeof v === "string")
        .map(([k, v]) => (
          <div key={k}>
            <span>{k}</span> {String(v)}
          </div>
        ))}
      {sources.map((s) => (
        <small key={s.id}>
          {s.private ? "员工记忆" : "共享知识"} · {s.id.slice(0, 8)} · v
          {s.version}
        </small>
      ))}
      <small>
        事件 #{row.id} · {date(row.created)}
      </small>
    </div>
  );
}
