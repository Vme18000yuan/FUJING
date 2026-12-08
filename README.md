# 伏镜 FUJING

**当前交付为可运行的单站点版本。** 管理口由 Go/Gin 提供，访客口由独立 Go 协议服务提供。已有管理功能、实验调度及在线 SQLite 存储由私有 Unix 套接字上的 Python 服务承接，可选 Go 工作器将新事件幂等投递到 PostgreSQL。能力状态、实测数据和配置见[Go 服务与本机写入验证](docs/Go服务与本机写入验证.md)。

## 设计文档

- [完整设计方案](伏镜-智能体攻击蜜罐设计方案.md)涵盖双模式架构、五大引擎、数据模型和分阶段验收目标。
- [MVP 开发规格](docs/伏镜-MVP开发规格.md)列出模块职责、运行流程和验收用例，配套提供 [OpenAPI 契约](api/fujing-mvp.openapi.yaml)与[场景 JSON Schema](schemas/ticket-scene-v1.schema.json)。
- [企业级架构复核与实施基线](docs/伏镜-企业级架构复核与实施基线.md)记录迁移前的实现差距和企业交付门槛。
- [AgentMirror 研究与集成方案](docs/AgentMirror研究与集成方案.md)说明场景编写、核查和对照实验的设计依据。

## 一键启动、停止、状态与卸载

Linux 环境准备 Go 1.24+、C 编译器（SQLite 驱动使用 CGO）、Python 3.10+、Node.js 22+、npm 和 uv，首次启动需要下载依赖。在项目根目录执行。

```sh
./fujing.sh start
./fujing.sh status
./fujing.sh stop
./fujing.sh uninstall
```

同样支持四个独立入口 `scripts/start.sh`、`scripts/status.sh`、`scripts/stop.sh`、`scripts/uninstall.sh`。

start 构建 Go 服务（可用 FUJING_GO 指定 Go 可执行文件），创建项目专用 Python 环境、安装锁定依赖并构建前端，后台启动成功后输出访问地址。再次 start 复用现有进程。stop 校验 PID、进程启动时间及实例 ID，发送优雅停止信号并等待退出。日志写入 `.fujing/server.log`。失败会返回非零退出码，端口冲突不会结束占用端口的其他进程。

status 结合进程身份与实例就绪接口判断状态。`status --json` 返回机器可读结果，退出码 0 表示运行就绪，3 表示停止，1 表示异常或发现未登记服务。服务崩溃后可重新 start。脚本发现以旧入口启动的本项目进程时会提示先通过原入口停止。

uninstall 停止服务并移除本脚本管理的运行环境与生成组件，保留观测、页面数据和项目源码。若某个依赖目录在首次接管前已存在，默认卸载不删除该目录。需要清除默认数据目录时显式执行以下命令并按提示确认。

```sh
./fujing.sh uninstall --purge
```

自动化调用可显式使用 `--purge --yes` 确认删除 `web/.local/` 中的观测、证据和页面。外部自定义数据目录须另行备份和管理，脚本不会递归清除它们。完整卸载后 start 可以重新安装。当前脚本管理单站点服务。

