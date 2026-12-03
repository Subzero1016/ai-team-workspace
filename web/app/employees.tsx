"use client";
import { Button } from "../components/ui/button";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ArrowUp, KeyRound, Paperclip, Plus, Wrench } from "lucide-react";
import { Choices, date, Empty, Field, fields, list, limits, Limits, number, useResource, Row, selected, Status, string, Title, useCall, useRows } from "./client";
import {stageName} from "./operations";
import { Artifacts, readStream } from "./tasks";

import { McpGuide } from "./agent-capabilities";

export function Employees({initial}:{initial:string}) {
  const query=new URLSearchParams(initial.split("?")[1]);
  const project=query.get("project")||"";
  const [search,setSearch]=useState("");
  const [favoritesOnly,setFavoritesOnly]=useState(false);
  const [stateFilter,setStateFilter]=useState(query.get("state")==="running"?"执行中":"");
  const [view, setView] = useState("list");
  const [role, setRole] = useState("");
  const directory = useRows("/team-directory", true, 5000).rows;
  const favoriteKey="desk.favorites."+(typeof window!=="undefined"?sessionStorage.getItem("desk.company")||"local":"local");
  const [favorites,setFavorites]=useState<string[]>(()=>{try{return JSON.parse(localStorage.getItem(favoriteKey)||"[]");}catch{return [];}});
  const {rows,error}=useRows("/agents");
  const members=useRows("/projects/"+project+"/members",!!project).rows;
  const running=useRows("/runs?state=running&"+(project?"project="+project:"all_projects=true"),true,4000).rows;
  const filtered=rows.filter(a=>(!role || a.role === role) && (!project||members.some(m=>m.agent===a.id))&&(!stateFilter||stateFilter===(a.enabled===false?"已停用":running.some(r=>r.agent===a.id)?"执行中":"待命"))&&(!favoritesOnly||favorites.includes(a.id))&&(a.name+" "+a.role).includes(search));
  return <section className="stack directory"><h2>员工目录</h2><small>{filtered.length} 位员工</small><div className="toolbar"><select aria-label="状态过滤" value={stateFilter} onChange={e=>setStateFilter(e.target.value)}><option value="">全部状态</option>{["执行中","待命","已停用"].map(x=><option key={x}>{x}</option>)}</select><input placeholder="搜索姓名或角色" aria-label="搜索员工" value={search} onChange={e=>setSearch(e.target.value)}/><button aria-pressed={favoritesOnly} onClick={()=>setFavoritesOnly(!favoritesOnly)}>仅看收藏</button></div>
    <div className="toolbar">
      <select aria-label="角色过滤" value={role} onChange={e=>setRole(e.target.value)}>
        <option value="">全部角色</option>
        {[...new Set(rows.map(a=>a.role).filter(Boolean))].map(r=><option key={r}>{r}</option>)}
      </select>
      {["list", "cards"].map(v=><button key={v} aria-pressed={view===v} onClick={()=>setView(v)}>{v==="list" ? "列表" : "卡片"}</button>)}
    </div>
    {error && <p role="alert">{error}</p>}
    <div className={"roster "+(view==="list" ? "roster-list" : "")}>
      {filtered.map(a=>{
        const details=directory.find(d=>d.id===a.id);
        const latest=(details?.current || details?.latest) as Row|undefined;
        return <div className="item" key={a.id}>
          <div><a href={"#chat/"+a.id+(project?"?project="+project:"")}>{a.name}</a>
          <small>{a.role}</small>
          {view==="cards" && <><small>{(details?.projects as string[] || []).join("、") || "个人工作区"}</small>
            {latest && <small>{details?.current ? "执行中" : "最近任务"} · {latest.title}</small>}</>}
          </div>
          <button onClick={()=>{
            const next=favorites.includes(a.id)?favorites.filter(id=>id!==a.id):[...favorites,a.id];
            setFavorites(next);localStorage.setItem(favoriteKey,JSON.stringify(next));
          }}>{favorites.includes(a.id)?"取消收藏":"收藏员工"}</button>
        </div>;
      })}
    </div>
    {!filtered.length && <Empty>没有符合条件的员工</Empty>}</section>;
}

