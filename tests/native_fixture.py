"""Wire adapter for business-scenario fixtures written against the former completion protocol."""

import json

from crewai.utilities.planning_types import StepObservation


def reply(adapter, config, payload, timeout):
    schema = payload.get("response_format", {}).get("json_schema", {}).get("name")
    if schema == "next_step":
        return response({"content": json.dumps("完成当前任务", ensure_ascii=False)}, 1, 1)
    if schema == "step_ok":
        return response({"content": "true"}, 1, 1)
    if schema == "native_plan":
        step = {
            "step_number": 1,
            "description": "完成用户交办的当前任务并交付结果",
            "depends_on": [],
            "tool_to_use": None,
        }
        return response(
            {"content": json.dumps({"plan": "执行业务任务", "ready": True, "steps": [step]})}, 1, 1
        )
    if schema == "StepObservation":
        return response(
            {"content": StepObservation(step_completed_successfully=True).model_dump_json()}, 1, 1
        )
    offered = {
        d["function"]["description"].split(" ", 1)[0]: d["function"]["name"] for d in payload.get("tools", [])
    }
    from platform_app.execution.streaming import STREAM

    answer = adapter.complete(
        config,
        payload["messages"],
        stream=STREAM.get(),
        max_tokens=payload.get("max_tokens", payload.get("max_completion_tokens")),
        timeout=timeout,
    )
    try:
        proposal = json.loads(answer.text)
    except ValueError:
        proposal = None
    if isinstance(proposal, dict) and proposal.get("action") in {"message", "delegate", "tool"}:
        target = proposal.get("tool") if proposal["action"] == "tool" else proposal["action"]
        args = (
            proposal["args"]
            if proposal["action"] == "tool"
            else {k: v for k, v in proposal.items() if k != "action"}
        )
        message = {
            "content": "",
            "tool_calls": [
                {
                    "type": "function",
                    "id": "fixture-tool",
                    "function": {"name": offered.get(target, target), "arguments": json.dumps(args)},
                }
            ],
        }
    else:
        message = {"content": answer.text}
    return response(message, answer.input_tokens, answer.output_tokens)


def response(message, input_tokens, output_tokens):
    return {
        "choices": [{"message": message}],
        "usage": {"prompt_tokens": input_tokens, "completion_tokens": output_tokens},
    }


def planning_response():
    return response(
        {
            "content": json.dumps(
                {
                    "plan": "核对后交付",
                    "ready": True,
                    "steps": [
                        {
                            "step_number": 1,
                            "description": "核对归档号并返回",
                            "tool_to_use": None,
                            "depends_on": [],
                        }
                    ],
                }
            )
        },
        11,
        5,
    )


def ordinary_response(config, payload, timeout):
    kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
    if kind == "next_step":
        return response({"content": json.dumps("完成当前任务", ensure_ascii=False)}, 11, 5)
    if kind == "step_ok":
        return response({"content": "true"}, 11, 5)
    if kind == "native_plan":
        return planning_response()
    if kind == "StepObservation":
        return response(
            {"content": StepObservation(step_completed_successfully=True).model_dump_json()}, 11, 5
        )
    return response({"content": "H42"}, 11, 5)


def step(number, tool=None, description="核对资料", depends=None):
    return {
        "step_number": number,
        "description": description,
        "tool_to_use": tool,
        "depends_on": depends if depends is not None else ([number - 1] if number > 1 else []),
    }


def native_plan(*steps):
    return response(
        {"content": json.dumps({"ready": True, "plan": "按序完成", "steps": steps}, ensure_ascii=False)},
        11,
        5,
    )


def invoke_tool(name, args):
    return response(
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "fixture-call",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        },
        11,
        5,
    )


def count_words_provider(config, payload, timeout):
    kind = payload.get("response_format", {}).get("json_schema", {}).get("name")
    if kind == "native_plan":
        return native_plan(step(1, "count_words"))
    if payload.get("tool_choice"):
        return invoke_tool("count_words", {"text": "测试"})
    return ordinary_response(config, payload, timeout)
