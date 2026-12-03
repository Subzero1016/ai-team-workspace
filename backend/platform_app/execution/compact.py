"""Compact wire representations for tool-free SDK steps in small context windows."""

from contextvars import ContextVar

OBSERVATION = ContextVar("observed_native_result", default=None)


def payload_for(config, authorized, material, phase, step, completed):
    system = authorized[0]["content"]
    schema = None
    if phase == "planning":
        system += "\n请用一句短语写下一步执行计划。"
        name = "next_step"
        schema = {"type": "string", "minLength": 1, "maxLength": 100}
    elif phase == "observation":
        system += "\n检查步骤结果是否满足任务，返回布尔值。"
        result = OBSERVATION.get()
        material = {**material, "本步结果": result}
        name = "step_ok"
        schema = {"type": "boolean"}
    elif step:
        material = {**material, "当前计划步骤": step}
    elif completed:
        material = {**material, "已完成步骤": completed}
        system += "\n根据步骤结果回答当前任务。"
    material = {k: v for k, v in material.items() if v and k != "工具参数"}
    payload = {"model": config["model"]}
    if schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": name, "schema": schema}}
    messages = [{"role": "system", "content": system}, *authorized[1:]]
    return payload, messages, material
