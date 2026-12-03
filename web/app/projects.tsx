"use client";
import { Button } from "../components/ui/button";
import { useState } from "react";
import { FolderClosed, Plus } from "lucide-react";
import { Choices, date, Empty, Field, fields, list, limits, Limits, number, Row, selected, Status, string, Title, useCall, useRows } from "./client";
import { Memory } from "./employees";
import { Artifacts } from "./tasks";

const tabs = [["team", "团队权限"], ["messages", "项目通讯"], ["knowledge", "共享知识"], ["files", "项目文件"]];

export function Projects({initial=""}:{initial?:string}) {
  const [id, setId] = useState(initial);
  const [tab, setTab] = useState("team");
  const [editing, setEditing] = useState(false);
  const { rows } = useRows("/projects");
  const agents = useRows("/agents").rows;
  const tasks=useRows("/runs?project="+id+"&limit=20",!!id&&id!=="org",4000);
  const project = rows.find(row => row.id === id);
  const { rows: members } = useRows(`/projects/${id}/members`, !!project);
  const team = agents.filter(row => members.some(member => member.agent === row.id));
  return <><Title title="项目与团队" detail="设置负责人、成员权限和项目共享范围。">
    <Button onClick={() => { setId(""); setEditing(true); }}><Plus size={17}/> 新建项目</Button></Title>
    <div className="split">
      <aside className="card panel list-pane"><h2>项目</h2>{rows.map(row => <button key={row.id}
        className={`item ${row.id === id ? "selected" : ""}`} onClick={() => { setId(row.id); setEditing(false); setTab("team"); }}>
        <span className="row-avatar"><FolderClosed size={17}/></span><div><strong>{row.name}</strong><small>{String(row.goal || "项目工作区")}</small></div></button>)}
        <button className={`item ${id === "org" ? "selected" : ""}`} onClick={() => { setId("org"); setEditing(false); }}>组织知识</button>
      </aside>
      <section className="card panel min-panel">
        {editing ? <ProjectForm key={id} project={project} agents={project ? team : agents} onSaved={row => { setId(row.id); setEditing(false); setTab("team"); }}/> :
          project ? <><div className="panel-title"><div><h2>{project.name}</h2><p>{String(project.goal || "")}</p></div><button onClick={() => setEditing(true)}>项目设置</button></div>
            <section className="record"><h3>团队负责人</h3><p>{agents.find(a=>a.id===project.leader)?.name || "尚未指定"}</p><h3>团队任务概览</h3>
            <small>最近 {tasks.rows.length} 项 · {tasks.rows.filter(r=>r.status==="running").length} 项执行中</small>{tasks.rows.slice(0,3).map(r=><a className="item" key={r.id} href={"#tasks/"+r.id}>{r.title}<Status status={r.status}/></a>)}
            {!tasks.rows.length && <p>{tasks.error || (tasks.loading?"正在读取任务…":"暂无团队任务。")}</p>}</section>
            <div className="toolbar">{tabs.map(([key, label]) => <button key={key} className={tab === key ? "active-button" : ""} onClick={() => setTab(key)}>{label}</button>)}</div>
            {tab === "team" && <Team key={id} project={id} members={members} agents={agents} leader={String(project.leader || "")}/>}
            {tab === "messages" && <Messages key={id} project={id} team={team}/>}
            {tab === "knowledge" && <Knowledge key={id} project={id}/>}
            {tab === "files" && <Artifacts project={id}/>}</> :
          id === "org" ? <><h2>组织共享知识</h2><Knowledge project=""/></> : <Empty>选择项目或创建新的项目。</Empty>}
      </section>
    </div></>;
}

