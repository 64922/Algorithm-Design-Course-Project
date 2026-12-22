<div align="center">
  <h1>RailMind</h1>
  <p>仅在本机 Windows 运行的轨道交通智能客服 Web 应用：旅客在同一个对话里完成查票、行程规划与对比、模拟票务和铁路规则问答，并附带可复现的 NLP / 检索 / 规划算法实验。</p>
  <img src="frontend/tests/baselines/home-1440x900.png" alt="RailMind 浅色中文工作台首页：六条灵感规划路线、12 座城市照片、对话输入与左侧导航" width="720">
</div>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#使用示例">使用示例</a> ·
  <a href="#算法实验">算法实验</a> ·
  <a href="#架构与模块">架构与模块</a> ·
  <a href="#测试与验收">测试与验收</a> ·
  <a href="#文档索引">文档</a>
</p>

## 是什么

RailMind 是一个面向铁路出行场景的本地单人 Web 应用（免登录、仅监听 `127.0.0.1`）。它把对话助手、行程画布、方案对比、我的行程、订单中心、铁路知识中心和 AI 算法实验室放在同一个工作台里：

- **一个对话完成全流程**：查票、规划、方案比较、插问铁路规则、模拟购票 / 改签 / 退票都走同一输入框，无模式选择器；对话与画布共享同一份计划。
- **可解释的行程规划**：支持 1～5 名模拟成人、单程 / 往返 / 多城市（最多 4 段）、直达或最多一次同站换乘，区分硬性条件、出行偏好与全程 / 人均预算；无解时试算放宽条件的最小代价。
- **对话与画布同步**：自然语言修改、条件编辑面板和方案对比工作台修改的是同一计划；显式确认后才执行模拟交易。
- **可信铁路知识问答**：固定收录 12306 等官方页面的人工核验摘录，回答带可回读的条款引用、版本与核验时间；材料不足或无依据时拒答。
- **算法实验室**：只读展示意图与槽位、工具调用 DAG、耗时、Token 用量、检索证据与 E / R / P 实验评估，不记录密钥与模型内部推理。
- **可复现的独立算法实验**：NLP（E0～E3）、铁路知识检索（R0～R3）、行程组合搜索（P0～P2）均有离线测试、固定数据与真实指标记录。

> 本项目为已完成验收的课程项目。模拟票务产生的订单与电子车票均无实际乘车效力；默认自动化检查不调用任何真实付费服务。

<details>
<summary>目录</summary>

