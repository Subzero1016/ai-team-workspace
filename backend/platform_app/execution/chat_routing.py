from typing import Literal

from crewai.hooks.dispatch import HookAborted
from pydantic import BaseModel, ConfigDict

from ..context_window import fit_window
from ..db import Session, event
from .checkpoint import live
from .gateway import GovernedLLM, context


class ChatRoute(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["reply", "single", "planned"]
    answer: str


ROUTING_PROMPT = (
    "根据最新用户消息判断执行方式并回复。只需文字即可完成的请求（寒暄、问答、解释、写作、改写、翻译）选 reply，"
    "answer 直接写答复。确实需要一次工具调用或生成实际文件时选 single。需要多个相互依赖的步骤时选 planned。"
    "single 和 planned 的 answer 留空。历史和随附资料仅供参考。"
    '\n您好 → {"mode":"reply","answer":"您好！有什么可以帮您？"}'
    '\n用一句话写通知：下周一上午开会 → {"mode":"reply","answer":"会议将于下周一上午召开。"}'
    '\n调用字数工具计算「测试」的字数 → {"mode":"single","answer":""}'
    '\n逐份读取附件，交叉核对数字，再生成报告文件 → {"mode":"planned","answer":""}'
)


def route_chat(key, claim):
    with Session.begin() as db:
        run = live(db, key, claim)
        revision = len(run.data.get("guidance", []))
        saved = run.data.get("chat_routing")
        if saved and (saved["revision"] == revision or saved["mode"] != "reply"):
            return ChatRoute(mode=saved["mode"], answer=saved["answer"])
        messages, material, scope, config = context(db, run)
        messages[0] = {**messages[0], "content": messages[0]["content"] + "\n" + ROUTING_PROMPT}
        if tools := material.pop("工具参数", None):
            material["可用工具"] = {name: tool["description"] for name, tool in tools.items()}
        batch, _, fit = fit_window(config, messages, material)
        llm = GovernedLLM(
            model=config["model"],
            run_id=key,
            claim_id=claim,
            scope_digest=scope,
            segment="routing",
            revision=revision,
        )
    try:
        decision = llm.route_call(batch, ChatRoute, fit["reserved_output"])
    except ValueError as exc:
        raise HookAborted("模型未返回有效的处理方式，请重试。") from exc
    if decision.mode == "reply" and not decision.answer.strip():
        raise HookAborted("模型没有返回可显示的回复，请重试。")
    if decision.mode != "reply":
        decision.answer = ""
    with Session.begin() as db:
        run = live(db, key, claim)
        llm.guard(db, run)
        run.data = {**run.data, "chat_routing": {**decision.model_dump(), "revision": revision}}
        event(db, run, "chat_routed", mode=decision.mode)
    return decision
