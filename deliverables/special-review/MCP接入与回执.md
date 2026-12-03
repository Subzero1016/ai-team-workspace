# 第三方 MCP 服务接入与回执核验

## 连接与授权

在「工具中心 → MCP 连接器」登记可访问的 Streamable HTTP 地址，按服务要求配置凭据。重新发现会读取分页工具目录、输入 Schema 和能力声明。连接健康只表示发现成功。到员工详情的「工具与 MCP」选择个人或项目范围、动作、有效期和配额，保存后该员工才能使用该工具。停用动作、撤销授权、过期或 Schema 变化均会限制后续使用。已有标准 MCP 工具可直接按此流程接入。

工具的 `annotations.readOnlyHint: true` 表示服务端声明只读，显式 false 表示可能写入，缺少标注则显示作用未知。平台对可能写入及作用未知的工具均采用高风险审批。工具发现与授权不会试写业务系统。首次集成可使用隔离测试数据核对副作用。

## 可选扩展

以下两个键是平台协议。在 MCP 的 `tools/list` 返回值中，把它们放在对应工具描述的 `_meta` 内。两项均声明后，授权人可以勾选「启用中断后只读回执核验」。员工授权仍须逐个设置。

```json
{
  "name": "append_record",
  "inputSchema": {
    "type": "object",
    "properties": {"value": {"type": "string"}},
    "required": ["value"]
  },
  "annotations": {"readOnlyHint": false},
  "_meta": {
    "agent-platform/durable-replay-v1": true,
    "agent-platform/receipt-resource-v1": true
  }
}
```

收到 `tools/call` 后，从请求的 `params._meta["agent-platform/operation-id"]` 读取平台分配的稳定操作 ID。参数 Schema 无须增加操作 ID 字段。FastMCP 示例使用 `ctx.request_context.meta.model_dump()` 取出该字段。服务端要将操作 ID 绑定到调用方授权范围、动作名和参数摘要。

同一数据库事务中完成实际 INSERT 并登记唯一操作 ID、动作、摘要和结果。重复请求命中相同 ID、动作和摘要时，返回第一次的结果。任一项不匹配便返回工具错误。并发请求用唯一约束及事务串行判定。对原业务记录执行覆盖更新会丢失重复写入的证据。可运行的测试服务使用无去重约束的业务表和独立 INSERT 触发器计数。[测试服务与事务示例](../../tests/test_mcp_write_recovery.py)

## 只读回执

服务端提供资源模板 `receipt://operations/{operation}`。读资源时核实调用方权限并返回单个文本内容，URI 必须精确匹配。下面给出一个已完成回执的形状。替换操作 ID 为收到的实际值，摘要按下方 Python 算法计算。

```json
{
  "operation": "<operation-id>",
  "tool": "append_record",
  "args_digest": "<sha256>",
  "status": "completed",
  "result": "archive-receipt-1"
}
```

```python
import hashlib
import json

encoded_args = json.dumps({"value": "归档"}, sort_keys=True, separators=(",", ":")).encode("utf-8")
args_digest = hashlib.sha256(encoded_args).hexdigest()
```

上述序列化使用 Python 默认的 `ensure_ascii=True`，嵌套对象键也排序。其他语言实现需要与该字节表示一致。数组保持原顺序，参数类型是摘要的一部分。

## 故障行为

| 事件 | 服务端与平台的处理 |
| --- | --- |
| 同一 ID、相同参数再次到达 | 服务端返回原结果。测试断言实际业务 INSERT 仍只有一次。 |
| 同一 ID、参数变化 | 服务端返回工具错误，事务不写入。使用不同参数读取原回执也会被平台拒绝。 |
| 写入已提交，响应丢失 | Worker 恢复原任务。有效授权仍匹配且已启用两项扩展时，只读查询原操作 ID 的回执。核对 URI、动作、摘要、状态及结果后消费原步骤。 |
| 服务超时、回执缺失、回执不匹配或查询再次中断 | 保留账本原状态和调用配额，待核实。平台不会再调用写入动作。 |
| 服务未声明扩展或授权已变更 | 结果未知时暂停。操作员可在任务页依据独立服务端日志或测试库登记证据。 |

人工核验保存操作 ID、证据位置、结论、核验人和时间，重复提交同一记录会返回原证据 ID。人工作出的判断进入审计记录，任务保持暂停，可取消归档。服务端回执有单独的检查和消费路径。连接详情展示服务端声明，授权列表展示在该授权下最近一次实际核对成功的时间。线上自动恢复只使用只读查询，即使远端支持同键重放也不会重发写入。不同工具、端点或授权的实测结论各自独立。

```sh
.venv/bin/python -m pytest -q tests/test_special_review.py::test_remote_contract_conflict_and_replay
.venv/bin/python -m pytest -q -s tests/test_mcp_write_recovery.py
```
