# 业务语义解析与大小模型协同实现验证记录（W04 / Issue #11）

本文件记录 `#11`（[T10] 业务语义解析与大小模型协同）的实现范围、接口与数据模型、统一入口接入方式、真实本地 E1 实测结果、自动化测试命令与结果、未测项。默认测试与本地实测均不调用真实 DeepSeek 外部 API、不消耗外部额度。

- 工作分支：`codex/w04-t10`（起点 `bdefb1c76756c14c949809f6d762f2dc9712069d`，基于集成分支 `codex/railmind-integration`）
- 运行环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11.18，`torch==2.11.0+cu128`，`transformers==5.27.1`）
- 真实 E1 产物：主工作树已存在的 `D:\Algorithm Design Course Project\artifacts\models\nlp\e1`（通过 `--model-dir` 指向 `artifacts\models\nlp`，解析器自动发现 `e1/` 子目录；未复制大文件到本票工作树，未修改主工作树）

## 1. 范围、接口与数据模型

### 1.1 范围与边界

- 在既有统一消息入口 `POST /api/conversations/{id}/messages` → `RunManager` 中、回答生成之前增加第二层业务语义解析阶段。
- 不实现 `#22` 对话状态追踪/上下文工程：只输出结构化 `StateUpdate` 列表供后续消费，不写入或覆盖 `conversation_states`（仅在 `RunManager` 中只读读取会话状态版本号供 `revision` 使用）。
- 不实现交易执行、不创建第二套执行器、不自动调用任何交易工具；解析结果 `authorized` 恒为 `false`、`requires_backend_validation` 恒为 `true`。
- `business-semantics.md` 表格实际列出 **23 个**业务意图标识（Issue 正文提到的“24 个”与表格数量不一致，本实现以文档表格为准逐项覆盖）：
  `SEARCH_TRAIN`、`QUERY_TRAIN_DETAIL`、`PLAN_TRIP`、`MODIFY_TRIP`、`COMPARE_OPTIONS`、`RECOMMEND_OPTION`、`SAVE_TRIP`、`LIST_TRIPS`、`LOAD_TRIP`、`RENAME_TRIP`、`COPY_TRIP`、`DELETE_TRIP`、`BOOK_TICKET`、`QUERY_ORDER`、`CHANGE_TICKET`、`REFUND_TICKET`、`ESTIMATE_FEE`、`QUERY_POLICY`、`CONFIRM`、`CANCEL`、`RESUME_TASK`、`GENERAL_CHAT`、`OUT_OF_SCOPE`。
- 业务意图枚举 `BusinessIntent` 与第一层监督标签 `SupervisorIntentLabel`（E1 的 8 类 `INFORM_CONSTRAINT`、`REQUEST_TRAIN`、`REQUEST_PRICE`、`REQUEST_DEPARTURE_TIME`、`REQUEST_ARRIVAL_TIME`、`REQUEST_DURATION`、`GREETING`、`GENERAL`）及 BIO 标签（11 类）完全分离，类型、值与输出字段均独立；不使用业务意图替代监督标签。

### 1.2 新增模块（`backend/app/nlp/`）

| 文件 | 职责 |
| --- | --- |
| `labels.py` | 冻结监督标签常量/版本、`SupervisorIntentLabel`、`BusinessIntent`(23)、实体类型、允许辅助字段列表 |
| `schemas.py` | 全部跨模块/协议 Pydantic 模型，`ConfigDict(extra="forbid")`；输出模型与辅助提议模型分离 |
| `local_model.py` | 已交付 E1 冻结产物离线懒加载与推理适配；缺失/加载失败/超长/推理异常映射为脱敏异常 |
| `geo.py` / `temporal.py` / `amounts.py` / `chinese_numbers.py` | 城市/站（12 城 32 站）、日期与到发时段（Asia/Shanghai）、中文/阿拉伯金额、人数、车型席别、预算归一化 |
| `normalizers.py` | 上述归一化能力的统一导出入口 |
| `intent_rules.py` | 第二层业务意图确定性规则判定 |
| `rule_helpers.py` | `RuleParse`、日期角色、时段合并、必要字段计算、政策主题 |
| `rules.py` | 字段抽取、对象/引用绑定、冲突与缺失收敛（冲突时不产生更新） |
| `assist.py` | DeepSeek 辅助协议、真实 OpenAI 兼容客户端、严格提议校验（额外字段/允许枚举/原文区间回读/原文依据校验） |
| `assist_merge.py` | 校验通过的辅助字段与规则结果合并、冲突复核、缺失字段重算 |
| `service.py` | `SemanticService`：有界并发（默认信号量 2）+ `asyncio.to_thread` 移出事件循环、懒加载、降级标记与结果组装 |
| `context.py` | 将解析结果转换为有界、受控的系统消息语义数据段 |
| `demo.py` | 离线固定样例 CLI（`python -m app.nlp.demo`） |