- [快速开始](#快速开始)
- [使用示例](#使用示例)
- [算法实验](#算法实验)
- [架构与模块](#架构与模块)
- [测试与验收](#测试与验收)
- [文档索引](#文档索引)
- [FAQ / 故障排查](#faq--故障排查)
- [已知边界与未测项](#已知边界与未测项)
- [致谢与第三方资产](#致谢与第三方资产)
- [参与贡献](#参与贡献)
- [License](#license)

</details>

## 快速开始

### 前置条件

- Windows 本机环境（端到端与视觉回归使用 Edge；项目未验证其他平台）
- Conda，用于按根目录 `environment.yml` 创建独立 `railmind` 环境（Python 3.11）
- Node.js 与 npm（版本未在仓库锁定），用于构建前端
- 可选：`DEEPSEEK_API_KEY`（对话生成）、`RAILWAY_API_KEY`（在线铁路查询）、本地模型权重（见下文说明）

### 安装与启动

在仓库根目录依次执行：

```powershell
conda env create -f environment.yml
conda activate railmind
Copy-Item .env.example .env
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start.ps1
```

`setup.ps1` 会安装锁定 Python 依赖、执行数据库迁移、初始化本地模拟车次与乘车人、导入固定铁路知识、运行启动检查，并执行 `npm ci` 与前端生产构建。

启动成功后 `start.ps1` 会输出并打开浏览器：

```text
RailMind 已启动：http://127.0.0.1:8000（单 Worker，仅监听 127.0.0.1）
```

`setup.ps1` 结束时会输出：

```text
RailMind 初始化完成。运行 scripts\start.ps1 启动本地服务。
```

启动脚本通过 `scripts/health_probe.py` 等待 `/api/health` 就绪；若缺少可选资源，会如实列出未就绪能力，例如：

```text
健康检查通过：DEGRADED；未就绪能力：deepseek, knowledge_index
```

### 配置（`.env`）

复制 `.env.example` 为 `.env` 后按需填写；真实 `.env` 已被 `.gitignore` 排除，密钥仅由后端与本地验证脚本读取。未填写时服务仍可启动，但对应能力会在健康检查中标记为未就绪。

| 变量 | 作用 | 缺省行为 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 服务端调用 DeepSeek 生成对话回答与语义辅助 | 标记 `deepseek` 未就绪 |
| `DEEPSEEK_MODEL` | 模型名，示例为 `deepseek-flash` | 示例默认值 |
| `RAILWAY_API_KEY` / `RAILWAY_JISU_APPKEY` | 极速数据在线铁路查询凭据 | 在线查询不可用，默认使用本地模拟车次数据 |
| `RAILWAY_ALIYUN_APPCODE` | 在线数据源 live 验证专用 | 仅 `verify-live` 使用 |

### 可选能力与本地模型

`artifacts/` 与 `data/raw/`、`data/processed/` 已被 `.gitignore` 排除，**模型权重与实验产物不随仓库提交**。以下能力需要自备本地产物，缺失时不阻塞启动：

- 本地语义模型：`artifacts/models/nlp/`（MacBERT 实验模型，E1～E3）
- 铁路知识索引：在 `backend` 目录执行 `python -m app.rag.build_index`（需本地 `artifacts/models/bge-small-zh-v1.5` 权重），索引写入 `artifacts/indexes/knowledge/`
- 本地语音转写：`artifacts/models/speech/`（faster-whisper）

前端 `dist/` 中还会生成可离线双击体验的原型入口（`RailMind.html` 等），其说明见 [`frontend/README.md`](frontend/README.md)。

## 使用示例

### 双人往返：从规划到模拟购票

在首页或对话框描述需求（例如「两个人从武汉去上海，周五去周日回，预算 1500」），工作台会展示候选方案、费用与理由；在对比工作台组合「第一套去程 + 第二套返程」并采用后，对话与画布保持一致。随后说「按这个方案买往返车票」会进入待确认状态，核对乘车人、车次与金额后输入「确认模拟购票」才生成模拟订单与电子车票。

![RailMind 行程规划工作台：票面、行程段、人数与预算条件](frontend/tests/baselines/planner-C.png)

### 方案对比与组合采用

对比工作台展示多套候选方案的时间带、换乘等待、预算占用与评分理由，支持在文字或画布中锁定去程、替换返程并重新核验；预算不足时会给出最小差额。采用后画布、对话与后续修改同步更新。

![RailMind 方案对比工作台：多套方案时间轴、评分与预算对照](frontend/tests/baselines/compare-C.png)

### 插入知识问答与模拟退改

规划途中可直接插问「学生票核验」或「毕业生呢」，回答沿用主题并给出可点击的条款引用，关闭来源阅读面板后恢复原画布。订单中心支持针对指定乘车人和行程段试算退票费、改签差额，并在明确文字确认后执行模拟退票 / 改签；重复确认不会重复扣减模拟库存。

### 我的行程与算法实验室

「我的行程」支持保存、搜索、重命名、复制、续编、比较与删除计划，以及查看已完成旅行的城市足迹。算法实验室可查看每轮的意图与槽位、任务依赖图、工具状态、时延与 Token 用量（缺失标为未知），以及本地实验产物中的指标与失败案例。

## 算法实验

三组实验均可在 `railmind` 环境离线复现，默认测试不触网、不消耗外部额度。完整配置、失败案例与未测项见各自实验文档。

### NLP：意图与槽位联合解析（E0～E3）

数据来自 RiSAWOZ 火车领域语料（固定划分与标签映射，仅当前轮目标，E1～E3 为 MacBERT 共享编码器联合模型），测试集 379 条样本：

| 组 | 输入策略 | 意图宏 F1 | 集合完全匹配率 | 实体严格 macro F1 | 实体严格 micro F1 | 推理 P95（RTX 4060 fp32） |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| E0 | 当前句字符 TF-IDF + 逻辑回归 + 词典规则（CPU） | 0.9224 | 0.8179 | 0.8482 | 0.8462 | 4.094 ms |
| E1 | MacBERT 当前句 | 0.9402 | 0.8575 | 0.9347 | 0.9328 | 30.410 ms |
| E2 | MacBERT 上一轮系统回复 + 当前句 | 0.9449 | 0.8364 | 0.9204 | 0.9140 | 30.944 ms |
| E3 | MacBERT 预测历史状态摘要 + 当前句 | 0.9526 | 0.8839 | 0.9740 | 0.9723 | 29.616 ms |

复现入口与命令：[`experiments/nlp/README.md`](experiments/nlp/README.md) · 报告：[`docs/nlp-e0-baseline.md`](docs/nlp-e0-baseline.md)、[`docs/nlp-e1-macbert.md`](docs/nlp-e1-macbert.md)、[`docs/nlp-e2-e3-context.md`](docs/nlp-e2-e3-context.md)

### 铁路知识检索（R0～R3）

固定 30 题人工核对题集（24 道有依据 + 6 道无依据）、7 篇官方文档 / 68 个片段，不生成、不训练、不联网：

| 组 | 检索方案 | Recall@5（24 题） | MRR@5 | 必要证据全命中 | 无依据拒答（6 题） |
| --- | --- | ---: | ---: | ---: | ---: |
| R0 | BM25 | 0.9514 | 0.9181 | 23/24 | 2/6 |
| R1 | BGE-small-zh-v1.5 向量 | 0.9236 | 0.9514 | 24/24 | 2/6 |
| R2 | RRF 融合 | 0.9653 | 0.9792 | 23/24 | 2/6 |
| R3 | RRF 前 6 经 BGE-reranker-base 重排 | 0.9653 | 1.0 | 23/24 | 2/6 |

如实保留失败反例（如 R3 无依据 final 拒答 0/3、`CF-01` 漏检、`FU-06` 扩展漏检）。报告见 [`docs/rag-evaluation-experiment.md`](docs/rag-evaluation-experiment.md)。

### 行程组合搜索（P0～P2）

固定 12 场景候选树，`python experiments/planning/cli.py --repeats 50` 实测结果：

| 算法 | 总访问节点 | 加权节点减少（分母 P0） | 可行集一致率 | 最优一致率 | 硬违规 | 平均耗时 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| P0 | 81 | 0 | 1.0 | 1.0 | 0 | 0.5497 |
| P1 | 35 | 0.5679 | 0.5 | 0.9167 | 0 | 0.2016 |
| P2 | 58 | 0.2840 | 1.0 | 1.0 | 0 | 0.4096 |

P2（带约束剪枝 DFS）为生产规划复用算法；P1 贪心失败不证明无解，保留反例场景。报告见 [`docs/planning-search-experiment.md`](docs/planning-search-experiment.md)。

## 架构与模块

**技术栈**：前端 React 19、TypeScript、Vite、Tailwind CSS 4、Radix UI；后端 Python 3.11、FastAPI、Pydantic、SQLAlchemy 2、Alembic、SQLite；经 OpenAI Python SDK 在服务端调用 DeepSeek；前端通过 REST 提交操作、通过 SSE 接收统一编排事件。运行架构为本地模块化单体，详见 [ADR 0007](docs/adr/0007-local-modular-monolith.md)。

**唯一标准执行路径**：`POST /api/conversations/{id}/messages` → `RunManager` → 语义解析 → 只读状态绑定 → 任务图静态校验与调度（`graphlib` + `asyncio`，只读有限并发、写任务串行并复核版本）→ 回答生成 → 持久化与脱敏轨迹。模型只能提出工具建议，后端校验参数、对象归属与版本；模型无直接出票、退款或改签权限，确认轮由后端校验待办并幂等执行。

| 后端模块（`backend/app/`） | 职责 |
| --- | --- |
| `main.py`、`core` | 依赖装配、配置、应用生命周期、启动检查与能力报告 |
| `api` | REST、SSE、参数校验与错误转换 |
| `agent` | 单智能体编排、工具注册与 22 项工具白名单、DAG 调度、进度事件与脱敏轨迹 |
| `conversation` | 会话、业务焦点、指代、分支版本与上下文预算 |
| `nlp` | 本地联合模型推理与业务语义衔接 |
| `railway` | 在线铁路查询、本地模拟查询、来源标识与数据标准化 |
| `planning` | 行程组合、约束剪枝、排序与解释数据 |
| `trips` | 出行计划与乘车区间管理 |
| `ticketing` | 模拟订单、票据、费用试算、确认、事务与幂等 |
| `rag` | 证据检索、融合、重排、充分性判断与引用校验 |
| `speech` | 本地语音转写（默认不保留音频） |
| `laboratory` | 只读展示实验结果与脱敏执行轨迹 |
| `database` | SQLite 连接、会话、迁移与事务基础设施 |

目录结构：`frontend/`（前端与离线原型）、`backend/`（FastAPI 服务与测试）、`experiments/`（离线实验与数据源验证）、`data/knowledge/`（固定铁路知识）、`scripts/`（初始化 / 启动 / 统一检查）。约束细节见 [`docs/architecture.md`](docs/architecture.md) 与 [`docs/orchestration.md`](docs/orchestration.md)。

## 测试与验收

在仓库根目录（`railmind` 环境）运行统一检查：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
```

检查覆盖：

- **后端**：Ruff、mypy（strict）、pytest 与 HTTPX 接口测试
- **离线实验**：实验目录 Ruff，以及 NLP / 铁路数据源 / 规划搜索 / RAG 检索四套 pytest
- **前端**：ESLint、TypeScript、Vitest 单元测试、Vite 生产构建与离线入口副本生成
- **端到端与视觉回归**：23 个 Edge Playwright 脚本，串行运行并逐字节比对既有截图基准

最终验收（2026-12-22，提交 `b619252` 记录）实测：后端 **781 passed**；离线实验 **185 passed**（NLP 127、铁路 31、规划 5、RAG 22）；前端 Vitest **25 个文件 / 116 项通过**；23 个 Edge 脚本全部通过。`-SkipE2E` 会跳过必需的视觉回归并按未完成处理返回非零退出码。完整 53 条故事逐项证据、受控替身说明与未测项见 [`docs/w14-final-acceptance.md`](docs/w14-final-acceptance.md)。

> 完整检查串行执行耗时较长（后端 pytest 约 12 分钟）；日常开发可先跑对应模块测试。

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [`GLOSSARY.md`](GLOSSARY.md) | 领域术语（意图、槽位、出行计划、行程段、模拟票务等） |
| [`docs/design.md`](docs/design.md) | 产品目标、行程与页面范围 |
| [`docs/interaction.md`](docs/interaction.md) | 交互规范与页面元素行为 |
| [`docs/architecture.md`](docs/architecture.md) | 工程规范、模块边界与目录 |
| [`docs/orchestration.md`](docs/orchestration.md) | 唯一执行路径、工具权限、调度与会话记忆 |
| [`docs/api.md`](docs/api.md) | REST、SSE 事件与错误契约 |
| [`docs/database.md`](docs/database.md) | 数据模型、迁移与事务 |
| [`docs/planning.md`](docs/planning.md) | 规划、换乘范围、约束剪枝与推荐规范 |
| [`docs/rag.md`](docs/rag.md) | 铁路知识检索、融合、重排与引用规范 |
| [`docs/nlp-proposal.md`](docs/nlp-proposal.md) | NLP 方案与 E0～E3 设计 |
| [`docs/knowledge-base.md`](docs/knowledge-base.md) | 固定铁路知识清单、切分与核验口径 |
| [`docs/adr/`](docs/adr/) | 7 份架构决策记录（大小模型分工、模拟票务、单一执行路径等） |
| [`frontend/README.md`](frontend/README.md) | 前端离线原型入口、场景说明与图片署名清单 |
| [`experiments/nlp/README.md`](experiments/nlp/README.md) | RiSAWOZ 数据处理、E0～E3 复现命令与产物结构 |
| [`experiments/railway/README.md`](experiments/railway/README.md) | 铁路在线数据源权限、字段、费用与 live 验证 |
| [`docs/railway-data-source-validation.md`](docs/railway-data-source-validation.md) | 铁路数据源验证结论与未测项 |
| [`docs/w14-final-acceptance.md`](docs/w14-final-acceptance.md) | 最终验收、三层测试、实验指标与资源实测 |

## FAQ / 故障排查

<details>
<summary>scripts 提示未找到 railmind 独立 Conda 环境，或 Python 版本不是 3.11</summary>

先执行 `conda env create -f environment.yml` 再 `conda activate railmind`。脚本要求 Python 3.11，也可通过 `RAILMIND_PYTHON` 指向该环境的 `python.exe`。
</details>

<details>
<summary>启动检查通过，但提示「以下可选能力尚未就绪」</summary>

这是设计行为，不阻塞本地启动。健康检查会列出 `deepseek`（缺 `DEEPSEEK_API_KEY`）、`railway_query`（缺铁路凭据，默认走本地模拟数据）、`nlp_model`、`speech`、`knowledge_index`（缺本地权重或索引）。模型权重与索引不随仓库提交；知识索引可在 `backend` 目录执行 `python -m app.rag.build_index` 构建。
</details>

<details>
<summary>启动失败：数据库迁移版本不一致或缺少表 / 索引</summary>

重新运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1`，它会执行迁移、种子初始化、知识导入与启动检查。
</details>

<details>
<summary>start.ps1 提示未找到前端生产构建或前端依赖</summary>

运行 `scripts\setup.ps1`，或在 `frontend` 目录执行 `npm ci` 与 `npm run build`。使用 `-Mode dev` 启动 Vite 开发服务器（`http://127.0.0.1:5173`，代理 `/api` 到 8000）。端到端与视觉回归需要本机 Edge。
</details>

## 已知边界与未测项

- **平台与形态**：仅验证 Windows + Edge 1440×900；仅供本机单人使用，无登录与多用户隔离，不做移动端适配、深色模式或公网部署。
- **模拟票务**：购票、改签、退票与产生的订单 / 电子车票均为课程内模拟，无实际乘车效力；未配置铁路凭据时车次、票价与库存来自本地模拟数据。
- **真实外部服务**：默认自动化检查使用受控模型 / 替身 / 本地模拟数据，不调用真实 DeepSeek、在线铁路 API 或付费服务。极速数据 live 验证仅覆盖 2026-12-20 的 5 条路线；真实 DeepSeek 复杂工具遵循度、阿里云候选接口未实测。
- **语音与模型资源**：真实本机 GPU 转写与 BGE 检索已单独实测；浏览器真实麦克风 + 真实转写模型的完整链路未做人工端到端；E / R / 语音资源测量分别运行，非同时常驻，未做多模型并发显存压测。
- **算法结果**：R3 存在无依据误接受与漏检反例；E2 意图宏 F1 略高于 E1，但集合完全匹配率与实体指标低于 E1。结果均如实记录，未修饰方向。
- **实验产物**：`artifacts/experiments/*`、处理后的 `data/` 与模型权重不入库；README 中的实验数字来自本机真实运行记录，复现需自行准备数据与权重。
- **浏览器端到端范围**：Firefox / Safari、移动端以及操作系统中文输入法人工交互未测；真实在线故障切换由受控测试覆盖。

## 致谢与第三方资产

- **RiSAWOZ 火车领域语料**（CC BY-NC 4.0，仅非商业课程用途）：来源、固定提交与处理改动见 [`experiments/nlp/README.md`](experiments/nlp/README.md) 与 [`docs/dataset-review.md`](docs/dataset-review.md)。
- **城市照片**：来自 Wikimedia Commons，作者、来源与许可逐条记录于 [`frontend/README.md`](frontend/README.md) 与 `frontend/src/assets/cities/photos.json`，随项目分发时请保留署名和许可链接。
- **地图轮廓数据**：阿里云 DataV.GeoAtlas 全国轮廓数据，仅用于本地原型的旅行足迹示意。
- **铁路知识资料**：来自中国铁路 12306 网站、国家铁路局 / 公安部、中国国家铁路集团有限公司公开页面的人工核验摘录，来源 URL、版本与核验时间见 [`docs/knowledge-base.md`](docs/knowledge-base.md)。
- **模型**：实验与推理使用 `hfl/chinese-macbert-base`、`BGE-small-zh-v1.5`、`BGE-reranker-base` 与 `faster-whisper` 系列权重，权重文件不随仓库分发。

## 参与贡献

本项目为课程项目，暂无独立 `CONTRIBUTING.md`；任务与需求通过 GitHub Issues 跟踪，约定见 [`docs/agents/issue-tracker.md`](docs/agents/issue-tracker.md)。

## License

[MIT](LICENSE) © 2026 idiotGu
