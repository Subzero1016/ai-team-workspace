"""Typed, bounded predicates over JSON deliveries."""

import json
import math
from typing import Literal

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Predicate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    op: Literal["and", "or", "exists", "eq", "ne", "lt", "lte", "gt", "gte"]
    path: str = Field(default="", max_length=192)
    value: str | bool | int | float | None = None
    rules: list["Predicate"] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def shape(self):
        group = self.op in {"and", "or"}
        if (
            group != bool(self.rules)
            or group
            and self.path
            or not group
            and (not self.path or any(not p for p in self.path.split(".")))
        ):
            raise ValueError("规则需要字段路径，组合需要非空子条件")
        if len(self.path.split(".")) > 6 or self.depth() > 4 or len(self.model_dump_json()) > 8192:
            raise ValueError("规则超过大小或深度限制")
        if self.op in {"lt", "lte", "gt", "gte"} and type(self.value) not in (float, int):
            raise ValueError("数值比较需要数字")
        return self

    def depth(self):
        return 1 + max((r.depth() for r in self.rules), default=0)

    def matches(self, data):
        if self.rules:
            checks = [r.matches(data) for r in self.rules]
            return all(checks) if self.op == "and" else any(checks)
        current = data
        for key in self.path.split("."):
            if not isinstance(current, dict):
                raise ValueError("字段路径经过非对象：" + self.path)
            if key not in current:
                if self.op == "exists":
                    return False
                raise ValueError("缺少条件字段：" + self.path)
            current = current[key]
        if self.op == "exists":
            return True
        numeric = type(current) in (int, float) and type(self.value) in (int, float)
        if not numeric and type(current) is not type(self.value):
            raise ValueError("条件字段类型不符：" + self.path)
        if self.op == "eq":
            return current == self.value
        if self.op == "ne":
            return current != self.value
        import operator

        return {"lt": operator.lt, "lte": operator.le, "gt": operator.gt, "gte": operator.ge}[self.op](
            current, self.value
        )


def validate_subset(schema, depth=0):
    if not isinstance(schema, dict) or depth > 4 or len(json.dumps(schema)) > 8192:
        raise ValueError("交付 Schema 超过限制")
    allowed = {
        "type",
        "properties",
        "required",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "items",
        "additionalProperties",
        "allOf",
        "anyOf",
        "enum",
    }
    if (
        schema.keys() - allowed
        or "additionalProperties" in schema
        and type(schema["additionalProperties"]) is not bool
    ):
        raise ValueError("不支持的交付 Schema 关键字")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError("交付 Schema 无效") from exc
    for child in [*schema.get("properties", {}).values(), *schema.get("allOf", []), *schema.get("anyOf", [])]:
        validate_subset(child, depth + 1)
    if "items" in schema:
        validate_subset(schema["items"], depth + 1)
    for field in ("minimum", "maximum"):
        if field in schema and not math.isfinite(schema[field]):
            raise ValueError("边界必须为有限数值")