### 1.3 数据模型（`ParseResult` 关键字段）

- 输入与版本：`raw_text`（用户原话，始终保留）、`session_time`（带 `+08:00` 偏移）、`timezone="Asia/Shanghai"`、`conversation_revision`。
- 业务意图：`business_intents`、`rule_confidence`、`requested_attributes`（如 `PRICE`、`FEE`、`TRAIN` 等，`二等座多少钱` 得到 `["PRICE"]`）。
- 第一层输出：`supervisor.labels`、`probabilities`、`thresholds`、`entities`（类型 `DEPARTURE`/`DESTINATION`/`DATE`/`TRAIN_TYPE`/`SEAT_TYPE`，半开区间）、`input_token_count`。
- 本地模型状态：`local_model.status`（`OK`/`MISSING`/`FAILED`/`OVERLONG`）、`reason`（脱敏原因码，如 `MODEL_NOT_FOUND`、`MODEL_LOAD_FAILED`、`OVERLONG_UTTERANCE`、`INFERENCE_ERROR`）、`device`、`latency_ms`、`artifact_version`。
- 辅助解析状态：`assistant.status`（`NOT_NEEDED`/`APPLIED`/`REJECTED`/`NOT_CONFIGURED`/`UNAVAILABLE`/`TIMEOUT`）、`reason`、`applied_fields`、`rejected_reasons`。
- 规范化更新：`state_updates`（与 `normalized_fields` 同步输出），每项 `StateUpdate` 含：
  - `op`：`SET`/`ADD`/`REMOVE`/`KEEP`/`REFERENCE`（本票实际产生 `SET` 与 `REFERENCE`，其余保留语义）；
  - `field`：`origin`、`destination`、`departure_date`、`return_date`、`departure_time_window`、`arrival_time_window`、`seat_type(s)`、`train_type(s)`、`train_number`、`passenger_count`、`budget`、`requested_attributes`、`target_passenger`、`target_segment`、`order_reference`、`policy_topic`、`fee_action`、`trip_title`、`compare_dates`、`outbound_option`/`return_option`/`options_reference`/`trip_reference` 等；
  - `value`：规范值（`LocationValue{kind:CITY|STATION, city, name, station_code, candidates}`、`BudgetValue{spoken_amount_fen, basis, scope, constraint, per_person_fen, total_fen}`、`TimeWindowValue{after,before,period}`、稳定枚举字符串/整数/列表等）；
  - `raw_text`、`start`、`end`（原话半开区间，若来自原文则满足 `text[start:end] == raw_text`）；
  - `source`（`USER_EXPLICIT`/`CONTEXT`/`SYSTEM_DEFAULT`）、`target{kind: GLOBAL|PLAN|SEGMENT|PASSENGER|ORDER|TICKET|OPTION|PENDING_OPERATION, reference, passenger, segment}`、`revision`、`proposed_by`（`RULE`/`ASSIST`）。
- 缺失与冲突：`missing_fields`（按意图的全部阻塞字段）、`next_question_fields`（仅取首个阻塞字段，体现“按下一步判断必要信息”；可选字段不进入）、`clarification_fields`（可选字段中无法可靠区分者，如未说明每人/合计的预算范围，与阻塞字段分开）、`conflicts[{code, message, fields}]`。
- 结果与授权：`applied`（无冲突为 `true`；有冲突为 `false` 且 `state_updates=[]`、`normalized_fields=[]`、`missing_fields=[]`）、`requires_backend_validation=true`、`authorized=false`、`requires_user_confirmation`（`BOOK_TICKET`/`CHANGE_TICKET`/`REFUND_TICKET` 为 `true`，`CONFIRM`/`ESTIMATE_FEE` 不授予交易授权）、`confirmation_invalidated`（如“确认，不过换成周一”）、`degraded`、`degraded_reasons`。

