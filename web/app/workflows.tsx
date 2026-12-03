"use client";
import { Button } from "../components/ui/button";
import { useState, type FormEvent, type ReactNode } from "react";
import { Background, Controls, ReactFlow, MiniMap, MarkerType, type ReactFlowInstance, addEdge, useEdgesState, useNodesState, type Connection, type Edge, type Node } from "@xyflow/react";
import { GitBranch, Play, Plus, Save } from "lucide-react";
import { Choices, Empty, Field, fields, Row, Status, string, Title, useCall, useRows } from "./client";

import {ConditionEditor,type Rule} from "./condition-editor";

type Kind = "agent" | "task" | "condition" | "handoff";
type Branch = "always" | "yes" | "no";
type Contract = {minimum?:number;maximum?:number;json_schema?:object;artifacts?:string[];kind: "text"|"number"|"json"; equals: string; required_key: string; review: string; corrections: number};
type Spec = { condition?:Rule; contract?: Contract; group?: string; id: string; kind: Kind; label: string; agent: string; text: string; x: number; y: number };
type Link = { id: string; source: string; target: string; branch: Branch };
type Graph = { name: string; project: string; nodes: Spec[]; edges: Link[] };
type FlowNode = Node<{ label: ReactNode; spec: Spec }>;
type FlowEdge = Edge<{ branch: Branch }>;
const kindName = { agent: "员工", task: "任务", condition: "条件", handoff: "交接" };

export function Workflows({ onRun }: { onRun: (id: string) => void }) {
  const [id, setId] = useState("");
  const { rows } = useRows("/workflows");
  const workflow = rows.find(row => row.id === id);
  return <><Title title="工作流" detail="拖动和连接节点，用已保存的流程编排实际任务。">
    <Button onClick={() => setId(id === "" ? "new" : "")}><Plus size={17}/>新建流程</Button></Title>
    <div className="toolbar workflow-toolbar">{rows.map(row => <button key={row.id} className={row.id === id ? "active-button" : ""}
      onClick={() => setId(row.id)}><GitBranch size={15}/>{row.name} · v{Number.isSafeInteger(row.version)?String(row.version):"未知"}</button>)}</div>
    <Editor key={id} row={workflow} onSaved={newId => setId(newId)} onRun={onRun}/>
  </>;
}

