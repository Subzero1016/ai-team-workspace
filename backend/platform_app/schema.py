from typing import Annotated, Literal

from pydantic import BaseModel, Field, HttpUrl, model_validator

from .node_acceptance import OutputContract
from .workflow_rules import Predicate

ID = Field(default="", max_length=32)
Title = Field(min_length=1, max_length=120)
Body = Field(min_length=1, max_length=32000)

MODEL_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "compatible": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "deepseek": "https://api.deepseek.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "kimi": "https://api.moonshot.cn/v1",
}


class Limits(BaseModel):
    total_calls: int = Field(default=0, ge=0, le=1000000000)
    total_cost: float = Field(default=0, ge=0, le=1000000000)
    concurrency: int = Field(default=4, ge=1, le=64)
    max_calls: int = Field(default=16, ge=1, le=100)
    max_tokens: int = Field(default=20000, ge=256, le=250000)
    max_cost: float = Field(default=10, gt=0, le=10000)
    timeout: int = Field(default=600, ge=30, le=7200)


class ModelInput(BaseModel):
    name: str = Title
    provider: Literal["openai", "compatible", "anthropic", "deepseek", "gemini", "qwen", "kimi"] = (
        "compatible"
    )
    model: str = Title
    base_url: HttpUrl = Field(default_factory=lambda data: HttpUrl(MODEL_BASE_URLS[data["provider"]]))
    api_key: str = Field(default="", max_length=4096)
    clear_api_key: bool = False
    native_tools: bool | None = None
    structured_output: Literal["json_schema", "json_object"] = Field(
        default_factory=lambda data: (
            "json_object" if data["provider"] in {"deepseek", "qwen", "kimi"} else "json_schema"
        )
    )
    streaming: bool = True
    context_window: int = Field(default=4096, ge=256, le=4000000)
    output_reserve: int = Field(default=512, ge=64, le=65536)
    input_price: float = Field(default=0, ge=0, le=1000000)
    cached_input_price: float | None = Field(default=None, ge=0, le=1000000)
    output_price: float = Field(default=0, ge=0, le=1000000)
    limits: Limits = Limits()


class AgentInput(BaseModel):
    name: str = Title
    avatar: str = Field(default="", max_length=6)
    role: str = Field(default="AI 助手", min_length=1, max_length=120)
    goal: str = Field(default="", max_length=4000)
    prompt: str = Field(default="", max_length=12000)
    skills: str = Field(default="", max_length=4000)
    boundaries: str = Field(default="", max_length=4000)
    connection: str = ID
    enabled: bool = True
    tools: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(default=[], max_length=64)
    memory: bool = True
    auto_memory: bool = False
    memory_connection: str = ID
    limits: Limits = Limits()


class ProjectInput(BaseModel):
    connection: str = ID
    tool_policy: list[Literal["file.read", "file.write", "terminal.stats", "http.get"]] | None = None
    name: str = Title
    goal: str = Field(default="", max_length=4000)
    leader: str = ID
    max_depth: int = Field(default=3, ge=0, le=5)
    delegate: bool = True
    auto_publish: bool = False
    limits: Limits = Limits()


class MemberInput(BaseModel):
    role: str = Field(default="成员", max_length=120)
    communicate: bool = True
    knowledge: bool = True
    org_knowledge: bool = False
    delegate: bool = True
    delegate_types: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        default=[], max_length=40
    )
    contacts: list[str] | None = Field(default=None, max_length=100)


class ConversationInput(BaseModel):
    name: str = Title
    agent: str = Field(min_length=1, max_length=32)
    project: str = ID


class RunInput(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def accept_legacy_mode(cls, value):
        if isinstance(value, dict) and "execution_mode" in value:
            if value["execution_mode"] not in ("direct", "planned"):
                raise ValueError("已停用执行模式字段，请移除 execution_mode")
            return {key: item for key, item in value.items() if key != "execution_mode"}
        return value

    skill_ids: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(default=[], max_length=3)
    auto_route: bool = False
    queue_turn: bool = False
    priority: Literal["normal", "high", "low"] = "normal"
    task_type: str = Field(default="通用", min_length=1, max_length=80)
    title: str = Title
    instruction: str = Body
    agent: str = ID
    project: str = ID
    conversation: str = ID
    parent: str = ID
    depends: list[str] = Field(default=[], max_length=30)
    attachments: list[str] = Field(default=[], max_length=12)
    messages: list[str] = Field(default=[], max_length=16)
    limits: Limits = Limits()


class MessageInput(BaseModel):
    sender: str = ID
    recipients: list[str] = Field(min_length=1, max_length=32)
    task: str = ID
    channel: str = Field(default="团队", min_length=1, max_length=40)
    mode: Literal["询问", "回复", "委派", "交接", "复核", "退回", "完成", "通知"] = "通知"
    text: str = Body
    attachments: list[str] = Field(default=[], max_length=12)
    nonce: str = Field(min_length=1, max_length=80)


class MemoryInput(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)
    text: str = Body
    agent: str = ID
    project: str = ID


class PublicationInput(BaseModel):
    scope: Literal["project", "organization"]
    project: str = ID
    source_type: Literal["message", "memory", "run", "artifact"]
    source_id: str = Field(min_length=1, max_length=32)
    text: str = Body


class EndpointInput(BaseModel):
    name: str = Title
    url: HttpUrl


class NodeInput(BaseModel):
    condition: Predicate | None = None
    contract: OutputContract = Field(default_factory=OutputContract)
    group: str = Field(default="", max_length=80)
    id: str = Field(min_length=1, max_length=64)
    kind: Literal["agent", "task", "condition", "handoff"]
    label: str = Title
    agent: str = ID
    text: str = Field(default="", max_length=12000)
    x: float = 0
    y: float = 0


class EdgeInput(BaseModel):
    id: str = Field(min_length=1, max_length=140)
    source: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=64)
    branch: Literal["always", "yes", "no"] = "always"


class WorkflowInput(BaseModel):
    name: str = Title
    project: str = ID
    nodes: list[NodeInput] = Field(min_length=1, max_length=50)
    edges: list[EdgeInput] = Field(default=[], max_length=100)


class ChatExcerpt(BaseModel):
    summary: str = Field(default="", max_length=4000)
    attachments: list[str] = Field(default=[], max_length=12)
    message: str = Field(min_length=1, max_length=32)
    project: str = Field(min_length=1, max_length=32)
    recipients: list[str] = Field(min_length=1, max_length=32)
    text: str = Body
    nonce: str = Field(min_length=1, max_length=60)