### 1.4 归一化与冲突规则要点

- 城市/站：基于 `app.railway.catalog` 的 12 城 / 32 站目录。裸城市名解析为 `CITY` 并保留该城所有车站候选（如武汉 → `HKN:汉口`、`WDN:武汉东`、`WHN:武汉`）；带“站”后缀或非城市名的站名解析为 `STATION` 及稳定站码（如汉口 → `HKN`、上海虹桥 → `AOH`、武汉站 → `WHN`）；不自动代选。
- 日期：按会话时间戳与 `Asia/Shanghai` 解释今天/明天/后天/大后天、本周/下周/星期几、周末、月日、年月日、昨天/前天；区分出发/到达（返程）日期。裸月日按会话当年解释，早于会话日为冲突；星期/周末按周一为一周起点，`周末` 解释为不早于会话日的最近周六（周日时下一个周六）。明确的年月日早于会话日、昨天/前天与返程早于去程均产生冲突。
- 到发时段：“九点以后”→ `departure_time_window.after="09:00"`；“12点前到”→ `arrival_time_window.before="12:00"` 且原文保留为“12点前到”；“上午/下午/晚上/早上/凌晨/中午”→ 可比较的起止边界（如下午 12:00–18:00、晚上 18:00–23:59）；未给出的时间不臆造。冲突条件（如“九点以后八点前”）产生 `TIME_WINDOW_CONFLICT`。
- 车型/席别：`高铁→G`、`动车→D`、`城际→C`、`直达特快/直达→Z`、`特快→T`、`快速/普快→K`；`二等座→SECOND_CLASS`、`一等座→FIRST_CLASS`、`商务座→BUSINESS_CLASS`、`软卧/硬卧/硬座/无座` 到 `SeatType`。“二等座多少钱”得到 `seat_type=SECOND_CLASS`、`requested_attributes=["PRICE"]`，业务意图 `SEARCH_TRAIN`，不把席别当作意图或监督标签。
- 人数：支持 1–5，含“两个人/俩人/三人/五位乘客/一家三口/4个人/两大一小”；超出 1–5 或同轮不一致产生冲突，不静默截断。
- 预算：中文/阿拉伯数字金额解析为整数分；区分 `basis`（`PER_PERSON`/`TOTAL`/`UNKNOWN`）、`scope`（`FULL_TRIP`/`PER_SEGMENT`/`UNKNOWN`）、`constraint`（`HARD_CAP`/`PREFERENCE`/`UNKNOWN`）。在两人全程预算下，“两个人一共一千五”→ `spoken_amount_fen=150000, basis=TOTAL, total_fen=150000`（1500 元）；“每人一千五”→ `basis=PER_PERSON, per_person_fen=150000, total_fen=300000`（合计 3000 元）。未明确上限/偏好时 `constraint=UNKNOWN`，不猜测为硬约束。
- 冲突：出发地=目的地、人数越界、日期早于会话日、互斥时段、返程早于去程、无法唯一依附对象（“只改小王的返程”在未指定计划/订单时 `TARGET_AMBIGUOUS`，且仍归属 `MODIFY_TRIP` 而非 `CHANGE_TICKET`）。
- 试算/确认/取消/交易区分：`ESTIMATE_FEE` 与 `REFUND_TICKET`/`CHANGE_TICKET` 分离（“如果退了…要扣多少”“只退小王…要多少钱”只试算）；`CONFIRM` 仅标注确认意图并需后端校验；`CANCEL` 不等于退票；“确认，不过换成周一”不产生 `CONFIRM`，解析为 `MODIFY_TRIP` 且 `confirmation_invalidated=true`；`REFUND_TICKET`/`CHANGE_TICKET` 的按人返程对象落入 `target_passenger`/`target_segment` 更新。

## 2. 本地模型与 DeepSeek 协同实现

