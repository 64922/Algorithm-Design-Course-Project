# W13 · #31 已完成行程与旅行足迹

起点为集成分支提交 `63fda65e452a9e95818de3ecddf074645fe99afc`。从订单列表、详情及同名对话工具读取票据。发车前或发车时已出票的车票，按带时区的出票快照与注入时钟比较，达到到达时刻即显示已完成。全退订单保留已退票状态，有有效票且这些票全完成时订单显示已完成。旧票和退款保留在详情及历史，查询过程中不生成交易事件。改签试算、报价和执行均拒绝已到达的票，在途仍适用已确认的改签规则。沿用数据库版本 `0007_orders_ticketing` 及现有 API 结构。

已保存计划有有效票且关联订单的有效票均完成时归为已结束，只有已购去程完成也满足该规则。草案优先归为规划中，日期已过且无有效票的计划也归为规划中。足迹独立读取订单及票据，以车次、稳定上车站和下车站 ID、规范化发车时刻去重。城市只统计一次，返程及同站换乘的各个唯一区间各计一次，并按区间城市中心直线距离估算里程。

发车后补出的模拟票沿用原出票记录，乘车区间不自动归为已完成。改签确认获得 SQLite 写权限后重新读取注入时钟，按实际办理时点复核到达时刻和报价有效期。订单摘要请求失败时，已保存计划仍可管理，票务状态显示待确认并提供重试。从足迹返回计划时重新读取状态。

| 检查 | 证据 |
| --- | --- |
| 同日跨午夜、时区等价、到达边界、查询工具和列表筛选一致 | `backend/tests/test_w13_completed_orders.py` 注入时钟，比较到达前 1 微秒和恰好到达的同一订单，再读历史评估时点核对票态和快照。删除会话后订单详情保持一致。 |
| 部分退款、全部退款、完成订单聚合 | `backend/tests/test_w10_ticketing_api.py`、`backend/tests/test_w10_ticketing_domain.py`。带已退票的订单在剩余票完成后命中已完成筛选。 |
| 到达后禁止改签与识别晚出票 | `backend/tests/test_w13_completed_orders.py` 覆盖候选、试算、入口即到达和认领时到达，还核对开车后出票、到站后出票、操作历史及已完成订单筛选。 |
| 真实订单与足迹 | `frontend/tests/w13_footprints.py`。Edge 1440×900、减少动效，临时 SQLite 和本地真实后端。固定模拟交易日期，推进同一服务的时钟。验证空足迹、跨日完成后的 3 城、5 次、约 4170 km 和 SVG 高亮。模拟订单摘要返回 503 和 422，验证计划与管理操作可用、恢复后重新分类。重命名、复制和删除后重读订单和足迹，确认仅计划关联解除。 |
| 既有行程体验 | `frontend/tests/trips.py` 原型视觉对比、`frontend/tests/w10_trips.py` 正式行程端到端，以及 `frontend/tests/w10_orders.py` 从计划详情的关联订单跳转到该订单。 |

首轮测试在跨日返程到达前仍读到两张已出票车票。改签守卫首轮测试在到达后仍返回两个候选。前端分类首轮测试将无票过期计划归入已结束。对应实现调整后通过回归。

从仓库根可运行以下命令。Python 使用 `railmind` 环境，Playwright 用本机 Edge 和固定数据，未消耗外部 API 配额。

```powershell
python -m pytest backend/tests/test_w13_completed_orders.py backend/tests/test_w10_ticketing_api.py backend/tests/test_w10_ticketing_domain.py -q
npm --prefix frontend test
npm --prefix frontend run build
python frontend/tests/trips.py
python frontend/tests/w10_trips.py
python frontend/tests/w13_footprints.py
```
