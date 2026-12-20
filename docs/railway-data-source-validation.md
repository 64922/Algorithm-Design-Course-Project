# 铁路在线数据源验证报告（W01 / Issue #12）

- 验证日期：2026-12-20（北京时间，UTC+8；文档抓取约 01:10–01:23，未认证探测 01:25；极速数据官方已认证 live 验证在用户于本地 `.env` 配置 `RAILWAY_JISU_APPKEY` 后完成）
- 工作树/分支：`codex/railmind-integration`（W01 集成分支；基于起始 SHA `7588a083f327b8ea647fea9df377ac0d1d2128b0`）
- 约束：遵守父规格 #1 与 ADR 0002；铁路 API 预算上限 30 元（3000 分），DeepSeek 另计；不注册账号、不购买/开通任何套餐、不提交凭据、不写入在线库存。凭据仅由用户自行填写在本地已被 git 忽略的 `.env`，验证脚本只输出变量名且输出前断言凭据值未出现。
- 配套文件：`experiments/railway/`（验证模块、CLI、fixtures、测试）与 `experiments/railway/README.md`。

## 0. 结论摘要

1. **极速数据官方已通过已认证 live 验证**：用户自行注册并在本地 `.env` 提供 `RAILWAY_JISU_APPKEY` 后，对 5 条代表路线执行 `verify-live --provider jisuapi_official --all-routes`：最终运行发出 10 次调用（5 条路线 `ticket` + 各首条车次 `line`），全部 `HTTP 200`、`classification=OK`、`verified=true`。真实站码/站名（如汉口 HKN、上海虹桥 AOH、北京南 VNP、杭州东 HGH、广州 GZQ、深圳东 BJQ、成都东 ICW、重庆北 CUW）、有序经停（8～28 站）、分席别票价与余票文本（数字/`无`/`-`）、到发时间与多人同行判定（1/2/3/5 人）均已取得脱敏样本并核对；详见第 4.4 节与 `fixtures/live_verified_jisu_2026-12-20.json`。开发核对阶段另有 6 次调用（首次 5 次 ticket + 1 次结构核对），合计 16 次，均在免费 50 次额度内，未购买付费套餐。
2. **未认证可达性仍可复核**：极速数据官方 3 个文档化地址与阿里云市场 6 个候选商品的主接入地址共 10 个探测目标全部网络可达；未携带凭据时均返回“缺少认证”错误（极速数据为 HTTP 200 + `status=101 APPKEY为空`；阿里云市场为 HTTP 400 + `X-Ca-Error-Code: A400MA`）。该探测仅证明地址可达及错误分类。
3. **仍未验证的部分（明确阻碍）**：用户未提供阿里云市场 AppCode，也未开通任何市场商品，因此 6 个阿里云市场候选的已认证权限、字段、准确性与配额均未实测；仅依据 2026-12-20 公开商品页记录文档声称与费用。聚合数据、怜花数科、聚美智数公开页未展示响应字段；诚数科技余票仅有“有/无/--”无具体张数；网极有经停接口且免费 100 次，但商品很新、免责声明弱且 `/stops` 参数自相矛盾。本次 5 条极速数据样例未遇到跨日车次，跨日 `day` 语义未直接验证；个人实名/限流/SLA 等运营条款未通过接口实测。
4. **文档与费用结论**：静态材料与实测共同确认**极速数据官方**字段最完整、最适合 RailMind 需求（免费 50 次在 30 元预算内；付费计次最低档 750 元超预算，若免费额度耗尽可选阿里云市场同源 `cmapi011240` 2 元/100 次，但仍需验证其网关字段一致性）。
5. **当前运行策略**：在线数据源验证已完成（极速官方可用）；按 W01 白名单，运行时接入与数据源切换属后续 W02 #13，接入前仍使用**本地模拟铁路查询与公开铁路知识**并明确标注来源。在线查询失败或额度不足时按 ADR 0002 先征得用户同意再切换，不把失败当作无票；在线数据只读，不写入在线库存。

## 1. 凭据与预算核查

- 首次探查时（用户提供凭据前）环境变量与 `.env*` 均无铁路凭据，未认证探测不消耗任何账号配额。
- 用户随后自行注册极速数据并在仓库根目录本地 `.env` 填入 `RAILWAY_JISU_APPKEY`、`DEEPSEEK_API_KEY`（`.env` 已被 `.gitignore` 忽略，未提交、未打印值）。CLI 复核 `python experiments/railway/cli.py credential-status` 输出 `present_names: ["RAILWAY_JISU_APPKEY", "DEEPSEEK_API_KEY"]`、`values_exposed: false`。
- 预算是**铁路 API ≤ 30 元**；DeepSeek 费用另计，不在本报告预算核算中。未发生任何支付、订购、注册（由用户自行完成）或在线库存写入；本次极速数据验证共 16 次已认证调用，均使用免费 50 次额度，未购买付费套餐。

## 2. 候选数据源与文档来源（2026-12-20 抓取）

