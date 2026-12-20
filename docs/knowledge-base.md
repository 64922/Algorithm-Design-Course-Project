# 官方铁路知识库与分类阅读（W03 / Issue #18）

本票建立官方铁路资料人工核验后的固定清单、条款/问答切分、幂等版本导入、只读 REST 接口与铁路知识分类阅读闭环。固定资料随仓库提交于 `data/knowledge/`，运行时不联网抓取、不调用外部 API。完整范围内仍只读展示知识，不修改票务数据，也不扩大模拟办理范围。

- 分支：`codex/w03-t18`（起点 `451b6f0`，集成分支 `codex/railmind-integration`）
- 迁移：`0004_knowledge_base`（衔接 `0003_simulated_railway`）
- 后端代码：`backend/app/rag/{models,schema,importer,import_knowledge,service,dto,errors}.py`、`backend/app/api/knowledge.py`
- 前端代码：`frontend/src/studio/Knowledge.tsx`、`frontend/src/studio/studio.css`、`frontend/src/services/knowledge.ts`
- 固定资料：`data/knowledge/catalog.json` 与 `data/knowledge/documents/*.json`
- 测试：`backend/tests/test_knowledge_{database,import,cli,api}.py`、`frontend/src/services/knowledge.test.ts`、`frontend/tests/knowledge.py`

## 1. 官方清单（六类固定顺序）

分类顺序固定为：`购票服务`、`退票与改签`、`优惠与特殊票种`、`行李与物品`、`进站与乘车`、`特殊运输情况`。清单保存于 `data/knowledge/catalog.json`，六个分类与全部文档（含未启用条目）均在清单中；清单中声明的 `schema_version` 为 `1`。

| 分类 | 文档标题 | 发布机构 | 版本 | 生效日期 | 失效日期 | 核验日期 | 片段数 | 来源 URL |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 购票服务 | 车票的种类 | 中国铁路12306网站 | `2026-12-20` | 未标注（`null`） | 未标注（`null`） | `2026-12-20` | 7 | https://kyfw.12306.cn/otn/gonggao/ticketType.html |
| 退票与改签 | 售票窗口退票 | 中国铁路12306网站 | `2026-12-20` | 未标注（`null`） | 未标注（`null`） | `2026-12-20` | 6 | https://kyfw.12306.cn/otn/gonggao/windowRefund.html |
| 退票与改签 | 改签 | 中国铁路12306网站 | `2026-12-20` | 未标注（`null`） | 未标注（`null`） | `2026-12-20` | 11 | https://kyfw.12306.cn/otn/gonggao/windowEndorse.html |
| 优惠与特殊票种 | 学生 | 中国铁路12306网站 | `2026-12-20` | 未标注（`null`） | 未标注（`null`） | `2026-12-20` | 17 | https://kyfw.12306.cn/otn/gonggao/student.html |
| 行李与物品 | 随身携带品 | 中国铁路12306网站 | `2026-12-20` | 未标注（`null`） | 未标注（`null`） | `2026-12-20` | 6 | https://kyfw.12306.cn/otn/gonggao/luggage.html |
| 行李与物品 | 铁路旅客禁止、限制携带和托运物品目录 | 国家铁路局、公安部 | `国家铁路局公安部公告第1号` | `2022-07-01` | 未标注（`null`） | 未核验（`null`） | 0 | https://www.nra.gov.cn/xxgk/gkml/ztjg/gfzd/gfxw/202205/t20220527_326566.shtml |
| 进站与乘车 | 进出站 | 中国铁路12306网站 | `2026-12-20` | 未标注（`null`） | 未标注（`null`） | `2026-12-20` | 5 | https://kyfw.12306.cn/otn/gonggao/enterAndExit.html |
| 特殊运输情况 | 铁路旅客运输规程 | 中国国家铁路集团有限公司 | `2026-06-01` | `2026-06-01` | 未标注（`null`） | `2026-12-20` | 16 | https://kyfw.12306.cn/otn/gonggao/saleTicketMeans.html |

清单要点：

