"use client";
import { useState } from "react";
import { BookOpen, Cable, FlaskConical } from "lucide-react";
import {
  Choices,
  date,
  metric,
  Title,
  Empty,
  Field,
  fields,
  list,
  useResource,
  Row,
  Status,
  string,
  useCall,
  useRows,
} from "./client";

type Props = { agent: Row; project: string };
type Skill = {
  reuse_read_results?: boolean;
  name: string;
  summary: string;
  body: string;
  tags: string[];
  roles: string[];
  triggers: string[];
  risk: string;
  required_tools: string[];
  references: { name: string; text: string }[];
  owner_scope: string;
  visibility: string;
  project: string;
};
const empty: Skill = {
  name: "",
  summary: "",
  body: "",
  tags: [],
  roles: [],
  triggers: [],
  risk: "read",
  required_tools: [],
  references: [],
  owner_scope: "personal",
  visibility: "personal",
  project: "",
};
const words = (s: string) =>
  s
    .split(/[,，、\n]/)
    .map((t) => t.trim())
    .filter(Boolean);
const scopes = [
  ["personal", "个人"],
  ["company", "公司"],
  ["project", "项目"],
];
const risks: Record<string, string> = {
  read: "只读",
  write: "写入",
  high: "高风险",
};
type Trace = {
  skills: { id: string; name: string; version: number; missing: string[] }[];
  tools: { name: string }[];
  bound_skills: number;
  available_tools: number;
};
function Selection({ value, selected }: { value: Trace; selected?:string }) {
  return (
    <div className="record">
      <strong>
        命中 {value.skills.length} 项 Skill · 提供 {value.tools.length} 个工具
      </strong>
      {value.skills.map((s) => (
        <p key={s.id}>
          {s.name} · {Number.isSafeInteger(s.version)?"v"+s.version:"版本未记录"} · {selected===undefined?"":s.id===selected?"手动指定 · ":"根据任务文字匹配名称、标签、触发词或摘要 · "}
          {s.missing.length ? "未加载，缺少授权：" + s.missing.join("、") : "已加载"}
        </p>
      ))}
      {value.tools.length > 0 && (
        <small>{value.tools.map((t) => t.name).join("、")}</small>
      )}
    </div>
  );
}