- **E1 接入与离线**：`E1LocalNluPredictor` 自动解析 `settings.nlp_model_dir` 或其中的 `e1/` 子目录，严格检查冻结 `labels.json`（`risawoz-train-intent-v1`/`risawoz-train-bio-v1` 与冻结标签顺序）、`thresholds.json`、`metadata.json`（`schema_version="e1-model-artifact-v1"`）；导入 `torch`/`transformers`/`safetensors` 前设置 `HF_HUB_OFFLINE=1`、`TRANSFORMERS_OFFLINE=1`，加载统一使用 `local_files_only=True`、`use_fast=True`、`use_kernels=False`。优先 CUDA，不可用回退 CPU；线程锁保证懒加载安全，`SemanticService` 用信号量（默认 2）限制并发并通过 `asyncio.to_thread` 将阻塞推理与规则解析移出事件循环。
- **模型分数不决定授权/适用范围**：业务意图、字段与冲突由规则/后端判定；E1 输出用于第一层监督结果展示、记录与辅助触发条件参考；`authorized` 恒为 `false`；`model_missing` 时规则仍可解析并明确标记降级。
- **辅助触发**：仅当本地模型 `status=="OK"` 且（监督标签为空、最大意图概率 `< 0.60`、规则置信度 `LOW`、复杂指代如“它/它们/前者/后者/那套/刚才那个/那个方案”、或存在冲突）时，或 `status=="OVERLONG"`（超训练范围）时，才尝试调用辅助解析器；模型 `MISSING`/`FAILED` 不额外发起请求（保持 W03 普通输入单次流式请求契约）。辅助不可用/未配置/超时/非法输出均标记相应 `assistant.status` 与 `degraded=true`，不阻断正常回答。
- **辅助严格校验**（`assist.py` / `assist_merge.py`）：
  - Pydantic `AssistProposal`/`AssistProposalField` 均 `extra="forbid"`，字段名用 `Literal` 白名单，意图用 `BusinessIntent` 枚举；
  - 原始区间回读：`0 <= start < end <= len(text)` 且 `text[start:end] == raw_text`；
  - 原文依据校验：对 `raw_text` 用本地确定性归一化重新解析，要求与 `value` 得到的规范值一致（日期、时间边界、城市/站、席别、车型、人数、车次号、政策主题、乘车人、行程段、费用动作）；未知字段、非法值、不在原文依据的值、与规则既有字段冲突的值均拒绝；
  - 非法 JSON/未知字段/未知意图/区间不符/依据不符/冲突分别产生 `rejected_reasons` 脱敏原因码，状态 `REJECTED`，保留规则本地结果，不写入非法辅助字段。
- **真实 DeepSeek 客户端**：`DeepSeekSemanticAssist` 使用 `AsyncOpenAI` 非流式 `chat.completions.create`（`response_format={"type":"json_object"}`、`max_retries=0`、配置超时），密钥仅后端读取，错误映射为 `NOT_CONFIGURED`/`TIMEOUT`/`UNAVAILABLE` 脱敏状态；仅通过本地 mock OpenAI 兼容 HTTP 服务与受控桩测试，未消耗真实外部额度。该辅助请求与回答生成使用不同的调用入口，不改变 W03 的流式 `/chat/completions` 事件契约。

## 3. 统一消息入口接入

- `backend/app/main.py`：`create_app(settings, database=None, chat_model=None, semantic_service=None)` 新增可选注入；默认用 `SemanticService.from_settings(settings)`；`app.state.semantic_service` 暴露服务实例；`RunManager` 新增 `semantic_service` 参数与 `set_semantic_service()`。
- `backend/app/agent/repository.py`：`load_context` 只读补充当前用户消息 `created_at`（UTC，供按 `Asia/Shanghai` 解释相对日期）与 `ConversationState.revision`（供更新 `revision`），不写入状态表。
- `backend/app/agent/manager.py`：`RunManager._execute` 在 `run.started`/`task.started` 之后、回答流式生成之前等待 `_parse_semantics`：
  - 解析任务与取消事件并发等待；取消时取消解析任务并按 W03 既有取消路径产生唯一 `run.cancelled`；
  - 解析抛出异常（包括测试中受控的爆炸服务）时记录脱敏日志（仅 `run_id` 与异常类名），以 `{"status":"UNAVAILABLE","degraded":true,"reason":"SEMANTIC_PARSE_FAILED",...}` 语义段继续正常回答，不让正常回答崩溃；
  - 将 `build_semantic_context(result)` 附加到 `system` 消息 `SYSTEM_INSTRUCTION` 之后，保留原用户消息内容不变；数据段包含 `business_intents`、`normalized_fields`、`missing_fields`、`next_question_fields`、`clarification_fields`、`conflicts`、`local_model`、`assistant`、`degraded`/`degraded_reasons`、`authorized=false`、`requires_backend_validation=true` 与“不得授权交易/只追问阻塞字段”的指令，最大 8000 字符并带截断兜底；
  - 事件类型、顺序、唯一终态、REST 字段均未改变；既有 W03 取消/恢复/错误/脱敏测试全部继续通过。