- 12306 常见问题页面未标明发布或更新时间，`effective_at`、`expires_at` 保持 `null`，不得编造；`version` 记录为本次人工核验快照的内容版本 `2026-12-20`（并非页面宣称的发布日期），API 与前端对未知日期明示“未标注/未知”。
- 七个已核验文档 `verified_at` 均为 `2026-12-20`，`enabled=true`，`unavailable_reason=null`。
- 《铁路旅客禁止、限制携带和托运物品目录》公告仅记录清单元数据：`publisher=国家铁路局、公安部`、`version=国家铁路局公安部公告第1号`、`effective_at=2022-07-01`、`expires_at=null`、`verified_at=null`、`enabled=false`，`unavailable_reason=尚未完成人工核验，公告附件与现行效力待确认，暂不启用`，`file=null`。其正文/附件未导入为可用证据，API 与页面绝不返回其片段。
- 固定资料来自 2026-12-20 人工核验的官方页面纯文本快照；仓库只提交整理后的固定 JSON，测试不访问网络。

## 2. 资料结构与切分

`data/knowledge/catalog.json` 保存六类顺序、全部文档元数据与片段文件相对路径；`data/knowledge/documents/*.json` 保存对应文档的有序 `chunks`。

- 文档字段：`id`（清单内可读标识）、`category`、`source_url`、`title`、`publisher`、`scope`、`version`、`effective_at`、`expires_at`、`verified_at`、`keywords`、`enabled`、`unavailable_reason`、`file`。未知日期显式写 `null`；`enabled=true` 必须有 `verified_at`、`file` 且不得填写 `unavailable_reason`；`enabled=false` 必须填写 `unavailable_reason` 且不得提供任何正文片段。
- 片段字段：`key`（文档内稳定键）、`position`（从 1 开始、文档内唯一）、`parent_key`（可空）、`section`（标题/章节路径）、`location`（原文位置，如“问答 3（原文段落 1-5）”“第五十条（一）（原文段落 2）”）、`content`（原文）、`related_keys`（同文档交叉引用键）、`table`（可选表格结构）。
- 问答切分：每个编号问答一个 chunk，保留问题与全部回答段落。列举项保留引导句并在同一 chunk 内保留全部子项（如“哪些情况不办理退票？”及 4 项、改签规定 6 项、改签费梯次 5 项、违章携带处理 5 项、学生票条件等）。
- 条款切分：`铁路旅客运输规程` 节选第三十三条、第三十五条、第四十五条、第四十六条、第五十条、第五十一条、第五十二条、第五十三条、第九十一条～第九十四条，按原文章节路径与原文位置记录。第五十条拆分为父 chunk（保留引导句与“不收退票费”共同条件/例外）与 4 个子项 chunk，子 chunk 的 `parent_key` 指向父条，导入后 `parent_id` 指向父片段 UUID。
- 交叉引用：导入时把 `related_keys` 解析为 `related_ids`，保存目标片段在**当前文档具体版本**中的 UUID。例如第三十三条引用第五十条；第五十一条、第五十二条分别引用第四十五条与第四十六条；第九十二条引用第五十条；目标 UUID 由包含 `source_url+version` 的文档 ID 派生，因此跨版本不混淆。当前设计只支持同文档同版本内的交叉引用；不存在的引用按文档校验失败处理。
- 表格支持：`table` 为 `{caption?, headers[], units[], rows[][]}`，`units` 与 `headers` 等长（空串表示无单位），每行列数与表头一致；导入时将表头拼接单位（如 `票价比例（%）`）生成 Markdown 表格追加到 `content` 并保存。当前固定官方快照未包含表格，表格保留由固定单元测试资料覆盖（见表头、单位、标题、行数据及错误列数/单位数校验）。

稳定哈希与标识：

- `content_hash` 为规范化 JSON 的 SHA-256：元数据字段按键排序，`keywords` 排序，`chunks` 按 `position` 排序，`related_keys` 去重排序；相同内容即使 JSON 键顺序、片段数组顺序或关键词顺序变化，哈希保持一致，重复导入不新增行、ID 不变、已有片段与引用不被破坏。
- 文档 ID 为 UUIDv5（命名空间由 `railmind:knowledge:v1` 派生）：`document:{source_url}:{version}`；片段 ID 由 `chunk:{document_id}:{position}` 派生，跨重复导入与数据库重建保持稳定。

校验：六类合法且在清单中按固定顺序出现；必填 `source_url`/`title`/`publisher`/`scope`/`version`/`category`/`keywords` 等；`enabled=false` 不得含正文片段；启用文档必须有非空片段；`content` 非空；`key` 与 `position` 文档内唯一；`parent_key` 必须存在且无环；`related_keys` 必须存在且不能自引；片段文件路径必须在资料目录内；表格结构合法。单文档校验失败会报告该文档失败且不写入任何行。