function ProjectForm({ project, agents, onSaved }: { project?: Row; agents: Row[]; onSaved: (row: Row) => void }) {
  const { call, busy } = useCall();
  const connections=useRows("/models").rows;
  const tools=useRows("/tools").rows;
  return <><h2>{project ? "编辑项目" : "新建项目"}</h2><form className="form-grid" onSubmit={async e => {
    const data = fields(e);
    const row = await call(project ? `/projects/${project.id}` : "/projects", project ? "PUT" : "POST",
      { name: string(data, "name"), goal: string(data, "goal"), leader: string(data, "leader"),
        connection: string(data,"connection"), tool_policy: selected(data,"inherit_tools")?null:list(data,"tool_policy"), max_depth: number(data, "max_depth", 3), delegate: selected(data, "delegate"),
        auto_publish: selected(data, "auto_publish"), limits: limits(data) });
    if (row) onSaved(row);
  }}>
    <Field label="项目名称"><input name="name" defaultValue={project?.name} required/></Field>
    <Field label="负责人"><Choices name="leader" rows={agents} value={String(project?.leader || "")} empty="稍后指定"/></Field>
    <Field label="项目模型"><Choices name="connection" rows={connections} value={String(project?.connection||"")} empty="使用员工模型"/></Field>
    <Field label="项目工具范围"><Choices name="tool_policy" rows={tools} value={(project?.tool_policy||[]) as string[]} labelKey="label" multiple/></Field>
    <label className="check"><input type="checkbox" name="inherit_tools" defaultChecked={project?.tool_policy==null}/>沿用员工内置工具范围</label>
    <Field label="项目目标"><textarea name="goal" defaultValue={String(project?.goal || "")}/></Field>
    <Field label="最大委派深度"><input name="max_depth" type="number" min="0" max="5" defaultValue={Number(project?.max_depth ?? 3)}/></Field>
    <label className="check"><input type="checkbox" name="delegate" defaultChecked={project?.delegate !== false}/>允许自动委派</label>
    <label className="check"><input type="checkbox" name="auto_publish" defaultChecked={!!project?.auto_publish}/>允许申请发布已成功任务的完整结果</label>
    <Limits value={project?.limits}/><Button disabled={busy}>保存项目</Button>
  </form></>;
}

