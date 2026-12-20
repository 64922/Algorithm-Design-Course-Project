# experiments/railway — 铁路在线数据源验证（Issue #12）

本目录只做数据源接入验证，不改动 `backend/`、`frontend/` 或共享 `scripts/`。
完整调研结论、证据与未测项见 [`docs/railway-data-source-validation.md`](../../docs/railway-data-source-validation.md)。

## 目录

- `core.py`：fixtures 加载、脱敏、金额/时长解析、余票与多人判断、环境变量名扫描与 `.env` 读取。
- `mappers.py`：极速数据/诚数字段映射与错误分类（公开 `error_info`）。
- `probes.py`：预算核算与未认证可达性探测。
- `live.py`：已认证 live 验证脚手架（`verify_live` / `verify_live_jisu` / `verify_live_aliyun`）。
- `cli.py`：可重复运行的命令行工具。
- `fixtures/candidates.json`：候选数据源文档摘录、接口、字段覆盖、价格、限制（2026-12-20 抓取）。
- `fixtures/routes.json`：代表性路线核对矩阵（5 条路线，含同城多站候选）。
- `fixtures/probe_targets.json`：未认证可达性探测目标（不含任何凭据）。
- `fixtures/evidence_matrix.json`：文档声称 / 实际验证 / 未验证矩阵。
- `fixtures/live_unauthenticated_probe_2026-12-20.json`：真实未认证探测的脱敏结果样本。
- `fixtures/live_verified_jisu_2026-12-20.json`：极速数据官方已认证 live 验证脱敏结果（5 条路线，`verified=true`，`appkey=REDACTED`）。
- `fixtures/samples/`：官方文档示例（`DOCUMENTED_OFFICIAL_SAMPLE`）与按商品页字段表构造的映射夹具（`SYNTHETIC_FROM_DOCUMENTED_FIELDS`，非真实响应）。
- `tests/test_validation.py`、`tests/test_live.py`：离线自动化测试（unittest 风格，pytest 兼容，不触网）。

模块通过 `experiments.railway` 包直接导入（如 `from experiments.railway import core, live`），不再保留旧
`validation.py` 门面或私有名称转发。

## 运行（Windows / railmind 环境）

先按仓库根目录 `environment.yml` 创建并激活环境（`conda env create -f environment.yml`、
`conda activate railmind`），确认 `python` 指向该环境后在仓库根目录运行：

```powershell
# 仅查看相关环境变量与仓库根目录 .env 中是否存在凭据名，不打印值
python experiments/railway/cli.py credential-status

# 离线：候选、价格、30 元预算内套餐摘要
python experiments/railway/cli.py summary

# 离线：文档样本/夹具字段映射演示
python experiments/railway/cli.py map-sample --provider jisu-ticket
python experiments/railway/cli.py map-sample --provider jisu-line
python experiments/railway/cli.py map-sample --provider jisu-station2s
python experiments/railway/cli.py map-sample --provider chengshu

# 真实网络但无凭据：只验证可达性与缺少凭据错误分类，不消耗付费额度
python experiments/railway/cli.py probe-unauthenticated --output experiments/railway/fixtures/live_unauthenticated_probe_2026-12-20.json

# 真实网络但无凭据时会返回退出码 2 + BLOCKED，不发任何请求
python experiments/railway/cli.py verify-live --provider jisuapi_official

# 自动化测试（默认离线，不消耗外部额度）
python -m pytest experiments/railway/tests -q
```

### 配置真实凭据后

凭据既可通过进程环境变量，也可写在仓库根目录 `.env`（已在 `.gitignore` 中排除；模板见
`.env.example`）。`.env` 由标准库按 `KEY=VALUE` 解析，忽略空行和 `#` 注释，去掉成对引号，
支持可选 `export ` 前缀；不记录或不输出值。`verify-live` 在未显式传入环境映射时读取仓库根目录
`.env`，进程环境变量优先覆盖同名键；显式传入的 `env` 不会读取 `.env`。变量名：

- 极速数据官方：`RAILWAY_JISU_APPKEY`（兼容别名 `JISU_API_KEY`、`JISU_APPKEY`）
- 阿里云市场：`RAILWAY_ALIYUN_APPCODE`（兼容别名 `ALIYUN_APPCODE`、`ALIBABA_CLOUD_APPCODE`）

然后显式运行（默认只跑 1 条路线；`--all-routes` 跑 5 条，极速数据约 10 次调用，仍在免费 50 次内）：

```powershell
# 方式一：当前终端环境变量
$env:RAILWAY_JISU_APPKEY = "<本地凭据>"
python experiments/railway/cli.py verify-live --provider jisuapi_official --output artifacts/railway-live-jisu.json

# 方式二：写入仓库根目录 .env 后直接运行（verify-live 会读取，不打印值）
python experiments/railway/cli.py verify-live --provider jisuapi_official --output artifacts/railway-live-jisu.json
```

### live 结果语义

- `status=BLOCKED`：缺少凭据、未选择路线或所有路线被跳过（例如网极 `/stops` 需人工指定车次），
  `requests_made=0`、`verified=false`，不发出请求。
- `status=COMPLETED`：至少发出了一个已认证请求，流程完成；**并不代表验证通过**，必须同时检查
  `verified` 与 `verification_issues`。
- `verified=true` 仅当所有已尝试的已认证调用分类为 `OK` 且取得可用数据：极速数据要求 ticket 映射出
  车次，若取得车次号则 line 调用也必须 `OK` 且映射出经停；阿里云已实现映射的候选
  （`aliyun_cmapi011240`、`aliyun_cmapi00073741`）要求映射车次数大于 0，未实现映射的候选要求
  返回合法 JSON 对象。
- 认证失败/过期、权限、配额耗尽、无数据、HTTP 4xx/5xx、网络超时或 DNS/连接错误、非 JSON 或畸形
  JSON、部分路线失败均不会抛出原始异常：每条路线记录结构化 `http_status`、脱敏响应头/摘要、
  `classification`、`status` 与 `verification_issues`，整体 `verified=false`。
- 输出对 `appkey`、`Authorization`/`AppCode` 等脱敏并断言凭据值不出现在结果中；真实 live 结果
  只应保存在本地未提交产物（`/artifacts/` 已被忽略）。未设置凭据时不会编造连通性或数据。