## 3. 数据库与迁移扩展

新增迁移 `backend/migrations/versions/0004_knowledge_base.py`（`down_revision=0003_simulated_railway`），按 `docs/database.md` 契约创建两表，SQLAlchemy 2 模型位于 `backend/app/rag/models.py`，在 `main.py`、`core/startup.py`、`migrations/env.py` 注册；启动检查会校验表、列与索引。

| 表 | 契约字段 | 约束/外键 | 最小扩展字段 |
| --- | --- | --- | --- |
| `knowledge_documents` | `id`、`source_url`、`title`、`publisher`、`scope`、`version`、`effective_at`、`expires_at`、`verified_at` | 主键 `pk_knowledge_documents`；唯一 `uq_knowledge_documents_source_url_version`（`source_url, version`） | `category`、`keywords`（JSON list）、`content_hash`、`enabled`、`unavailable_reason` |
| `knowledge_chunks` | `id`、`document_id`、`parent_id`、`section`、`position`、`content`、`related_ids`（JSON list） | 主键 `pk_knowledge_chunks`；唯一 `uq_knowledge_chunks_document_id_position`（`document_id, position`）；`document_id` 外键指向 `knowledge_documents.id`（`ON DELETE CASCADE`）；`parent_id` 自引用外键指向 `knowledge_chunks.id`（`ON DELETE SET NULL`，可空） | `location` |

### 契约扩展与待用户知悉状态

- 为满足 #18 票面（分类、关键词检索、内容哈希冲突检测、启用/不可用说明、原文位置），在既有 `knowledge_documents`/`knowledge_chunks` 契约字段之外做了最小扩展：文档增加 `category`、`keywords`、`content_hash`、`enabled`、`unavailable_reason`；片段增加 `location`。不改表数量、既有列、唯一约束与级联语义，不添加额外索引（唯一约束与主键已覆盖主要查询）。
- 日期字段统一使用 SQLAlchemy `Date`（存储 `YYYY-MM-DD`），未知为 `NULL`；契约的 UTC 时间约定用于带时刻的时间戳，本票知识日期按业务日期解释，可用性计算使用 `Asia/Shanghai` 当日日期。
- 风险：`keywords`/`related_ids` 的 JSON 结构由导入边界（Pydantic）与应用层校验，SQLite 表级无 JSON schema CHECK；绕过导入器直接写库可能产生非法结构，读取时可能表现为错误。`category` 合法值也由导入/模型边界校验，数据库未额外加分类 CHECK 以保持迁移最小。
- 该扩展仅记录为实施结果，**尚未获得用户对 `docs/database.md` 契约扩展的明确确认，特此标明待用户知悉**；如用户不同意，应后续评估回退或调整迁移（同时调整导入/API/前端）。

## 4. 导入与 setup 集成

CLI 与服务：`backend/app/rag/importer.py`（编排）与 `backend/app/rag/schema.py`（资料模型、哈希、确定性 ID、切分校验），入口 `backend/app/rag/import_knowledge.py`。

```powershell
# 在 backend 目录
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.rag.import_knowledge
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.rag.import_knowledge --source-dir <资料目录> --database-url sqlite:///<db路径>

# 在仓库根目录（直接运行脚本或作为命名空间模块）
& C:\Users\33755\anaconda3\envs\railmind\python.exe backend\app\rag\import_knowledge.py
& C:\Users\33755\anaconda3\envs\railmind\python.exe -m backend.app.rag.import_knowledge
```

- 默认读取仓库 `data/knowledge` 与配置的 `RAILMIND_DATABASE_URL`；`--source-dir`、`--database-url` 便于测试与临时库。
- 每篇文档独立事务：同 `(source_url, version)` 已存在且哈希一致 → `unchanged`（不写库、不破坏已有片段/ID/引用）；哈希不同 → `conflict`，拒绝覆盖并保留原可用版本与原片段；新 `version` → 插入新文档，旧版本保留供历史读取；校验非法、重复位置、父子/引用缺失、数据库写入失败 → 该文档 `failed` 并回滚，保留原版本。
- 清单整体不可读/分类不合法抛 `KnowledgeImportError` 且不写库；单文档失败继续处理其他文档。输出逐文档状态与汇总；有 `conflict` 或 `failed` 时 CLI 退出码为 1，且不输出异常栈。
- 首次导入固定资料：新增文档 8、片段 68（其中禁限带公告 0 片段）；重复导入：新增 0、已有文档 8、已有片段 68。
- `scripts/setup.ps1` 在迁移与 `app.railway.seed` 之后调用 `python -m app.rag.import_knowledge`，失败则中止；重复运行保持幂等并保留用户已有的会话、模拟库存修改与知识文档修改（`test_scripts.py` 断言知识标题修改在第二次 setup 后仍保留）。