function Editor({ row, onSaved, onRun }: { row?: Row; onSaved: (id: string) => void; onRun: (id: string) => void }) {
  const saved = row?.graph as Graph | undefined;
  const [name, setName] = useState(saved?.name || "");
  const [project, setProject] = useState(saved?.project || "");
  const [canvas,setCanvas]=useState<ReactFlowInstance<FlowNode,FlowEdge>|null>(null);
  const [lookup,setLookup]=useState("");
  const [chosen, setChosen] = useState("");
  const [edgeTarget,setEdgeTarget]=useState("");
  const [latest, setLatest] = useState("");
  const [version, setVersion] = useState(String(row?.version || ""));
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>((saved?.nodes || []).map(spec =>
    ({ id: spec.id, position: { x: spec.x, y: spec.y }, data: { label: `${kindName[spec.kind]} · ${spec.label}`, spec } })));
  const [edges, setEdges, onEdgesChange] = useEdgesState<FlowEdge>((saved?.edges || []).map(link =>
    ({ ...link, data: { branch: link.branch }, label: link.branch === "always" ? undefined : link.branch === "yes" ? "是" : "否" })));
  const projects = useRows("/projects").rows;
  const employees = useRows("/agents").rows;
  const members = useRows(`/projects/${project}/members`, !!project).rows;
  const versions = useRows(`/workflows/${row?.id}/versions`, !!row).rows;
  const runs = useRows(`/runs?project=${project}`, !!row, 1200).rows;
  const matching = runs.filter(run => run.workflow === row?.id);
  const latestRun = matching.find(run => run.id === latest) || matching[0];
  const states = ((latestRun && latestRun.version===row?.version ? latestRun.nodes : null) || {}) as Record<string, { status: string }>;
  const { call, busy,report } = useCall();
  const selectedNode = nodes.find(node => node.id === chosen);
  const agents = employees.filter(item => item.enabled !== false && (!project || members.some(m => m.agent === item.id)));

  function connect(value: Connection) {
    if (!value.source || !value.target || value.source === value.target) return;
    setEdges(links => addEdge({ ...value, id: crypto.randomUUID(), data: { branch: "always" } }, links));
  }
  function create(kind: Kind) {
    const id = crypto.randomUUID();
    const spec: Spec = { id, kind, label: kindName[kind], agent: "", text: "", x: 50 + (nodes.length % 3) * 190, y: 65 + Math.floor(nodes.length / 3) * 130 };
    setNodes(items => [...items, { id, position: { x: spec.x, y: spec.y }, data: { spec, label: kindName[kind] } }]);
    setChosen(id);
  }
  const graph = { name, project, nodes: nodes.map(node => ({ ...node.data.spec, x: node.position.x, y: node.position.y })),
    edges: edges.map(edge => ({ id: edge.id, source: edge.source, target: edge.target, branch: edge.data?.branch || "always" })) };
  const nodeValues = (node: Spec) => [node.id,node.kind,node.label,node.agent,node.text,node.x,node.y,node.group || "",node.contract,node.condition];
  const dirty = !saved || name !== saved.name || project !== saved.project ||
    JSON.stringify(graph.nodes.map(nodeValues))!==JSON.stringify(saved.nodes.map(nodeValues)) || graph.edges.length!==saved.edges.length ||
    graph.edges.some((e,i)=>["source","target","id","branch"].some(k=>e[k as keyof Link]!==saved.edges[i]?.[k as keyof Link]));
  function applyTemplate(template:string) {
    const labels:Record<string,string[]>={"调研→汇总":["调研","汇总"],"设计→审核→修改":["设计","审核","修改"],"多员工并行→汇总":["资料调研","独立核对","汇总"],"执行→条件→分支":["执行","检查结果","通过","修订"]};
    const parallel=template==="多员工并行→汇总", branch=template==="执行→条件→分支";
    const specs:Spec[]=labels[template].map((label,i)=>({
      id:crypto.randomUUID(),label,kind:branch&&i===1?"condition":"task",
      agent:branch&&i===1?"":agents[project?i%Math.max(agents.length,1):0]?.id || "",
      text:branch&&i===0?'检查任务，并返回含 approved 布尔字段的 JSON 对象。':branch&&i===1?"":label+"并交付可用于下一步的结果。",
      ...(branch&&i===0?{contract:{kind:"json" as const,required_key:"approved",equals:"",review:"",corrections:0}}:{}),
      ...(branch&&i===1?{condition:{op:"eq",path:"approved",value:true}}:{}),
      x:40+(parallel?(i===2?1:0):branch?Math.min(i,2):i)*210,y:60+((parallel&&i===1)||(branch&&i===3)?130:0)
    }));
    const links:[number,number,Branch][]=parallel?[[0,2,"always"],[1,2,"always"]]:branch?[[0,1,"always"],[1,2,"yes"],[1,3,"no"]]:specs.slice(1).map((_,i)=>[i,i+1,"always"]);
    if(!name)setName(template);
    setNodes(specs.map(spec=>({id:spec.id,position:{x:spec.x,y:spec.y},data:{spec,label:spec.label}})));
    setEdges(links.map(([a,b,branch])=>({id:crypto.randomUUID(),source:specs[a].id,target:specs[b].id,data:{branch},label:branch==="always"?undefined:branch==="yes"?"是":"否"})));
    setChosen(specs[0].id);
    requestAnimationFrame(()=>canvas?.fitView({padding:.2}));
  }
  function arrange() {
    const levels=new Map<string,number>();
    for(let pass=0;pass<nodes.length;pass++) {
      for(const n of nodes) {
        const upstream=edges.filter(e=>e.target===n.id);
        if(!levels.has(n.id)&&upstream.every(e=>levels.has(e.source)))
          levels.set(n.id, Math.max(-1,...upstream.map(e=>levels.get(e.source)!))+1);
      }
    }
    const cols=new Map<number,number>();
    const positions=new Map([...nodes].sort((a,b)=>(a.data.spec.group||"").localeCompare(b.data.spec.group||"")).map(n=>{
      const level=levels.get(n.id)??levels.size, col=cols.get(level)||0;
      cols.set(level,col+1);
      return [n.id,{x:40+col*200,y:40+level*155}];
    }));
    setNodes(ns=>ns.map(n=>({...n,position:positions.get(n.id)!})));
    requestAnimationFrame(()=>canvas?.fitView({padding:0.2,duration:220}));
  }
  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const result = await call(row ? `/workflows/${row.id}` : "/workflows", row ? "PUT" : "POST", graph);
    if (result) { setVersion(String(result.version)); onSaved(result.id); }
  }

  return <div className="card flow-card">
    <form className="toolbar flow-top" onSubmit={save}>
      <input aria-label="流程名称" placeholder="流程名称" value={name} onChange={e => setName(e.target.value)} required/>
      <select aria-label="流程项目" value={project} onChange={e => setProject(e.target.value)} disabled={!!row}>
        <option value="">个人工作区</option>{projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select>
      <small aria-live="polite">{dirty?"未保存":"已保存"}</small>
      <button type="submit" disabled={busy || !nodes.length}><Save size={15}/>保存</button>
      {row && <><select aria-label="执行版本" value={version} onChange={e => setVersion(e.target.value)}>
        {versions.map(item => <option key={item.id} value={String(item.version)}>v{String(item.version)}</option>)}</select>
        <Button type="button" disabled={busy} onClick={async () => {
          const result = await call(`/workflows/${row.id}/run${version ? "?version=" + version : ""}`, "POST");
          if (result) setLatest(result.id);
        }}><Play size={15}/>运行已保存版本</Button></>}
    </form>
    {!nodes.length && <section className="template-picker"><strong>从模板开始</strong><div className="toolbar">{["调研→汇总","设计→审核→修改","多员工并行→汇总","执行→条件→分支"].map(t=><button key={t} disabled={t==="多员工并行→汇总"&&(!project||agents.length<2)} onClick={()=>applyTemplate(t)}>{t}</button>)}</div>{(!project||agents.length<2)&&<small>并行协作需要选择至少有两位员工的项目。</small>}</section>}
    <div className="toolbar flow-actions">{(Object.keys(kindName) as Kind[]).filter(kind=>kindName[kind].includes(lookup.trim())).map(kind =>
      <button key={kind} onClick={() => create(kind)} disabled={kind === "handoff" && !project}><Plus size={14}/>{kindName[kind]}</button>)}
      <button onClick={arrange} disabled={!nodes.length}>自动排列</button>
      <input aria-label="搜索节点" placeholder="搜索类型、节点名称或分组" value={lookup} onChange={e=>setLookup(e.target.value)}/>
      {lookup&&nodes.filter(n=>(n.data.spec.label+" "+(n.data.spec.group||"")).includes(lookup)).map(n=><button key={n.id} onClick={()=>{setChosen(n.id);canvas?.fitView({nodes:[{id:n.id}],maxZoom:1});setLookup("");}}>{n.data.spec.label}</button>)}
      {latestRun && <><small>执行记录 · {Number.isSafeInteger(latestRun.version)?"版本 "+latestRun.version:"版本未记录"}</small><Status status={latestRun.status}/><button onClick={() => onRun(latestRun.id)}>查看执行详情</button></>}</div>
    <div className="flow-grid">
      <div className="canvas">
        <ReactFlow onInit={setCanvas} defaultEdgeOptions={{markerEnd:{type:MarkerType.ArrowClosed}}} nodes={nodes.map(node => ({ ...node, data:{...node.data,label:<div className="node-label"><small>{kindName[node.data.spec.kind]}</small><strong>{node.data.spec.label}</strong><span>{employees.find(a=>a.id===node.data.spec.agent)?.name}</span>{states[node.id]&&<Status status={states[node.id].status}/>}</div>}, className: states[node.id] ? `node-${states[node.id].status}` : undefined }))}
          edges={edges} onNodesChange={onNodesChange} onEdgesChange={onEdgesChange} onConnect={connect}
          onNodeClick={(_, node) => setChosen(node.id)} fitView={!!saved} minZoom={0.2}>
          <Background color="var(--line)" gap={20}/><MiniMap pannable zoomable ariaLabel="流程小地图"/><Controls/>
        </ReactFlow>
        {!nodes.length && <div className="canvas-empty"><GitBranch size={27}/><p>添加节点开始编辑流程</p></div>}
      </div>
      <aside className="flow-side" hidden={!selectedNode}><div className="panel-title"><small>节点配置</small><button type="button" onClick={()=>setChosen("")}>收起</button></div>
        <h2>节点设置</h2>{nodes.length>0&&<Field label="选择节点"><select value={chosen} onChange={e=>setChosen(e.target.value)}><option value="">选择要配置的节点</option>{nodes.map(n=><option key={n.id} value={n.id}>{n.data.spec.label}</option>)}</select></Field>}
        {selectedNode && nodes.length>1 && <details key={selectedNode.id}><summary>管理节点连线</summary>
          <Field label="连接到节点"><select value={edgeTarget} onChange={e=>setEdgeTarget(e.target.value)}>
            <option value="">选择下游节点</option>{nodes.filter(n=>n.id!==chosen && !edges.some(e=>e.source===chosen && e.target===n.id)).map(n=><option key={n.id} value={n.id}>{n.data.spec.label}</option>)}</select></Field>
          <button disabled={!edgeTarget || edgeTarget===chosen || !nodes.some(n=>n.id===edgeTarget) || edges.some(e=>e.source===chosen && e.target===edgeTarget)} onClick={()=>{
            connect({source:chosen,target:edgeTarget,sourceHandle:null,targetHandle:null});setEdgeTarget("");
          }}>添加连线</button>
          {edges.filter(e=>e.source===chosen).map(e=><button key={e.id} onClick={()=>setEdges(items=>items.filter(item=>item.id!==e.id))}>移除通往{nodes.find(n=>n.id===e.target)?.data.spec.label}的连线</button>)}
        </details>}
        {selectedNode ? <form key={selectedNode.id} className="stack" onSubmit={e => {
          const data = fields(e);
          const spec = { ...selectedNode.data.spec, label: string(data, "label"), group:string(data,"group"), text: string(data, "text"), agent: string(data, "agent") };
          if(spec.kind==="condition")spec.condition=string(data,"condition")?JSON.parse(string(data,"condition")):undefined;
          if (["agent","task"].includes(spec.kind)) {
            spec.contract = { kind: string(data,"kind") as Contract["kind"], equals: string(data,"equals"),
              minimum:string(data,"minimum")?Number(data.get("minimum")):undefined,
              maximum:string(data,"maximum")?Number(data.get("maximum")):undefined,
              artifacts:string(data,"artifacts").split(/[,，\s]+/).filter(Boolean),
              required_key: string(data,"required_key"), review: string(data,"review"), corrections: Number(data.get("corrections")) };
            try{spec.contract.json_schema=string(data,"json_schema")?JSON.parse(string(data,"json_schema")):undefined;}
            catch{report("交付 Schema 需要有效 JSON");return;}
          }
          setNodes(items => items.map(node => node.id === chosen ? { ...node, data: { spec, label: `${kindName[spec.kind]} · ${spec.label}` } } : node));
        }}>
          <Status status={states[selectedNode.id]?.status}/>
          <Field label="分组"><input name="group" defaultValue={selectedNode.data.spec.group||""} maxLength={80}/></Field>
          <Field label="节点名称"><input name="label" defaultValue={selectedNode.data.spec.label} required/></Field>
          {selectedNode.data.spec.kind !== "condition" && <Field label={selectedNode.data.spec.kind === "handoff" ? "接收员工" : "执行员工"}>
            <Choices name="agent" rows={agents} empty="选择员工" value={selectedNode.data.spec.agent} required/></Field>}
          {selectedNode.data.spec.kind==="condition"?<ConditionEditor initial={selectedNode.data.spec.condition} text={selectedNode.data.spec.text}/>:<Field label="执行说明"><textarea name="text" defaultValue={selectedNode.data.spec.text}/></Field>}
          {["agent","task"].includes(selectedNode.data.spec.kind) && <details className="delivery-contract"><summary>交付验收条件</summary>
            <Field label="输出类型"><select name="kind" defaultValue={selectedNode.data.spec.contract?.kind || "text"}><option value="text">非空文本</option><option value="number">有限数值</option><option value="json">JSON 对象</option></select></Field>
            <Field label="期望值（可选）"><input name="equals" maxLength={512} defaultValue={selectedNode.data.spec.contract?.equals}/></Field>
            <Field label="JSON 必需字段（可选）"><input name="required_key" maxLength={128} defaultValue={selectedNode.data.spec.contract?.required_key}/></Field>
            <Field label="数值下限"><input type="number" step="any" name="minimum" defaultValue={selectedNode.data.spec.contract?.minimum}/></Field>
            <Field label="数值上限"><input type="number" step="any" name="maximum" defaultValue={selectedNode.data.spec.contract?.maximum}/></Field>
            <Field label="JSON Schema（字段类型与组合条件）"><textarea name="json_schema" defaultValue={selectedNode.data.spec.contract?.json_schema?JSON.stringify(selectedNode.data.spec.contract.json_schema,null,2):""}/></Field>
            <Field label="授权交付物 ID（用逗号分隔）"><input name="artifacts" defaultValue={selectedNode.data.spec.contract?.artifacts?.join(",")}/></Field>
            <Field label="模型复核标准（可选）"><textarea name="review" maxLength={512} defaultValue={selectedNode.data.spec.contract?.review}/></Field>
            <Field label="验收失败后"><select name="corrections" defaultValue={selectedNode.data.spec.contract?.corrections || 0}><option value="0">停止节点</option><option value="1">允许一次交付修正</option></select></Field>
          </details>}
          <Button>应用节点设置</Button>
          <button className="danger" type="button" onClick={() => {
            setNodes(items => items.filter(item => item.id !== chosen));
            setEdges(items => items.filter(item => item.source !== chosen && item.target !== chosen)); setChosen("");
          }}>删除节点</button>
          {selectedNode.data.spec.kind === "condition" && edges.filter(edge => edge.source === chosen).map(edge =>
            <Field key={edge.id} label={`通往 ${nodes.find(node => node.id === edge.target)?.data.spec.label || edge.target}`}>
              <select value={edge.data?.branch || "always"} onChange={e => {
                const branch = e.target.value as Branch;
                setEdges(items => items.map(item => item.id === edge.id ? { ...item, data: { branch }, label: branch === "always" ? undefined : branch === "yes" ? "是" : "否" } : item));
              }}><option value="always">始终</option><option value="yes">匹配</option><option value="no">不匹配</option></select>
            </Field>)}
        </form> : <Empty>在画布上选择节点。</Empty>}
      </aside>
    </div>
    {row&&<details className="record"><summary>运行历史 · {matching.length}</summary>{matching.map(r=><button key={r.id} className="item" onClick={()=>onRun(r.id)}>{r.title} <Status status={r.status}/></button>)}</details>}
  </div>;
}
