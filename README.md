# 协作台

通用 AI 团队工作空间。通过网页配置模型连接和员工，建立项目团队，组织会话、共享通讯、任务审批及工作流。平台业务状态保存在 PostgreSQL 中，模型调用由 CrewAI 适配器执行。

## 在这台 Mac 上使用

项目已经装好独立 Python 3.12 和 `.venv`，并准备了本地 Node、PostgreSQL、Redis 兼容服务 Valkey 及可选的 Qwen 模型。运行服务、依赖、模型权重和数据均放在此目录。

```bash
./scripts/workspace.sh start
```

浏览器打开 [本地工作台](http://127.0.0.1:3000) 即可直接进入。

1. 在「设置与模型」测试已有的「本地 Qwen 2.5」连接。也可新增 OpenAI 或 OpenAI 兼容接口，填写模型 ID、Base URL 和由供应商发放的 API Key。
2. 在「AI 员工」新建员工并选择连接。可以让多位员工共用这条连接。添加会话后可对话、上传和引用文件。在某条消息下点击「分享摘录」，可以选择原文片段和项目接收人。
3. 在「项目与团队」建立项目、添加成员、设置负责人及授权。项目通讯和共享知识有各自的入口。
4. 在「任务工作台」指定员工、依赖、附件及想让员工读取的通讯。可追踪步骤和产物，处理终端、网络工具及私有上下文传递审批。
5. 在「工作流」添加、拖动和连接员工、任务、条件、交接节点。节点设置应用到画布后保存，按已保存版本运行。
6. 关闭浏览器后，Worker 会继续执行已入队的任务。停止整套本地服务运行 `./scripts/workspace.sh stop`。

试用模型地址为 `http://127.0.0.1:8088/v1`，模型 ID 为 `Qwen2.5-0.5B-Instruct`。运行 `WORKSPACE_NO_LOCAL_MODEL=1 ./scripts/workspace.sh start` 可以跳过本地模型。Qwen 小模型已用于验证真实调用链，其角色指令和格式遵循能力有限。可以在界面替换或新增实际业务所用模型。

## 新机器安装

本地开发需要 Node 24、UV、Python 3.12 和 PostgreSQL。Redis/Valkey 用于 Celery，如果 `REDIS_URL` 为空，独立 Worker 会直接轮询 PostgreSQL 队列。服务启动脚本优先复用本目录内的运行时。准备 PostgreSQL 后把 `.env.example` 复制为 `.env`，填写数据库连接，再安装锁定依赖。

```bash
./scripts/workspace.sh install
./scripts/workspace.sh start
./scripts/workspace.sh check
```

Docker Desktop 可用于 macOS 和 Windows，Compose 将创建数据库、Redis、迁移、API、Worker、Web 服务和持久化卷。宿主机的 `.venv` 与容器的 Python 环境相互独立。

```bash
docker compose up --build -d
docker compose logs -f worker
docker compose down
```

模型 API 从容器内部访问宿主机时，连接地址要使用 Docker 提供的宿主机地址，例如 `http://host.docker.internal:8088/v1`，并确保模型监听地址可由容器访问。Compose 浏览器入口默认绑定 `127.0.0.1:3000`。Windows Docker Desktop 可直接运行上述 Compose 命令。

当前运行环境是单管理员工作空间。能连接工作台的用户即有管理员权限，Agent 使用服务端的项目及工具授权运行。该版本的部署目标是本地或受控内网；跨组织用户登录、SSO 和公开注册没有接入。

## 结构与数据

| 位置 | 作用 |
| --- | --- |
| `backend/platform_app/api.py`、`project_api.py`、`run_api.py` | FastAPI 接口、角色授权、资源作用域、审批、SSE、工作流版本 |
| `backend/platform_app/db.py`、`backend/migrations` | SQLAlchemy 记录、运行、事件与 Alembic 迁移 |
| `backend/platform_app/worker.py`、`queue.py` | 可恢复队列、运行租约、步骤检查点、工具与模型调度 |
| `backend/platform_app/context.py`、`execution_policy.py` | 授权上下文构建、执行时权限、并发检查与模型额度预留 |
| `backend/platform_app/models.py`、`native.py` | 模型连接测试适配器及 CrewAI 隔离基类。正式任务的模型请求预留、流与结算位于 execution/ |
| `backend/platform_app/memory.py` | CrewAI Memory 的 LanceDB 存储后端、项目及员工分区、PostgreSQL 权威 ACL |
| `backend/platform_app/tools.py` | 工具注册表与扩展协议，受控文件、终端统计、登记的 HTTPS GET |
| `web` | Next.js、React、TypeScript、TanStack Query、React Flow、Tailwind CSS 和 shadcn/ui |
| `scripts`、`tests` | 启停、真实服务验收、备份、PostgreSQL 集成测试 |

通用业务表记录员工、连接、项目、成员、会话、记忆、通讯、发布、工作流和权限证据。运行和追加事件各有独立表，队列、恢复和事件查询使用索引。PostgreSQL 中的任务状态是队列的权威记录，Celery 负责唤醒和调度，即使一次通知丢失，周期任务也会重新领取待处理工作。运行租约过期后可以重新领取，旧 claim 的结果不会覆盖新状态。

- 模型密钥以 Fernet 密文保存在数据库，前端只能读到密钥配置状态。可以在模型设置中替换或清除密钥。
- 运行使用项目、员工、会话和任务范围组装上下文。会话个人区与项目区分别保存。员工通用角色和技能来自员工配置。
- 项目消息与投递状态在数据库同一事务写入。消息重复请求通过项目和 nonce 去重，来源和接收方授权会在消费时重查。
- 长期知识以独立发布记录追踪。来自私有记忆的运行若要自动发出项目通讯或委派，要先获得人工批准。工作流节点由用户显式连接，执行使用节点输入、授权项目知识和所选上游结果。
- 启用「自动保存私有运行结果」后，员工结果只保存到当前员工和当前项目的私有范围。默认使用本地字符向量，若设置 `EMBEDDING_MODEL`、`EMBEDDING_API_KEY`、`EMBEDDING_BASE_URL`，可以启用独立语义服务。更换该配置会建立新分区，索引在查询时重建。有效记录分批建立索引，每次在授权范围内取最多 6 条匹配记忆。员工设置中可另选私有记忆分析模型，分析调用单独计量并受预算限制。
- 模型限额从员工、连接、项目和任务配置中取适用的较小值，限制并发和任务树的调用次数、Token、估算费用。服务报告用量不足时采用本地估算，价格以连接中所填的单位计算。模型请求发出后，暂停或取消会阻止平台应用旧运行的结果；供应商侧仍可能产生用量。
- 网络工具只访问已登记的公开 HTTPS 资源，每次审批，固定已校验的目标 IP，保留 TLS 主机名，禁止重定向。终端现有命令是预定义的文字统计。文件工具只接受授权范围内的 UTF-8 文本，生成的文件存入受管理目录。
- 工作流的 CrewAI Flow 派发就绪节点。每个员工任务经 Worker 领取，由 CrewAI AgentExecutor 生成计划、执行步骤、观察和重规划。恢复使用同一任务 ID，校验检查点与平台回执。PostgreSQL 持久化任务状态、审批和交接，模型用量事件标记执行引擎。画布中的跨员工交接遵循配置的连线。普通项目任务允许模型在成员授权内主动委派。

### API 和日志

生产网页通过同源 `/api` 转发 API。直接查看 FastAPI 文档可打开 [接口文档](http://127.0.0.1:8000/docs)。业务请求可直接访问本机 API。

| 资源 | 主要路径 |
| --- | --- |
| 健康检查、员工和模型 | `/health`、`/agents`、`/models`、`/models/{id}/test` |
| 会话与文件 | `/conversations`、`/conversations/{id}/chat`、`/artifacts/{id}/download` |
| 项目、知识与通讯 | `/projects/{id}/members`、`/projects/{id}/messages`、`/memory`、`/publications` |
| 任务、日志与审批 | `/runs`、`/runs/{id}/events`、`/runs/{id}/stream`、`/runs/{id}/control/{action}` |
| 工作流 | `/workflows`、`/workflows/{id}/versions`、`/workflows/{id}/run` |

后台日志写入 `.runtime`。运行事件支持 `after` / `Last-Event-ID` 游标。模型和项目数据保存在 PostgreSQL。迁移命令如下。

```bash
.venv/bin/alembic -c backend/alembic.ini upgrade head
```

### 备份

停止写入进程，保持 PostgreSQL 运行，随后在项目目录内执行导出。如果使用本机脚本，可以分别停止 `api`、`worker`，在备份后重新启动。压缩包包含业务数据、文件和本地凭证，权限为 0600。向量索引可由业务记录与原 Embedding 配置重建。

```bash
.venv/bin/python scripts/process.py stop api
.venv/bin/python scripts/process.py stop worker
PYTHONPATH=backend .venv/bin/python scripts/backup.py
./scripts/workspace.sh start
```

Compose 可在停止写入服务后用 `docker compose exec -T postgres pg_dump -U workspace -Fc workspace` 导出数据库，并另外备份 `workspace-data` 卷或按生产配置备份密钥。恢复时先在隔离数据库和文件卷还原，保留原 Fernet 密钥和工作区标识，再运行迁移并重建向量索引。恢复脚本要求一个新的数据目录及空 PostgreSQL 数据库。设置 RESTORE_DATABASE_URL 后运行 `PYTHONPATH=backend .venv/bin/python scripts/restore.py 备份文件.tar.gz 新目录`。恢复后使用该数据库和该目录的密钥启动服务。

### 原生 Agent 执行器迁移状态

当前源码中的任务 Worker 使用 CrewAI 1.15.45 的原生 AgentExecutor。普通任务、会话、委派和工作流节点共用模型与工具网关，按持久化检查点恢复。从本次迁移到下一个 API 主版本，创建任务时继续接收旧字段 `execution_mode` 的 `direct` 和 `planned` 两种值并忽略它们。下一主版本计划移除兼容解析。生产切换仍受全量回归验收约束。见 [失败项修复与复测](./deliverables/engine-release/regression-fixes/修复与复测.md) 和 [迁移与回滚说明](./deliverables/engine-release/验收与切换.md)。

### 验证

```bash
./scripts/workspace.sh check
TEST_REAL_MODEL=Qwen2.5-0.5B-Instruct \
TEST_REAL_BASE_URL=http://127.0.0.1:8088/v1 .venv/bin/python -m pytest -q
# 测试网页反向代理应指向独立开发数据库对应的 API
.venv/bin/python scripts/smoke.py --url "$TEST_WEB_URL" --workspace "$TEST_WORKSPACE"
cd web
npm run build -- --webpack
TEST_WEB_URL="$TEST_WEB_URL" TEST_WORKSPACE="$TEST_WORKSPACE" npx playwright test
```

pytest 默认创建独立的 PostgreSQL 批次。浏览器测试要求开发或测试批次中的样例工作区；冒烟脚本会在其中准备本地模型连接并运行双员工交接流程。批次创建、端口配置、清理和本轮结果见 [V2 验收与回退](./deliverables/v2/验收与回退.md)。可通过 `TEST_BROWSER_PATH` 指定浏览器。详细验收结果见 [验收记录](./验收记录.md)。

## 技术来源

界面为自行实现，Coze Studio 和 Cherry Studio 提供交互参考。官方资料如下。

- [CrewAI Memory](https://docs.crewai.com/en/concepts/memory)、[CrewAI 模型配置](https://docs.crewai.com/en/concepts/llms)
- [React Flow 文档](https://reactflow.dev/learn)
- [Coze Studio Apache 2.0 许可证](https://github.com/coze-dev/coze-studio/blob/main/LICENSE-APACHE)
- [Cherry Studio 社区版许可证](https://github.com/CherryHQ/cherry-studio/blob/main/LICENSE)
- [Qwen 模型发布页](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF)、[node-llama-cpp](https://github.com/withcatai/node-llama-cpp)

项目成员的「允许委派的任务类型」支持逗号分隔的类型名，留空允许全部。模型提出委派时，服务端会检查任务类型、接收对象及委派权限。模型、员工、项目和运行均可配置累计调用次数与估算费用上限，0 表示无限额。并发任务在调用模型前预留额度。

在「设置与模型」中为每个连接设置单次上下文窗口和单次输出预留，旧连接默认采用 4096 和 512 Token。内置本地 Qwen 会用加载的 GGUF 分词器和聊天模板计数，并取配置窗口与运行时容量的较小值。其他 OpenAI 兼容接口按 UTF-8 字节估算输入，窗口值应与服务商配置一致。每次请求另留 16 Token 模板余量。

在聊天消息上点击「置顶到上下文」可保留该消息全文，之后可以取消置顶。置顶仅对所属会话生效。窗口紧张时先减少召回记忆，再移除较早对话。系统指令、当前任务、置顶消息和必要交接资料仍会保留；这些内容本身过长时，任务显示超窗原因。任务详情中的 context_window 事件记录计数方式、输入估计、输出上限及裁剪条数。累计任务额度单独结算。

## 工作区与工具

顶部可搜索页面、员工和任务（⌘K 或 Ctrl+K），切换深浅色和显示密度。在左栏选择公司。本地管理员可管理本机登记的公司，浏览器标签页分别保存当前选择。单用户部署继续绑定回环地址。

在工具中心填写 MCP Streamable HTTP 服务地址，发现工具后为具体员工、项目、工具动作和期限授权。需要时可限定任务 ID。审批可以仅用一次，或复用相同参数的已批准动作。工具中心可以撤回授权。公网服务使用 HTTPS。内网 MCP 须由管理员在 API 与 Worker 环境的 `PLATFORM_MCP_URLS` 登记完整地址，使用内网 DNS 名称时同时设置 `PLATFORM_MCP_CIDRS`。HTTP 仅支持显式登记的回环服务。

任务工作台支持列表和状态看板、检查器、文件审阅、排队消息和补充指令。查看 [改造验收](deliverables/upgrade/验收与差距.md)、[官方来源研究](deliverables/upgrade/设计与来源.md) 与 [界面前后对照](deliverables/upgrade/界面对照.html)。

## 员工 Skill 与工具

在「AI 员工」打开员工，复制浏览器地址即可返回该员工。「Skills」支持创建、导入、发布版本和按项目绑定。「工具与 MCP」可连接只读文字统计示例，选择具体动作并授权，再输入文字测试调用。「运行记录 → 能力明细」可查看命中的版本、授权动作、窗口和用量。

项目自带的本地 Qwen 服务支持受约束的原生工具调用。已有模型连接的显式设置优先，其他兼容服务可在「设置与模型」声明原生工具支持及缓存输入单价。本地桌面默认沿用单管理员入口。受管身份网关、回退过程、实测结果和浏览器截图见[专项验收](deliverables/capabilities/验收与回退.md)。


### Worker 恢复与验收

模型回执未知、授权发生变化或检查点与账本不一致时，任务显示「等待人工核实」。MCP 写入结果不明时，Worker 保留原操作 ID。服务须声明 `agent-platform/receipt-resource-v1` 和持久幂等协议，授权须显式允许按键恢复，才能读取 `receipt://operations/{operation_id}`。只读资源返回 JSON，包含 `status=completed`、`operation`、`tool`、`args_digest` 和字符串 `result`。参数摘要使用服务端与平台一致的排序键紧凑 JSON 的 SHA-256。无法核实的任务保留在人工核验状态。

可在任务详情直接点击「继续」。模型回执缺失时，协作台保留原请求的预算记录并重试模型。外部操作结果不明时，协作台按原操作 ID 查询可信回执，核实后继续剩余步骤。

隔离环境的完整测试命令、服务端写入次数和桌面及手机截图见[本轮整改报告](deliverables/final-review/整改报告.md)。