阿里云市场检索页 `https://market.aliyun.com/products/?key=%E7%81%AB%E8%BD%A6%E7%A5%A8&scene=market&k=%E7%81%AB%E8%BD%A6%E7%A5%A8` 显示 33 条结果；排除 OCR 类商品后，本报告覆盖以下 7 个候选（1 个官方站 + 6 个市场商品）：

| 候选 ID | 名称 / 服务商 | 主接入地址与方法 | 认证 | 文档来源 URL |
|---|---|---|---|---|
| `jisuapi_official` | 极速数据 火车查询 / 杭州极速互联科技有限公司 | `api.jisuapi.com/train/station2s`（站站）、`/train/line`（车次经停）、`/train/ticket`（余票）；GET/POST | 查询参数 `appkey` | https://www.jisuapi.com/api/train/ ，https://www.jisuapi.com/vip/ |
| `aliyun_cmapi00071761` | 【聚合数据】12306 火车票查询 / 天聚地合（苏州）科技股份有限公司 | `trainss.market.alicloudapi.com/fapigw/train/query`（GET） | APPCODE 或 AppKey&AppSecret | https://market.aliyun.com/detail/cmapi00071761 |
| `aliyun_cmapi011240` | 【极速数据】火车票查询 / 杭州网尚科技有限公司 | `jisutrain.market.alicloudapi.com/train/ticket`（ANY/GET；页面另有站站/车次标签） | APPCODE 或 AppKey&AppSecret | https://market.aliyun.com/detail/cmapi011240 ，字段参照 https://www.jisuapi.com/api/train/ |
| `aliyun_cmapi00071389` | 火车票查询（怜花数科）/ 杭州怜花科技有限公司 | `lhhcpcx.market.alicloudapi.com/train-query/ticket`（POST，Body 参数） | APPCODE 或 AppKey&AppSecret | https://market.aliyun.com/detail/cmapi00071389 |
| `aliyun_cmapi00071386` | 【聚美智数】火车票查询 / 杭州安那其科技有限公司 | `jmhccx.market.alicloudapi.com/train-query/ticket`（POST，Body 参数） | APPCODE 或 AppKey&AppSecret | https://market.aliyun.com/detail/cmapi00071386 |
| `aliyun_cmapi00073741` | 全国火车票车次时刻余票票价查询服务（诚数科技）/ 贵州诚数科技有限公司 | `hcpcx.market.alicloudapi.com/v3/train_ticket/query`（GET） | APPCODE 或 AppKey&AppSecret | https://market.aliyun.com/detail/cmapi00073741 |
| `aliyun_cmapi00076579` | 火车票查询 API（网极）/ 西安网极网络科技有限公司 | `trainapi.market.alicloudapi.com/stops`（GET；页面另有票价/余票标签） | APPCODE 或 AppKey&AppSecret | https://market.aliyun.com/detail/cmapi00076579 |

> 阿里云市场商品页的“成功响应/失败响应/错误码”部分依赖交互或登录，且详情页多次自动访问后触发验证码；聚合、怜花、聚美的响应字段未在公开页文本中取得，统一标记为未验证。商品页展示的市场信号（上架日期、近 180 天成交、近 7 天响应、近一月 SLA、评分）已摘录到 `experiments/railway/fixtures/candidates.json`。

### 2.1 实际验证：未认证可达性探测（VERIFIED_LIVE，限可达性与缺凭据错误）

命令：`python experiments/railway/cli.py probe-unauthenticated --output experiments/railway/fixtures/live_unauthenticated_probe_2026-12-20.json`（探测时间 `2026-12-20T01:25:49+08:00`）。所有请求**不带** `appkey`/`AppCode`/`Authorization`，结果全部脱敏。

| 探测 ID | 候选 | HTTP | 响应摘要（已脱敏） | 分类 | 耗时 ms |
|---|---|---:|---|---|---:|
| `jisu_station2s_no_auth` | 极速官方 | 200 | `{"status":"101","msg":"APPKEY为空","result":""}` | `AUTH_MISSING` / `101` | 128.4 |
| `jisu_line_no_auth` | 极速官方 | 200 | 同上 | `AUTH_MISSING` / `101` | 128.4 |
| `jisu_ticket_no_auth` | 极速官方 | 200 | 同上 | `AUTH_MISSING` / `101` | 106.2 |
| `jisu_ticket_empty_appkey` | 极速官方 | 200 | 同上（空 `appkey=`，URL 记录为 `appkey=REDACTED`） | `AUTH_MISSING` / `101` | 93.3 |
| `ali_juhe_query_no_auth` | 聚合数据 | 400 | 空 body；`X-Ca-Error-Code: A400MA`；`X-Ca-Error-Message: Need authorization, ... Authorization: APPCODE ... is required` | `AUTH_MISSING` / `A400MA` | 90.1 |
| `ali_jisu_ticket_no_auth` | 极速数据市场 | 400 | 同上 | `AUTH_MISSING` / `A400MA` | 118.7 |
| `ali_lianhua_ticket_no_auth` | 怜花数科 | 400 | 同上 | `AUTH_MISSING` / `A400MA` | 113.1 |
| `ali_jumei_ticket_no_auth` | 聚美智数 | 400 | 同上 | `AUTH_MISSING` / `A400MA` | 100.0 |
| `ali_chengshu_ticket_no_auth` | 诚数科技 | 400 | 同上 | `AUTH_MISSING` / `A400MA` | 105.2 |
| `ali_wangji_stops_no_auth` | 网极 | 400 | 同上 | `AUTH_MISSING` / `A400MA` | 92.6 |

