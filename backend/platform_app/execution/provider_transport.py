"""Translate the platform's chat requests to the configured provider protocol."""

import json

import httpx

from ..access import decrypt
from .streaming import STREAM, read_stream


class ProviderResponseError(ValueError):
    pass


def provider_url(config, *, list_models=False):
    endpoint = "/messages" if config.get("provider") == "anthropic" else "/chat/completions"
    base = config["base_url"].rstrip("/").removesuffix(endpoint)
    return base + ("/models" if list_models else endpoint)


def read_reply(response, anthropic):
    message = (
        "供应商未返回 Claude Messages 格式，请检查 Base URL 和供应商选项。"
        if anthropic
        else "供应商未返回 Chat Completions 格式，请检查中转站的 API Base URL、模型 ID 和供应商选项。"
    )
    try:
        reply = response.json()
        # Some relays return the upstream JSON body as a quoted JSON string.
        if isinstance(reply, str):
            reply = json.loads(reply)
        if anthropic:
            valid = isinstance(reply["content"], list)
        else:
            valid = isinstance(reply["choices"][0]["message"], dict)
    except (ValueError, TypeError, KeyError, IndexError):
        valid = False
    if not valid:
        raise ProviderResponseError(message)
    return reply


def anthropic_request(payload):
    system = []
    messages = []
    for message in payload["messages"]:
        role = message["role"]
        text = message.get("content")
        if role == "system":
            if text:
                system.append(text)
            continue
        if role == "tool":
            role = "user"
            blocks = [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": text or ""}]
        else:
            blocks = [{"type": "text", "text": text}] if text else []
            blocks.extend(
                {
                    "type": "tool_use",
                    "id": call["id"],
                    "name": call["function"]["name"],
                    "input": json.loads(call["function"]["arguments"]),
                }
                for call in message.get("tool_calls") or []
            )
        if blocks:
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"].extend(blocks)
            else:
                messages.append({"role": role, "content": blocks})

    wire = {"model": payload["model"], "max_tokens": payload["max_tokens"], "messages": messages}
    structured = payload.get("response_format", {}).get("json_schema")
    if structured:
        # Claude tool inputs have an object root, so scalar contracts need a wrapper.
        schema = structured["schema"]
        if schema.get("type") != "object":
            schema = {
                "type": "object",
                "properties": {"value": schema},
                "required": ["value"],
                "additionalProperties": False,
            }
        output_name = structured["name"]
        wire["tools"] = [
            {
                "name": output_name,
                "description": "Submit the requested structured output.",
                "input_schema": schema,
            }
        ]
        system.append(f"Use the {output_name} tool to submit the requested output.")
    elif payload.get("tools"):
        wire["tools"] = [
            {
                "name": fn["name"],
                "description": fn.get("description", ""),
                "input_schema": fn["parameters"],
            }
            for fn in (tool["function"] for tool in payload["tools"])
        ]
        choice = payload.get("tool_choice")
        if choice:
            name = choice["function"]["name"]
            wire["tools"] = [tool for tool in wire["tools"] if tool["name"] == name]
            system.append(f"Call the {name} tool now to complete the current step.")
    if wire.get("tools"):
        wire["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}
    if system:
        wire["system"] = "\n\n".join(system)
    return wire


def anthropic_reply(reply, structured=None):
    blocks = reply["content"]
    uses = [block for block in blocks if block["type"] == "tool_use"]
    if structured:
        if len(uses) != 1 or uses[0]["name"] != structured["name"]:
            raise ValueError("Claude 未返回请求的结构化输出")
        value = uses[0]["input"]
        if structured["schema"].get("type") != "object":
            value = value["value"]
        message = {"content": json.dumps(value, ensure_ascii=False)}
    else:
        message = {"content": "".join(block["text"] for block in blocks if block["type"] == "text")}
        if uses:
            message["tool_calls"] = [
                {
                    "id": block["id"],
                    "type": "function",
                    "function": {"name": block["name"], "arguments": json.dumps(block["input"])},
                }
                for block in uses
            ]
    source = reply.get("usage") or {}
    usage = {}
    if "input_tokens" in source:
        cached = source.get("cache_read_input_tokens") or 0
        usage["prompt_tokens"] = (
            source["input_tokens"] + (source.get("cache_creation_input_tokens") or 0) + cached
        )
        if "cache_read_input_tokens" in source:
            usage["prompt_tokens_details"] = {"cached_tokens": cached}
    if "output_tokens" in source:
        usage["completion_tokens"] = source["output_tokens"]
    return {"choices": [{"message": message}], "usage": usage}


def read_anthropic_stream(response, receive):
    parts = []
    usage = {}
    for line in response.iter_lines():
        if not line.startswith("data:"):
            continue
        frame = json.loads(line[5:])
        kind = frame["type"]
        if kind == "error":
            raise ValueError("Claude 流返回错误")
        if kind == "message_start":
            usage.update(frame["message"].get("usage") or {})
        elif kind == "message_delta":
            usage.update(frame.get("usage") or {})
        elif kind in {"content_block_start", "content_block_delta"}:
            block = frame.get("content_block") or frame.get("delta") or {}
            if block["type"] == "tool_use":
                raise ValueError("交付阶段不能请求工具")
            if block["type"] in {"text", "text_delta"} and (text := block.get("text")):
                receive(text)
                parts.append(text)
        elif kind == "message_stop":
            return anthropic_reply({"content": [{"type": "text", "text": "".join(parts)}], "usage": usage})
    raise ValueError("Claude 流中断")


def provider_headers(config):
    secret = decrypt(config.get("secret", ""))
    if config.get("provider") == "anthropic":
        headers = {"anthropic-version": "2023-06-01"}
        if secret:
            headers["x-api-key"] = secret
        return headers
    return {"Authorization": "Bearer " + secret} if secret else {}


def provider(config, payload, timeout):
    headers = provider_headers(config)
    name = config.get("provider")
    url = provider_url(config)
    receive = STREAM.get() if config.get("streaming", True) else None
    structured = None
    if name == "anthropic":
        structured = payload.get("response_format", {}).get("json_schema")
        payload = anthropic_request(payload)
        if payload.get("tools"):
            receive = None
        stream_options = {}
        parse_stream = read_anthropic_stream
    else:
        if name == "deepseek":
            # Tool turns use the platform's saved messages without provider reasoning state.
            payload = {**payload, "thinking": {"type": "disabled"}}
        if name == "qwen" and payload.get("response_format"):
            payload = {**payload, "enable_thinking": False}
        stream_options = {"stream_options": {"include_usage": True}}
        parse_stream = read_stream

    with httpx.Client(timeout=timeout, trust_env=False) as client:
        if receive:
            with client.stream(
                "POST", url, headers=headers, json={**payload, "stream": True, **stream_options}
            ) as response:
                response.raise_for_status()
                if "text/event-stream" in response.headers.get("content-type", ""):
                    return parse_stream(response, receive)
                response.read()
                reply = read_reply(response, name == "anthropic")
        else:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            reply = read_reply(response, name == "anthropic")
    return anthropic_reply(reply, structured) if name == "anthropic" else reply
