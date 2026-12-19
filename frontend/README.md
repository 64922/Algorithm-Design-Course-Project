# RailMind 浅色视觉原型

已确定「线路手册」及 02 字母 R 标志。Q116～Q117 已验收 C 融合票面。双击 dist/RailMind.html 体验。点击票面直接进入规划，圆点或箭头切换六条路线，悬停暂停。输入示例仅填入草稿。

在 frontend 执行 npm ci、npm run build 生成独立离线 HTML。npm run dev 启动本机开发。按根目录 environment.yml 创建并激活 railmind 后运行 python tests/preview.py，使用 Edge。实测截图在 test-results 下。[首页基准](tests/baselines/home-1440x900.png)使用 Windows Edge、1440×900、像素比 1、减少动效及首条武汉至上海路线。测试逐字节比对 PNG，浏览器版本或字体变化也可能触发差异，需人工复核。

示例时刻、票价和站点仅为交互演示。语音按钮展示模拟波形和计时，不访问麦克风。输入通过关键词匹配，不连接大模型或真实业务。历史、改名、删除和行程仅在当前页面有效。原型内 1500 元为示例预算。

## 对话页已验收

双击 dist 下任一 Chat-1.html 至 Chat-6.html。每个文件可独立运行，右上角切换或重播会重置评审对话和草稿。RailMind.html 不显示评审控件。两套入口共用实际对话组件，无需 API 密钥。

| 文件 | 体验步骤 |
| --- | --- |
| Chat-1.html | 发送预填问题，追问“第二个方案，改成三个人”，比较表格、文字及画布 |
| Chat-2.html | 打开进度行，观察去程、返程及总价。重播后中途停止 |
| Chat-3.html | 先在画布增减人数，悬停编号并点击，按 Esc 恢复画布 |
| Chat-4.html | 生成中停止，在操作栏重新生成。向上滚动后可回到最新位置 |
| Chat-5.html | 用箭头查看两人及三人方案，编辑提问为“成都去重庆，三个人”，返回已有版本 |
| Chat-6.html | 输入草稿后重试。异常类型可切换超时、模型、断网、空车次、无依据及听写失败 |

