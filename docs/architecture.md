# RailMind 工程规范

Q70～Q79 已确认。本文约束后续实现，目录、命令与检查项为交付要求。运行架构见 [ADR 0007](adr/0007-local-modular-monolith.md)。

Q80～Q88 的实现依据为[数据库与交易](database.md)、[REST 与 SSE](api.md)、[内部工具](tools.md)。表名、权限、事件和错误行为须与这些契约一致。

## 应用边界

- Windows 本机单用户 Web 应用。只监听 127.0.0.1。开发时 Vite 使用 5173 端口并将 API 请求代理到 8000。正式运行由 FastAPI 在 8000 端口提供前端生产构建与 API。前端路由回退不得吞掉 API 错误。
- 前端经 REST 提交消息、画布编辑、停止请求和普通业务操作。后端经 SSE 返回[统一编排事件](orchestration.md)。前端按执行 ID 与顺序号处理事件，拒绝过期更新。连接中断不代表交易失败，重新连接不能重放写入。
- REST、SSE 与工具入参在边界使用 Pydantic 校验。接口模型、领域对象、SQLAlchemy 持久化模型和前端视图模型分开转换。前端和大模型不能直接更改订单、库存或已确认费用。

## 前端

React 19、TypeScript、Vite、Tailwind CSS 4、Radix UI、自定义设计系统。图标使用 Lucide React，动画使用 Motion for React，图表使用 Apache ECharts。按页面需要引入 React Router、Zustand、TanStack Query、react-markdown、remark-gfm 与日期工具。先验证现有图表和 SVG 能否满足依赖图，避免重复引入图形库。

服务端业务数据以接口结果为准。组件只管理输入草稿、面板展开、选中项等交互状态。流式内容按当前执行增量更新，不把模型返回的 HTML 或脚本直接注入页面。五个页面及四种工作台状态遵循[交互规范](interaction.md)。

原型直接在 frontend 中实现，使用可替换的示例数据。验收时记录页面源码路径、视口、测试数据与截图基准。接入真实数据时复用已确认的组件和布局。视觉差异必须核查，不允许仅更新基准让检查通过。

## 后端与依赖方向

Python 3.11、FastAPI、Pydantic、pydantic-settings、Uvicorn、HTTPX、SQLAlchemy 2、Alembic 和 SQLite。选用支持原生 SSE 的 FastAPI 版本。通过 OpenAI Python SDK 在服务端调用 DeepSeek。使用 Python logging，日志不包含密钥、私有推理或完整敏感参数。

| backend/app 下的模块 | 职责与边界 |
| --- | --- |
| main.py、core | 装配依赖、配置、应用生命周期、模型资源管理 |
| api | REST、SSE、参数校验与错误转换，调用应用用例 |
| agent | 单智能体编排、工具注册、参数与依赖校验、执行调度、进度事件 |
| conversation | 会话、业务焦点、指代、摘要与上下文预算 |
| nlp | [本地联合模型](nlp-proposal.md)推理与[业务语义衔接](business-semantics.md) |
| railway | 在线铁路查询、本地模拟查询、来源标识和数据标准化 |
| planning | [行程组合、约束、排序与解释数据](planning.md)，只处理标准化输入 |
| trips | 出行计划与乘车区间的保存、读取和修改 |
| ticketing | 模拟订单、票据、费用试算、确认、事务及幂等 |
| rag | [证据检索、重排和引用](rag.md)，不修改票务数据 |
| speech | 本地语音转写，默认不保留音频 |
| laboratory | 只读展示实验结果及脱敏执行轨迹 |
| database | SQLite 连接、会话与事务基础设施，具体业务表由对应领域维护 |

依赖从接口进入编排或领域用例，再由用例调用算法、存储和外部服务。领域模块不反向调用 agent 或 api。编排器使用 graphlib 与 asyncio 实现统一调度，不引入 LangChain、LangGraph 或第二套智能体流程。网络请求和模型生成不得持有 SQLite 写事务。

## 模型与实验

单 Uvicorn Worker 进程内复用推理实例，MacBERT 优先使用 GPU，BGE 编码与重排、faster-whisper 按显存实测安排设备与按需加载。推理设置有界并发，阻塞式计算移出异步事件循环。记录设备、显存峰值和耗时，不能假定全部模型能同时常驻 GPU。

训练使用 PyTorch、Transformers 和独立 Conda 环境。传统基线使用 scikit-learn，数值计算使用 NumPy。候选依赖包括 seqeval、jieba、rank-bm25、Sentence Transformers。安装前核对 Windows、驱动与二进制库兼容性并锁定验证过的版本。训练与推理复用模型定义、分词和标签映射，实验脚本复用正式检索与规划算法。Web 请求不触发训练。

## 目录与运行

目录按实现需要建立，不创建空模块。

| 路径 | 内容 |
| --- | --- |
| frontend/src | app、components/ui、features、services、styles、assets |
| frontend/src/features | chat、canvas、trips、orders、knowledge、laboratory |
| backend | app、migrations、tests、pyproject.toml |
| experiments | nlp、railway（铁路在线数据源离线验证）、retrieval、planning 离线入口 |
| data | raw、processed、knowledge、railway |
| artifacts | models、indexes、experiments、database |
| scripts | setup.ps1、start.ps1、check.ps1 |
| docs | 设计、验收和架构决策 |

- 根目录 environment.yml 复现 railmind 独立 Conda 环境。使用 conda env create -f environment.yml 创建，conda activate railmind 激活。开发、训练、测试均在该环境中运行 Python。前端通过 frontend/package.json 和 package-lock.json 管理，使用 npm ci 复现。
- setup.ps1 负责初始化依赖与数据库迁移。start.ps1 检查环境、配置、数据库版本、模型及索引，按运行方式启动，健康检查成功后打开浏览器。失败需说明具体问题，不自动购买或下载付费服务。
- .env.example 仅提供 DEEPSEEK_API_KEY、DEEPSEEK_MODEL、RAILWAY_API_KEY 等配置示例，默认模型 deepseek-flash。真实凭据只由后端读取。排除 .env、运行日志、本地数据库、原始语料、模型权重和生成产物。

## 统一验收

check.ps1 汇总前端 ESLint、TypeScript、Vitest、Vite 生产构建，后端 Ruff、mypy、pytest 与 HTTPX 接口测试，以及 Playwright 端到端和视觉回归。任一必需检查失败应返回非零状态，未执行项明确列出。使用固定数据与可控时间验证布局、流式消息、中断、重复确认和过期结果。默认检查不消耗外部 API 配额。E0～E3、R0～R3、P0～P2 离线实验单独记录配置与结果。