export function Chat({ current, onRun, onFork, employee }: { current: Row; onRun: (id: string) => void; onFork: (id: string)=>void; employee?:Row }) {
  const scope = "desk.draft."+[sessionStorage.getItem("desk.company")||"local",current.agent,current.project||"personal",current.id||"new"].join(".");
  const sending=useRef(false);
  const bottom=useRef<HTMLDivElement>(null);
  const [sharing, setSharing] = useState<Row>();
  const [search, setSearch] = useState("");
  const [instruction, setInstruction] = useState(()=>sessionStorage.getItem(scope)||"");
  function edit(value:string){setInstruction(value);if(value)sessionStorage.setItem(scope,value);else sessionStorage.removeItem(scope);}
  const [attachments, setAttachments] = useState<string[]>(()=>{try{return JSON.parse(sessionStorage.getItem(scope+".files")||"[]");}catch{return [];}});
  useEffect(()=>{if(attachments.length)sessionStorage.setItem(scope+".files",JSON.stringify(attachments));else sessionStorage.removeItem(scope+".files");},[scope,attachments]);
  const [draft, setDraft] = useState("");
  const { call, busy, report } = useCall();
  const { rows } = useRows(`/conversations/${current.id}/chat?q=${encodeURIComponent(search)}`, !!current.id, 1000);
  const { rows: runs } = useRows(`/runs?project=${current.project || ""}&conversation=${current.id}`, !!current.id, 900);
  const { rows: files } = useRows(`/artifacts?project=${current.project || ""}&agent=${current.agent}`);
  const recent = runs.find(r=>r.status==="running"||r.status==="approval"||r.status==="paused") || runs.filter(r=>r.status==="queued"||r.status==="waiting").at(-1) || runs[0];
  const progress=useRows("/runs/"+recent?.id+"/events?include_deltas=false",!!recent?.id,2000).rows;
  const live = !!recent && !["success", "failed", "cancelled", "skipped"].includes(recent.status || "");
  useEffect(() => {
    if (!recent || !live) return;
    const controller = new AbortController();
    let claim = "";
    let output = "";
    readStream(recent.id, controller.signal, item => {
      if (item.kind === "running" || (item.kind === "delta_reset" && item.claim === claim)) { claim = String(item.claim); output = ""; setDraft(""); }
      if (item.kind === "delta" && item.claim === claim) { output += String(item.text || ""); setDraft(output); }
    }).catch(err => { if (!controller.signal.aborted) report(err.message); });
    return () => controller.abort();
  }, [recent?.id, live, recent?.status, report]);
  useEffect(()=>{bottom.current?.scrollIntoView({block:"nearest"});},[rows.length,draft]);
  async function post(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if(sending.current || !instruction.trim())return;
    sending.current=true;
    try {
      const conversation=current.id || (await call("/conversations","POST",{name:instruction.trim().slice(0,48),agent:current.agent,project:current.project||""}))?.id;
      if(!conversation)return;
      const result=await call("/runs","POST",{title:instruction.trim().slice(0,55),auto_route:true,queue_turn:live,instruction,agent:current.agent,project:current.project||"",conversation,attachments});
      if(result){sessionStorage.removeItem(scope);sessionStorage.removeItem(scope+".files");setInstruction("");setAttachments([]);setDraft("");}
      else if(!current.id){const next=scope.slice(0,-3)+conversation;sessionStorage.setItem(next,instruction);sessionStorage.setItem(next+".files",JSON.stringify(attachments));}
      if(!current.id)onFork(conversation);
    }finally{sending.current=false;}
  }
  return <div className="chat">
    <div className="conversation">
      {!rows.length&&!draft&&<div className="chat-welcome"><span className="welcome-avatar">{String(employee?.avatar||employee?.name?.slice(0,1)||"✦")}</span>
      <h2>和{employee?.name||"员工"}开始对话</h2></div>}
      {rows.map(row => <div className={`bubble ${row.role === "user" ? "human" : "assistant"}`} key={row.id}><span>{row.role === "user" ? "你" : "员工"} · {date(row.created)}</span><p>{row.text}</p><details className="msg-actions"><summary>消息操作</summary><button className="link" aria-pressed={!!row.pinned} onClick={() => call(`/conversations/${current.id}/chat/${row.id}/pin?pinned=${!row.pinned}`, "PUT")}>{row.pinned ? "取消置顶" : "置顶到上下文"}</button><button className="link" onClick={async()=>{const target=await call(`/conversations/${current.id}/chat/${row.id}/continue`,"POST");if(target)onFork(target.id);}}>引用到新会话</button><button className="link" onClick={() => setSharing(row)}>分享摘录</button></details></div>)}
      {live && draft && <div className="bubble assistant"><span>员工回复</span><p>{draft}</p></div>}
    <div ref={bottom}/></div>
    {current.id&&<details className="chat-more"><summary>检索与上下文</summary><input aria-label="搜索会话" placeholder="搜索历史消息" value={search} onChange={e=>setSearch(e.target.value)}/><ChatSummaries conversation={current.id} run={recent?.id}/></details>}
    {sharing && <ShareExcerpt key={sharing.id} current={current} message={sharing} close={() => setSharing(undefined)}/>}
    {recent && !(recent.auto_route && recent.status === "success" && !recent.task_plan) && <div className="run-strip"><div className="toolbar"><Status status={recent.status}/><button onClick={() => onRun(recent.id)}>{recent.status==="approval"?"处理审批":"查看执行进展"}</button>
      {recent.status==="paused"&&recent.engine!=="legacy"&&<button className="primary" disabled={busy} onClick={()=>call("/runs/"+recent.id+"/control/resume","POST")}>继续</button>}
      {live&&<button disabled={busy} onClick={()=>call("/runs/"+recent.id+"/control/cancel","POST")}>取消任务</button>}
      {recent.status==="failed"&&!recent.verification_required&&<button disabled={busy} onClick={()=>call("/runs/"+recent.id+"/control/retry","POST")}>重试</button>}
      {["paused", "failed"].includes(recent.status || "") && !!recent.error && <small>{String(recent.error)}</small>}</div>
      {progress.length>0&&<details><summary>执行记录 · {progress.length}</summary>{progress.slice(-8).map(e=><p key={e.id}>{date(e.created)} · {stageName[String(e.kind)]||String(e.kind)} {typeof e.tool==="string"?e.tool:""}</p>)}</details>}
      {files.some(f=>f.parent===recent.id)&&<Artifacts run={recent.id} project={current.project||""} allowUpload={false}/>}</div>}
    <form onSubmit={post} className="composer">
      <textarea aria-label="消息" placeholder="输入消息…" value={instruction} onKeyDown={e=>{if(e.key==="Enter"&&(e.metaKey||e.ctrlKey)&&!e.nativeEvent.isComposing){e.preventDefault();e.currentTarget.form?.requestSubmit();}}} onChange={event => edit(event.target.value)} required maxLength={32000}/>
      <div className="toolbar">
        <label className="attachment"><Paperclip size={16}/> 上传并引用<input type="file" onChange={async e => {
          const file = e.target.files?.[0]; if (!file) return;
          const data = new FormData(); data.set("file", file);
          const row = await call(`/artifacts?project=${current.project || ""}&agent=${current.agent}`, "POST", data);
          if (row) setAttachments(old => [...old, row.id]);
        }}/></label>
        {!!files.length && <select aria-label="引用已有文件" value="" onChange={e => {
          const id = e.currentTarget.value;
          if (id) setAttachments(old => [...new Set([...old, id])]);
        }}><option value="">引用已有文件</option>{files.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select>}
        {attachments.map(id => <button type="button" key={id} onClick={() => setAttachments(old => old.filter(item => item !== id))}>{files.find(row => row.id === id)?.name || "附件"} ×</button>)}
        <button className="primary push" disabled={busy || !instruction.trim()}><ArrowUp size={16}/>{live?"排队发送":"发送"}</button>
      </div>
    </form>
  </div>;
}

function ChatSummaries({conversation,run}:{conversation:string;run?:string}){
  const [open,setOpen]=useState(false);
  const base="/conversations/"+conversation+"/summaries";
  const {rows,error}=useRows(base,open);
  const events=useRows("/runs/"+run+"/events",open&&!!run,2500).rows;
  const actual=(events.filter(e=>e.kind==="context_window").at(-1)?.excerpt_refs||[]) as {id:string;version:number}[];
  const {call,busy}=useCall();
  return <details onToggle={e=>setOpen(e.currentTarget.open)}><summary>历史摘要与召回</summary>
    {error&&<p role="alert">{error}</p>}
    <p>最近运行实际纳入的摘录 · {actual.map(r=>r.id.slice(0,8)+" v"+r.version).join("、")||"无记录"}</p>
    {!rows.length&&<Empty>尚无超出窗口的会话摘要。</Empty>}
    {rows.map(r=><form className="record stack" key={r.id+String(r.version)} onSubmit={e=>{const d=fields(e);void call(base+"/"+r.id,"PUT",{version:r.version,text:string(d,"text")});}}>
      <strong>{r.category==="decision"?"决策与约束":"会话摘要"} · v{String(r.version)}{r.active===false?" · 已撤销":""}</strong>
      <small>{date(String(r.start))} 至 {date(String(r.end))} · 来源消息 {((r.sources||[]) as string[]).join("、")}</small>
      <textarea aria-label="更正摘要" name="text" defaultValue={String(r.text||"")} required maxLength={2000}/>
      <div className="toolbar"><button disabled={busy}>保存更正</button>
      <button type="button" aria-pressed={!!r.pinned} disabled={busy} onClick={()=>call(base+"/"+r.id,"PUT",{version:r.version,pinned:!r.pinned})}>{r.pinned?"取消置顶":"置顶摘要"}</button>
      <button type="button" disabled={busy} onClick={()=>call(base+"/"+r.id,"PUT",{version:r.version,active:r.active===false})}>{r.active===false?"恢复摘要":"撤销摘要"}</button></div>
    </form>)}</details>;
}

function ShareExcerpt({ current, message, close }: { current: Row; message: Row; close: () => void }) {
  const [project, setProject] = useState(current.project || "");
  const [nonce] = useState(() => crypto.randomUUID());
  const path = `/runs/${message.run}`;
  const { data: source } = useResource<Row>(path);
  const granted = (source?.explicit_attachments || source?.attachments || []) as string[];
  const files = useRows(`/artifacts?project=${current.project || ""}`).rows.filter(row =>
    message.role === "user" ? granted.includes(row.id) : row.parent === message.run);

  const projects = useRows("/projects").rows;
  const members = useRows(`/projects/${project}/members`, Boolean(project)).rows;
  const agents = useRows("/agents").rows.filter(agent => members.some(m => m.agent === agent.id && m.communicate));
  const { call, busy } = useCall();
  return <form className="record form-grid" onSubmit={async e => {
    const data = fields(e);
    if (await call(`/conversations/${current.id}/share`, "POST", {
      message: message.id, project, text: string(data,"text"), recipients: list(data,"recipients"), nonce, summary: string(data,"summary"), attachments: list(data,"attachments"),
    })) close();
  }}>
    <Field label="目标项目"><select required disabled={Boolean(current.project)} value={project} onChange={e => setProject(e.target.value)}>
      <option value="">选择项目</option>{projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></Field>
    <Field label="接收成员"><Choices name="recipients" rows={agents} multiple required/></Field>
    <Field label="摘录原文"><textarea name="text" placeholder="粘贴希望分享的连续原文" required/></Field>
    <Field label="发送摘要（可选）"><textarea name="summary" maxLength={4000} placeholder="填写后仅发送摘要，保留原文出处"/></Field>
    {!!files.length && <Field label="随消息分享附件"><Choices multiple name="attachments" rows={files}/></Field>}
    <div className="toolbar"><Button disabled={busy}>授权发送</Button><button type="button" onClick={close}>取消</button></div>
  </form>;
}

export function Memory({ project, agent = "" }: { project: string; agent?: string }) {
  const [query, setQuery] = useState("");
  const { rows } = useRows(`/memory?project=${project}&agent=${agent}&q=${encodeURIComponent(query)}`);
  const { call } = useCall();
  return <div className="stack">
    <button className="link" disabled={!rows.length} onClick={()=>{const url=URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download="作用域记忆.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}}>导出当前结果</button>
    <input aria-label="搜索记忆" placeholder="搜索记忆" value={query} onChange={e => setQuery(e.target.value)}/>
    {agent && <form className="inline" onSubmit={async e => {
      const form = e.currentTarget; const data = fields(e);
      if (await call("/memory", "POST", { project, agent, text: string(data, "text") })) form.reset();
    }}><input name="text" aria-label="新记忆内容" placeholder="添加一条私有记忆" required/><Button>保存</Button></form>}
    {rows.map(row => <article key={row.id} className="record"><p>{row.text}</p><small>版本 {String(row.version)} · {date(row.created)} · 来源 {String(row.source||"发布记录").slice(0,16)}{row.publication ? ` · 发布 ${String(row.publication).slice(0, 8)}` : ""}</small>
      <div className="toolbar">{agent && <button onClick={async () => { const text = prompt("修订记忆内容", row.text); if (text?.trim()) await call(`/memory/${row.id}`, "PUT", { text, project, agent, expected_version: row.version }); }}>修订</button>}
        <button onClick={() => call(`/memory/${row.id}`, "DELETE")}>失效</button>
        <button className="danger" onClick={() => {
          if (confirm("删除此记忆的正文？已产生的发布记录会保留。")) call(`/memory/${row.id}?purge=true`, "DELETE");
        }}>删除正文</button></div></article>)}
    {!rows.length && <Empty>没有匹配的记忆。</Empty>}
  </div>;
}

const modelProviders = {
  openai: {
    label: "OpenAI", url: "https://api.openai.com/v1", format: "json_schema",
    models: ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-5.4-mini"],
  },
  anthropic: {
    label: "Claude（Anthropic）", url: "https://api.anthropic.com/v1", format: "json_schema",
    models: ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"],
  },
  deepseek: {
    label: "DeepSeek", url: "https://api.deepseek.com", format: "json_object",
    models: ["deepseek-flash", "deepseek-v4-pro"],
  },
  gemini: {
    label: "Google Gemini", url: "https://generativelanguage.googleapis.com/v1beta/openai/", format: "json_schema",
    models: ["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"],
  },
  qwen: {
    label: "阿里通义千问（Qwen）", url: "https://dashscope.aliyuncs.com/compatible-mode/v1", format: "json_object",
    models: ["qwen3.7-plus", "qwen3.8-flash", "qwen4-max"],
  },
  kimi: {
    label: "Kimi（月之暗面）", url: "https://api.moonshot.cn/v1", format: "json_object",
    models: ["kimi-k3.1-pro", "kimi-k3"],
  },
  compatible: {
    label: "OpenAI 兼容接口", url: "https://api.openai.com/v1", format: "json_schema", models: [],
  },
};
type ModelProvider = keyof typeof modelProviders;

function modelProvider(value: unknown): ModelProvider {
  return typeof value === "string" && Object.hasOwn(modelProviders, value) ? value as ModelProvider : "openai";
}

export function Models() {
  const { rows } = useRows("/models");
  const [editing, setEditing] = useState("");
  const model = rows.find(row => row.id === editing);
  return <><Title title="设置与模型" detail="模型连接可供多个员工使用。各员工的会话和任务独立保存。"/>
    <div className="split"><aside className="card panel list-pane"><div className="panel-title"><h2>模型连接</h2><button title="添加模型" onClick={() => setEditing("")}><Plus size={16}/></button></div>
      {rows.map(row => <button key={row.id} className={`item ${editing === row.id ? "selected" : ""}`} onClick={() => setEditing(row.id)}><span className="row-avatar"><KeyRound size={17}/></span><div><strong>{row.name}</strong><small>{modelProviders[modelProvider(row.provider)].label} · {String(row.model)}</small></div></button>)}
      {!rows.length && <Empty>暂无模型连接。</Empty>}
    </aside><ModelConnection key={editing} model={model} onSaved={setEditing}/></div><Audit/>
  </>;
}

function ModelConnection({ model, onSaved }: { model?: Row; onSaved: (id: string) => void }) {
  const { call, busy, report } = useCall();
  const [provider, setProvider] = useState(() => modelProvider(model?.provider));
  const [baseUrl, setBaseUrl] = useState(() => String(model?.base_url || modelProviders[provider].url));
  const [format, setFormat] = useState(() => String(model?.structured_output || modelProviders[provider].format));
  const savedModelId = String(model?.model || "");
  const [selection, setSelection] = useState(() => savedModelId ? `id:${savedModelId}` : "");
  const [customId, setCustomId] = useState("");
  const [available, setAvailable] = useState<{ provider: ModelProvider; baseUrl: string; models: string[] }>();
  const usingSavedEndpoint = provider === model?.provider && baseUrl === model.base_url;
  const selectedId = selection.startsWith("id:") ? selection.slice(3) : "";
  const discovered = available?.provider === provider && available.baseUrl === baseUrl ? available.models : [];
  const modelIds = [...new Set([
    ...modelProviders[provider].models,
    ...(usingSavedEndpoint ? discovered : []),
    ...(selectedId ? [selectedId] : []),
  ])];
  const fixedFormat = provider === "anthropic" || provider === "deepseek";
  return <section className="card panel"><div className="panel-title"><h2>{model ? "编辑模型连接" : "添加模型连接"}</h2>
      {model && <button disabled={busy} onClick={async () => {
        const result = await call<{ milliseconds: number }>(`/models/${model.id}/test`, "POST");
        if (result) report(`模型连通，耗时 ${result.milliseconds} ms。`);
      }}>测试连接</button>}</div>{model&&<div className="toolbar"><button disabled={busy||model.default===true} onClick={()=>call("/models/"+model.id+"/default","PUT")}>{model.default?"默认模型":"设为默认"}</button></div>}
      <form className="form-grid" onSubmit={async e => {
        const data = fields(e);
        const modelId = selection === "custom" ? customId.trim() : selectedId;
        if (!modelId) {
          report("请选择模型或输入模型 ID。");
          return;
        }
        const row = await call(model ? `/models/${model.id}` : "/models", model ? "PUT" : "POST", {
          name: string(data, "name"), model: modelId, provider,
          base_url: baseUrl, api_key: string(data, "api_key"), clear_api_key: selected(data, "clear_api_key"),native_tools:selected(data,"native_tools"),structured_output:fixedFormat ? modelProviders[provider].format : format,streaming:selected(data,"streaming"), input_price: number(data, "input_price"),
          context_window: number(data, "context_window", 4096), output_reserve: number(data, "output_reserve", 512),
          output_price: number(data, "output_price"),cached_input_price:string(data,"cached_input_price")?number(data,"cached_input_price"):null, limits: limits(data),
        });
        if (row) {
          setSelection(`id:${modelId}`);
          setBaseUrl(String(row.base_url || baseUrl));
          if (string(data, "api_key") || selected(data, "clear_api_key")) setAvailable(undefined);
          onSaved(row.id);
        }
      }}>
        <Field label="连接名称"><input name="name" required defaultValue={model?.name}/></Field>
        <Field label="供应商"><select name="provider" value={provider} onChange={e => {
          const next = modelProvider(e.target.value);
          setProvider(next);
          setBaseUrl(next === model?.provider ? String(model.base_url) : modelProviders[next].url);
          setFormat(next === model?.provider ? String(model.structured_output || modelProviders[next].format) : modelProviders[next].format);
          setSelection(next === model?.provider && savedModelId ? `id:${savedModelId}` : next === "compatible" ? "custom" : "");
          setCustomId("");
        }}>
          {Object.entries(modelProviders).map(([value, item]) => <option key={value} value={value}>{item.label}</option>)}
        </select></Field>
        <Field label="模型名称"><select name="model_choice" required value={selection} onChange={e => setSelection(e.target.value)}>
          <option value="" disabled>请选择模型</option>
          {modelIds.map(id => <option key={id} value={`id:${id}`}>{id}</option>)}
          <option value="custom">手动输入模型 ID</option>
        </select></Field>
        {selection === "custom" && <Field label="自定义模型 ID"><input name="model" required maxLength={120} value={customId} onChange={e => setCustomId(e.target.value)}/></Field>}
        {model && <div className="toolbar"><button type="button" disabled={busy || !usingSavedEndpoint} onClick={async () => {
          const result = await call<{ models: string[] }>(`/models/${model.id}/available`, "GET");
          if (result) {
            setAvailable({ provider, baseUrl, models: result.models });
            if (!result.models.length) report("此服务未公布模型。");
          }
        }}>发现模型</button></div>}
        <Field label="Base URL"><input name="base_url" required type="url" value={baseUrl} onChange={e => setBaseUrl(e.target.value)}/></Field>
        {provider === "compatible" && <small>使用中转站时，填写其 Chat Completions API 地址和中转站提供的模型 ID。</small>}
        <Field label={model ? "替换 API Key（可留空）" : "API Key"}><input key={provider} name="api_key" type="password" autoComplete="new-password"/></Field>
        <details className="advanced"><summary>高级参数与预算</summary><Field label="单次上下文窗口（Token）"><input type="number" name="context_window" min={256} max={4000000} required defaultValue={Number(model?.context_window || 4096)}/></Field>
        <Field label="单次输出预留（Token）"><input type="number" name="output_reserve" min={64} max={65536} required defaultValue={Number(model?.output_reserve || 512)}/></Field>
        <Field label="输入单价（每百万 Token）"><input type="number" min="0" step="any" name="input_price" defaultValue={Number(model?.input_price || 0)}/></Field>
        <Field label="缓存输入单价（可留空，每百万 Token）"><input type="number" min="0" step="any" name="cached_input_price" defaultValue={model?.cached_input_price==null?"":Number(model.cached_input_price)}/></Field>
        <Field label="输出单价（每百万 Token）"><input type="number" min="0" step="any" name="output_price" defaultValue={Number(model?.output_price || 0)}/></Field>
        {!!model?.has_key && <label className="check"><input type="checkbox" name="clear_api_key"/>清除已保存的密钥</label>}
        <Field label="结构化输出协议"><select name="structured_output" value={fixedFormat ? modelProviders[provider].format : format} disabled={fixedFormat} onChange={e => setFormat(e.target.value)}><option value="json_schema">{provider === "anthropic" ? "Claude 工具输入 Schema" : "JSON Schema"}</option><option value="json_object">JSON 对象（本地校验）</option></select></Field>
        <label className="check"><input name="streaming" type="checkbox" defaultChecked={model?.streaming!==false}/>支持流式回复</label>
        <label className="check"><input type="checkbox" name="native_tools" defaultChecked={model?.native_tools===true}/>此模型支持原生工具调用</label><small>兼容模式下，模型提交动作建议，写入与外部调用须经审批。</small><Limits value={model?.limits}/></details>
        <Button disabled={busy}>保存连接</Button>
      </form>
    </section>;
}

export function ToolCenter() {
  const { rows: tools } = useRows("/tools");
  const { rows: endpoints } = useRows("/endpoints");
  const { call } = useCall();
  return <><Title title="工具中心" detail="在员工设置中启用工具。终端统计和网络请求会在任务工作台等待审批。"/>
    <div className="stat-grid">{tools.map(item => <div className="card tool-card" key={item.id}><Wrench size={20}/><strong>{String(item.label)}</strong><code>{item.id}</code>{item.approval ? <span>需要人工审批</span> : <span>按员工权限调用</span>}</div>)}</div>
    <McpGuide/><ConsentPanel/><section className="card panel"><h2>HTTPS 资源登记</h2>
      <form className="form-grid" onSubmit={async e => {
        const form = e.currentTarget; const data = fields(e);
        if (await call("/endpoints", "POST", { name: string(data, "name"), url: string(data, "url") })) form.reset();
      }}><Field label="资源名称"><input name="name" required/></Field><Field label="HTTPS URL"><input name="url" required type="url"/></Field><Button>登记资源</Button></form>
      {endpoints.map(row => <div className="item" key={row.id}><div><strong>{row.name}</strong><small>{String(row.url)}</small></div><button onClick={() => call(`/endpoints/${row.id}`, "DELETE")}>移除</button></div>)}
    </section><Audit/>
  </>;
}

function ConsentPanel(){const rows=useRows("/tool-consents").rows.filter(r=>r.active),{call}=useCall();return rows.length?<section className="card panel"><h2>重复调用审批</h2>{rows.map(r=><div className="item" key={r.id}><strong>{String(r.tool)}</strong><small>{date(String(r.expires))} 到期</small><button onClick={()=>call("/tool-consents/"+r.id,"DELETE")}>撤回审批授权</button></div>)}</section>:null}
export function Audit() {
  const { rows } = useRows("/audit", true, 3500);
  return <section className="card panel audit"><h2>审计记录</h2>{rows.length ? rows.slice(-15).reverse().map(row =>
    <details key={row.id} className="record"><summary>{date(row.created)} · {String(row.action)} · {String(row.target || "").slice(0, 8)}</summary><small>员工 {String(row.agent || "管理员").slice(0,8)} · 记录 {row.id.slice(0,8)}</small></details>) : <Empty>暂无审计记录。</Empty>}</section>;
}