汇总：`total=10`，`reachable=10`，`classification_counts={"AUTH_MISSING":10}`，`paid_quota_consumed=0`。脱敏响应样本见 `fixtures/live_unauthenticated_probe_2026-12-20.json`；示例：

```json
{
  "id": "ali_chengshu_ticket_no_auth",
  "method": "GET",
  "request_url": "https://hcpcx.market.alicloudapi.com/v3/train_ticket/query?start=%E6%AD%A6%E6%B1%89&end=%E4%B8%8A%E6%B5%B7&isHigh=0&date=2026-12-25",
  "request_auth": "none (未认证可达性探测)",
  "reachable": true,
  "http_status": 400,
  "response_headers": {
    "content-type": "application/oct-stream",
    "x-ca-error-message": "Need authorization, `X-Ca-Key` or `Authorization: APPCODE ...` is required",
    "x-ca-error-code": "A400MA"
  },
  "response_body_snippet": "",
  "classification": {"category": "AUTH_MISSING", "retryable": false, "code": "A400MA"}
}
```

## 3. 个人可用性、费用与配额（极速官方已实测可用，其余文档声称）

| 候选 | 个人可用性/开通文档声称 | 免费额度（文档） | 30 元预算内的付费档（文档） | 超过 30 元的档位（摘要） |
|---|---|---|---|---|
| 极速官方 | 公开文档；页面“立即申请”“申请就送 50 次”，需注册账号并申请 appkey；**用户已自行注册并申请 appkey，`/train/ticket` 与 `/train/line` 已认证调用成功；免费 50 次额度已用约 16 次，未购买付费档** | 免费套餐 50 次 0 元（30 天说明未在官方计次表出现） | 仅免费 50 次在预算内；付费最低档 750 元已超限 | Level3 750 元/50000 次；Level4 1000 元/100000 次；VIP 白银 75 元/季起、钻石 225 元/季起（另计，不明确是否可抵扣本接口次数） |
| 聚合数据 `cmapi00071761` | 阿里云市场公开页；需登录阿里云账号并免费试用/购买后取 AppCode；未开通未实测 | 免费试用 10 次，30 天 | 2 元/100 次（200 分） | 99 元/4000 次；499 元/25000 次；2999 元/200000 次 |
| 极速数据市场 `cmapi011240` | 同上；未开通未实测 | 免费试用 50 次，30 天 | 2 元/100 次（200 分） | 250 元/1 万次；400 元/2 万次；750 元/5 万次；1000 元/10 万次 |
| 怜花数科 `cmapi00071389` | 同上；未开通未实测 | 免费试用 50 次，30 天 | “测试专享” 2 元（次数未展示）；3 元/100 次 | 250 元/1 万次起，最高 1500 元/10 万次 |
| 聚美智数 `cmapi00071386` | 同上；未开通未实测 | 免费试用 50 次，30 天 | “测试” 2 元、 “聚美特惠” 2 元（次数未展示）；3 元/100 次 | 250 元/1 万次起，最高 1500 元/10 万次 |
| 诚数科技 `cmapi00073741` | 同上；未开通未实测 | 免费试用 50 次，30 天 | 新客特惠 0.2 元（列表页标 0.2 元/100 次，详情页未列次数）；3 元/100 次；27 元/1000 次 | 52 元/2000 次；250 元/1 万次起至 1500 元/10 万次 |
| 网极 `cmapi00076579` | 同上；未开通未实测 | 免费试用 100 次，30 天 | 9 元/1000 次（900 分） | 80 元/1 万次；680 元/10 万次；最高 36800 元/1000 万次 |

- 以上价格/配额均来自 2026-12-20 商品页文本，未购买、未支付，价格可能变动。
- 所有候选的“个人是否有权限、是否需要实名/企业资质、赠量是否限新用户、购买后额度有效期、并发/QPS 限制”均**未实测**，不作肯定结论。

## 4. 代表性路线与准确性核对

### 4.1 路线矩阵（`fixtures/routes.json`）

| 路线 ID | 出发→到达 | 日期 | 人数 | 同城多站候选（待逐站核对） |
|---|---|---|---:|---|
| `wuhan_shanghai` | 武汉→上海 | 2026-12-25 | 2 | 武汉/汉口/武汉东；上海/上海虹桥/上海南 |
| `beijing_shanghai` | 北京→上海 | 2026-12-26 | 1 | 北京/北京南/北京西；上海/上海虹桥/上海南 |
| `hangzhou_beijing` | 杭州→北京 | 2026-12-25 | 3 | 杭州/杭州东/杭州西；北京/北京南 |
| `guangzhou_shenzhen` | 广州→深圳 | 2026-12-25 | 2 | 广州/广州南/广州东；深圳/深圳北/深圳东 |
| `chengdu_chongqing` | 成都→重庆 | 2026-12-27 | 5 | 成都/成都东/成都南；重庆/重庆北/重庆西 |

