"""Translate a schema-bound text response into a single SDK tool proposal."""

import json

from jsonschema import Draft202012Validator
from referencing import Registry


def contract_for(definitions, required):
    options = []
    for item in definitions:
        fn = item["function"]
        if not required or fn["name"] == required:
            options.append(
                {
                    "type": "object",
                    "properties": {"name": {"const": fn["name"]}, "arguments": fn["parameters"]},
                    "required": ["name", "arguments"],
                    "additionalProperties": False,
                }
            )
    if not required:
        options.append(
            {
                "type": "object",
                "properties": {"answer": {"type": "string"}},
                "required": ["answer"],
                "additionalProperties": False,
            }
        )
    return options[0] if len(options) == 1 else {"oneOf": options}


def decode(message, contract, call_id):
    if message.get("tool_calls"):
        raise ValueError("文本连接返回了未请求的函数调用")
    proposal = json.loads(message["content"])
    if not Draft202012Validator(contract, registry=Registry()).is_valid(proposal):
        raise ValueError("文本工具建议不符合已授权步骤")
    if "answer" in proposal:
        return {"content": proposal["answer"], "tool_calls": []}
    return {
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "function": {
                    "name": proposal["name"],
                    "arguments": json.dumps(proposal["arguments"], ensure_ascii=False),
                },
            }
        ],
    }