推理、检索、工具执行和网络故障均按本地脚本模拟。学生票示例使用[中国铁路 12306 学生票购票说明](https://mobile.12306.cn/otsmobile/h5/otsbussiness/studentInstruction/student-ticket-instruction.html)的离线摘录，查看官方页面需联网。版本和反馈保留在当前会话内存中。激活 railmind 环境后执行 python tests/chat.py 做场景验收，实际截图位于 test-results/chat-1.png 至 chat-6.png，逐一与[验收基准](tests/baselines/chat)比较。

## 行程规划工作台已验收

Q139～Q140 已选定 C 融合工作台。正式文件 dist/RailMind.html 从首页、历史会话及我的行程进入融合画布。独立文件 dist/Plan-1.html 至 Plan-7.html 对应以下七个场景，场景菜单只出现在这些演示文件中。Chat-1 至 Chat-6 保留原对话验收时的配套画布，用于独立回归。

1. 单人单程。检查无预算时的票面和费用。
2. 双人往返。输入“帮我把人数改成三个人，预算提高到两千元”，检查 ¥2016 总价和 ¥16 差额。
3. 多城市。切换南京、杭州、上海照片，展开四个行程段。
4. 同站换乘。南京南预留 45 分钟。更换第一班车，检查不足 30 分钟的禁用选项。
5. 条件编辑。点日期、人数或偏好，选择乘车人、预算类型与席别，检查暂估和应用后的结果。
6. 预算冲突。查看全程 ¥900 与可选组合差距，调整预算或放弃修改。
7. 经停与换车。检查次日到达，展开经停信息，切换其他车次。

所有时间、票价、库存、车次、查询延时和换乘阈值均为演示值。对话仅支持示例关键词，如“推迟一天”“经济优先”“改成一等座”“对比方案”。输入“按这个方案买往返车票”，核对整份计划后输入“确认模拟购票”，可在订单中心查看本次打开期间的模拟快照。此处仅演示全计划确认，不涉及真实出票。计划与订单在页面刷新后重置。

在 railmind 环境执行 python tests/planner.py 验证。画布截图保存在 test-results/planner.png，与[融合画布基准](tests/baselines/planner-C.png)对照。

## 方案对比工作台已验收

Q152 已验收 C 组合视图。在 dist/RailMind.html 或 Plan 行程画布点击「对比方案」，也可发送「比较三套方案」。正式入口固定使用 C，不展示评审控件。独立 dist/Compare-C.html 保留七个模拟场景和布局切换，切换场景重新载入示例。[截图基准](tests/baselines/compare-C.png)取自原验收页面。

| 场景 | 建议操作 |
| --- | --- |
| 01 双人往返 | 输入“我喜欢第一套方案的去程，但是第二套方案的返程更合适，帮我组合一下”，核对 ¥1234，再采用组合 |
| 02 单程取舍 | 切换日间和夜行，比较时间轴与跨日标识 |
| 03 多城市旅行 | 将不同方案的四段组合，检查总价与耗时 |
| 04 评分与换乘 | 展开或收起评分，检查南京南换乘等待 |
| 05 分段组合 | 解锁去程、替换车次，切换布局后检查组合 |
| 06 少量方案 | 在一套和两套之间切换，观察可用宽度分配 |
| 07 条件与异常 | 切换预算、时间、余票及查询失败，检查差额与重试 |

在 railmind 环境执行 `python tests/comparison.py`。评审使用本地枚举和关键词规则，覆盖上述示例，不含实时车票、开放式语义理解或正式服务端求解器。

## 我的行程已验收

双击 dist/Trips-A.html（列表）、Trips-B.html（城市影集）或 Trips-C.html（突出近期行程）。右上角直接切换布局可保留当前数据。切换场景或重置会重建行程样例，刷新页面后本次操作消失。Q162 已选择 C，RailMind.html 的「我的行程」沿用该页面。

| 场景 | 体验方法 |
| --- | --- |
| 01 全部行程 | 选两至三份计划对比，或在底部打开城市照片 |
| 02 即将出发 | 查看待出发项目，打开详情后点击关联模拟订单 |
| 03 多城市详情 | 查看四段票面、经停站、城市停留和费用 |
| 04 搜索与筛选 | 将上海改为南京，切换分类和排序，尝试清空结果 |
| 05 管理行程 | 重命名、复制或确认删除，不影响历史乘车记录 |
| 06 AI 续编 | 分别发送「在南京多停留一天」「推迟一个星期」「增加一个人」，点击保存计划后选择更新或另存 |
| 07 空行程 | 点击开始规划，保存一份新计划，再从侧栏返回 |
| 08 旅行足迹 | 点击右侧已结束旅行，观察地图连线高亮 |

在 railmind 环境执行 `python tests/trips.py`。地图来自[阿里云 DataV.GeoAtlas](https://datav.aliyun.com/portal/school/atlas/area_selector) 的[全国轮廓数据](https://geo.datav.aliyun.com/areas_v3/bound/100000.json)，仅保留 MultiPolygon 坐标到 src/trips/china.json。城市点位为近似值，线路示意连接城市中心。仅用于本地原型。

## 订单中心、铁路知识与算法实验室已验收

Q163～Q165 已定稿。构建后双击 dist/RailMind.html，从左侧导航体验全部页面。下列独立文件用于复现评审界面，额外提供顶部切换。请在同一窗口切换页面，刷新或另开文件会重置模拟数据。运行 railmind 环境下的 python tests/studio.py 可核对截图基准与正式入口联动。

| 文件 | 体验步骤 |
| --- | --- |
| Studio-2.html | 选乘车人和车次，查看试算，输入“确认改签”或“确认退票”，核对其他车票和操作记录 |
| Studio-3.html | 提问“学生票核验”，核对条款，尝试“宠物托运”查看无证据提示 |
| Studio-4.html | 解析示例，检查多意图、任务步骤、证据命中与实验组。真实模型与训练结果尚未接入 |

## 图片署名

[本地照片](src/assets/cities/)均来自 Wikimedia Commons，按城市名匹配。[署名清单](src/assets/cities/photos.json)记录作者、来源、许可及链接。使用下载的缩略图，卡片通过 CSS 裁切并叠加渐变，大图保留完整构图。各照片及其展示改编沿用对应许可。查看照片无需联网，打开来源或许可网站需要联网。随项目分发时请保留署名和许可链接。

| 城市 | 取景 | 作者与原图 | 许可 |
| --- | --- | --- | --- |
| 北京 | 景山远眺 | [Han Zheng](https://commons.wikimedia.org/wiki/File:%E6%99%AF%E5%B1%B1%E5%85%AC%E5%9B%AD_%2820315852831%29-_cropped.jpg) | [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0) |
| 上海 | 浦东夜景 | [DAVID C ZHANG](https://commons.wikimedia.org/wiki/File:Pudong_night_skyline_viewed_from_the_Bund_in_Shanghai_(41199899084).jpg) | [CC BY-SA 2.0](https://creativecommons.org/licenses/by-sa/2.0) |
| 武汉 | 黄鹤楼 | [Meraj Chhaya](https://commons.wikimedia.org/wiki/File:Yellow_Crane_Tower%2C_2013_photo.jpg) | [CC BY 2.0](https://creativecommons.org/licenses/by/2.0) |
| 广州 | 广州塔 | [Tim Wu](https://commons.wikimedia.org/wiki/File:Canton_Tower_20241027.jpg) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| 深圳 | 福田天际线 | [Charlie fong](https://commons.wikimedia.org/wiki/File:Commercial_area_of_futian_to_east2020.jpg) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| 南京 | 秦淮河 | [钉钉](https://commons.wikimedia.org/wiki/File:Qinhuai_River_in_Fuzi_Miao_3.jpg) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| 杭州 | 雷峰塔 | [xiquinhosilva](https://commons.wikimedia.org/wiki/File:Leifeng_Pagoda_20191102.jpg) | [CC BY 2.0](https://creativecommons.org/licenses/by/2.0) |
| 长沙 | 爱晚亭 | [Junchong](https://commons.wikimedia.org/wiki/File:%E7%88%B1%E6%99%9A%E4%BA%AD%EF%BC%88%E7%A7%8B-%E4%BE%A7%E9%9D%A2%EF%BC%89.jpg) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| 郑州 | 郑东新区 | [白诗棋](https://commons.wikimedia.org/wiki/File:Zhengzhou_CBDcity.jpg) | [CC0](https://creativecommons.org/publicdomain/zero/1.0/deed.en) |
| 西安 | 钟楼 | [xiquinhosilva](https://commons.wikimedia.org/wiki/File:Xi%27an_Bell_Tower_%2854073909787%29.jpg) | [CC BY 2.0](https://creativecommons.org/licenses/by/2.0) |
| 成都 | 安顺廊桥 | [N509FZ](https://commons.wikimedia.org/wiki/File:Anshun_Bridge_%2820250403192915%29.jpg) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0) |
| 重庆 | 山城风光 | [Renek78](https://commons.wikimedia.org/wiki/File:September_2025_in_Chongqing_05.jpg) | [CC0](https://creativecommons.org/publicdomain/zero/1.0/deed.en) |
