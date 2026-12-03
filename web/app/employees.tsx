"use client";
import { Button } from "../components/ui/button";
import { useEffect, useState, type FormEvent } from "react";
import { Bot, Copy, KeyRound, MessageSquarePlus, Paperclip, Plus, Send, Trash2, Wrench } from "lucide-react";
import { Choices, date, Empty, Field, fields, list, limits, Limits, number, useResource, Row, selected, Status, string, Title, useCall, useRows } from "./client";
import { Artifacts, readStream } from "./tasks";

import { AgentSkills, BuiltinPanel, McpGuide, Overview, RunHistory } from "./agent-capabilities";

export function Employees({ initial, onRun }: { initial: string; onRun: (id: string) => void }) {
  const [employeeId, query] = initial.split("?");
  const preset = new URLSearchParams(query);
  const rosterProject = preset.get("project") || "";
  const [id, setId] = useState(employeeId);
  const [search, setSearch] = useState("");
  const [roleFilter,setRoleFilter]=useState("");
  const [onlyFavorites,setOnlyFavorites]=useState(false);
  const [layout,setLayout]=useState<"cards"|"list">("cards");
  const [stateFilter,setStateFilter]=useState(preset.get("state") === "running" ? "执行中" : "");
  const directory=useRows("/team-directory",true,5000).rows;
  const models=useRows("/models").rows;
  const [shown,setShown]=useState(36);
  const [favorites,setFavorites]=useState<string[]>([]);
  const favoriteKey=()=> "desk.favorites."+ (sessionStorage.getItem("desk.company")||"local");
  useEffect(()=>{try{setFavorites(JSON.parse(localStorage.getItem(favoriteKey())||"[]"));}catch{setFavorites([]);}},[]);
  function favorite(id:string){const list=favorites.includes(id)?favorites.filter(i=>i!==id):[...favorites,id];setFavorites(list); localStorage.setItem(favoriteKey(),JSON.stringify(list));}
  const rosterScope = rosterProject ? "project=" + encodeURIComponent(rosterProject) : "all_projects=true";
  const roster = useRows("/runs?" + rosterScope + "&state=running", true, 4000).rows;
  const rosterMembers = useRows("/projects/" + encodeURIComponent(rosterProject) + "/members", !!rosterProject).rows;
  const memberIds = new Set(rosterMembers.map(member => member.agent));
  const [project, setProject] = useState("");
  const [conversation, setConversation] = useState("");
  const [editing, setEditing] = useState(false);
  const [tab, setTab] = useState("overview");
  const [manage,setManage]=useState(false);
  const [filters,setFilters]=useState(false);
  const {rows,error:employeeError,loading:employeeLoading}=useRows("/agents");
  const { rows: projects } = useRows("/projects");
  const { rows: members } = useRows(`/projects/${project}/members`, !!project);
  const working=new Set(roster.map(r=>r.agent));
  if (!rosterProject) {
    for (const entry of directory) if (entry.current) working.add(entry.id);
  }
  const activity=(r:Row)=>r.enabled===false?"已停用":working.has(r.id)?"执行中":"待命";
  const visible = rows.filter(r=>(!rosterProject || memberIds.has(r.id)) && (!stateFilter || (stateFilter==="执行中" ? working.has(r.id) : activity(r)===stateFilter))&&(!roleFilter||r.role===roleFilter)&&(!onlyFavorites||favorites.includes(r.id))&&(r.name+" "+r.role).toLowerCase().includes(search.toLowerCase()));
  const agent = rows.find(item => item.id === id);
  const { rows: conversations } = useRows(`/conversations?agent=${id}&project=${project}`, !!agent);
  const active = conversations.find(row => row.id === conversation) || conversations.at(-1);
  const { call } = useCall();
  function pick(next: string) {
    const params = new URLSearchParams(query);
    if (stateFilter === "执行中") params.set("state", "running");
    else params.delete("state");
    const suffix = params.size ? "?" + params : "";
    window.history.replaceState(null, "", "#employees" + (next || suffix ? "/" + next + suffix : ""));setId(next); setConversation(""); setProject(""); setEditing(false); setTab("overview");setManage(false); }
  return <>
    <Title title="AI 员工" detail="管理员工配置、独立会话和私有记忆。"><Button onClick={() => { pick(""); setEditing(true); }}><Plus size={17}/> 新建员工</Button></Title>
    {employeeError && <p role="alert">{employeeError}</p>}
    <div className={"split team-split"+(agent||editing?" has-detail":"")}>
      <aside className="card panel list-pane"><h2>员工目录</h2>{rosterProject && <small>项目范围 · {projects.find(p => p.id === rosterProject)?.name || "当前项目"}</small>}<input aria-label="搜索员工" value={search} onChange={e=>setSearch(e.target.value)} placeholder="搜索姓名或角色"/>
        {!agent&&!editing&&<><button className="mobile-filters" aria-expanded={filters} onClick={()=>setFilters(!filters)}>筛选（{[stateFilter,roleFilter,onlyFavorites].filter(Boolean).length}）</button><div className={"task-filters "+(filters?"expanded":"")}><div className="toolbar"><button aria-pressed={onlyFavorites} onClick={()=>setOnlyFavorites(!onlyFavorites)}>{onlyFavorites?"查看全部":"仅看收藏"}</button></div><Field label="状态过滤"><select value={stateFilter} onChange={e=>setStateFilter(e.target.value)}><option value="">全部状态</option>{["执行中","待命","已停用"].map(s=><option key={s}>{s}</option>)}</select></Field><Field label="角色"><select value={roleFilter} onChange={e=>setRoleFilter(e.target.value)}><option value="">全部角色</option>{[...new Set(rows.map(r=>r.role))].map(r=><option key={r}>{r}</option>)}</select></Field></div></>}
        {(agent||editing)&&visible.map(row => <button key={row.id} className={`item ${id === row.id ? "selected" : ""}`} onClick={() => pick(row.id)}>
          <span className="row-avatar"><Bot size={17}/></span><div><strong>{row.name}</strong><small>{row.role}{row.enabled === false ? " · 已停用" : ""}</small></div></button>)}
        {!rows.length && !employeeError && <Empty>{employeeLoading?"正在读取员工…":"工作区还没有员工，请先新建员工。"}</Empty>}
        {!!agent && !editing && tab==="chat" && <><h2 className="list-divider">会话</h2>
          {conversations.map(row => <button key={row.id} className={`item ${active?.id === row.id ? "selected" : ""}`}
            onClick={() => { setConversation(row.id); setTab("chat"); }}><strong>{row.name}</strong></button>)}
          <form className="inline" onSubmit={async e => {
            const data = fields(e);
            const result = await call("/conversations", "POST", { name: string(data, "name"), agent: agent.id, project });
            if (result) { setConversation(result.id); setTab("chat"); }
          }}><input aria-label="会话名称" name="name" placeholder="新会话名称" required/><button title="创建会话"><MessageSquarePlus size={17}/></button></form></>}
      </aside>
      <section className="card panel min-panel">
        {(agent||editing) && <button className="link" onClick={()=>pick("")}>返回员工目录</button>}
        {editing && <AgentForm key={agent?.id || "new"} agent={agent} onSave={(row,next) => {pick(row.id);if(next){setManage(true);setTab(next);}}} />}
        {!editing && !agent && <><div className="panel-title"><h2>团队名册</h2><small>{visible.length} 位员工</small></div><div className="segmented">{(["cards","list"] as const).map(v=><button key={v} aria-pressed={layout===v} onClick={()=>setLayout(v)}>{v==="cards"?"卡片":"列表"}</button>)}</div>
          <div className={"roster "+(layout==="list"?"roster-list":"")}>{visible.slice(0,shown).map(a=>{
            const entry=directory.find(r=>r.id===a.id);
            const current=entry?.current as Row|undefined, last=entry?.latest as Row|undefined;
            return <button className="person" key={a.id} onClick={()=>pick(a.id)}>
              <span className="row-avatar">{a.role?.slice(0,1)||"员"}</span><strong>{a.name}</strong><span>{a.role} · {activity(a)}</span>
              <small>{models.find(m=>m.id===a.connection)?.name||"未配置模型"}</small>
              <small>{(a.tools as string[]||[]).length} 项内置工具 · {Number(entry?.grants||0)} 项 MCP 授权 · {Number(entry?.bindings||0)} 项技能绑定</small>
              <small>{(entry?.projects as string[]||[]).join("、")||"个人工作区"}</small>
              {current?<small>执行中 · {current.title}</small>:last?<small>最近任务 · {last.title}</small>:null}</button>})}</div>{visible.length>shown&&<button onClick={()=>setShown(shown+36)}>显示更多员工</button>}{!visible.length&&<Empty>没有符合条件的员工</Empty>}</>}
        {!editing && agent && <>
          <div className="panel-title"><div><h2>{agent.name}</h2><p>{agent.role} · {projects.some(p=>p.leader===agent.id)?"项目负责人":"团队员工"} · {activity(agent)}</p><small>{String(agent.goal || "")}</small></div><div className="toolbar"><button aria-pressed={favorites.includes(agent.id)} onClick={()=>favorite(agent.id)}>{favorites.includes(agent.id)?"取消收藏":"收藏员工"}</button><button className="primary" disabled={agent.enabled===false} onClick={()=>onRun("new?agent="+id+"&project="+project)}>分配任务</button><button onClick={() => setEditing(true)}>编辑员工</button><button aria-expanded={manage} onClick={()=>{setManage(!manage);setTab(manage?"overview":"skills");}}>管理能力</button></div></div>
          <div className="toolbar">
            <select aria-label="会话范围" value={project} onChange={e => { setProject(e.target.value); setConversation(""); }}>
              <option value="">个人工作区</option>{projects.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
            </select>
            <button aria-pressed={tab==="overview"} onClick={()=>{setTab("overview");setManage(false);}}>概览</button>
            <button aria-pressed={tab==="chat"} onClick={()=>{setTab("chat");setManage(false);}}>会话</button>
          </div>
          {manage && <div className="area-tabs" aria-label="员工管理">{[["skills","Skills"],["tools","工具与 MCP"],["memory","记忆"],["permissions","项目权限"],["files","文件"],["runs","运行记录"]].map(([v,n])=><button key={v} aria-pressed={tab===v} onClick={()=>setTab(v)}>{n}</button>)}</div>}
          {project && !members.some(row => row.agent === agent.id) ? <Empty>请先在该项目中添加这位员工。</Empty> :
            tab==="overview"?<><Overview agent={agent} project={project}/><p>所属项目 · {(directory.find(d=>d.id===id)?.projects as string[]||[]).join("、")||"个人工作区"}</p><RecentDelivery id={id} project={project} onRun={onRun}/></>:
            tab==="permissions"?<div className="record">{project?<><p>通讯 · {members.find(m=>m.agent===id)?.communicate?"允许":"未授权"}　委派 · {members.find(m=>m.agent===id)?.delegate?"允许":"未授权"}</p><a href={"#projects/"+project}>管理项目成员权限</a></>:<p>选择项目查看此员工的成员权限。</p>}</div>:
            tab==="skills"?<AgentSkills key={id+project} agent={agent} project={project}/>:
            tab==="tools"?<><BuiltinPanel agent={agent} project={project}/><McpGuide key={id+project} employee={agent} project={project}/></>:
            tab==="runs"?<RunHistory key={id+project} agent={agent} project={project} onRun={onRun}/>:
            tab === "chat" ? active ? <Chat key={active.id} current={active} onRun={onRun} onFork={setConversation}/> : <Empty>在左侧为该范围创建会话。</Empty> :
            tab === "memory" ? <><Memory key={project + agent.id} project={project} agent={agent.id}/>{project&&members.some(m=>m.agent===id&&m.knowledge===true)&&<details><summary>当前项目共享知识</summary><Memory project={project}/></details>}</> : <Artifacts project={project} agent={agent.id}/>}
        </>}
      </section>
    </div>
  </>;
}

function RecentDelivery({id,project,onRun}:{id:string;project:string;onRun:(id:string)=>void}){
  const {rows,error,loading}=useRows("/runs?agent="+id+"&project="+project+"&limit=3",true,4000);
  return <section><h3>最近任务与交付</h3>{rows.map(r=><button key={r.id} className="item" onClick={()=>onRun(r.id)}><strong>{r.title}</strong><Status status={r.status}/></button>)}{!rows.length&&<p>{error|| (loading?"读取中…":"暂无任务，可为这位员工分配第一项任务。")}</p>}</section>;
}

function AgentForm({ agent, onSave }: { agent?: Row; onSave: (row: Row, next?:string) => void }) {
  const models = useRows("/models").rows;
  
  const templates = useRows("/templates").rows;
  const [template, setTemplate] = useState("");
  const { call, busy } = useCall();
  const [stage,setStage]=useState(0);
  const [confirmation,setConfirmation]=useState("");
  const [capability,setCapability]=useState("");
  const stages=["基本信息","模型","初始能力","权限与预算","确认创建"];
  const seed = agent || templates.find(row => row.name === template);
  return <><div className="panel-title"><h2>{agent ? "员工设置" : "新建员工"}</h2>{agent && <div className="toolbar">
    <button onClick={async () => { const row = await call(`/agents/${agent.id}/duplicate`, "POST"); if (row) onSave(row); }}><Copy size={15}/>复制</button>
    <button className="danger" onClick={async () => { if (confirm("删除该员工？")) { const row = await call(`/agents/${agent.id}`, "DELETE"); if (row) onSave({ id: "" }); } }}><Trash2 size={15}/></button>
  </div>}</div>
  {!agent && <p role="status">{stage+1} / 5 · {stages[stage]}</p>}
  {!agent && stage===0 && <Field label="职业模板"><select value={template} onChange={e => setTemplate(e.target.value)}>
    <option value="">自定义</option>{templates.map(row => <option key={row.name}>{row.name}</option>)}</select></Field>}
  <form className="form-grid" key={template} onSubmit={async e => {
    const data = fields(e);
    if(!agent && stage<4){
      if(stage===3)setConfirmation([string(data,"name"),string(data,"role"),models.find(m=>m.id===string(data,"connection"))?.name || "稍后指定模型"].join(" · "));
      setStage(stage+1);return;
    }
    const payload = { name: string(data, "name"), role: string(data, "role"), goal: string(data, "goal"), prompt: string(data, "prompt"),
      boundaries: string(data, "boundaries"), skills: string(data, "skills"), connection: string(data, "connection"),
      enabled: agent?selected(data, "enabled"):true, memory: agent?selected(data, "memory"):true, auto_memory: selected(data, "auto_memory"), memory_connection: string(data,"memory_connection"), tools: agent?.tools||[], limits: limits(data) };
    const row = await call(agent ? `/agents/${agent.id}` : "/agents", agent ? "PUT" : "POST", payload);
    if (row) onSave(row,capability);
  }}>
    <div className="form-grid" hidden={!agent && stage!==0}>
    <Field label="姓名"><input name="name" required maxLength={120} defaultValue={seed?.name}/></Field>
    <Field label="职业角色"><input name="role" required maxLength={120} defaultValue={seed?.role}/></Field>
    <Field label="工作目标"><textarea name="goal" defaultValue={String(seed?.goal || "")}/></Field>
    {agent && <><Field label="职责边界"><textarea name="boundaries" defaultValue={String(seed?.boundaries || "")}/></Field>
    <Field label="旧版技能描述"><textarea name="skills" defaultValue={String(seed?.skills || "")}/></Field>
    <Field label="系统提示词"><textarea name="prompt" defaultValue={String(seed?.prompt || "")}/></Field>
    </>}</div><div hidden={!agent && stage!==1}><Field label="模型连接"><Choices name="connection" rows={models} empty="稍后指定模型" value={String(seed?.connection || "")}/></Field></div>
    {!agent && stage===2 && <Field label="创建后的下一步"><select value={capability} onChange={e=>setCapability(e.target.value)}><option value="">跳过，稍后配置</option><option value="skills">绑定已有 Skill</option><option value="tools">授权 MCP 工具</option></select></Field>}
    <div hidden={!agent && stage!==3}>{!agent&&<p>默认启用员工和私有记忆检索。项目权限在添加成员时配置。</p>}
    {agent&&<><label className="check"><input type="checkbox" name="enabled" defaultChecked={seed?.enabled !== false}/> 启用员工</label>
    <label className="check"><input type="checkbox" name="memory" defaultChecked={seed?.memory !== false}/> 允许检索私有记忆</label>
    <label className="check"><input type="checkbox" name="auto_memory" defaultChecked={!!seed?.auto_memory}/>自动保存私有运行结果</label>
    <Field label="记忆分析模型"><Choices name="memory_connection" rows={models} value={String(seed?.memory_connection||"")} empty="使用原交付结果"/></Field></>}
    <Limits value={seed?.limits}/></div>
    {!agent && stage===4 && <p><strong>{confirmation}</strong><br/>创建后可在员工详情继续添加工作方法、工具和项目权限。</p>}
    <div className="toolbar">{!agent&&stage>0&&<button type="button" onClick={()=>setStage(stage-1)}>上一步</button>}<Button disabled={busy}>{agent||stage===4?"保存员工":"下一步"}</Button></div>
  </form></>;
}

function Chat({ current, onRun, onFork }: { current: Row; onRun: (id: string) => void; onFork: (id: string)=>void }) {
  const [sharing, setSharing] = useState<Row>();
  const [search, setSearch] = useState("");
  const [instruction, setInstruction] = useState("");
  const [attachments, setAttachments] = useState<string[]>([]);
  const [draft, setDraft] = useState("");
  const { call, busy, report } = useCall();
  const { rows } = useRows(`/conversations/${current.id}/chat?q=${encodeURIComponent(search)}`, true, 1000);
  const { rows: runs } = useRows(`/runs?project=${current.project || ""}&conversation=${current.id}`, true, 900);
  const { rows: files } = useRows(`/artifacts?project=${current.project || ""}&agent=${current.agent}`);
  const recent = runs.find(r=>r.status==="running"||r.status==="approval"||r.status==="paused") || runs.filter(r=>r.status==="queued"||r.status==="waiting").at(-1) || runs[0];
  const live = !!recent && !["success", "failed", "cancelled"].includes(recent.status || "");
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
  async function post(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const result = await call("/runs", "POST", { title: instruction.slice(0, 55), queue_turn: live, instruction, agent: current.agent,
      project: current.project || "", conversation: current.id, attachments });
    if (result) { setInstruction(""); setAttachments([]); setDraft(""); }
  }
  return <div className="chat">
    <input aria-label="搜索会话" placeholder="搜索历史消息" value={search} onChange={e => setSearch(e.target.value)}/>
    <ChatSummaries key={current.id} conversation={current.id} run={recent?.id}/>
    <div className="conversation">
      {!rows.length && <Empty>发送消息开始会话。</Empty>}
      {rows.map(row => <div className={`bubble ${row.role === "user" ? "human" : "assistant"}`} key={row.id}><span>{row.role === "user" ? "你" : "员工"} · {date(row.created)}</span><p>{row.text}</p><button className="link" aria-pressed={!!row.pinned} onClick={() => call(`/conversations/${current.id}/chat/${row.id}/pin?pinned=${!row.pinned}`, "PUT")}>{row.pinned ? "取消置顶" : "置顶到上下文"}</button><button className="link" onClick={async()=>{const target=await call(`/conversations/${current.id}/chat/${row.id}/continue`,"POST");if(target)onFork(target.id);}}>引用到新会话</button><button className="link" onClick={() => setSharing(row)}>分享摘录</button></div>)}
      {live && draft && <div className="bubble assistant"><span>员工回复</span><p>{draft}</p></div>}
    </div>
    {sharing && <ShareExcerpt key={sharing.id} current={current} message={sharing} close={() => setSharing(undefined)}/>}
    {recent && <div className="toolbar"><Status status={recent.status}/><button onClick={() => onRun(recent.id)}>查看运行</button>
      {recent.status === "failed" && <small>{String(recent.error || "")}</small>}</div>}
    <form onSubmit={post} className="composer">
      <textarea aria-label="消息" placeholder="输入消息…" value={instruction} onChange={event => setInstruction(event.target.value)} required maxLength={32000}/>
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
        <button className="primary push" disabled={busy || !instruction.trim()}><Send size={16}/>{live?"排队发送":"发送"}</button>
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
  openai: { label: "OpenAI", url: "https://api.openai.com/v1", format: "json_schema" },
  anthropic: { label: "Claude（Anthropic）", url: "https://api.anthropic.com/v1", format: "json_schema" },
  deepseek: { label: "DeepSeek", url: "https://api.deepseek.com", format: "json_object" },
  gemini: { label: "Google Gemini", url: "https://generativelanguage.googleapis.com/v1beta/openai/", format: "json_schema" },
  qwen: { label: "阿里通义千问（Qwen）", url: "https://dashscope.aliyuncs.com/compatible-mode/v1", format: "json_object" },
  kimi: { label: "Kimi（月之暗面）", url: "https://api.moonshot.cn/v1", format: "json_object" },
  compatible: { label: "OpenAI 兼容接口", url: "https://api.openai.com/v1", format: "json_schema" },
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
  const fixedFormat = provider === "anthropic" || provider === "deepseek";
  return <section className="card panel"><div className="panel-title"><h2>{model ? "编辑模型连接" : "添加模型连接"}</h2>
      {model && <button disabled={busy} onClick={async () => {
        const result = await call<{ milliseconds: number }>(`/models/${model.id}/test`, "POST");
        if (result) report(`模型连通，耗时 ${result.milliseconds} ms。`);
      }}>测试连接</button>}</div>
      <form className="form-grid" onSubmit={async e => {
        const data = fields(e);
        const row = await call(model ? `/models/${model.id}` : "/models", model ? "PUT" : "POST", {
          name: string(data, "name"), model: string(data, "model"), provider,
          base_url: baseUrl, api_key: string(data, "api_key"), clear_api_key: selected(data, "clear_api_key"),native_tools:selected(data,"native_tools"),structured_output:fixedFormat ? modelProviders[provider].format : format,streaming:selected(data,"streaming"), input_price: number(data, "input_price"),
          context_window: number(data, "context_window", 4096), output_reserve: number(data, "output_reserve", 512),
          output_price: number(data, "output_price"),cached_input_price:string(data,"cached_input_price")?number(data,"cached_input_price"):null, limits: limits(data),
        });
        if (row) onSaved(row.id);
      }}>
        <Field label="连接名称"><input name="name" required defaultValue={model?.name}/></Field>
        <Field label="供应商"><select name="provider" value={provider} onChange={e => {
          const next = modelProvider(e.target.value);
          setProvider(next);
          setBaseUrl(next === model?.provider ? String(model.base_url) : modelProviders[next].url);
          setFormat(next === model?.provider ? String(model.structured_output || modelProviders[next].format) : modelProviders[next].format);
        }}>
          {Object.entries(modelProviders).map(([value, item]) => <option key={value} value={value}>{item.label}</option>)}
        </select></Field>
        <Field label="模型 ID"><input name="model" required defaultValue={String(model?.model || "")}/></Field>
        <Field label="Base URL"><input name="base_url" required type="url" value={baseUrl} onChange={e => setBaseUrl(e.target.value)}/></Field>
        {provider === "compatible" && <small>使用中转站时，填写其 Chat Completions API 地址和中转站提供的模型 ID。</small>}
        <Field label={model ? "替换 API Key（可留空）" : "API Key"}><input key={provider} name="api_key" type="password" autoComplete="new-password"/></Field>
        <Field label="单次上下文窗口（Token）"><input type="number" name="context_window" min={256} max={4000000} required defaultValue={Number(model?.context_window || 4096)}/></Field>
        <Field label="单次输出预留（Token）"><input type="number" name="output_reserve" min={64} max={65536} required defaultValue={Number(model?.output_reserve || 512)}/></Field>
        <Field label="输入单价（每百万 Token）"><input type="number" min="0" step="any" name="input_price" defaultValue={Number(model?.input_price || 0)}/></Field>
        <Field label="缓存输入单价（可留空，每百万 Token）"><input type="number" min="0" step="any" name="cached_input_price" defaultValue={model?.cached_input_price==null?"":Number(model.cached_input_price)}/></Field>
        <Field label="输出单价（每百万 Token）"><input type="number" min="0" step="any" name="output_price" defaultValue={Number(model?.output_price || 0)}/></Field>
        {!!model?.has_key && <label className="check"><input type="checkbox" name="clear_api_key"/>清除已保存的密钥</label>}
        <Field label="结构化输出协议"><select name="structured_output" value={fixedFormat ? modelProviders[provider].format : format} disabled={fixedFormat} onChange={e => setFormat(e.target.value)}><option value="json_schema">{provider === "anthropic" ? "Claude 工具输入 Schema" : "JSON Schema"}</option><option value="json_object">JSON 对象（本地校验）</option></select></Field>
        <label className="check"><input name="streaming" type="checkbox" defaultChecked={model?.streaming!==false}/>支持流式回复</label>
        <label className="check"><input type="checkbox" name="native_tools" defaultChecked={model?.native_tools===true}/>此模型支持原生工具调用</label><small>兼容模式下，模型提交动作建议，写入与外部调用须经审批。</small><Limits value={model?.limits}/>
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
function Audit() {
  const { rows } = useRows("/audit", true, 3500);
  return <section className="card panel audit"><h2>审计记录</h2>{rows.length ? rows.slice(-15).reverse().map(row =>
    <details key={row.id} className="record"><summary>{date(row.created)} · {String(row.action)} · {String(row.target || "").slice(0, 8)}</summary><small>员工 {String(row.agent || "管理员").slice(0,8)} · 记录 {row.id.slice(0,8)}</small></details>) : <Empty>暂无审计记录。</Empty>}</section>;
}
