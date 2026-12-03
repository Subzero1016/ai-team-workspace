"""Fit authorized messages to one model call, independently of cumulative task limits."""

import json

import httpx
from fastapi import HTTPException

from .models import local_provider


def fit_window(connection, messages, supplied):
    window = connection.get("context_window", 4096)
    output = connection.get("output_reserve", 512)
    url = connection["base_url"].rstrip("/")
    local = local_provider(connection)
    if local:
        output = min(output, 512)
    history = messages[1:-1]
    memories = supplied.get("授权记忆", [])

    # Drop whole earlier turns; keep the current instruction and required handoff/tool records intact.
    def render(start, keep, excerpts):
        material = dict(supplied)
        if not excerpts:
            material.pop("早期会话摘录", None)
        if memories:
            if keep:
                material["授权记忆"] = memories[:keep]
            else:
                del material["授权记忆"]
        prompt = messages[-1]["content"]
        if material:
            prompt = "授权资料：" + json.dumps(material, ensure_ascii=False) + "\n\n当前任务：" + prompt
        batch = [messages[0], *history[start:], {"role": "user", "content": prompt}]
        components = {
            k: json.dumps(v, ensure_ascii=False)
            for k, v in {
                "skills": material.get("任务方法"),
                "tools": material.get("工具参数"),
                "retrieval": material.get("授权记忆"),
                "steps": material.get("执行步骤"),
                "history": history[start:],
                "excerpts": material.get("早期会话摘录"),
            }.items()
            if v
        }
        component_tokens = {k: len(v.encode()) for k, v in components.items()}
        method = "byte_upper_estimate"
        if local:
            try:
                reply = httpx.post(
                    url + "/context-tokens",
                    json={
                        "model": connection["model"],
                        "messages": batch,
                        "components": components,
                    },
                    timeout=10,
                    trust_env=False,
                )
                reply.raise_for_status()
                measured = reply.json()
                if "components" in measured:
                    component_tokens = measured["components"]
                    method = "local_tokenizer"
                count, capacity = int(measured["input_tokens"]), min(window, int(measured["context_window"]))
            except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
                raise HTTPException(503, "本地模型分词计数失败，请检查模型服务") from exc
        else:
            count = sum(len(item["content"].encode()) + 12 for item in batch)
            capacity = window
        return batch, count, capacity, component_tokens, method

    # Candidate order favours recent conversation, then higher-ranked recalled facts.
    excerpts = supplied.get("早期会话摘录", [])
    options = [(0, len(memories), True)] if excerpts else []
    if excerpts and "version" in excerpts[0]:
        options.extend((0, n, True) for n in reversed(range(len(memories))))
        options.extend((i, 0, True) for i in range(1, len(history)) if history[i]["role"] == "user")
        options.append((len(history), 0, True))
        # After exhausting optional history the next candidate removes the excerpts.
        options.append((len(history), 0, False))
    else:
        options.append((0, len(memories), False))
        options.extend((0, n, False) for n in reversed(range(len(memories))))
        options.extend((i, 0, False) for i in range(1, len(history)) if history[i]["role"] == "user")
        if history:
            options.append((len(history), 0, False))
    left, right = 0, len(options) - 1
    best = None
    while left <= right:
        pos = 0 if left == 0 else (left + right) // 2
        start, keep, retain_excerpts = options[pos]
        batch, count, capacity, component_tokens, method = render(start, keep, retain_excerpts)
        if count + output + 16 <= capacity:
            best = (
                batch,
                count,
                {
                    "window": capacity,
                    "component_tokens": component_tokens,
                    "component_method": method,
                    "attachments": [a["id"] for a in supplied.get("授权附件", [])],
                    "shared_messages": [m["id"] for m in supplied.get("授权通讯", [])],
                    "constraint_sources": [item["id"] for item in supplied.get("会话约束与待办摘录", [])],
                    "excerpt_ids": [v["id"] for v in excerpts] if retain_excerpts else [],
                    "excerpt_refs": [{k: v[k] for k in ("id", "version")} for v in excerpts if "version" in v]
                    if retain_excerpts
                    else [],
                    "memory_sources": [
                        {k: item.get(k) for k in ("id", "version", "source", "private")}
                        for item in memories[:keep]
                    ],
                    "reserved_output": output,
                    "history_removed": start,
                    "memories_removed": len(memories) - keep,
                    "count_method": "local_tokenizer" if local else "byte_estimate",
                },
            )
            right = pos - 1
        else:
            left = pos + 1
    if best is None:
        raise HTTPException(
            422,
            f"保留当前指令、必要资料及 {output} 个输出 Token 后超过 {capacity} 的单次窗口；请拆分任务或调整模型窗口和输出预留",
        )
    return best