## 4. 真实本地 E1 固定样例实测

实际执行命令（工作目录 `backend`，不调用真实 DeepSeek）：

```powershell
C:\Users\33755\anaconda3\envs\railmind\python.exe -m app.nlp.demo `
  --model-dir "D:\Algorithm Design Course Project\artifacts\models\nlp"
```

- 固定会话时间：`2026-12-20T10:00:00+08:00`（固定样例默认值），时区 `Asia/Shanghai`。
- 模型加载设备：`cuda`（本机 NVIDIA GeForce RTX 4060 Laptop GPU，`torch.cuda.is_available()==True`）。
- 首次调用 `二等座多少钱` 的 `latency_ms=26902.742`（包含 `E1LocalNluPredictor` 懒加载 400MB 权重、tokenizer 与首次 CUDA 前向）；其后 9 个样例的 `latency_ms` 约 `20.9–27.8 ms`；10 个样例总耗时 `27144.812 ms`。延迟为本机单进程实测，不同机器/负载会变化。
- 本次固定样例中所有样例 `local_model.status="OK"`、`device="cuda"`、`reason=null`；无模型缺失/加载失败/超长/推理异常。`确认，就按这个办` 与 `从武汉到武汉，明天的车票` 因需要辅助而当前 CLI 未配置辅助解析器，实际输出 `assistant.status="NOT_CONFIGURED"`、`degraded=true`、`degraded_reasons=["ASSIST_NOT_CONFIGURED"]`；其余 8 个样例 `assistant.status="NOT_NEEDED"`、`degraded=false`。未伪造任何分数或耗时。

| # | 原话 | E1 监督意图（实际预测） | 业务意图（第二层） | 关键规范字段 / 缺失 / 冲突 / 降级（实际输出） |
| --- | --- | --- | --- | --- |
| 1 | 二等座多少钱 | `REQUEST_PRICE`（0.9938；实体 `SEAT_TYPE[0:3]="二等座"`） | `SEARCH_TRAIN` | `seat_type=SECOND_CLASS`（raw `二等座` [0,3)→PLAN）、`requested_attributes=["PRICE"]`（raw `多少钱` [3,6)）；`missing_fields=["origin","destination","departure_date"]`、`next_question_fields=["origin"]`；`applied=true, degraded=false` |
| 2 | 明天从汉口到上海虹桥，两个人，二等座，每人一千五 | `INFORM_CONSTRAINT`(0.9994)、`REQUEST_TRAIN`(0.9853) | `PLAN_TRIP` | `origin=STATION 汉口/武汉/HKN`、`destination=STATION 上海虹桥/上海/AOH`、`departure_date=2026-12-21`、`seat_type=SECOND_CLASS`、`passenger_count=2`、`budget{spoken=150000, basis=PER_PERSON, per_person=150000, total=300000, scope=UNKNOWN, constraint=UNKNOWN}`；`missing=[]`、`clarification=["budget_scope"]`、`applied=true, degraded=false` |
| 3 | 帮我规划两个人往返上海的行程，两个人一共一千五 | `INFORM_CONSTRAINT`(0.9841)、`REQUEST_TRAIN`(0.7927) | `PLAN_TRIP` | `destination=CITY 上海`（候选 `AOH:上海虹桥, SHH:上海, SNH:上海南`）、`passenger_count=2`、`budget{spoken=150000, basis=TOTAL, per_person=75000, total=150000, scope=FULL_TRIP, constraint=UNKNOWN}`；`missing=["origin","departure_date"]`、`next=["origin"]`；`applied=true, degraded=false` |
| 4 | 明天从武汉到上海的高铁票有哪些 | `INFORM_CONSTRAINT`(0.9974)、`REQUEST_TRAIN`(0.9963) | `SEARCH_TRAIN` | `origin=CITY 武汉`、`destination=CITY 上海`、`departure_date=2026-12-21`、`train_type=G`（raw `高铁`）、`requested_attributes=["TRAIN"]`；`missing=[]`、`applied=true, degraded=false` |
| 5 | 如果退了小王的返程票要扣多少 | `REQUEST_PRICE`(0.9931) | `ESTIMATE_FEE` | `target_passenger=小王`(PASSENGER)、`target_segment=RETURN`(SEGMENT, raw `返程`)、`fee_action=REFUND`(ORDER, raw `退了`)、`requested_attributes=["FEE"]`；`missing=[]`、`applied=true, degraded=false` |
| 6 | 申请改签小王的返程 | `INFORM_CONSTRAINT`(0.8312)、`REQUEST_TRAIN`(0.9262) | `CHANGE_TICKET` | `target_passenger=小王`、`target_segment=RETURN`；`missing=[]`、`applied=true, degraded=false`（第一层标签与业务意图分离） |
| 7 | 申请退票小王的去程 | `REQUEST_TRAIN`(0.9196) | `REFUND_TICKET` | `target_passenger=小王`、`target_segment=OUTBOUND`(raw `去程`)；`missing=[]`、`applied=true, degraded=false` |
| 8 | 确认，就按这个办 | `[]`（概率最高 `REQUEST_PRICE=0.0701`） | `CONFIRM` | 无字段更新；`authorized=false`；因本地监督无可靠标签触发辅助，但 CLI 未配置辅助 → `assistant.status=NOT_CONFIGURED, degraded=true, ASSIST_NOT_CONFIGURED` |
| 9 | 第一套去程配第三套返程，能带自行车吗 | `INFORM_CONSTRAINT`(0.9995)、`REQUEST_TRAIN`(0.9501) | `MODIFY_TRIP`、`QUERY_POLICY` | `outbound_option=1`(REFERENCE, raw `第一套`)、`return_option=3`(REFERENCE, raw `第三套`)、`policy_topic=BICYCLE`(raw `自行车`, GLOBAL)；未把自行车当作筛选条件；`missing=[]`、`applied=true, degraded=false` |
| 10 | 从武汉到武汉，明天的车票 | `INFORM_CONSTRAINT`(0.9978)、`REQUEST_TRAIN`(0.9979) | `SEARCH_TRAIN` | 实体 `DEPARTURE 武汉`、`DESTINATION 武汉`；冲突 `ORIGIN_DESTINATION_SAME`（“出发地与目的地不能相同”）；`applied=false`、`state_updates=[]`、`missing=[]`、`conflicts=[ORIGIN_DESTINATION_SAME]`；因冲突触发辅助但 CLI 未配置 → `assistant.status=NOT_CONFIGURED, degraded=true` |

说明：CLI 未注入 DeepSeek 辅助解析器（`assist_parser=None`），因此需要辅助的样例明确标记 `NOT_CONFIGURED` 与降级，符合“辅助不可用时明确降级、不伪装成功”；不代表真实本地模型缺失。真实 DeepSeek 辅助路径另由本地 mock OpenAI 兼容服务与受控桩测试覆盖。

## 5. 自动化测试命令与真实结果

工作目录均为 `backend`，使用 `C:\Users\33755\anaconda3\envs\railmind\python.exe`：

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests` | `All checks passed!`（退出码 0） |
| `python -m mypy app` | `Success: no issues found in 68 source files`（退出码 0） |
| `python -m pytest -q` | `234 passed in 206.63s (0:03:26)`（退出码 0；包含既有 W02/W03/铁路/知识库/健康检查测试与新增 58 项语义解析测试） |
| `python -m app.nlp.demo --model-dir "D:\Algorithm Design Course Project\artifacts\models\nlp"` | 退出码 0；10 个固定样例总耗时 `27144.812 ms`，设备 `cuda`，结果见第 4 节 |