## 5. REST API

服务层 `rag/service.py` 只返回 DTO，`api/knowledge.py` 负责 Pydantic 请求/响应模型与错误映射，注册在 `/api` 路由下；错误体统一为 `{error:{code,message,retryable,request_id}}`，未知 id 与指定版本不存在返回 404 中文错误，无效 UUID 返回 422，消息不暴露异常栈。

- `GET /api/knowledge?category=&q=`
  - 返回 `{items, categories, total}`；`categories` 固定包含六类（`name`、`document_count`、`available_count`），按固定顺序；`items` 每个 `source_url` 只返回一个当前代表版本：优先可用版本（`enabled=true`、`verified_at` 非空且当前 `Asia/Shanghai` 日期在 `[effective_at, expires_at]` 范围内；未知边界不限），否则取最高版本字符串作为不可用说明条目。
  - 条目字段：`id`、`title`、`publisher`、`category`、`scope`、`version`、`source_url`、`effective_at`、`expires_at`、`verified_at`、`keywords`、`available`、`unavailable_reason`；不返回片段原文。
  - `category` 精确筛选；六类之外返回成功的空 `items`/`total=0` 且仍返回六类统计。`q` 在代表文档的标题、关键词、片段章节路径与正文中做中文包含检索；未启用/未核验文档不参与正文命中；无结果返回成功空列表，不补造答案。
- `GET /api/knowledge/{id}?version=`
  - 返回文档元数据、`available`、`unavailable_reason`、`chunks`（`id`、`parent_id`、`section`、`position`、`location`、`content`、`related_ids`，按 `position` 升序）与 `versions`（同 `source_url` 全部历史版本，按版本字符串降序，含 `id`、`version`、`enabled`、`available`、`verified_at`、`effective_at`、`expires_at`、`unavailable_reason`）。
  - `?version=` 按同一 `source_url` 读取指定版本，找不到返回 404“指定版本的知识文档不存在”。
  - 未启用或未核验文档返回 `available=false`、不可用原因与 `chunks=[]`，绝不返回正文；已核验启用但超出有效期的历史版本可回读原文，但 `available=false` 并给出“已失效/尚未生效”等原因。日期字段返回 `YYYY-MM-DD` 或 `null`。

## 6. 前端铁路知识页

- `Knowledge` 依据 `isFormalRuntime()` 分流：`file://` 离线原型继续使用原有 `OfflineKnowledge`（原 7 条示例、`articles`/`matches` 导出、原有 class/布局与 `studio-3.png` 截图基准完全不变，`Lab.tsx` 仍可导入 `articles`/`matches`）；`http/https` 正式运行时使用 `FormalKnowledge` 并调用 `services/knowledge.ts`。
- 新增 `frontend/src/services/knowledge.ts`：集中处理 `/api/knowledge` 与 `/api/knowledge/{id}`、snake_case→camelCase、错误体/网络失败/非法响应，并有 Vitest 单元测试。
- 正式页沿用已验收的 `sx` 组件与布局 class：支持“全部”+固定六类切换、提问/关键词搜索、加载/空结果/错误/重试状态（`role=status`/`role=alert` 与重试按钮）、文档列表与阅读、关键词标签、来源链接与发布机构/适用范围/版本/生效失效核验日期（未知显示“未标注/未核验”）、版本记录切换、关联条款显示以及未核验禁限带公告的不可用说明。仅新增不影响离线页面的 `.sxTags`、`.sxNotice`、`.sxChunk*`、`.sxVersions` 等样式。
- `frontend/tests/knowledge.py` 使用临时 SQLite + 导入固定资料 + 正式 uvicorn 子进程，验证 API 与页面分类、搜索、原文、关键词、历史版本切换、不可用说明、空结果、列表失败重试、1440×900 等视口无横向溢出与离线 `Studio-3.html` 回归。固定官方清单每来源只有一个版本；端到端测试另外向临时库插入一条已过期的历史版本（`2025-06-01`）用于验证历史版本切换与历史原文回读，不修改仓库固定资料。未替换任何既有截图基准。
- 正式知识页新增固定状态截图基准 `frontend/tests/baselines/knowledge-formal-1440x900.png`：1440×900 视口、`reduced_motion=reduce`、等待字体/图片/两帧 RAF，页面固定为“全部”分类、已加载 8 条知识且选中首条《车票的种类》、无加载中占位、滚动在顶部、鼠标移出内容区后截图。`knowledge.py` 参考 `studio.py` 的像素比较方式，对 PNG 字节差异计算平均色差（阈值 `< 0.25`）与明显变化像素数（单通道差 `> 20`，阈值 `< 30`），可捕获明显回归同时容忍 Edge 渐变/圆角合成微小色差；该基准为新增文件，不改动既有基准。