function Team({ project, members, agents, leader }: { project: string; members: Row[]; agents: Row[]; leader: string }) {
  const [agent, setAgent] = useState("");
  const entry = members.find(row => row.agent === agent);
  const { call, busy } = useCall();
  return <div className="stack">
    {members.map(row => <div className="item" key={row.id}><div><strong>{agents.find(item => item.id === row.agent)?.name || row.agent}</strong>
      <small>{row.role}{leader === row.agent ? " · 项目负责人" : ""}</small></div><button onClick={() => setAgent(row.agent || "")}>权限</button>
      <button className="danger" onClick={async () => { if (confirm("撤销该员工的项目权限？")) await call(`/projects/${project}/members/${row.agent}`, "DELETE"); }}>移除</button></div>)}
    <form className="form-grid divider" key={agent} onSubmit={async e => {
      const data = fields(e);
      await call(`/projects/${project}/members/${agent}`, "PUT", {
        role: string(data, "role") || "成员", communicate: selected(data, "communicate"), knowledge: selected(data, "knowledge"),
        org_knowledge: selected(data, "org_knowledge"), delegate: selected(data, "delegate"),
        delegate_types: string(data, "delegate_types").split(/[,，、]/).map(item => item.trim()).filter(Boolean),
        contacts: selected(data, "restrict") ? list(data, "contacts") : null,
      });
    }}>
      <Field label="添加或修改成员"><select required value={agent} onChange={e => setAgent(e.target.value)}><option value="">选择员工</option>
        {agents.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field>
      <Field label="项目角色"><input name="role" defaultValue={entry?.role || "成员"}/></Field>
      {([["communicate", "允许项目通讯"], ["knowledge", "读取项目知识"], ["org_knowledge", "读取组织知识"], ["delegate", "允许委派"]] as const).map(([key, title]) =>
        <label key={key} className="check"><input type="checkbox" name={key} defaultChecked={entry ? !!entry[key] : key !== "org_knowledge"}/>{title}</label>)}
      <Field label="允许委派的任务类型"><input name="delegate_types" placeholder="用逗号分隔，留空允许全部" defaultValue={((entry?.delegate_types || []) as string[]).join("，")}/></Field>
      <label className="check"><input type="checkbox" name="restrict" defaultChecked={Array.isArray(entry?.contacts)}/>启用联系名单</label>
      <Field label="允许联系"><Choices name="contacts" rows={agents.filter(item => item.id !== agent && members.some(row => row.agent === item.id))}
        value={(entry?.contacts || []) as string[]} multiple/></Field>
      <Button disabled={!agent || busy}>保存权限</Button>
    </form>
  </div>;
}

function Messages({ project, team }: { project: string; team: Row[] }) {
  const { rows } = useRows(`/projects/${project}/messages`, true, 1400);
  const { rows: runs } = useRows(`/runs?project=${project}`);
  const { rows: artifacts } = useRows(`/artifacts?project=${project}`);
  const { call } = useCall();
  const label = (id: string) => team.find(row => row.id === id)?.name || id.slice(0, 8);
  return <div className="stack">
    {rows.length ? rows.map(row => <article className="record" key={row.id}>
      <div className="panel-title"><strong>{row.agent ? label(row.agent) : "工作台管理员"} → {(row.recipients as string[]).map(label).join("、")}</strong>
        <small>{String(row.channel)} · {String(row.mode)} · {date(row.created)}</small></div>
      <p>{row.text}</p><small>追踪 {String(row.trace_id).slice(0, 12)}
        {row.parent ? ` · 任务 ${runs.find(run => run.id === row.parent)?.title || row.parent.slice(0, 8)}` : ""}</small>
      <div className="toolbar">{Object.entries(row.delivery as Record<string, string>).map(([recipient, status]) =>
        <span key={recipient}>{label(recipient)} <Status status={status}/></span>)}</div>
      <small>{(row.attachments as string[]).map(id => artifacts.find(file => file.id === id)?.name || id.slice(0, 8)).join("、")}</small>
    </article>) : <Empty>暂无项目通讯。</Empty>}
    <form className="form-grid divider" onSubmit={async e => {
      const form = e.currentTarget; const data = fields(e);
      const row = await call(`/projects/${project}/messages`, "POST", { sender: "", recipients: list(data, "recipients"), task: string(data, "task"),
        channel: string(data, "channel") || "团队", mode: string(data, "mode"), text: string(data, "text"),
        attachments: list(data, "attachments"), nonce: crypto.randomUUID() });
      if (row) form.reset();
    }}>
      <Field label="接收成员"><Choices name="recipients" rows={team} multiple required/></Field>
      <Field label="关联任务"><Choices name="task" rows={runs} empty="无" labelKey="title"/></Field>
      <Field label="频道"><input name="channel" defaultValue="团队"/></Field>
      <Field label="消息类型"><select name="mode">{["通知", "询问", "回复", "交接", "复核", "退回", "完成"].map(item => <option key={item}>{item}</option>)}</select></Field>
      <Field label="内容"><textarea name="text" required/></Field>
      <Field label="授权附件"><Choices name="attachments" rows={artifacts} multiple/></Field>
      <Button>发送到项目</Button>
    </form>
  </div>;
}

export function Knowledge({ project }: { project: string }) {
  const [type, setType] = useState(project ? "message" : "artifact");
  const [agent, setAgent] = useState("");
  const { rows: agents } = useRows("/agents");
  const messages = useRows(`/projects/${project}/messages`, !!project && type === "message").rows;
  const files = useRows(`/artifacts?project=${project}`, type === "artifact").rows;
  const runs = useRows(`/runs?project=${project}`, type === "run").rows;
  const memory = useRows(`/memory?project=${project}&agent=${agent}`, type === "memory" && !!agent).rows;
  const { rows: publications } = useRows(`/publications?project=${project}`);
  const { call } = useCall();
  const options = ({ message: messages, artifact: files, run: runs, memory }[type] || []).map(row => ({
    ...row, title: (row.title || row.name || row.text || row.id).slice(0, 72)
  }));
  return <div className="stack"><Memory project={project}/>
    <form className="form-grid divider" onSubmit={async e => {
      const form = e.currentTarget; const data = fields(e);
      if (await call("/publications", "POST", { project, scope: string(data, "scope"), source_type: type,
        source_id: string(data, "source_id"), text: string(data, "text") })) form.reset();
    }}>
      <h2 className="span">申请发布</h2>
      <Field label="发布范围"><select name="scope" defaultValue={project ? "project" : "organization"}>
        {project && <option value="project">项目知识</option>}<option value="organization">组织知识</option></select></Field>
      <Field label="来源类型"><select value={type} onChange={e => setType(e.target.value)}>
        {project && <option value="message">项目通讯</option>}<option value="memory">私有记忆</option><option value="run">任务结果</option><option value="artifact">文件</option></select></Field>
      {type === "memory" && <Field label="记忆所有者"><select value={agent} onChange={e => setAgent(e.target.value)}>
        <option value="">请选择员工</option>{agents.map(row => <option value={row.id} key={row.id}>{row.name}</option>)}</select></Field>}
      <Field label="来源记录"><Choices name="source_id" rows={options} labelKey="title" empty="请选择来源" required/></Field>
      <Field label="获准发布的内容"><textarea name="text" required/></Field><Button>提交发布申请</Button>
    </form>
    {publications.map(row => <article className="record" key={row.id}><div className="panel-title"><strong>发布记录</strong><Status status={row.status}/></div>
      <p>{row.text}</p><small>{String(row.scope) === "project" ? "项目" : "组织"} · 来源 {String(row.source_id).slice(0, 12)} · 版本 {String(row.version)}</small>
      <div className="toolbar">{(row.status === "pending" ? [["approve", "通过"], ["reject", "拒绝"]] : row.status === "approved" ? [["revoke", "撤回"]] : []).map(([key, label]) =>
        <button key={key} onClick={() => call(`/publications/${row.id}/${key}`, "POST")}>{label}</button>)}</div>
    </article>)}
  </div>;
}