日期选在 2026-12-20 之后 15 天内，兼容聚合数据“仅允许 15 天内”和网极“今天起未来 14 天”的窗口。**极速数据官方已使用本地 `RAILWAY_JISU_APPKEY` 对上述 5 条路线全部完成已认证 live 验证**；阿里云市场候选因无 AppCode 尚未真实调用。

### 4.2 文档声称 / 实际验证 / 未验证

| 能力 | 极速数据官方（文档声称） | 阿里云市场候选（文档声称） | 实际验证结果 |
|---|---|---|---|
| 站码 | ticket 参数表列出 `stationcode/endstationcode/departstationcode/terminalstationcode`；station2s/line 无站码；无独立站点查询接口；**官方 ticket 示例未包含站码字段** | 聚合支持 `search_type=2` 传站码但无站码查询接口；网极入参支持三字码/全拼/简拼；诚数返回出发/到达站 code；怜花/聚美仅见站名入参且响应字段未公开 | **极速官方已验证**：真实 ticket 响应返回站码字段；样例 汉口 HKN→上海虹桥 AOH、北京南 VNP→上海虹桥 AOH、杭州东 HGH→北京南 VNP、广州 GZQ→深圳东 BJQ、成都东 ICW→重庆北 CUW；按城市名查询会返回实际出发/到达站名与站码（如武汉→上海首条为汉口→上海虹桥）。**阿里云市场未验证**（无 AppCode） |
| 经停 | `/train/line` 返回有序 `result.list[]`（站序、站名、到发/停留、天数），仅站名无站码，需已有车次号 | 网极 `/stops` 明确经停接口；怜花/聚美有“过站停留信息查询”标签但参数/字段未展开；聚合描述声称经停查询但调试区只见一个接口；诚数未展示独立经停接口 | **极速官方已验证**：5 条路线首条车次经停均返回有序列表，站数 12/13/14/8/28；例：G2368 汉口→红安西→麻城北→六安→合肥南→南京南→镇江→常州→无锡→苏州→昆山南→上海虹桥。**阿里云市场未验证** |
| 票价/席别 | 三个接口均有分席别 `price*`（商务/特等/高级软卧/软卧/硬卧/一等/二等/软座/硬座/无座/其他/动卧/高级动卧）；示例空串或 `0.0` 表示无席位 | 诚数按 `yz/wz/rw/ze/swz/yw/zy` 给出 `price/num` 及卧铺上中下铺价；聚合/怜花/聚美/网极公开文本未逐项列响应字段 | **极速官方已验证**：真实响应包含 `price*` 与席别余票；样例 G2368 商务座 1145 元、一等座 593 元、二等座 371 元、无座 371 元，未提供席别价格为 `-`（映射为 null）；G531 二等座可满足 1 人；G814 商务座余票 5 满足 3 人。**阿里云市场未验证** |
| 到发时间/跨日 | `departuretime/arrivaltime/costtime/day`；line 始发站 `arrivaltime="-"`；`costtime` 示例格式三套不一致 | 诚数字段表含到发时间/`costtime` 但无格式示例；网极说明有到发时刻与停留时长；聚合有 `departure_time_range` 筛选；怜花/聚美响应字段未公开 | **极速官方已验证（除跨日样例）**：真实 ticket 样例 `costtime` 为 `5小时24分` 并正确映射为 324 分钟，`day` 为数字；line 经停含到发时间与天数，始发站到达时间为 `-`→null。本次 5 条路线首条样例未遇跨日车次，**跨日语义仍未直接验证**；阿里云市场未验证 |
| 余票与多人 | ticket 返回 `num*`；文档称“余票数量”，示例含数字字符串、`无`、`--`，缺完整取值图例；无 `passenger_count` 入参 | 诚数 `num` 仅“有=充足 / 无=无票 / --=无席位”，**无具体张数**，2 人及以上无法证明可同行；聚合 `enable_booking` 仅区分是否可预定；其他候选余票字段未取得 | **极速官方已验证**：真实 `num*` 出现数字字符串、`无` 与 `-`（均映射为不可用）；按人数核对：G531 二等座 1 人 YES；G2368 商务座/一等座 2 人 YES、二等座 2 人 UNKNOWN（文本余票未证明 2 人）、6 座 5 人 YES；G814 商务座 3 人 YES；D3058 5 人各席别为 NO/UNKNOWN。未知不当可用；**阿里云市场未验证** |
| 个人权限/额度 | 需注册申请 appkey，未注册未验证 | 需登录阿里云开通/取 AppCode，未登录未验证 | **极速官方已验证**：用户自行注册并提供 appkey 后，`/train/ticket` 与 `/train/line` 已认证调用成功（最终运行 10 次调用全部 OK，`verified=true`；含核对合计 16 次，均在免费 50 次内，未购买付费档）。阿里云市场候选个人权限/额度、所有付费 SLA 与限流仍**未验证** |

