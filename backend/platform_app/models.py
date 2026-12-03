import os
import time
from dataclasses import dataclass

from .access import decrypt
from .db import DATA

os.environ.setdefault("CREWAI_STORAGE_DIR", str(DATA / "crewai"))
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")


def native_tools_enabled(config):
    if config.get("native_tools") is not None:
        return bool(config["native_tools"])
    return local_provider(config)


def local_provider(config):
    port = os.getenv("LOCAL_MODEL_PORT", "8088")
    return config.get("model") == os.getenv("LOCAL_MODEL_NAME", "Qwen2.5-0.5B-Instruct") and str(
        config.get("base_url", "")
    ).rstrip("/") in {f"http://127.0.0.1:{port}/v1", f"http://localhost:{port}/v1"}


@dataclass
class Completion:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    milliseconds: int


class CrewAIAdapter:
    def complete(self, connection, messages, *, max_tokens, timeout):
        from .native import ConnectionCheckLLM

        started = time.monotonic()
        llm = ConnectionCheckLLM(
            model=connection["model"],
            base_url=connection["base_url"].rstrip("/"),
            api_key=decrypt(connection.get("secret", "")) or "local-provider",
            **(
                {"max_completion_tokens": max_tokens}
                if connection.get("provider") == "openai"
                else {"max_tokens": max_tokens}
            ),
            timeout=timeout,
            max_retries=0,
            stream=False,
        )
        try:
            result = llm.call(messages)
            usage = llm.get_token_usage_summary()
        finally:
            llm.close()
        return Completion(
            str(result),
            usage.prompt_tokens if llm._usage_reported else None,
            usage.completion_tokens if llm._usage_reported else None,
            round((time.monotonic() - started) * 1000),
        )


adapter = CrewAIAdapter()


def public_error(exc):
    status = getattr(exc, "status_code", None)
    if status in (400, 401, 403, 404, 429):
        return f"模型请求被拒绝（HTTP {status}），请检查模型、密钥和额度。"
    return "模型连接失败或超时，请检查供应商地址、模型和网络。"
