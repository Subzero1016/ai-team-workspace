import json
from functools import partial

import httpx
import pytest
from native_fixture import ordinary_response
from platform_app.execution import gateway, provider_transport
from test_platform import client as client
from test_platform import drain, employee, post


@pytest.mark.parametrize(
    ("name", "url"),
    [
        ("anthropic", "https://api.anthropic.com/v1/messages"),
        ("deepseek", "https://api.deepseek.com/chat/completions"),
        ("gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
        ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"),
        ("kimi", "https://api.moonshot.cn/v1/chat/completions"),
    ],
)
def test_save_check_and_run_model(client, monkeypatch, name, url):
    def upstream(request):
        assert str(request.url) == url
        body = json.loads(request.content)
        assert body["model"] == "fixture-model"
        assert body["max_tokens"] >= 64
        if name != "anthropic":
            assert request.headers["authorization"] == "Bearer fixture-key"
        if name == "deepseek":
            assert body["thinking"] == {"type": "disabled"}
        structured = body.get("response_format", {})
        if structured.get("type") == "json_object":
            if name == "qwen":
                assert body["enable_thinking"] is False
            schema = json.loads(body["messages"][-1]["content"].split("：", 1)[1])
            fields = schema["properties"]
            if "steps" in fields:
                key = "native_plan"
            elif "step_completed_successfully" in fields:
                key = "StepObservation"
            else:
                key = "step_ok" if fields["value"]["type"] == "boolean" else "next_step"
            reply = ordinary_response({}, {"response_format": {"json_schema": {"name": key}}}, 0)
            message = reply["choices"][0]["message"]
            value = json.loads(message["content"])
            if "value" in fields:
                value = {"value": value}
            else:
                value = {k: v for k, v in value.items() if k in fields}
            message["content"] = json.dumps(value)
            return httpx.Response(200, json=reply)
        if structured.get("type") == "json_schema":
            return httpx.Response(200, json=ordinary_response({}, body, 0))
        if name == "anthropic":
            assert request.headers["x-api-key"] == "fixture-key"
            assert request.headers["anthropic-version"] == "2023-06-01"
            assert "authorization" not in request.headers
            assert body["messages"][-1]["role"] == "user"
            usage = {"input_tokens": 4, "output_tokens": 2, "cache_read_input_tokens": 3}
            if body.get("tools"):
                tool = body["tools"][0]
                reply = ordinary_response({}, {"response_format": {"json_schema": {"name": tool["name"]}}}, 0)
                value = json.loads(reply["choices"][0]["message"]["content"])
                if "value" in tool["input_schema"]["properties"]:
                    value = {"value": value}
                return httpx.Response(
                    200,
                    json={
                        "content": [{"type": "tool_use", "name": tool["name"], "input": value}],
                        "usage": usage,
                    },
                )
            if body.get("stream"):
                frames = [
                    {"type": "message_start", "message": {"usage": usage}},
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "fixture reply"}},
                    {"type": "message_stop"},
                ]
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    text="".join(f"data: {json.dumps(frame)}\n\n" for frame in frames),
                )
            return httpx.Response(
                200, json={"content": [{"type": "text", "text": "fixture reply"}], "usage": usage}
            )
        usage = {"prompt_tokens": 7, "completion_tokens": 2}
        if body.get("stream"):
            assert body["stream_options"] == {"include_usage": True}
            frame = {"choices": [{"delta": {"content": "fixture reply"}}], "usage": usage}
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                text=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n",
            )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "fixture reply"}}], "usage": usage}
        )

    monkeypatch.setattr(
        provider_transport.httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(upstream))
    )
    monkeypatch.setattr(gateway, "provider", provider_transport.provider)
    model = post(
        client,
        "/models",
        name=name,
        provider=name,
        model="fixture-model",
        api_key="fixture-key",
        context_window=32768,
    )
    assert model["provider"] == name and model["has_key"]
    assert "secret" not in model and "api_key" not in model
    assert client.post(f"/models/{model['id']}/test").json()["reply"] == "fixture reply"

    agent = employee(client, name, model["id"], memory=False)
    conversation = post(client, "/conversations", name=name, agent=agent)
    run = post(
        client, "/runs", agent=agent, conversation=conversation["id"], title="回复", instruction="请回复。"
    )
    outcome = drain(client, [run["id"]])[0]
    assert outcome["status"] == "success", client.get(f"/runs/{run['id']}/events").json()
    assert client.get(f"/conversations/{conversation['id']}/chat").json()[-1]["text"] == "fixture reply"
    events = client.get(f"/runs/{run['id']}/events").json()
    assert any(event["kind"] == "delta" and event["text"] == "fixture reply" for event in events)
    assert any(event["kind"] == "usage" and event["input_tokens"] == 7 for event in events)


def test_claude_tools_and_scalar_contract():
    call = {"id": "toolu_example", "function": {"name": "read", "arguments": '{"file":"note.txt"}'}}
    payload = {
        "model": "fixture",
        "max_tokens": 64,
        "messages": [
            {"role": "system", "content": "Instructions"},
            {"role": "user", "content": "Read the note"},
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call["id"], "content": "Note content"},
        ],
        "tools": [{"function": {"name": "read", "parameters": {"type": "object"}}}],
        "tool_choice": {"type": "function", "function": {"name": "read"}},
    }
    request = provider_transport.anthropic_request(payload)
    assert request["system"].startswith("Instructions\n\n")
    assert request["messages"][1]["content"] == [
        {"type": "tool_use", "id": "toolu_example", "name": "read", "input": {"file": "note.txt"}}
    ]
    assert request["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_example", "content": "Note content"}
    ]
    assert request["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    reply = provider_transport.anthropic_reply({"content": request["messages"][1]["content"]})
    function = reply["choices"][0]["message"]["tool_calls"][0]["function"]
    assert function["name"] == "read"
    assert json.loads(function["arguments"]) == {"file": "note.txt"}

    structured = {"name": "step_ok", "schema": {"type": "boolean"}}
    request = provider_transport.anthropic_request(
        {**payload, "response_format": {"json_schema": structured}}
    )
    assert request["tools"][0]["input_schema"]["properties"]["value"] == {"type": "boolean"}
    reply = provider_transport.anthropic_reply(
        {"content": [{"type": "tool_use", "name": "step_ok", "input": {"value": True}}]}, structured
    )
    assert reply["choices"][0]["message"] == {"content": "true"}


@pytest.mark.parametrize("body", ["wrapped_json", "html", "wrong_json"])
def test_relay_completion_url_and_response_errors(client, monkeypatch, body):
    def upstream(request):
        assert str(request.url) == "https://relay.example/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer fixture-key"
        assert "max_tokens" in json.loads(request.content)
        if body == "wrapped_json":
            return httpx.Response(200, json=json.dumps({"choices": [{"message": {"content": "OK"}}]}))
        if body == "html":
            return httpx.Response(
                200, text="<html>Private relay error page</html>", headers={"Content-Type": "text/html"}
            )
        return httpx.Response(200, json={"message": "wrong API endpoint"})

    monkeypatch.setattr(
        provider_transport.httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(upstream))
    )
    model = post(
        client,
        "/models",
        name="中转站",
        model="fixture",
        provider="compatible",
        base_url="https://relay.example/v1/chat/completions",
        api_key="fixture-key",
    )
    response = client.post(f"/models/{model['id']}/test")
    if body == "wrapped_json":
        assert response.json()["reply"] == "OK"
    else:
        assert response.status_code == 502
        assert response.json()["detail"] == (
            "供应商未返回 Chat Completions 格式，请检查中转站的 API Base URL、模型 ID 和供应商选项。"
        )