## 7. 实际验证记录

2026-12-20 在 worktree `C:\Users\33755\AppData\Local\Temp\opencode\wt-w03-t18`，railmind Python 3.11.18，执行：

1. `python -m ruff check app tests` → `All checks passed!`
2. `python -m mypy app` → `Success: no issues found in 43 source files`
3. `python -m pytest -q`（backend，含迁移、导入、CLI、REST、setup 脚本与既有回归）→ `151 passed in 182.67s (0:03:02)`
4. `npm run lint` → 通过（无输出错误）
5. `npx tsc --noEmit` → 通过
6. `npm test` → `Test Files  3 passed (3)`，`Tests  13 passed (13)`
7. `npm run build` → `dist/index.html 7,340.63 kB` 构建成功（Vite 仅提示依赖 `"use client"` 指令被忽略）
8. `python frontend/tests/knowledge.py` → `OK: knowledge formal API + UI categories, search, chunks, keywords, versions, unavailable, empty, retry, layout, offline regression`
9. `python frontend/tests/studio.py` → `studio OK`（离线三张截图基准与既有 studio 交互通过，未修改基准）
10. `python frontend/tests/conversations.py` → `OK: conversations formal service, ... unknown id 404`（正式会话回归通过）
11. `test_scripts.py` 内 setup 集成用例通过：首次 setup 后 8 篇知识文档/68 片段；修改学生文档标题后第二次 setup 计数不变且修改保留；迁移、模型、索引检查通过。

### Code-review 修复后复验（2026-12-20，主工作树 `codex/railmind-integration`）

- 在集成主工作树执行 `python frontend/tests/knowledge.py`，生成并连续重复运行正式页截图基准比对：首次生成基准后连续两次运行均输出 `OK: knowledge formal API + UI categories, search, chunks, keywords, versions, unavailable, empty, retry, layout, offline regression`，新增 `knowledge-formal-1440x900.png` 比对稳定通过；既有 `studio-3.png` 等基准未替换，`python frontend/tests/studio.py` 仍输出 `studio OK`。
- 后端全量 `python -m pytest -q` → `176 passed in 219.07s (0:03:39)`；前端 `npm run lint`、`npx tsc --noEmit`、`npm test`（`5 passed (5)`、`29 passed (29)`）、`npm run build` 通过。
- 迁移 0004 的契约扩展字段设计及文档记录仍保持“待用户知悉/确认”状态，见第 3 节；本次 code-review 修复未更改迁移与知识元数据设计。

本票未执行/未测项：

- 未联网重新抓取官方页面或核验国家铁路局公告正文、附件及现行效力；该公告按清单标记未核验并保持不启用，未来需人工核验后另行更新清单版本。
- 未接入 BM25/向量检索、重排、对话编排或聊天引用（后续检索/对话票范围）；本票只提供固定资料导入、版本管理与知识中心只读浏览。
- 固定官方快照中无表格数据，表格表头/单位保留由单元测试固定资料覆盖；跨文档交叉引用未实现（当前固定资料均为同文档引用）。
- 版本排序采用版本字符串降序；当前固定版本均为 ISO 日期或单一公告版本，若未来混用非日期版本号需明确排序/语义规则。
- `scripts/check.ps1` 按票面要求未由本票修改（主代理整合 `frontend/tests/knowledge.py` 与新增检查）；未触碰 #4/#9 范围文件、未关闭 issue。
- 数据库契约扩展字段的状态为“待用户知悉/确认”，见第 3 节。