### 4.3 文档内部不一致与准确性风险（可复现核对）

1. 极速数据三接口 `costtime` 格式不一致：station2s 示例 `"5时49分"`、ticket 示例 `"06:40"`、line 示例 `"21"`（分钟）。映射必须兼容三种格式。
2. 极速 ticket 参数表列出站码与 `price*` 字段，但官方 JSON 示例只展示到 `numqt`，**示例与参数表不一致**；本次已认证实测确认真实响应包含 `stationcode/endstationcode` 等站码与全套 `price*` 字段，同时发现真实响应 `result` 是对象 `{start,end,date,list[]}`（文档示例是数组），且无席位/未开售值常用 `-`（文档示例用 `--`）。映射与 live 验证已兼容两种形态并把 `-` 与 `--` 都视为 `NOT_OFFERED`。
3. 极速 station2s：`isend` 参数表写 int、示例为字符串 `"1"`；无席位票价出现 `"0.0"` 与空串；`day` 在 ticket 示例为 `"0"`、line 示例为 `"1"`，跨日语义需实测。
4. 极速页面声称“数据和12306同步”“余票数量”但未给出同步频率、授权或 SLA；不得把文档声称当作已核验。
5. 诚数 `yw.size.sp_price` 注释写“下铺价格”，与 `sp/zp/xp` 命名及软卧 `sp` 注释“上铺”不一致（疑文档笔误）；余票无张数。
6. 网极 `/stops` 的 `train_no` 在参数表标“必填 Y”，字段说明却写“可选，按车次号精确过滤”，存在文档矛盾；免责声明称数据来自铁路公开查询通道、仅供参考、不保证 100% 准确完整实时；商品 2026-12-15 上架且近 180 天仅 1 笔成交。
7. 聚合数据声称支持经停站点/余票检查，但公开调试区仅见 `/fapigw/train/query`；到达站站码示例写 `OHH`，未核实对应站点；响应字段表未取得。
8. 怜花数科与聚美智数使用相同路径 `/train-query/ticket` 与相同参数命名，疑似同一上游或模板，不能当作两个独立数据源。
9. 极速数据市场商品 `cmapi011240` 与极速官方同源，不构成独立第二数据源。

### 4.4 极速数据官方已认证 live 验证结果（2026-12-20）

命令：`python experiments/railway/cli.py verify-live --provider jisuapi_official --all-routes --output artifacts/railway-live-jisu.json`（脱敏结果已整理入库为 `experiments/railway/fixtures/live_verified_jisu_2026-12-20.json`；`artifacts/` 不提交）。

| 路线 ID | 当日车次数 | 样例车次 | 出发/到达站（站码） | 时间与历时 | 经停站数 | 多人核对样例 |
|---|---:|---|---|---|---:|---|
| `wuhan_shanghai` | 60 | G2368 | 汉口 HKN → 上海虹桥 AOH | 07:38–13:02，324 分钟 | 12 | 2 人：商务座 YES、一等座 YES、二等座 UNKNOWN |
| `beijing_shanghai` | 52 | G531 | 北京南 VNP → 上海虹桥 AOH | 06:08–12:04，356 分钟 | 13 | 1 人：二等座 YES |
| `hangzhou_beijing` | 28 | G814 | 杭州东 HGH → 北京南 VNP | 06:50–13:07，377 分钟 | 14 | 3 人：商务座 YES、一等座/二等座 UNKNOWN |
| `guangzhou_shenzhen` | 525 | V1231 | 广州 GZQ → 深圳东 BJQ | 05:31–08:30，179 分钟 | 8 | 2 人：各席别样例余票不满足或未知 |
| `chengdu_chongqing` | 154 | D3058 | 成都东 ICW → 重庆北 CUW | 06:10–08:34，144 分钟 | 28 | 5 人：各席别 NO/UNKNOWN |

- 所有 5 条路线 `ticket` 与 `line` 请求均为 `HTTP 200`、`classification=OK`，整体 `status=COMPLETED`、`requests_made=10`、`verified=true`、`verification_issues` 为空。
- `ticket` 真实响应顶层 `result` 为对象且含 `list[]`（本次样例每条路线 28～525 条车次）；字段包含 `trainno/type/typename/station/endstation/departstation/terminalstation/*code/departuretime/arrivaltime/costtime/day/num*/price*`，未开售席别价格为 `-`、余票为 `-`/`无`。
- 首次调用时旧映射仅支持文档示例的 `result[]` 数组，导致 `train_count=0`；已修正为兼容 `result.list[]` 与 `result[]`，补充 `-` 余票/价格处理与经停明细采集后重跑通过（上表为修正后最终验证结果）。
- 额度：最终运行 10 次已认证调用；开发核对阶段另有 6 次（首次 5 次 ticket + 1 次响应结构核对），合计 16 次，均在免费 50 次额度内，未购买/未支付任何付费套餐。
- 限制：结果仅代表 2026-12-20 当次查询，不构成实时余票或开行承诺；未写入在线库存；仅测试了极速数据官方，不含阿里云市场候选。