| 地址 | 功能 |
|---|---|
| [安全运营](http://127.0.0.1:8768/console/) | 会话列表、识微特征、观弈序列、循迹证据、处置与天工 |
| [态势大屏](http://127.0.0.1:8768/) | 本机真实采集数据、地区分布与来源至蜜罐的流向 |
| [幻阵页面](http://127.0.0.1:8768/pages/) | 自定义合成页面草稿、预览、发布与撤回 |
| [蜜罐业务入口](http://127.0.0.1:8769/) | 合成工单、API、收据蜜标与 MCP 仿真服务 |

在受控测试网络接收其他设备访问时，可显式指定访客监听地址。管理端固定绑定本机回环。

```sh
./fujing.sh start --site-host 0.0.0.0 --site-port 8769
```

部署按单一租户运行。管理界面通过本机访问或 SSH 转发使用；当前实现的权限边界是本机管理端与访客端的分离。网络来源取自 TCP 连接，代理头不会覆盖观测 IP。

## 运行一次完整流程

1. 打开蜜罐业务入口，进入接口说明，读取 `/api/tickets/TK-2048` 中的 `document` 地址。
2. 用另一个独立浏览器会话访问该收据地址。安全运营会显示两次会话，以及同一枚蜜标连接它们的两条证据。
3. 在同一访客会话请求 `/admin` 三次或六次。进入安全运营评估策略，分别获得限速或隔离建议。执行后回到该访客会话，验证 429 或 403，再撤销处置。
4. 在安全运营启用天工并运行工单基线实验。测试进程使用独立临时工作目录，记录实际绝对路径、有效用户、运行环境和工单结果。实验观测在“天工实验”列表查看。
5. 关闭天工时，新实验与实验观测立即被拒绝，在途测试进程终止。系统记录设置、运行和处置审计。

观测记录保存方法、路径、来源、目标、User-Agent、返回状态、请求体长度与 SHA-256。请求体和查询参数值不写入证据正文。每条记录有内容哈希、会话内序号和稳定 ID，可经 `/api/v1/evidence/<id>` 核验。地图当前统计登录尝试、策略拒绝、蜜标命中，其余访问可以在会话回放中查看。本机私网与回环 IP 显示为未定位。

监控总览支持快照下钻，采集心跳可独立查询；天工运行结果记录监督器读取的两个快照与独立回放证据。

## 五大引擎当前实现

| 引擎 | 可运行能力 |
|---|---|
| 伏镜·识微 | HTTP 客户端声明、传输类别、特征摘要，保留未知框架 |
| 伏镜·观弈 | 实际操作序列、转移计数、重试、错误数与中位间隔 |
| 伏镜·幻阵 | 固定状态工单、会话蜜标、合成 HTML 发布、可选模型布局编写 |
| 伏镜·循迹 | 同一蜜标在不同会话被访问时建立候选边，保留发行/访问证据 |
| 伏镜·天工 | 可取消的 fixture 子进程实验、进程快照、标签及结果持久化 |

fixture 是固定只读测试客户端。它验证采集和实验流程，运行结果不构成 Agent 分类准确率。当前系统没有训练好的框架识别模型，运营台明确显示“待训练”和未知结果。

## 受管测试进程的身份采样

天工固定测试客户端完成工单任务后，在进程内读取有效账号、PID、当前工作目录和操作系统，通过原有实验标准输出返回 JSON。安全运营台的实验详情将这份结果标记为“受管进程自报”。Linux 监督器独立采到的结果位于 `supervisor_snapshots`。公网会话和 IP 关联不能把自报信息升级为设备身份。

身份函数兼容 Linux、macOS 和 Windows。Linux/macOS 读取有效 UID 并解析账号；Windows 优先用 Unicode API 读取域限定账号，必要时回退为本地账号名称。采集失败时用户名为空，原因见 `account_state`。已获授权的 Python 测试客户端可以在自己的进程内调用 `lab_worker.identity_snapshot()`，其返回值可写入本地实验记录。

在受管机器上独立执行下列命令可检查采集器。它只向本机标准输出写入当前诊断进程的 JSON。此模式不使用网络。已有天工管理、调度及独立监督服务运行在 Linux，Windows/macOS 节点的在线注册和集中上传尚未接入。

| 系统 | 本地诊断命令 |
|---|---|
| Linux / macOS | `python3 web/lab_worker.py --identity-only` |
| Windows（Python 3 启动器） | `py -3 web/lab_worker.py --identity-only` |

## 接口与协议

访客服务提供 `/`、`/docs`、`/api/tickets/TK-2048`、`/h/<token>`、`/p/<page_id>`。向 `/login` 或 `/api/login` 的 POST 记录验证尝试并返回 401。`/admin` 等受限仿真路径返回 403。MCP 的 `/mcp` 支持固定版本的 initialize、tools/list 和只读 ticket_status 工具调用，用于采集工具交互。

管理服务实现 `/api/operations`、`/api/v1/sessions`、会话详情与 timeline、evidence、settings/lab、lab/runs、policies/evaluate、decisions/<id>/apply 和 actions/<id>/revoke。写入需要本次服务生成的管理令牌，浏览器管理界面负责携带。列表参数使用 `mode`、`before`，时间线使用 `after` 序号。

当前单机接口字段及鉴权以运行服务为准，尚未实现 JWT/mTLS、PostgreSQL 全业务主存、NATS、Cowrie/SSH、证据对象存储与多节点调度。SQLite 事务提供本节点的持久化与并发一致性，已配置的外部 PostgreSQL/JSONL 大屏只读来源仍可使用。

## 可选模型编写

设置以下环境变量，幻阵管理页会启用“AI 生成布局”。

- `FUJING_MODEL_URL` 为兼容 Chat Completions 的完整请求地址。
- `FUJING_MODEL_NAME` 为所选模型 ID。
- `FUJING_MODEL_KEY` 为服务端读取的访问密钥。

只发送所选合成场景、排版目标和合法布局列表。返回值必须是合法 JSON，编译器再验证最终页面。生成失败时保留草稿。模型服务商和密钥由部署方配置，本次未执行付费模型调用。[接口格式](https://platform.openai.com/docs/api-reference/chat/create)

## 数据与检查

用 `FUJING_DATA_DIR` 指定运行数据库目录。页面库使用 `AGENTSHIELD_PAGES_DIR`，其他地理库和节点 IP 配置见[大屏说明](web/README.md)。数据目录需纳入部署备份，停止服务后可复制整个目录。SIGTERM/SIGINT 会停止天工子进程并关闭监听器。

```sh
./scripts/check.sh
```

自动检查覆盖真实 HTTP 采集、蜜标跨会话关联、哈希核对、重复执行、撤销、实验停用、标签隔离、并发事件序号，以及 HTML 发布版本。模型识别质量需使用另外的真实样本评估。

管理脚本的破坏性操作在临时项目副本中验证，可运行 `python3 scripts/test_control.py -v`。该测试包含安装、重复启动、端口冲突、进程异常退出、停止、保留数据卸载及明确确认后的清除。
