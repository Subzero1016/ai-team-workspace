import hashlib
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from fastapi import HTTPException
from sqlalchemy import select

from .access import get, member
from .collaboration import TERMINAL, create_run, send
from .db import Run, event, new_id
from .identity import actor
from .schema import RunInput, WorkflowInput


def validate(db, org, graph: WorkflowInput):
    if graph.project:
        get(db, org, "project", graph.project)
    nodes = {node.id: node for node in graph.nodes}
    if len(nodes) != len(graph.nodes) or len({edge.id for edge in graph.edges}) != len(graph.edges):
        raise HTTPException(422, "节点和连接 ID 必须唯一")
    sorter: TopologicalSorter[str] = TopologicalSorter()
    checked_agents = set()
    for node in graph.nodes:
        sorter.add(node.id)
        if node.kind == "condition" and not node.condition and not node.text.strip():
            raise HTTPException(422, "条件节点需要匹配文字")
        if node.kind == "handoff" and not graph.project:
            raise HTTPException(422, "交接节点需要项目")
        if node.kind in {"agent", "task", "handoff"} and node.agent not in checked_agents:
            member(db, org, graph.project, node.agent)
            checked_agents.add(node.agent)
    if not any(node.kind in {"agent", "task"} for node in graph.nodes):
        raise HTTPException(422, "请添加一个员工或任务节点")
    for edge in graph.edges:
        if edge.source not in nodes or edge.target not in nodes:
            raise HTTPException(422, "连接引用了不存在的节点")
        if edge.branch != "always" and nodes[edge.source].kind != "condition":
            raise HTTPException(422, "只有条件节点可以使用条件分支")
        sorter.add(edge.target, edge.source)
    try:
        order = list(sorter.static_order())
    except CycleError:
        raise HTTPException(422, "工作流包含循环") from None
    owners: dict[str, set[str]] = {}
    for key in order:
        node = nodes[key]
        incoming = {owner for edge in graph.edges if edge.target == key for owner in owners[edge.source]}
        if not graph.project and node.agent and incoming - {node.agent}:
            raise HTTPException(422, "跨员工工作流交接需要项目")
        owners[key] = incoming if node.kind == "condition" else {node.agent}
    return order


def launch(db, org, workflow):
    graph = WorkflowInput.model_validate(workflow.data["graph"])
    order = validate(db, org, graph)
    run = Run(
        id=new_id(),
        org=org,
        project=graph.project,
        agent="",
        conversation="",
        parent="",
        title=graph.name,
        data={
            "engine": "crewai.workflow/1",
            "created_by": actor(),
            "workflow": workflow.id,
            "version": workflow.data["version"],
            "graph": graph.model_dump(),
            "order": order,
            "nodes": {},
        },
    )
    db.add(run)
    event(db, run, "queued", workflow=workflow.id, version=workflow.data["version"])
    return run


def progress(db, run):
    from .native import DispatchFlow

    previous = {node["run"]: node["status"] for node in run.data["nodes"].values() if node.get("run")}
    children = {}
    if previous:
        scoped = (
            select(Run).filter_by(org=run.org, project=run.project, parent=run.id).where(Run.id.in_(previous))
        )
        if run.status == "waiting":
            statuses = dict(db.execute(scoped.with_only_columns(Run.id, Run.status)).all())
            if statuses == previous:
                return
        children = {child.id: child for child in db.scalars(scoped)}
        if children.keys() != previous.keys():
            raise HTTPException(409, "工作流子任务缺失或不在执行范围内")
    DispatchFlow(db, run, children).kickoff()