## 5. 字段映射（实现于 `experiments/railway/mappers.py`）

### 5.1 极速数据

| 标准化字段 | `/train/ticket` 来源 | `/train/station2s` 来源 | `/train/line` 来源 | 说明 |
|---|---|---|---|---|
| 车次/类型 | `trainno/type`（真实响应另有 `typename`） | `trainno/type` | `result.trainno/type` | 保留原始 `type`；真实响应 `result` 可为 `result[]` 或 `result.list[]`，映射兼容两者 |
| 出发/到达站 | `station/endstation`、`departstation/terminalstation` | `station/endstation` | list `station` | 始发终到与经停站名分开保留 |
| 站码 | `stationcode/endstationcode/departstationcode/terminalstationcode` | 无（→ null） | 无 | 已认证实测确认 ticket 返回站码；文档示例缺该字段时返回 null 不编造 |
| 时间/历时 | `departuretime/arrivaltime/costtime/day` | 同左 | list `arrivaltime/departuretime/stoptime/costtime/day` | `-`→null；三种 `costtime` 格式（含真实 `5小时24分`）统一为分钟 |
| 席别价格 | `price*`（按 13 个席别组） | 同左 | list `price*` | 元→分；`-`/`--`/`0.0`/空串→null；卧铺上中下铺保留 `price_variants_fen` |
| 余票 | `num*` | 无（→ UNKNOWN） | 无 | 数字=remaining；`无`→NO；`-`/`--`→NOT_OFFERED；`有/充足`→YES_UNKNOWN_COUNT；其他→UNKNOWN |
| 距离/序号/是否终点 | `distance/sequenceno/isend` | 同左 | list `distance/sequenceno/isend` | 字符串转 int，失败→null |

### 5.2 阿里云市场（诚数科技，字段表较完整者）

| 标准化字段 | 诚数 `data.detail[]` 来源 | 说明 |
|---|---|---|
| 车次/类型/序号 | `trainno/type/sequenceno/trainno_uuid` |  |
| 出发/到达站及始发终到 | `departstation/endstation/station/terminalstation` |  |
| 站码 | `departstation_code/terminalstation_code` |  |
| 时间/历时 | `departuretime/arrivaltime/costtime` | 支持 `时/分` 与 `HH:MM` 解析 |
| 席别 | `yz/wz/rw/ze/swz/yw/zy` → 硬座/无座/软卧/二等座/商务座/硬卧/一等座 | 每个对象含 `price_fen`、`availability`；卧铺 `size` 保留 `sleeping_price_variants_fen` |
| 余票 | 各席别 `num` | `有`→YES_UNKNOWN_COUNT；`无`→NO；`--`→NOT_OFFERED；多人判定 >=2 为 UNKNOWN |
| 是否始发/终点 | `is_start/is_end` | 保留原文 |

聚合、怜花、聚美、网极的公开页未取得足够响应字段，暂不实现猜测性映射；已保留候选元数据与 live 验证入口，待用户提供凭据并补充字段后接入。

## 6. 脱敏样本

- 真实未认证探测样本：`experiments/railway/fixtures/live_unauthenticated_probe_2026-12-20.json`（10 条，全部 `reachable=true`，无凭据值，`X-Ca-Error-Message` 等响应头白名单保留）。
- 真实已认证验证脱敏样本：`experiments/railway/fixtures/live_verified_jisu_2026-12-20.json`（`VERIFIED_LIVE_REDACTED`，5 条路线 `ticket` + `line` 的脱敏请求 URL `appkey=REDACTED`、响应头白名单、响应摘要、映射后样例、站码、有序经停与多人核对结果；输出前断言凭据值未出现）。
- 官方文档示例（标注 `DOCUMENTED_OFFICIAL_SAMPLE`，非实时）：
  - `fixtures/samples/jisu_ticket_documented_sample.json`
  - `fixtures/samples/jisu_station2s_documented_sample.json`
  - `fixtures/samples/jisu_line_documented_sample.json`
- 映射测试夹具（标注 `SYNTHETIC_FROM_DOCUMENTED_FIELDS`，**不是服务商真实响应**，仅按诚数商品页字段表构造）：`fixtures/samples/chengshu_mapping_fixture.json`。

脱敏规则：`redact_url` 掩码 `appkey/appcode/token/secret/...` 查询参数；`redact_text` 掩码 `Authorization: APPCODE/Bearer ...`（保留文档占位符 `...`）及 `X-Ca-Key/X-Ca-Signature`；`redact_headers` 仅保留 `content-type`、`x-ca-error-code`、`x-ca-error-message` 白名单；live 验证结果写出前断言凭据值未出现在序列化输出中。测试覆盖这些规则。

## 7. 错误分类

对应实现：`classify_jisu_response`、`classify_aliyun_gateway`、`classify_business_result`。

