# 前后端接口与事件契约

Q84、Q86～Q88 已确认。以下是接口设计，尚未启动服务。遵循[数据库契约](database.md)和[工具契约](tools.md)。

## 通用约定

根路径 /api。UTF-8 JSON，字段 snake_case，枚举大写英文，事件名沿用小写点分形式。ID 为 UUID。铁路日期 YYYY-MM-DD，时间戳为带时区的 ISO 8601，业务时区 Asia/Shanghai。金额字段以 _fen 结尾。未知用 null，不能当成零。列表返回 items，空结果为成功的空列表。时间、车站与席别的显示文本不能代替稳定标识。

前端服务层将协议字段转换为 camelCase，页面只依赖同一套类型与服务。原型实现和正式实现共用请求、响应、错误及事件约束。以 FastAPI OpenAPI 校对 REST 类型，以固定事件样例校对 SSE。后续替换数据服务时不改动验收过的页面。

## REST

| 方法与路径（省略 /api） | 请求与结果 |
| --- | --- |
| GET /conversations | 可选 q 搜索，返回会话 ID、标题与更新时间 |
| POST /conversations | 可选 title，创建并返回会话 |
| GET、PATCH、DELETE /conversations/{id} | 取详情、按 title 重命名、删除会话。删除成功返回 204 |
| GET /conversations/{id}/messages | 按顺序返回消息 ID、角色、正文、引用、状态和时间 |
| POST /conversations/{id}/messages | client_message_id、content、source（text 或 voice，为已确认小写值）。返回 202 和 message_id、run_id、status。同 ID 同内容返回原执行，内容不同返回 409 |
| GET /runs/{id} | 返回执行状态、关联消息、最后序号与最终结果引用，供断线核对 |
| GET /runs/{id}/events | 订阅 SSE，支持 Last-Event-ID |
| POST /runs/{id}/cancel | 请求停止，返回当前状态，重复停止不重复执行 |
| GET /trips、GET /trips/{id} | 已保存计划列表或含乘车人、约束、段、区间及 revision 的详情 |
| PATCH /trips/{id} | 提交期望 revision 与修改字段，复用自然语言修改用例；冲突 409，返回最新版本标识 |
| POST /trips/{id}/copy、DELETE /trips/{id} | 复制为独立计划或删除，不改变已有订单 |
| GET /passengers、PATCH /passengers/{id} | 列出模拟乘车人或修改 display_name |
| GET /orders、GET /orders/{id}、GET /orders/{id}/events | 读订单列表、快照及操作历史。禁止绕过对话直接提交模拟交易 |
| GET /knowledge、GET /knowledge/{id} | 按分类或 q 搜索、读取指定版本的知识原文与来源 |
| GET /experiments、GET /experiments/{id} | 查询实验结果与指标，不触发训练 |
| POST /audio/transcriptions | multipart 音频转写为可编辑 text，不自动发送 |
| GET /health | 返回各能力可用状态，不返回凭据或内部路径 |

错误体为 error 对象，含 code、message、retryable、request_id。不存在用 404，版本或幂等冲突用 409，参数非法用 422，依赖不可用用 503。流建立后的错误通过事件表达。错误文案用中文，不向页面暴露异常栈。

## SSE 生命周期

1. 创建执行后立即开始记录事件，订阅可晚于首个事件。event_id 由 run_id 和单调递增的 sequence 构成，写入 SSE 的 id 字段。JSON 包含 event_id、run_id、sequence、type、timestamp、payload。
2. run.started 后，task.started、task.completed、task.failed、task.skipped、task.cancelled 携带 task_id、tool、display_text，失败另附脱敏错误。canvas.updated 携带 plan_id、revision 和当前画布数据。message.delta 携带 message_id 与增量 text；message.completed 携带最终消息 ID 和引用。
3. run.completed、run.failed、run.cancelled 三者恰有一个终态。前端收到终态后关闭订阅，拒绝过期画布与重复序号。网络断开不自动取消任务。
4. 每轮保留有界事件缓冲。重连只补发已接收序号之后的事件。缓冲失效时明确通知客户端重新读取执行状态、消息与当前计划，仍在运行时从一致的快照序号续订。不得再次 POST 原业务消息。后端重启后对未完成执行核对持久化结果，不自动重放写入。
5. W03 实现补充（待用户知悉）：缓冲失效、游标失效或服务端执行状态已被回收时，服务端发送 `resync.required` 事件并关闭本次连接；事件字段为 `event_id`、`run_id`、`sequence`、`type`、`timestamp`、`payload`（`payload` 含 `reason`、`last_sequence`、`status`），具体格式见 [DeepSeek 流式验证记录](deepseek-streaming.md)。客户端应重读 `GET /runs/{id}`（及会话消息）快照，仍在运行时以最后序号作为 `Last-Event-ID` 续订，不再次 POST 原业务消息。该项为 W03 实现补充，尚未获得用户明确确认，特此标明待用户知悉；`resync.required` 协议与迁移 0004 的知识库契约扩展均需在交接时确认。

## 故障与验收

DeepSeek 超时保留输入和已完成结果，凭据异常提示检查配置。铁路查询不可用或额度用尽时须征得同意才切换模拟数据。MacBERT 缺失标明未运行，知识索引缺失时不编造答案。重排失败退回 RRF 并标记降级。显存不足时支持 CPU 的模块可切换并提示。语音失败保留草稿。交易失败依照数据库契约回滚。

用相同样例校验原型与正式服务的成功、空结果、失败、重试、取消和断线恢复。覆盖首次订阅晚到、重复事件、旧版本迟到、缓冲过期及交易已成功但回复丢失。真实模型与模拟输出在实验室明确区分。
