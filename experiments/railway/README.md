# experiments/railway — 铁路在线数据源验证（Issue #12）

本目录只做数据源接入验证，不改动 `backend/`、`frontend/` 或共享 `scripts/`。
完整调研结论、证据与未测项见 [`docs/railway-data-source-validation.md`](../../docs/railway-data-source-validation.md)。

## 目录

- `validation.py`：公开接口门面（保留原有导入方式）。
- `core.py`：fixtures 加载、脱敏、金额/时长解析、余票与多人判断、环境变量名扫描。
- `mappers.py`：极速数据/诚数字段映射与错误分类。
- `probes.py`：预算核算、未认证探测与已认证验证脚手架（均仅 Python 标准库）。
- `cli.py`：可重复运行的命令行工具。
- `fixtures/candidates.json`：候选数据源文档摘录、接口、字段覆盖、价格、限制（2026-12-20 抓取）。
- `fixtures/routes.json`：代表性路线核对矩阵（5 条路线，含同城多站候选）。
- `fixtures/probe_targets.json`：未认证可达性探测目标（不含任何凭据）。
- `fixtures/evidence_matrix.json`：文档声称 / 实际验证 / 未验证矩阵。
- `fixtures/live_unauthenticated_probe_2026-12-20.json`：真实未认证探测的脱敏结果样本。
- `fixtures/samples/`：官方文档示例（`DOCUMENTED_OFFICIAL_SAMPLE`）与按商品页字段表构造的映射夹具（`SYNTHETIC_FROM_DOCUMENTED_FIELDS`，非真实响应）。
- `tests/test_validation.py`：离线自动化测试（unittest 风格，pytest 兼容，不触网）。

## 运行（Windows / railmind 环境）

在仓库根目录运行：

```powershell
# 仅查看相关环境变量是否存在，不打印值
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py credential-status

# 离线：候选、价格、30 元预算内套餐摘要
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py summary

# 离线：文档样本/夹具字段映射演示
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py map-sample --provider jisu-ticket
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py map-sample --provider jisu-line
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py map-sample --provider jisu-station2s
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py map-sample --provider chengshu

# 真实网络但无凭据：只验证可达性与缺少凭据错误分类，不消耗付费额度
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py probe-unauthenticated --output experiments\railway\fixtures\live_unauthenticated_probe_2026-12-20.json

# 真实网络但无凭据时会返回退出码 2 + BLOCKED，不发任何请求
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py verify-live --provider jisuapi_official

# 自动化测试（默认离线，不消耗外部额度）
C:\Users\33755\anaconda3\envs\railmind\python.exe -m unittest discover -s experiments\railway\tests -v
```

### 配置真实凭据后

只在本地 `.env`/环境变量中设置，绝不提交：

- 极速数据官方：`RAILWAY_JISU_APPKEY`（或 `JISU_API_KEY`）
- 阿里云市场：`RAILWAY_ALIYUN_APPCODE`（或 `ALIYUN_APPCODE`）

然后显式运行（默认只跑 1 条路线；`--all-routes` 跑 5 条，极速数据约 10 次调用，仍在免费 50 次内）：

```powershell
$env:RAILWAY_JISU_APPKEY = "<本地凭据>"
C:\Users\33755\anaconda3\envs\railmind\python.exe experiments\railway\cli.py verify-live --provider jisuapi_official --output artifacts/railway-live-jisu.json
```

输出会对 `appkey`、`Authorization`/`AppCode` 脱敏并断言凭据值不出现在结果中；真实 live 结果只应保存在本地未提交产物（`/artifacts/` 已被忽略）。未设置凭据时不会编造连通性或数据。