| 类别 | 可重试 | 典型来源 |
|---|---|---|
| `AUTH_MISSING` | 否 | 极速 `101 APPKEY为空或不存在`（HTTP 200 业务错误，已实测）；阿里云网关 `A400MA Need authorization`（HTTP 400，已实测） |
| `AUTH_INVALID` | 否 | 阿里云 `Invalid AppCode` / `Invalid AppKey` / `Empty Signature` |
| `AUTH_EXPIRED` | 否 | 极速 `102 APPKEY已过期`；阿里云 `Quota Expired` 归入 `QUOTA_EXPIRED` |
| `PERMISSION_DENIED` | 否 | 极速 `103 APPKEY无请求此数据权限`；阿里云 `Unauthorized` / HTTP 403/401 |
| `QUOTA_EXHAUSTED` / `QUOTA_EXPIRED` | 否 | 极速 `104 请求超过次数限制`；阿里云 `Quota Exhausted` / `Quota Expired`（需用户决定购买或切换模拟，不自动重试/切换） |
| `IP_BLOCKED` | 否 | 极速 `105 IP被禁止` |
| `RATE_LIMITED` | 是 | 极速 `106 IP请求超过限制`；诚数 `609 请求过于频繁`、`606 调用超限`；HTTP 429 |
| `MAINTENANCE` / `DISABLED` | 否 | 极速 `107 接口维护中`/`108 接口已停用`；诚数 `500 系统维护` |
| `TIMEOUT` | 是 | 诚数 `610 请求超时`；网络超时归 `TIMEOUT` |
| `INVALID_PARAMS` | 否 | 极速 `201/202`；诚数 `400 参数错误` |
| `NO_DATA` | 否 | 极速 `203 没有信息`；诚数“查询成功，无数据” |
| `NETWORK_ERROR` / `SERVER_ERROR` | 是 | DNS/TLS/连接失败；HTTP 5xx（区分业务维护码） |
| `MALFORMED_RESPONSE` / `UNKNOWN` | 否 | 非 JSON 响应或未识别业务码 |

注意：极速数据缺少凭据时 HTTP 仍为 200，不能只看 HTTP 状态码；阿里云市场缺少认证时 HTTP 400 且 body 为空，错误信息在 `X-Ca-Error-Code`/`X-Ca-Error-Message` 响应头。

已认证 live 验证脚手架（`experiments/railway/live.py`）对每条路线捕获 HTTP 错误（提取状态码、响应头与正文）、网络/超时错误和 JSON 解析错误，统一归入上述分类并写入脱敏后的结构化路线结果（含 `classification`、`status`、`verification_issues`、响应头白名单与正文摘要），不向调用方抛出原始异常。`status=COMPLETED` 只表示验证流程完成；`verified=true` 仅当所有已尝试调用分类为 `OK` 且映射出可用数据（极速数据 ticket 映射出车次、有车次号时 line 调用也为 `OK` 且映射出经停；阿里云已实现映射的候选映射车次数大于 0；只有跳过的路线仍返回 `BLOCKED` 与 `verified=false`）。认证失败、配额耗尽、无数据、HTTP 4xx/5xx、畸形 JSON 或部分路线失败均不视为已验证。

`verify-live` 在未显式传入环境映射时读取仓库根目录 `.env`（纯标准库解析 `KEY=VALUE`，忽略空行/注释，去掉引号），进程环境变量优先覆盖同名键；显式传入 `env` 时不读取 `.env`。凭据变量为 `RAILWAY_JISU_APPKEY`（兼容 `JISU_API_KEY`、`JISU_APPKEY`）与 `RAILWAY_ALIYUN_APPCODE`（兼容 `ALIYUN_APPCODE`、`ALIBABA_CLOUD_APPCODE`），仅报告变量名，不打印或写入凭据值。

## 8. 结论、限制与模拟替代路径

- **结论（已实测）**：**极速数据官方**通过 5 条代表路线已认证验证（`verified=true`），字段完整支撑 RailMind 的站码、经停、分席别票价、到发时间、余票文本与 1～5 人同行核验；免费 50 次在 30 元铁路 API 预算内（当前已用约 16 次，剩余额度可用；未购买付费套餐）。建议 W02 #13 优先按此数据源接入，并在运行时明确标注来源、查询时间与范围；若免费额度耗尽，官方付费最低档 750 元超预算，可另行决定是否使用**阿里云市场同源 `cmapi011240`（2 元/100 次，仍在 30 元内）**，使用前仍需验证其网关响应与官方字段一致。
- **备选（文档声称，未实测）**：诚数科技字段表较全、3 元/100 次或 27 元/1000 次在预算内，但余票只有“有/无/--”无法核验多人，不满足“同行余票”的严格需求；网极有经停/免费 100 次，但新上架、文档矛盾且免责声明弱，仅作后续候选。
- **限制**：① 阿里云市场 6 个候选均未开通/无 AppCode，所有字段、准确性与配额未认证实测；② 聚合/怜花/聚美/网极部分响应字段未公开，无法完成映射；③ 未购买无法核对付费 SLA/限流/配额过期规则；④ 本次极速数据样例未覆盖跨日车次，跨日 `day` 语义未直接验证；⑤ 结果仅代表当次查询，不构成实时余票或开行承诺，在线数据不写库存，购票仍只走本地模拟业务；⑥ 凭据由用户保存在本地 `.env`，不提交仓库，其他机器需自行配置。
- **模拟替代路径（仍为当前默认）**：W01 不实施运行时在线查询接入；后端铁路查询在 W02 #13 接入前使用本地模拟查询与公开铁路知识，界面必须标注“本地模拟”及查询时间/范围。在线查询失败、无权限、额度耗尽时，按 ADR 0002 保留草稿与旧结果并询问用户是否重试或切换模拟，不将服务失败显示为无票；在线查询只读，绝不写入在线库存。