新增测试文件与覆盖摘要：

- `backend/tests/test_business_semantics.py`（44 项）：23 个业务意图各固定样例、第一层监督标签与业务意图分离与枚举数量、`二等座多少钱` 席别/票价请求属性/阻塞字段与非阻塞字段、多人往返预算“两个人一共一千五”1500 元与“每人一千五”3000 元及硬上限、城市/站规范值与候选、相对日期（今天/明天/后天/下周/月日/年月日/周末）与 `Asia/Shanghai`、出发/返程日期区分与返程早于去程冲突、到发时段边界及原文保留、车型/席别枚举、中文人数（两人/俩人/一家三口/4个人/五位/越界冲突）、出发地=目的地/日期过去/时段矛盾冲突不写入、`MODIFY_TRIP` 与 `CHANGE_TICKET` 区分及“只改小王的返程”目标歧义、试算/退票/改签/确认/取消区分、“确认，不过换成周一”旧确认失效、更新保留 `raw_text/source/target/revision`、复杂引用不代选及自行车不作筛选条件。
- `backend/tests/test_business_semantics_assist.py`（9 项）：模型目录缺失 `MISSING`/加载失败 `FAILED`/超长 `OVERLONG`/推理异常脱敏、低置信度辅助合法提议合并（区间回读、原文依据、对象与版本）、非法 JSON/未知字段/未知意图/区间不符/无依据值/与既有字段冲突均 `REJECTED` 并保留本地结果、辅助未配置/超时/异常降级、超长与复杂指代触发受控辅助、普通输入不触发辅助、通过本地 mock OpenAI 兼容 HTTP 服务验证真实 `DeepSeekSemanticAssist` 适配器请求体/角色/无密钥泄漏。
- `backend/tests/test_runs_semantics.py`（5 项）：统一入口注入结构化语义上下文且事件序列/REST 契约不变、系统消息含语义数据且用户原文不变、模型缺失在统一入口明确标记且不额外调用、解析异常降级仍正常回答、解析期间取消仍快速唯一 `run.cancelled` 且不调用回答模型、结合本地 mock OpenAI 兼容服务的统一入口辅助解析串联。

