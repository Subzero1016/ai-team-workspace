"""Claim-scoped public drafts for the final synthesis of a private conversation."""

import json
import time
from contextvars import ContextVar

from ..db import Session, event
from .checkpoint import digest, live

STREAM = ContextVar("final_text_stream", default=None)


class Draft:
    def __init__(self, llm):
        self.llm = llm
        self.pending = ""
        self.text = ""
        self.last_flush = 0.0

    def receive(self, chunk):
        self.pending += chunk
        if self.pending and (len(self.pending) >= 128 or time.monotonic() - self.last_flush >= 0.2):
            self.flush()

    def flush(self):
        if not self.pending:
            return
        with Session.begin() as db:
            run = live(db, self.llm.run_id, self.llm.claim_id)
            self.llm.guard(db, run)
            if not self.text and run.data.get("draft_claim"):
                event(db, run, "delta_reset", claim=run.claim, conversation=run.conversation)
            event(
                db,
                run,
                "delta",
                claim=run.claim,
                conversation=run.conversation,
                offset=len(self.text),
                text=self.pending,
            )
            self.text += self.pending
            run.data = {**run.data, "draft_claim": run.claim, "draft_digest": digest(self.text)}
        self.pending = ""
        self.last_flush = time.monotonic()


def read_stream(response, receive):
    parts = []
    usage = None
    finished = False
    for line in response.iter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            finished = True
            break
        frame = json.loads(data)
        if "error" in frame:
            raise ValueError("模型流返回错误")
        usage = frame.get("usage") or usage
        for choice in frame.get("choices", []):
            if choice.get("index", 0) != 0:
                continue
            if choice.get("delta", {}).get("tool_calls"):
                raise ValueError("交付阶段不能请求工具")
            if text := choice.get("delta", {}).get("content"):
                receive(text)
                parts.append(text)
    if not finished:
        raise ValueError("模型流中断")
    return {"choices": [{"message": {"content": "".join(parts)}}], "usage": usage or {}}