## 9. 可重复验证工具与测试证据

文件：`experiments/railway/core.py`、`mappers.py`、`probes.py`、`live.py`、`cli.py`、`fixtures/*`、`tests/test_validation.py`、`tests/test_live.py`、`README.md`。旧 `validation.py` 门面已删除，公开接口为包内模块的直接导入。

已执行命令与结果（2026-12-20，railmind 环境 Python 3.11.18；下列命令均在激活环境后从仓库根目录运行）：

1. `python experiments/railway/cli.py credential-status`：首次为 `present_names: []`；用户配置本地 `.env` 后为 `present_names: ["RAILWAY_JISU_APPKEY", "DEEPSEEK_API_KEY"]`、`values_exposed: false`，未输出值。
2. `python experiments/railway/cli.py summary`：离线输出 7 个候选与 30 元预算内套餐（极速官方免费 50 次；市场候选 2-27 元档位在预算内，高价档位列出超限计数）。
3. `python experiments/railway/cli.py map-sample`：`jisu-ticket`、`jisu-line`、`jisu-station2s`、`chengshu` 离线映射正常（示例 G42/G46、G34 经停、诚数合成夹具 G1722）。
4. `python experiments/railway/cli.py probe-unauthenticated --output ...`：10/10 可达、10 条 `AUTH_MISSING`、0 付费额度消耗。
5. `python experiments/railway/cli.py verify-live --provider jisuapi_official --all-routes --output artifacts/railway-live-jisu.json`：返回 `status=COMPLETED`、`requests_made=10`、`verified=true`，5 条路线全部 `status=OK`（详情见 4.4，脱敏结果见 `fixtures/live_verified_jisu_2026-12-20.json`）。无凭据场景仍由自动化 fake/mock 测试覆盖 `BLOCKED`、0 请求。
6. `python -m pytest experiments/railway/tests -q`：`31 passed`（退出码 0，离线，无网络调用）。
7. `python -m unittest discover -s experiments/railway/tests -v`：`Ran 31 tests ... OK`（退出码 0，兼容 unittest/pytest）。
8. `python -m ruff check --config backend/pyproject.toml experiments/railway`：`All checks passed!`。

测试覆盖：fixtures 无凭据/矩阵不夸大、已认证 live 脱敏样本完整性、环境变量扫描不泄露值、`.env` 解析与加载（临时路径、显式 `env` 绕过 `.env`、进程环境变量优先）、URL/文本/响应头脱敏、价格/时长解析、余票与 1-5 人判定（含 `-`）、极速三接口与诚数字段映射（含真实 `result.list[]` 形态）、极速/阿里云错误分类、30 元预算筛选、未认证探测拒绝携带凭据与 fake opener 离线验证、无凭据 `verify-live` BLOCKED 且 0 请求、有伪凭据时 live 脚手架映射与脱敏（不触网），以及 HTTP 400/403/500、网络超时、畸形 JSON、认证失败、配额耗尽、无数据、部分失败均被结构化捕获且 `verified=false`。

## 10. 后续限制、未验证项与需要用户决定的事项

1. **极速数据官方 live 验证已完成**：用户已自行注册并把 `RAILWAY_JISU_APPKEY` 放入本地 `.env`，5 条代表路线 `verified=true`；未购买付费套餐，免费额度剩余约 34 次。凭据未提交仓库，后续运行需在本地 `.env` 配置。
2. **阿里云市场候选仍未验证**：如后续要评估市场候选（例如极速市场同源 2 元/100 次），需用户自行开通免费试用并提供 `RAILWAY_ALIYUN_APPCODE` 到本地 `.env`，再显式运行 `verify-live --provider <id>`；在未验证前不得被运行时选为在线数据源。
3. **付费决策**：官方极速数据付费最低 750 元超出 30 元上限；若免费额度耗尽且需要在线数据，由用户明确决定是否使用预算内套餐（如极速市场同源 2 元/100 次），代理不代购。
4. **运行时接入**：W01 仅完成数据源验证与脚手架；在线查询接入、离线/在线切换与来源标识由 W02 #13 按本报告与契约实施。接入前默认保持本地模拟查询并明确标注来源。
5. **仍未验证清单**：阿里云 6 个市场候选的真实站码/经停/票价/席别/时间/余票/多人核对与个人权限/配额；极速数据跨日车次 `day` 语义；极速数据付费 SLA/限流/配额过期规则；聚合/怜花/聚美/网极部分响应字段。以上均未在报告中宣称为已验证。