export function SkillLibrary() {
  const [project,setProject]=useState("");
  const projects=useRows("/projects");
  return <><Title title="Skills 库" detail="管理工作方法与版本，在员工详情中绑定使用。"/>
    <Field label="方法库范围"><select value={project} onChange={e=>setProject(e.target.value)}><option value="">个人与组织</option>{projects.rows.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></Field>
    <div className="card panel"><AgentSkills key={project} project={project}/></div></>;
}

function SkillHistory({id}:{id:string}) {
  const [open,setOpen]=useState(false);
  const [selected,setSelected]=useState("");
  const path="/skills/"+id+"/versions";
  const history=useRows(path,open);
  const versions=history.rows.map(row=>Number(row.version)).filter(Number.isSafeInteger).sort((a,b)=>b-a);
  const version=selected || String(versions[0] || "");
  const detail=useResource<Skill>(path+"/"+version,false,open && !!version);
  return <details onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>历史版本</summary>
    {open && <><Field label="查看版本"><select value={version} onChange={e=>setSelected(e.target.value)}>
      {versions.map(v=><option key={v} value={v}>v{v}</option>)}</select></Field>
      {history.error || detail.error ? <p role="alert">{history.error || detail.error?.message}</p> :
        detail.data ? <><strong>{detail.data.name}</strong><p>{detail.data.summary}</p><pre>{detail.data.body}</pre></> : <small>读取版本中…</small>}
    </>}
  </details>;
}

export function AgentSkills({ agent, project }: {agent?: Row; project:string}) {
  const q = "?project=" + project,
    path = "/agents/" + agent?.id + "/skills";
  const library=useRows("/skills"+q);
  const catalog = library.rows,
    bindings = useRows(path + q, !!agent).rows,
    tools = useRows("/tools" + q + "&include_external=true").rows;
  const [manual,setManual]=useState("");
  const [fileName,setFileName]=useState("");
  const authorized = useRows("/agents/" + agent?.id + "/tools" + q, !!agent).rows;
  const availableTools = new Set(authorized.flatMap(tool => [tool.id, tool.resource]));
  const [search, setSearch] = useState(""),
    [draft, setDraft] = useState<Skill | null>(null),
    [edit, setEdit] = useState<Row | null>(null),
    [trace, setTrace] = useState<Trace | null>(null);
  const { call, report, busy } = useCall();
  async function load(s: Row, copy = false) {
    const data = await call<Skill>(
      "/skills/" + s.id + "/versions/" + s.version,
      "GET",
    );
    if (!data) return;
    setEdit(copy ? null : s);
    setDraft({ ...data, name: data.name + (copy ? "（副本）" : "") });
  }
  return (
    <section className="cap-section">
      <header>
        <BookOpen size={19} />
        <h3>工作方法</h3>
        {agent && <small>{bindings.filter((b) => b.effective).length} 项绑定已启用</small>}
      </header>
      <div className="toolbar">
        <input
          aria-label="搜索 Skill"
          placeholder="搜索名称、标签或用途"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <button
          onClick={() => {
            setEdit(null);
            setDraft({
              ...empty,
              ...(project
                ? { project, owner_scope: "project", visibility: "project" }
                : {}),
            });
          }}
        >
          新建 Skill
        </button>
        <button
          disabled={busy}
          onClick={async () => {
            await call("/skills/example" + q, "POST");
          }}
        >
          添加系统示例
        </button>
        <label className="file-action">
          导入 Skill
          <input
            type="file"
            accept=".json,application/json"
            onChange={async (e) => {
              const f = e.target.files?.[0];
              if (!f) return;
              setFileName(f.name+" · "+Math.ceil(f.size/1000)+" KB"); e.target.value="";
              try {
                if (f.size > 256000) {report("文件超过 256 KB，请缩小后重新选择");return;}
                const data = JSON.parse(await f.text());
                if (
                  !data || typeof data !== "object" || typeof data.body !== "string" ||
                  ["summary","risk","owner_scope","visibility","project"].some(k=>data[k]!==undefined && typeof data[k]!=="string") ||
                  (data.references!==undefined && (!Array.isArray(data.references) || !data.references.every((ref:Skill["references"][number])=>ref && typeof ref.name==="string" && typeof ref.text==="string"))) ||
                  typeof data.name !== "string" ||
                  ["tags", "roles", "triggers", "required_tools"].some(
                    (k) =>
                      data[k] !== undefined &&
                      (!Array.isArray(data[k]) ||
                        !data[k].every((v: unknown) => typeof v === "string")),
                  )
                )
                  throw Error();
                setDraft({ ...empty, ...data });
                setEdit(null);
              } catch {
                report("请选择包含 name 和 body 的 Skill JSON 文件");
              }
            }}
          />
        </label><small className="file-name">{fileName||"JSON · 最大 256 KB"}</small>
      </div>
      <small>Skill 提供工作方法，所需工具须单独授权。</small>
      {draft && (
        <form
          className="form-grid capability-editor"
          key={[edit?.id, draft.name, draft.body].join("-")}
          onSubmit={async (e) => {
            const d = fields(e),
              owner = string(d, "owner_scope"),
              visibility = string(d, "visibility");
            const value = {
              ...draft,
              reuse_read_results: d.has("reuse_read_results"),
              name: string(d, "name"),
              summary: string(d, "summary"),
              body: string(d, "body"),
              tags: words(string(d, "tags")),
              triggers: words(string(d, "triggers")),
              roles: words(string(d, "roles")),
              risk: string(d, "risk"),
              required_tools: list(d, "required_tools"),
              owner_scope: owner,
              visibility,
              project:
                owner === "project" || visibility === "project" ? project : "",
              expected_version: edit?.version,
            };
            if (
              await call(
                edit ? "/skills/" + edit.id : "/skills",
                edit ? "PUT" : "POST",
                value,
              )
            ) {
              setDraft(null);
              setEdit(null);
            }
          }}
        >
          <Field label="Skill 名称">
            <input required name="name" defaultValue={draft.name} />
          </Field>
          <Field label="用途摘要">
            <input
              required
              name="summary"
              maxLength={350}
              defaultValue={draft.summary}
            />
          </Field>
          <Field label="方法正文">
            <textarea required name="body" rows={5} defaultValue={draft.body} />
          </Field>
          {(["tags", "triggers", "roles"] as const).map((k, i) => (
            <Field
              key={k}
              label={["标签（逗号分隔）", "触发词", "适用角色"][i]}
            >
              <input name={k} defaultValue={draft[k].join("，")} />
            </Field>
          ))}
          {(["owner_scope", "visibility"] as const).map((k, i) => (
            <Field key={k} label={["归属", "可见范围"][i]}>
              <select name={k} defaultValue={draft[k]}>
                {scopes
                  .filter(([v]) => v !== "project" || project)
                  .map(([v, n]) => (
                    <option key={v} value={v}>
                      {n}
                    </option>
                  ))}
              </select>
            </Field>
          ))}
          <Field label="操作风险">
            <select name="risk" defaultValue={draft.risk}>
              {Object.entries(risks).map(([v, n]) => (
                <option value={v} key={v}>
                  {n}
                </option>
              ))}
            </select>
          </Field>
          <label className="check">
            <input
              type="checkbox"
              name="reuse_read_results"
              defaultChecked={draft.reuse_read_results}
            />
            按依赖顺序读取无参数只读工具，并复用本次结果
          </label>
          <Field label="依赖工具（可多选）">
            <Choices
              name="required_tools"
              rows={tools}
              multiple
              labelKey="name"
              value={draft.required_tools}
            />
          </Field>
          <div className="toolbar">
            <button className="primary" disabled={busy}>
              {edit ? "保存新版本" : "创建 Skill"}
            </button>
            <button type="button" onClick={() => setDraft(null)}>
              取消
            </button>
          </div>
        </form>
      )}
      {catalog
        .filter((s) =>
          (s.name + " " + s.summary + " " + s.tags)
            .toLowerCase()
            .includes(search.toLowerCase()),
        )
        .map((s) => {
          const b = bindings.find((b) => b.parent === s.id),
            version = Number(b?.version || s.version),
            missing = (
              (b ? (b.index as Skill) : s).required_tools as string[]
            ).filter(
              (k) => !availableTools.has(k),
            );
          return (
            <article key={s.id} className="cap-item">
              <div>
                <h4>{s.name}</h4>
                <small>
                  {String(s.summary || "暂无摘要")} · v{metric(version)} ·{" "}
                  {scopes.find(([k]) => k === s.owner_scope)?.[1]} ·{" "}
                  {!agent ? (s.enabled ? "可绑定" : "已停用") : s.enabled
                    ? b?.enabled
                      ? "已绑定"
                      : "待启用"
                    : "目录已停用"}
                </small>
                {agent && missing.length > 0 && <p>缺少授权 · {missing.join("、")}</p>}
              </div>
              {agent && <form
                className="toolbar"
                key={[b?.version, b?.order, b?.enabled, s.version].join("-")}
                onSubmit={async (e) => {
                  const d = fields(e);
                  await call(path + "/" + s.id + q, "PUT", {
                    version: Number(d.get("version")),
                    order: Number(d.get("order")),
                    enabled: true,
                  });
                }}
              >
                <select
                  aria-label="绑定版本"
                  name="version"
                  defaultValue={version}
                >
                  {Array.from({ length: Number(s.version) }, (_, i) => (
                    <option key={i} value={i + 1}>
                      v{i + 1}
                    </option>
                  ))}
                </select>
                <label>
                  顺序{" "}
                  <input
                    aria-label="顺序"
                    name="order"
                    type="number"
                    min={0}
                    max={999}
                    defaultValue={Number(b?.order || 0)}
                  />
                </label>
                <button disabled={busy || !s.enabled}>
                  {b ? "应用绑定" : "绑定到员工"}
                </button>
                {b && (
                  <>
                    <button
                      type="button"
                      onClick={() =>
                        call(path + "/" + s.id + q, "PUT", {
                          version,
                          order: b.order,
                          enabled: !b.enabled,
                        })
                      }
                    >
                      {b.enabled ? "暂停绑定" : "恢复绑定"}
                    </button>
                    <button
                      type="button"
                      onClick={() => call(path + "/" + s.id + q, "DELETE")}
                    >
                      移除绑定
                    </button>
                  </>
                )}
              </form>}
              <details>
                <summary>管理 Skill</summary>
                <SkillHistory id={s.id}/>
                <div className="toolbar">
                  <button onClick={() => load(s)}>编辑新版本</button>
                  <button onClick={() => load(s, true)}>复制</button>
                  <button
                    onClick={() =>
                      call(
                        "/skills/" + s.id + "?enabled=" + !s.enabled,
                        "PATCH",
                      )
                    }
                  >
                    {s.enabled ? "停用目录项" : "启用目录项"}
                  </button>
                  <button
                    onClick={() => {
                      if (confirm("归档该 Skill？已开始的任务保留版本。"))
                        call("/skills/" + s.id, "DELETE");
                    }}
                  >
                    归档
                  </button>
                  <button
                    onClick={async () => {
                      const d = await call(
                        "/skills/" + s.id + "/versions/" + version,
                        "GET",
                      );
                      if (d) {
                        const url = URL.createObjectURL(
                          new Blob([JSON.stringify(d, null, 2)], {
                            type: "application/json",
                          }),
                        );
                        const a = document.createElement("a");
                        a.href = url;
                        a.download = s.name + ".json";
                        a.click();
                        setTimeout(() => URL.revokeObjectURL(url), 1000);
                      }
                    }}
                  >
                    导出版本
                  </button>
                </div>
              </details>
            </article>
          );
        })}
      {library.loading && <p role="status">读取工作方法中…</p>}{library.error && <div role="alert">{library.error}。请检查当前工作空间及方法库范围。</div>}{!library.error && !catalog.length && !library.loading && <Empty>从系统示例开始，或创建自己的工作方法。</Empty>}
      {agent && <form
        className="toolbar"
        onSubmit={async (e) => {
          const d = fields(e);
          const v = await call<Trace>(
            "/agents/" + agent.id + "/capabilities/preview" + q,
            "POST",
            {
              instruction: string(d, "instruction"),
              skill_ids: d.get("manual") ? [string(d, "manual")] : [],
            },
          );
          setManual(string(d,"manual"));setTrace(v || null);
        }}
      >
        <input
          name="instruction"
          required
          aria-label="预览任务"
          placeholder="输入任务，检查命中的方法与工具"
        />
        <select name="manual" aria-label="指定 Skill">
          <option value="">自动匹配</option>
          {bindings
            .filter((b) => b.effective)
            .map((b) => (
              <option key={b.id} value={b.parent}>
                {String((b.index as Skill).name)}
              </option>
            ))}
        </select>
        <button>
          <FlaskConical size={15} />
          预览匹配
        </button>
      </form>}
      {trace && <Selection value={trace} selected={manual} />}
    </section>
  );
}

function ToolParameters({schema}:{schema:unknown}){
  const spec=schema as {properties?:Record<string,{type?:string;description?:string;examples?:unknown[];default?:unknown}>;required?:string[]};
  const params=Object.entries(spec?.properties||{});
  return <><dl className="cap-facts">{params.map(([key,v])=><div key={key}><dt>{key}{spec.required?.includes(key)?" · 必填":""}</dt><dd>{v?.description||v?.type||"由服务定义"}{v?.examples?.length?" · 示例 "+JSON.stringify(v.examples[0]):v?.type==="string"?" · 示例：示例文本":""}</dd></div>)}</dl>{!params.length&&<small>无需填写参数</small>}<details><summary>查看参数定义</summary><pre>{JSON.stringify(schema,null,2)}</pre></details></>;
}

export function McpGuide({
  employee,
  project: initial = "",
}: {
  employee?: Row;
  project?: string;
}) {
  const [step,setStep]=useState(employee ? 2 : 1);
  const [connectionHint,setConnectionHint]=useState("");
  const [editing,setEditing]=useState<Row>();
  const [scope, setScope] = useState(initial),
    [key, setKey] = useState(""),
    [owner, setOwner] = useState(initial ? "project" : "personal"),
    [auth, setAuth] = useState("none"),
    [chosen, setChosen] = useState(""),
    [text, setText] = useState("你好，MCP"),
    [result, setResult] = useState("");
  const q = "?project=" + scope,
    { call, busy } = useCall();
  const servers = useRows("/mcp" + q).rows,
    grants = useRows(
      "/mcp-grants" + q + (employee ? "&agent=" + employee.id : ""),
    ).rows,
    projects = useRows("/projects").rows,
    agents = useRows("/agents").rows,
    members = useRows("/projects/" + scope + "/members", !!scope).rows;
  const conn = servers.find((s) => s.id === key) || servers[0],
    catalog = (conn?.catalog || {}) as Record<string, unknown>,
    method = chosen in catalog ? chosen : Object.keys(catalog)[0],
    meta = (
      (conn?.metadata || {}) as Record<
        string,
        { risk: string; effect?: string; description: string; durable_replay?: boolean; receipt_resource?: boolean }
      >
    )[method];
  const disabled = (conn?.disabled_tools || []) as string[];
  return (
    <section className="card panel cap-section">
      <header>
        <Cable size={19} />
        <h2>MCP 连接器</h2>
      </header>
      {!employee && (
        <Field label="管理范围">
          <select
            value={scope}
            onChange={(e) => {
              setScope(e.target.value);setConnectionHint("");setStep(1);setEditing(undefined);setKey("");setChosen("");
              setOwner(e.target.value ? "project" : "personal");
              setResult("");
            }}
          >
            <option value="">个人工作区</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>
      )}
      {employee&&<><Field label="已接入的 MCP 服务"><select value={conn?.id||""} onChange={e=>{setKey(e.target.value);setChosen("");setStep(2);setEditing(undefined);}}>{servers.map(r=><option key={r.id} value={r.id}>{r.name}</option>)}</select></Field>{!servers.length&&<a href="#tools">前往系统设置接入服务</a>}</>}
      <div className="area-tabs" aria-label="MCP 配置步骤">{["连接服务","选择工具","授权员工"].map((name,i)=>employee&&i===0?null:<button key={name} aria-current={step===i+1?"step":undefined} disabled={i>0 && (!conn || (i===2 && !method))} onClick={()=>{setStep(i+1);setEditing(undefined);}}>{i+1} · {name}</button>)}</div>
      {step===1 && <><p>使用 Streamable HTTP 服务地址测试连接，连接成功后自动发现工具。</p>
      <div className="toolbar">
        <button
          disabled={busy}
          onClick={async () => {
            const r = await call("/mcp-demo" + q, "POST");
            if (r) {
              setKey(r.id);
              setChosen("count_words");setStep(2);
            }
          }}
        >
          连接只读示例
        </button>
      </div>
      <h3>服务连接</h3>{connectionHint && <p role="alert">{connectionHint}</p>}<details>
        <summary>添加远程 HTTP 连接</summary>
        <form
          className="form-grid"
          onSubmit={async (e) => {
            const form = e.currentTarget,
              d = fields(e);
            setConnectionHint("");
            const r = await call("/mcp", "POST", {
              name: string(d, "name"),
              url: string(d, "url"),
              owner_scope: owner,
              project: owner === "project" ? scope : "",
              auth_type: auth,
              credential: auth === "none" ? undefined : string(d, "credential"),
            });
            if (r) {
              form.reset();
              setKey(r.id);setChosen("");setStep(2);
            } else setConnectionHint("请检查 Streamable HTTP 地址、服务是否在线及所选凭据，再测试连接。");
          }}
        >
          <Field label="服务名称">
            <input name="name" required />
          </Field>
          <Field label="Streamable HTTP 地址">
            <input name="url" type="url" required />
          </Field>
          <Field label="所属范围">
            <select value={owner} onChange={(e) => setOwner(e.target.value)}>
              {scopes
                .filter(([v]) => (scope ? v !== "personal" : v !== "project"))
                .map(([v, n]) => (
                  <option key={v} value={v}>
                    {n}
                  </option>
                ))}
            </select>
          </Field>
          <Field label="认证方式">
            <select value={auth} onChange={(e) => setAuth(e.target.value)}>
              <option value="none">无需凭据</option>
              <option value="bearer">Bearer 令牌</option>
              <option value="api_key">X-API-Key</option>
            </select>
          </Field>
          {auth !== "none" && (
            <Field label="服务凭据">
              <input
                name="credential"
                type="password"
                autoComplete="new-password"
                required
              />
            </Field>
          )}
          <button disabled={busy}>测试并保存连接</button>
        </form>
      </details></>}
      {conn && (
        <article className="cap-item">
          {step===1 && <><div className="toolbar">
            <select
              aria-label="MCP 服务"
              value={conn.id}
              onChange={(e) => {
                setKey(e.target.value);
                setChosen("");
              }}
            >
              {servers.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
            <button
              onClick={async () => {const checked=await call("/mcp/" + conn.id + "/discover" + q, "POST");setConnectionHint(checked && checked.health!=="error"?"":"请检查服务地址和认证凭据，再重新发现工具。");}}
            >
              检查连接
            </button>
            <button
              onClick={() =>
                call(
                  "/mcp/" + conn.id + q + "&enabled=" + (conn.enabled === false),
                  "PATCH",
                )
              }
            >
              {conn.enabled !== false ? "停用连接" : "启用连接"}
            </button>
          </div>
          <small>
            {conn.health === "ok"
              ? "连接正常"
              : String(conn.last_error || "尚未验证")}{" "}
            · {Object.keys(catalog).length} 个工具 · {date(String(conn.checked))}
          </small>
          {conn.has_key === true && (
            <form
              className="inline"
              onSubmit={async (e) => {
                const form = e.currentTarget,
                  d = fields(e);
                if (
                  await call("/mcp/" + conn.id + "/credential" + q, "PUT", {
                    credential: string(d, "credential"),
                  })
                )
                  form.reset();
              }}
            >
              <input
                name="credential"
                type="password"
                placeholder="新的服务凭据"
                required
              />
              <button>更新凭据</button>
            </form>
          )}
          <button onClick={()=>setStep(2)}>选择已发现的工具</button></>}
          {step===2 && <><h3>{conn.name} 的工具</h3>
            <Field label="工具动作"><select value={method || ""} onChange={e=>setChosen(e.target.value)}>{Object.keys(catalog).map(n=><option key={n}>{n}</option>)}</select></Field>
            {method ? <><p>{meta?.description || "服务未提供用途说明"}</p>
            <strong>{meta?.risk==="read"?"声明只读":meta?.effect==="write"?"可能写入":"风险未知"}</strong>
            <ToolParameters schema={catalog[method]}/>
            <div className="toolbar"><button className="primary" onClick={()=>{setEditing(undefined);setStep(3);}}>授权此工具</button>
            {!employee&&<button onClick={()=>call("/mcp/"+conn.id+"/tools/"+encodeURIComponent(method)+q+"&enabled="+disabled.includes(method),"PATCH")}>{disabled.includes(method)?"启用动作":"停用动作"}</button>}</div></> : <Empty>未发现工具，请返回检查连接。</Empty>}</>}
          {step===3 && method && (
            <form
              className="form-grid" key={editing?.id || method}
              onSubmit={async (e) => {
                const d = fields(e);
                const saved = await call("/mcp/" + conn.id + "/grants", "POST", {
                  agent: editing?.agent || employee?.id || string(d, "agent"),
                  project: scope,
                  tool: method,
                  allow_keyed_replay: meta?.durable_replay === true && meta?.receipt_resource === true && d.has("receipt_lookup"),
                  days: Number(d.get("days")),
                  max_calls: Number(d.get("quota")),
                  run: editing ? editing.run : string(d, "run"),
                });
                if(saved){setEditing(undefined);setResult("授权已保存");}
              }}
            >
              <h3>{conn.name} · {method}</h3><p>授权范围为{scope ? "当前项目":"个人工作区"}。{editing?"保存后替换该员工同范围的原授权。":""}</p>
              {editing || employee ? <strong>{agents.find(a=>a.id===(editing?.agent||employee?.id))?.name}</strong> : (
                <Field label="授权员工">
                  <Choices
                    name="agent"
                    rows={agents.filter(
                      (a) =>
                        a.enabled &&
                        (!scope || members.some((m) => m.agent === a.id)),
                    )}
                    empty="选择员工"
                    required
                  />
                </Field>
              )}
              <Field label={editing?"从本次保存起的有效天数":"有效天数"}>
                <input
                  type="number"
                  name="days"
                  min={1}
                  max={365}
                  defaultValue={7}
                  required
                />
              </Field>
              <Field label="调用额度（0 为不限）">
                <input
                  type="number"
                  name="quota"
                  min={0}
                  max={100000}
                  defaultValue={Number(editing?.max_calls || 0)}
                  required
                />
              </Field>
              <Field label="限定任务 ID（可选）">
                <input name="run" maxLength={32} readOnly={!!editing} defaultValue={String(editing?.run||"")}/>
              </Field>
              <details className="tool-contract"><summary>高级能力 · 回执与安全重放</summary>
                <strong>{meta?.risk==="read" ? "声明只读" : meta?.effect==="write" ? "可能写入" : "作用未知 · 按高风险审批"}</strong>
                <small>工具目录版本 · {metric(conn.version)}</small><small>回执查询 · {meta?.receipt_resource ? "服务端已声明" : "未声明"}　幂等重放 · {meta?.durable_replay ? "服务端已声明" : "未声明"}</small>
                <small>发现工具时仅读取声明。发生中断时，平台逐笔核对回执；无法确认的操作会暂停。</small>
                {meta?.receipt_resource && meta?.durable_replay && <label key={method}><input type="checkbox" name="receipt_lookup" defaultChecked={editing?.allow_keyed_replay===true}/> 为本次授权启用中断后只读回执核验</label>}
              </details>
              <details>
                <summary>查看参数与说明</summary>
                <p>{meta?.description}</p>
                <pre>{JSON.stringify(catalog[method], null, 2)}</pre>
              </details>
              <div className="toolbar">
                <button
                  className="primary"
                  disabled={busy || conn.enabled === false || disabled.includes(method)}
                >
                  保存授权
                </button>

              </div>
            </form>
          )}
        </article>
      )}
      <h3>授权范围与工具测试</h3>{grants
        .filter((g) => g.active)
        .map((g) => (
          <div key={g.id} className="cap-item">
            <strong>
              {String(g.tool)} · {agents.find((a) => a.id === g.agent)?.name}
            </strong>
            <small>
              {servers.find((s) => s.id === g.parent)?.name} ·{" "}
              {Date.parse(String(g.expires))<=Date.now()?"已过期":Number(g.max_calls)>0&&Number(g.used)>=Number(g.max_calls)?"额度已用尽":"已授权"} · {String((servers.find(s=>s.id===g.parent)?.metadata as Record<string,{risk?:string}>|undefined)?.[String(g.tool)]?.risk==="read"?"只读":"需核对风险")} · {date(String(g.expires))} 到期 · 已用 {Number(g.used || 0)} /{" "}
              {Number(g.max_calls) || "不限"} · {g.last_receipt_verified ? "该授权曾核实远端回执 · "+date(String(g.last_receipt_verified)) : "暂无已核实的远端回执"}
            </small>
            <div className="toolbar">
              {servers.find((s) => s.id === g.parent)?.url ===
                "demo://text" && (
                <>
                  <input
                    aria-label="示例参数"
                    maxLength={1000}
                    value={text}
                    onChange={(e) => setText(e.target.value)}
                  />
                  <button
                    disabled={busy || !text}
                    onClick={async () => {
                      setResult("");
                      const r = await call(
                        "/agents/" + g.agent + "/demo/" + g.id + q,
                        "POST",
                        { text },
                      );
                      if (r)
                        setResult(
                          "字符数 " +
                            r.result +
                            " · " +
                            r.duration_ms +
                            " ms · 0 Token · 费用 0 · " +
                            r.approval,
                        );
                    }}
                  >
                    测试调用
                  </button>
                </>
              )}
              <button onClick={()=>{setKey(g.parent || "");setChosen(String(g.tool));setEditing(g);setStep(3);setResult("");}}>修改授权</button>
              <button className="danger" onClick={() => call("/mcp-grants/" + g.id, "DELETE")}>
                撤销授权
              </button>
            </div>
          </div>
        ))}
      {result && <output role="status">{result}</output>}
    </section>
  );
}

export function RunHistory({
  agent,
  project,
  onRun,
}: Props & { onRun: (id: string) => void }) {
  const runs = useRows("/runs?agent=" + agent.id + "&project=" + project).rows;
  const [id, setId] = useState("");
  const trace = useRows("/runs/" + id + "/capability-trace", !!id).rows;
  return (
    <section className="cap-section">
      <h3>运行记录</h3>
      {runs.map((r) => (
        <div className="item" key={r.id}>
          <div>
            <strong>{r.title}</strong>
            <small>{date(r.created)}</small>
          </div>
          <Status status={r.status} />
          <button onClick={() => setId(r.id)}>能力明细</button>
          <button onClick={() => onRun(r.id)}>任务详情</button>
        </div>
      ))}
      {!runs.length && <Empty>该范围还没有运行。</Empty>}
      {id && (
        <article className="cap-item">
          <h4>能力明细</h4>
          {trace.map((r, i) =>
            r.kind === "capability_selection" ? (
              <Selection key={i} value={r as unknown as Trace} />
            ) : (
              <details key={i}>
                <summary>
                  {String(r.kind)} · {date(r.created)}
                </summary>
                <pre>{JSON.stringify(r, null, 2)}</pre>
              </details>
            ),
          )}
        </article>
      )}
    </section>
  );
}

export function Overview({ agent, project }: Props) {
  const usagePath = "/agents/"+agent.id+"/usage?project="+project;
  const usage = useResource<{calls:number;tokens:number;unknown:number}>(usagePath, 5000);
  const q = "?project=" + project,
    skills = useRows("/agents/" + agent.id + "/skills" + q).rows,
    tools = useRows("/agents/" + agent.id + "/tools" + q).rows,
    models = useRows("/models").rows,
    runs = useRows(
      "/runs" + q + "&agent=" + agent.id + "&state=running",
      true,
      4000,
    ).rows;
  return (
    <section className="cap-section">
      <h3>概览</h3>
      <dl className="cap-facts">
        {Object.entries({
          职业角色: agent.role || "尚未配置",
          私有记忆: agent.memory ? "已启用检索" : "已停用检索",
          当前范围用量: usage.data ? `${usage.data.calls} 次调用 · ${usage.data.unknown>0 && usage.data.unknown===usage.data.calls?"供应商未提供 Token":"已知 "+metric(usage.data.tokens)+" Token"} · 待核实 ${usage.data.unknown} 次` : usage.error ? "用量读取失败" : "读取中…",
          员工状态: agent.enabled ? "已启用" : "已停用",
          模型连接:
            models.find((r) => r.id === agent.connection)?.name || "尚未配置",
          当前任务: runs.map((r) => r.title).join("、") || "待命",
          "已启用 Skill": skills.filter(b=>b.effective).map(b=>String((b.index as Row)?.name || "工作方法")+" · "+(Number.isSafeInteger(b.version)?"v"+b.version:"版本未记录")).join("、") || "暂无绑定",
          已授权工具: tools.length+" 项"+(tools.length?" · 写入和高风险动作须按策略审批":""),
        }).map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
export function BuiltinPanel({agent,project}:Props) {
  const items = useRows("/tools").rows,
    { call } = useCall();
  const names=useRows("/agents/"+agent.id+"/tools?project="+project).rows.filter(t=>t.provider_type==="builtin").map(t=>t.id);
  return (
    <details className="cap-item">
      <summary>员工基础工具 · {names.length} 项</summary>
      {items.map((t) => (
        <label className="check" key={t.id}>
          <input
            type="checkbox"
            checked={names.includes(t.id)}
            onChange={(e) =>
              call(
                "/agents/" +
                  agent.id +
                  "/builtin/" +
                  t.id +
                  "?enabled=" +
                  e.target.checked+"&project="+project,
                "PATCH",
              )
            }
          />
          {String(t.label)} · {t.id}
        </label>
      ))}
    </details>
  );
}