def dispatch(db, run, children):
    graph = run.data["graph"]
    states = dict(run.data["nodes"])
    specs = {node["id"]: node for node in graph["nodes"]}
    incoming = defaultdict(list)
    for edge in graph["edges"]:
        incoming[edge["target"]].append(edge)
    for key in run.data["order"]:
        node = specs[key]
        previous = states.get(key)
        if previous:
            if previous.get("run"):
                child = children[previous["run"]]
                status = child.status
                if status != previous["status"]:
                    states[key] = {"run": child.id, "status": status}
                    if acceptance := child.data.get("node_acceptance"):
                        states[key]["acceptance"] = acceptance
                    if status in {"failed", "paused", "cancelled"}:
                        states[key]["reason"] = child.data.get("error") or status
                    event(db, run, "node", node=key, status=status, child=child.id)
            continue
        edges = incoming[key]
        if any(states.get(edge["source"], {}).get("status") not in TERMINAL for edge in edges):
            continue
        eligible = [
            edge
            for edge in edges
            if states[edge["source"]]["status"] == "success"
            and (edge["branch"] == "always" or edge["branch"] == states[edge["source"]].get("branch"))
        ]
        failed_sources = [
            e["source"]
            for e in edges
            if states[e["source"]]["status"] in {"failed", "cancelled"}
            or states[e["source"]].get("failure_blocked")
        ]
        if failed_sources or (edges and not eligible):
            states[key] = {
                "status": "skipped",
                "failure_blocked": bool(failed_sources),
                "blocked_by": failed_sources or [e["source"] for e in edges],
            }
        else:
            upstream = [states[edge["source"]] for edge in eligible]
            results = []
            messages = []
            for item in upstream:
                if item.get("run"):
                    results.append(children[item["run"]])
                results.extend(children[result] for result in item.get("results", []))
                messages.extend(item.get("messages", []))
                if item.get("message"):
                    messages.append(item["message"])
            messages = list(dict.fromkeys(messages))
            results = list({item.id: item for item in results}.values())
            if node["kind"] == "condition":
                texts = [
                    get(db, run.org, "message", mid, project=run.project).data["text"] for mid in messages
                ]
                if node.get("condition"):
                    from .node_acceptance import parse_delivery
                    from .workflow_rules import Predicate

                    inputs = {item.data["node"]: item.data.get("result", "") for item in results}
                    inputs.update(zip(messages, texts, strict=True))
                    try:
                        if not inputs:
                            raise ValueError("条件节点没有上游交付")
                        parsed = {k: parse_delivery(v) for k, v in inputs.items()}
                        value = next(iter(parsed.values())) if len(parsed) == 1 else parsed
                        matched = Predicate.model_validate(node["condition"]).matches(value)
                    except (ValueError, RecursionError) as exc:
                        states[key] = {"status": "failed", "reason": "条件校验失败：" + str(exc)[:256]}
                        event(db, run, "node", node=key, **states[key])
                        continue
                else:
                    upstream_text = "\n".join(item.data.get("result", "") for item in results)
                    matched = node["text"] in (upstream_text + "\n" + "\n".join(texts))
                states[key] = {
                    "status": "success",
                    "messages": messages,
                    "branch": "yes" if matched else "no",
                    "results": [item.id for item in results],
                }
            elif node["kind"] == "handoff":
                if not run.project:
                    raise HTTPException(422, "交接节点需要项目")
                # Each input keeps its sender and follows the project's contact policy.
                inputs = [(item.agent, item.data.get("result", "")) for item in results]
                for mid in messages:
                    prior = get(db, run.org, "message", mid, project=run.project)
                    inputs.extend((recipient, prior.data["text"]) for recipient in prior.data["recipients"])
                delivered = []
                for index, (sender, content) in enumerate(inputs or [("", "")]):
                    message = send(
                        db,
                        run.org,
                        run.project,
                        {
                            "sender": sender,
                            "recipients": [node["agent"]],
                            "task": run.id,
                            "channel": "工作流",
                            "mode": "交接",
                            "nonce": hashlib.sha256(f"{run.id}:{key}:{index}".encode()).hexdigest(),
                            "text": (node["text"] + "\n" + content)[:32000],
                            "attachments": [],
                        },
                    )
                    delivered.append(message.id)
                states[key] = {"status": "success", "messages": delivered, "results": []}
            else:
                payload = RunInput(
                    title=node["label"],
                    instruction=node["text"] or node["label"],
                    agent=node["agent"],
                    project=run.project,
                    messages=messages,
                )
                child = create_run(
                    db,
                    run.org,
                    payload,
                    internal=True,
                    extra={"workflow_run": run.id, "node": key, "node_contract": node.get("contract", {})},
                )
                if results:
                    # A configured edge passes output only within one agent or as a durable project message.
                    for upstream_run in results:
                        if upstream_run.agent == child.agent:
                            child.data = {
                                **child.data,
                                "handoff": child.data.get("handoff", [])
                                + [
                                    {
                                        "run": upstream_run.id,
                                        "text": upstream_run.data.get("result", "")[:8000],
                                    }
                                ],
                            }
                        elif run.project:
                            message = send(
                                db,
                                run.org,
                                run.project,
                                {
                                    "sender": upstream_run.agent,
                                    "recipients": [child.agent],
                                    "task": run.id,
                                    "channel": "工作流",
                                    "mode": "交接",
                                    "nonce": new_id(),
                                    "text": upstream_run.data.get("result", "")[:8000],
                                    "attachments": [],
                                },
                            )
                            child.data = {**child.data, "messages": child.data["messages"] + [message.id]}
                        else:
                            raise HTTPException(403, "跨员工工作流交接需要项目")
                child.parent = run.id
                states[key] = {"status": "queued", "run": child.id}
        event(db, run, "node", node=key, **states[key])
    return states


def checkpoint(db, run, states, children):
    specs = {node["id"]: node for node in run.data["graph"]["nodes"]}
    run.data = {**run.data, "nodes": states, "engine": "crewai.workflow/1"}
    if all(item["status"] in TERMINAL for item in states.values()) and len(states) == len(specs):
        run.status = (
            "failed"
            if any(item["status"] in {"failed", "cancelled"} for item in states.values())
            else "success"
        )
        results = [
            f"{specs[key]['label']}\n{children[item['run']].data.get('result', '')}"
            for key, item in states.items()
            if item["status"] == "success" and item.get("run")
        ]
        run.data = {
            **run.data,
            "result": "\n\n".join(results)[:32000],
            "error": "部分节点未成功，请查看节点执行事件。" if run.status == "failed" else "",
        }
        event(db, run, run.status, nodes=states)
    else:
        run.status = "waiting"