## 6. 未测项与后续边界

- **真实 DeepSeek 外部 API 的结构化辅助解析**：本票未消耗真实额度调用外部 API；使用受控桩（覆盖成功/拒绝/超时/异常/未配置）与本机标准库 `http.server` 模拟 OpenAI 兼容端点（走真实 `AsyncOpenAI` 与 `DeepSeekSemanticAssist` 代码）验证了请求格式、角色、禁用明文密钥与响应解析。真实 DeepSeek 服务对 `response_format={"type":"json_object"}`、真实延迟、限流/认证服务端行为以及提示词在真实模型上的效果未实测。
- **真实 E1 产物默认测试**：默认 pytest 不加载 400MB E1 权重（使用小替身/受控桩与坏产物目录快速验证 `MISSING`/`FAILED`）；真实 E1 产物由 `python -m app.nlp.demo` 单独实测（见第 4 节，首次加载热身前耗时较长）。未将真实权重或大产物提交仓库。
- **`#22` 对话状态追踪与上下文工程**：未实现，不合并/覆盖 `conversation_states`、不解析跨轮焦点与候选版本合并；本票只输出供其消费的 `state_updates`/`reference`/缺失/冲突/版本字段。
- **交易执行与工具编排**：未实现任何模拟购票/改签/退票提交、待办确认执行或工具调用；`CONFIRM`/交易意图只是解析结果，`authorized=false`，仍待后续后端校验。
- **E2/E3 上下文增强模型**：不在本票范围，未实现。
- **前端与 `scripts/check.ps1`**：未修改前端页面、交互、截图基准或 `docs/agents/implement-spec.md`，未运行前端构建/Playwright 与 `scripts/check.ps1`；本票改动集中在 `backend/app/nlp/`、统一入口接入与后端测试/文档。
- **真实服务并发压测/显存占用**：`SemanticService` 设有界并发（信号量 2）且推理移出事件循环，但未做多请求并发压测或显存峰值测量；单进程懒加载与串行锁保证安全。
