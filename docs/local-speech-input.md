# 本地语音输入实现与验证记录（W04 / Issue #6）

本文件记录 T05「本地语音输入」的实现范围、接口补充、依赖与模型锁定、真实本机转写实测结果、测试命令与真实结果、未测项及待用户知悉事项。

- 工作分支：`codex/w04-t05`（起点 `codex/railmind-integration` tip `03be247`，已合并 #11/#15 最新集成改动）
- 运行环境：`C:\Users\33755\anaconda3\envs\railmind\python.exe`（Python 3.11）；本机 GPU 为 NVIDIA GeForce RTX 4060 Laptop GPU（约 8 GB 显存，torch 2.11.0+cu128）
- 提交信息见本分支 `git log`（包含本记录的提交）
- 默认测试不依赖真实语音模型权重，统一使用受控替身；真实模型实测单独记录于第 4 节

## 1. 交付范围与边界

### 1.1 后端（`backend/app/speech/` 与 `backend/app/api/audio.py`）

- 模块边界：
  - `errors.py`：语音域错误（`AudioValidationError`、`SpeechModelMissingError`、`SpeechModelUnavailableError`、`SpeechTranscriptionError`），错误码、中文可操作文案与 `retryable` 分离，不携带路径或异常细节。
  - `models.py` / `protocol.py`：领域数据模型（`EngineTranscript`、`TranscriptionResult`、`DeviceSelection`、`ValidatedAudio`）与引擎/工厂/探测协议，服务不反向依赖 `api` 或 `agent`。
  - `validation.py`：音频校验（非空、25MB 上限、MIME 白名单、忽略 `;codecs=...` 参数；使用本机 PyAV 在内存中探测并解码首帧，验证可解码性，不写磁盘）。
  - `device.py`：设备探测（`ctranslate2.get_cuda_device_count()`，不联网、不加载模型）与初始设备选择（默认优先 GPU，GPU 不可用时使用 CPU 并标记降级原因）。
  - `engine.py`：`FasterWhisperEngine` 使用 `faster-whisper==1.2.1` 从本地模型目录加载（`local_files_only=True`，严格离线），CUDA 使用 `float16`、CPU 使用 `int8`，`beam_size=5`、`language="zh"`；推理输入为内存 `io.BytesIO`。
  - `schemas.py`：Pydantic 响应模型 `TranscriptionResponse`（`extra="forbid"`、严格类型校验），未知元数据字段为 `null`，不填 0。
  - `service.py`：`SpeechService` 懒加载模型（`threading.RLock` 保护）、`asyncio.Semaphore` 有界并发（默认 1，可配置，保证单 GPU 推理串行）、所有模型加载/解码/推理均经 `asyncio.to_thread` 移出事件循环；GPU 加载失败或推理失败/显存不足自动降级 CPU 并返回 `degraded=true` 与中文原因；日志只记录设备、降级标志、字符数、字节数与耗时，不记录音频、路径、密钥或异常栈。代码审查修复后，转写槽位在底层工作线程真正结束前保持占用（`asyncio.shield` + `Future` done callback 释放，异常/取消不泄漏、不重复释放）；调用方取消仍立即返回 `CancelledError`，但取消期间不会让第二个请求突破 `max_concurrency`，底层线程稍后结束（包括延迟失败）时才释放槽位。
  - `benchmark.py`：`python -m app.speech.benchmark` 实测 CLI，输出真实转写文本、耗时、设备、降级标志与 GPU 显存占用。
- 接口：`POST /api/audio/transcriptions`
  - 请求：`multipart/form-data`，字段名固定为 `file`；缺少字段返回 `422 AUDIO_MISSING`。
  - 允许 MIME：`audio/wav`、`audio/x-wav`、`audio/webm`、`audio/ogg`、`audio/mpeg`、`audio/mp4`、`audio/flac`（忽略 `;codecs=...` 参数）。
  - 校验：非空、≤25MB、允许 MIME、可解码有效音频；不满足返回 `422` 标准错误体（`code`、`message`、`retryable`、`request_id`），中文可操作文案，不泄露栈或路径。
  - 成功 `200` 返回可编辑 `text` 及以下元数据；**以下元数据字段为本次实现补充的契约字段，待用户知悉**：

    | 字段 | 类型 | 说明 |
    | --- | --- | --- |
    | `text` | string | 可编辑转写文本（既有契约字段） |
    | `language` | string \| null | 识别语言，未知为 `null`（**新增，待用户知悉**） |
    | `duration_seconds` | number \| null | 音频时长（秒），未知为 `null`（**新增，待用户知悉**） |
    | `model` | string \| null | 本地模型标识，当前为 `faster-whisper-small`（**新增，待用户知悉**） |
    | `device` | `"cuda"` \| `"cpu"` \| null | 实际推理设备（**新增，待用户知悉**） |
    | `degraded` | boolean | 是否降级到 CPU（**新增，待用户知悉**） |
    | `degraded_reason` | string \| null | 中文降级原因，未降级为 `null`（**新增，待用户知悉**） |

  - 错误码与状态码：
    - `422`：`AUDIO_MISSING`、`AUDIO_EMPTY`、`AUDIO_TOO_LARGE`、`AUDIO_TYPE_UNSUPPORTED`、`AUDIO_INVALID`，均 `retryable=false`。
    - `503`：`SPEECH_MODEL_MISSING`（模型目录或必要文件缺失，`retryable=false`，提示安装/修复）、`SPEECH_MODEL_UNAVAILABLE`（模型加载失败/损坏，`retryable=false`）、`SPEECH_TRANSCRIPTION_FAILED`（推理失败，`retryable=true`）。
  - 接口不自动提交消息、不落库音频、不修改会话；应用层音频只在请求内存与推理缓冲（`io.BytesIO`）中处理，不写 localStorage/IndexedDB，也不由应用代码持久化或写入音频文件。需如实说明：HTTP `multipart/form-data` 由 Starlette `UploadFile` 解析，当上传体积超过框架的 spool 阈值（Starlette `SpooledTemporaryFile` 默认约 1 MB，随版本/配置而定）时，框架可能先把请求体暂存到系统临时文件，并在请求/文件关闭时清理；这不是应用持久保存，服务端不会保留音频。
- 装配：`create_app` 增加可选 `speech_service` 注入参数（保持现有签名兼容），`app.state.speech_service` 暴露；`app/api/audio.py` 注册到 `api_router`；`GET /api/health` 未新增字段，仍按配置/模型目录判断 `speech` 能力且不泄露路径。

### 1.2 前端（正式 `http/https` 入口）

- 离线 `file://` 原型继续使用既有 `Voice.tsx` 模拟听写与 `.voice`/`.wave` 视觉，不改既有截图基准；`preview.py`/`chat.py` 保持通过。
- 新增 `frontend/src/VoiceRecorder.tsx`：正式入口点击麦克风（明确用户操作）后异步申请 `getUserMedia` 授权，使用 `MediaRecorder` 真实录音；`AudioContext` + `AnalyserNode` 驱动 23 根波形柱高度（`frequencyBinCount` 实时数据，不使用固定假波形），显示 `mm:ss` 计时；提供“停止录音并转写”（`aria-label="停止录音并转写"`）与“取消听写”；取消/卸载/离开页面/结束均停止 `MediaRecorder`、停止并释放所有媒体轨道（`track.stop()`）、关闭 `AudioContext`，不创建或泄露 Blob URL。
- 新增 `frontend/src/services/voice.ts`：multipart 上传（字段 `file`，按 MIME 命名文件）、`AbortController` 取消、响应严格校验为 camelCase、错误映射为中文可操作提示（拒权、无设备、占用、不支持、无效音频、模型缺失、模型不可用、转写失败、网络失败），以及草稿追加、来源标记、降级提示等纯函数。
- `main.tsx`：转写成功后把文字追加到输入框并聚焦，保持可编辑，**不自动发送**；记录下一次发送来源为 `voice`，经 `conversationHistory.submitMessage` → `formalRun` → `POST /api/conversations/{id}/messages` 携带 `source="voice"`；发送后、手动清空、新建对话/切换会话/切换页面后恢复为 `text`。未修改既有消息 REST 响应字段或数据库 schema。`degraded=true` 时在输入区就地显示“当前已降级到 CPU 转写（…）”；拒权/取消/无效音频/模型缺失/转写错误保留原草稿并在录音区就地显示中文错误与“重试录音/取消听写”。
- `frontend/tests/voice.py`：新增端到端脚本（浏览器 fake media stub + `page.route` 模拟转写结果，模型缺失用例走真实后端 503），并在 `scripts/check.ps1` Playwright 列表追加 `voice.py`。
- 新增 `frontend/src/services/voice.test.ts`：Vitest 覆盖响应转换/非法结构、multipart 上传与 `AbortSignal`、网络与后端错误中文映射、麦克风异常映射、来源/追加/降级纯函数、`source` 经正式执行传递。

## 2. 依赖锁定与模型

### 2.1 依赖变化

- 安装前记录 `pip freeze`，安装 `faster-whisper==1.2.1` 与 `python-multipart==0.0.37` 后对比：仅新增 7 个包，无既有锁定版本变化，`pip check` 输出 `No broken requirements found.`，torch/transformers 未受影响。
- 新增锁定（`backend/requirements.txt` 与 `environment.yml` 严格一致，`test_lockfile.py` 验证）：
  - `av==18.1.1`
  - `ctranslate2==4.9.4`
  - `faster-whisper==1.2.1`
  - `flatbuffers==26.12.11`
  - `onnxruntime==1.32.0`
  - `protobuf==7.37.1`
  - `python-multipart==0.0.37`
- `backend/pyproject.toml` 运行时依赖新增直接导入的 `av==18.1.1`、`ctranslate2==4.9.4`、`faster-whisper==1.2.1`、`python-multipart==0.0.37`，版本与锁文件一致。

### 2.2 模型下载与离线加载

- 模型仓库：`Systran/faster-whisper-small`，revision `536b0662742c02347bc0e980a01041f333bce120`（Hugging Face 显示 last modified 2023-11-23 10:57:09 UTC）。
- 下载位置：`artifacts/models/speech`（被 `.gitignore` 的 `/artifacts/` 忽略，未提交权重）。下载命令（本机经本机代理；只需联网下载一次，运行时严格离线）：

  ```powershell
  $env:HTTPS_PROXY = 'http://127.0.0.1:7890'
  $env:HTTP_PROXY = 'http://127.0.0.1:7890'
  python -c "from huggingface_hub import snapshot_download; snapshot_download(repo_id='Systran/faster-whisper-small', local_dir='artifacts/models/speech')"
  ```

- 已下载文件（`model.bin` SHA-256 为 `3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671`）：
  - `model.bin` 483,546,902 字节
  - `tokenizer.json` 2,203,239 字节
  - `vocabulary.txt` 459,861 字节
  - `config.json` 2,370 字节
  - `.gitattributes` 1,477 字节、`README.md` 1,998 字节
- 运行时 `FasterWhisperEngine` 始终传 `local_files_only=True` 并加载本地目录，不访问 Hugging Face 或任何付费服务。默认 `--language zh`。
- 其它机器复现需按上述命令或手动下载同一模型目录到 `artifacts/models/speech`；未修改 `scripts/setup.ps1` 自动下载，是否把模型下载纳入安装脚本待用户决定。

## 3. 设备选择与降级策略

- 探测：`ctranslate2.get_cuda_device_count() > 0`（可在测试/调用方注入 `device_probe` 替换）。
- 默认优先 GPU（`device="cuda"`, `compute_type="float16"`）；若探测无 CUDA → 使用 CPU（`int8`），结果 `degraded=true`、`degraded_reason="未检测到可用的 CUDA GPU，当前已降级到 CPU 转写"`。
- 若 GPU 模型加载失败 → 自动改用 CPU 加载，结果 `degraded=true`、`degraded_reason="GPU 模型加载失败，当前已降级到 CPU 转写"`；若 GPU 推理失败/显存不足 → 自动改用 CPU 重试，结果 `degraded=true`、`degraded_reason="GPU 推理失败或显存不足，当前已降级到 CPU 转写"`。
- 若 CPU 加载也失败 → `503 SPEECH_MODEL_UNAVAILABLE`（模型损坏/不可用）；模型目录缺失必要文件 → `503 SPEECH_MODEL_MISSING`。
- 显式 `prefer_gpu=False`（或实测 CLI `--device cpu`）时使用 CPU 且不标记降级。
- 默认并发上限 1（`asyncio.Semaphore`），新请求排队；阻塞加载/推理均在 `asyncio.to_thread` 执行。

## 4. 真实本机转写实测（2026-12-20）

固定夹具：`backend/tests/fixtures/audio/wuhan_shanghai.wav`（Windows SAPI Microsoft Huihui 合成，内容“两个人从武汉去上海，坐高铁二等座。”；218,470 字节；Whisper 识别音频时长 4.9529375 秒）。夹具将随提交入库。模型权重在主工作树 `artifacts/models/speech` 本地存在（被 `.gitignore` 忽略，未提交）；默认自动化测试不依赖真实权重，统一使用受控替身，新机器需按 2.2 节手动下载模型目录后才能复现实测。

### 4.1 代码审查修复后本次复测

在 `backend` 目录执行指定命令（`--runs 2` 第 1 次含模型加载，第 2 次为热推理；未设置额外环境变量，引擎内部仍 `local_files_only=True` 严格离线）：

```powershell
python -X utf8 -m app.speech.benchmark --audio tests/fixtures/audio/wuhan_shanghai.wav --model-dir ..\artifacts\models\speech --device auto --runs 2
```

本次真实输出（2026-12-20，退出码 0）：

| 项目 | 实际值 |
| --- | --- |
| 音频 / 字节 / MIME | `wuhan_shanghai.wav` / `218470` / `audio/wav` |
| 模型目录文件 | `.gitattributes`、`README.md`、`config.json`、`model.bin`、`tokenizer.json`、`vocabulary.txt` |
| 请求设备 | `auto` |
| 第 1 次（含加载） | `3.645` 秒（`elapsed_seconds=3.645`），`device=cuda`、`degraded=false`、`degraded_reason=null` |
| 第 2 次（热推理） | `0.576` 秒（`elapsed_seconds=0.576`），`device=cuda`、`degraded=false`、`degraded_reason=null` |
| 转写文本（两次一致） | `两个人从武汉去上海,坐高铁二等坐。` |
| language / duration_seconds / model | `zh` / `4.9529375` / `faster-whisper-small` |
| GPU 显存采样（torch.cuda.mem_get_info，MB） | `baseline=1081.5`、`peak=1739.5`、`after=1675.5` |

说明与如实记录：

- 本次为修复后重新实测的真实输出；GPU 路径实际加载并推理成功，未发生降级。真实识别文本为 `两个人从武汉去上海,坐高铁二等坐。`（Whisper small 对夹具输出半角逗号且“座”识别为同音“坐”）；接口返回可编辑文本，用户可人工修改后再发送，不做自动提交。
- 显存采样显示基线 1081.5 MB、峰值 1739.5 MB、结束后 1675.5 MB（模型常驻显存约 594～658 MB，视机器负载波动）。`degraded=true` 与 CPU 自动降级路径由受控替身测试覆盖（见第 5 节）。

### 4.2 历史实测记录（保留原 W04 首次实测数据）

首次实测命令（`HF_HUB_OFFLINE=1`；GPU auto 与 CPU 两条）：

```powershell
$env:HF_HUB_OFFLINE = '1'
python -X utf8 -m app.speech.benchmark --audio tests/fixtures/audio/wuhan_shanghai.wav --model-dir ..\artifacts\models\speech --device auto --runs 2
python -X utf8 -m app.speech.benchmark --audio tests/fixtures/audio/wuhan_shanghai.wav --model-dir ..\artifacts\models\speech --device cpu --runs 2
```

历史真实结果（GPU 使用 `device="cuda"`、`compute_type="float16"`；CPU 使用 `compute_type="int8"`）：

| 设备 | 运行 | 耗时（秒） | 设备/降级 | 转写文本 | 显存测量（torch.cuda.mem_get_info 采样，单位 MB） |
| --- | --- | --- | --- | --- | --- |
| GPU（auto） | 第 1 次（含加载） | 3.882 | `cuda` / `degraded=false` | 两个人从武汉去上海,坐高铁二等坐。 | 基线 6903.1，峰值 7671.8，结束后 1675.5 |
| GPU（auto） | 第 2 次（热推理） | 1.432 | `cuda` / `degraded=false` | 两个人从武汉去上海,坐高铁二等坐。 | 同上（进程内模型常驻） |
| CPU（`--device cpu`） | 第 1 次（含加载） | 6.377 | `cpu` / `degraded=false` | 两个人从武汉去上海,坐高铁二等坐。 | 基线 6946.5，峰值 7018.0，结束后 6929.5 |

历史说明：当时本机同时存在其它 GPU 程序导致基线偏高（峰值减基线约 768.7 MB）；更早空闲测量 GPU 基线 1081.5 MB、峰值 1739.5 MB、结束后 1675.5 MB，对应第 1/2 次耗时 4.006/1.466 秒、CPU 第 1 次 6.322 秒/第 2 次 3.666 秒；数值随机器负载波动。

## 5. 自动化验证命令与真实结果（2026-12-20）

后端（工作目录 `backend`，`railmind` 环境）：

| 命令 | 真实结果 |
| --- | --- |
| `python -m ruff check app tests` | `All checks passed!`（本次审查修复后复验） |
| `python -m mypy app` | `Success: no issues found in 104 source files`（本次审查修复后复验） |
| `python -m pytest -q` | `337 passed in 276.99s (0:04:36)`（本次审查修复后全量复验，含语音与新增用例） |
| `python -m pytest tests/test_speech.py tests/test_speech_runtime.py tests/test_speech_cancellation.py tests/test_speech_endpoint_errors.py tests/test_lockfile.py -q` | ``22 passed in 5.68s`（语音接口/运行时/取消/端点错误/锁文件）` |
| `python -m pip check` | `No broken requirements found.` |

前端（工作目录 `frontend`，本次审查修复后重新运行，无 UI/截图基准变更）：

| 命令 | 真实结果 |
| --- | --- |
| `npm run lint` | 通过（无报错输出） |
| `npx tsc --noEmit` | 通过（无报错输出） |
| `npm test` | `6 passed` 测试文件、`35 passed` 用例（含 `voice.test.ts` 6 项） |
| `npm run build` | 通过（`dist/index.html 7,364.07 kB`，仅有既有依赖 `"use client"` 忽略警告；`main.tsx` 接入既有 `sourceAfterSend()`，无视觉变化） |

Playwright（工作目录仓库根，`python frontend/tests/<script>`；以下为 W04 原验证记录，本次审查修复未改 UI/截图基准，未重新运行）：

| 脚本 | 真实结果 |
| --- | --- |
| `preview.py` | 退出码 0：`OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search`（离线截图基准通过） |
| `chat.py` | 退出码 0：`OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports` |
| `conversations.py` | 退出码 0：`OK: conversations formal service, empty state, auto title, Asia/Shanghai grouping (hidden >7d), server search, rename, delete, persisted-only restore without fabricated replies, read-only state isolation, unknown id 404` |
| `streaming.py` | 退出码 0：`OK: streaming formal chat, progress fold, multi-turn context, markdown with no HTML execution, stop preserving partial, auth failure diagnostic with retry, IME/multiline, scroll follow, refresh restore` |
| `voice.py`（新增） | 退出码 0：`OK: voice recording permission, real waveform and timer, stop transcription fills editable draft without auto-send, voice message source, degraded notice, cancel/draft release, denied/no-device, invalid/error/missing-model preserve draft, page exit releases mic` |

后端新增测试覆盖摘要：

- `test_speech.py`：固定 WAV 夹具 multipart 成功转写与全部响应字段、未知元数据为 `null`、空音频/超大/非法 MIME/损坏音频/缺少 `file` 字段返回 422 标准错误体、模型目录缺失返回 503 `SPEECH_MODEL_MISSING` 且不泄露本机路径、`create_app(speech_service=...)` 注入生效。
- `test_speech_runtime.py`：GPU 可用使用 CUDA 不降级、GPU 加载失败降级 CPU 并标记 `degraded=true` 与中文原因、GPU 推理失败/显存不足降级 CPU、显式 CPU 不标记降级、损坏模型返回 503 `SPEECH_MODEL_UNAVAILABLE`、转写失败映射可重试 503 且不泄露路径/异常、解码错误映射 422 `AUDIO_INVALID`、阻塞推理期间心跳与 `/api/health` 正常响应（`asyncio.to_thread` 移出事件循环）、`max_concurrency=2` 有界并发峰值恰为 2、取消后槽位在底层线程结束前保持占用（第二个请求不进入推理、`max_active=1`、调用方及时收到 `CancelledError`）且不写盘、成功/失败日志不含音频/路径/栈。
- `test_speech_cancellation.py`：取消后底层线程延迟失败只释放一次槽位且后续请求可正常执行。
- `test_speech_endpoint_errors.py`：转写失败/损坏模型/模型缺失端点返回 503 且不泄露路径/异常栈，语音接口不修改会话与消息且响应无 `source`。
- 默认测试全部使用受控 `StubEngine`/假设备探测；真实模型仅用于第 4 节手工实测命令，默认测试不依赖 `artifacts/models/speech` 权重。新机器需按 2.2 节手动下载模型目录。

## 6. 未测项与待用户知悉事项

- **真实麦克风硬件与人工体验**：Playwright 使用浏览器 fake media（stub `getUserMedia`/`MediaRecorder`/`AudioContext`）验证授权、波形、计时、停止、取消与释放轨道；未在真人对着真实麦克风说话、实际系统权限弹窗与噪声环境下做手工体验测试。
- **浏览器兼容性**：自动化仅覆盖 Windows Edge（Chromium，Playwright `channel="msedge"`）；Firefox/Safari 及不同 `MediaRecorder` 编码支持组合未实测（前端按 `MediaRecorder.isTypeSupported` 择优选择 `audio/webm;codecs=opus` → `audio/webm` → `audio/ogg;codecs=opus` → `audio/mp4`）。
- **真实浏览器录音直连真实后端转写**：前端 E2E 除“模型缺失（真实后端 503）”外，转写响应由 `page.route` 模拟；真实后端音频校验、真实 faster-whisper 转写由后端 pytest 与第 4 节实测覆盖，未在浏览器中用真实录音做完整端到端真实模型转写。
- **流式/边说边转**：当前实现为停止录音后单次 multipart 上传并返回整段文本，不支持边录边出字。
- **真实 GPU 显存不足/驱动故障自动降级**：降级逻辑由受控替身（模拟加载/推理异常）覆盖，未在真实 GPU 上人为制造 OOM 或驱动故障验证。
- **真实模型文件损坏恢复**：模型缺失为真实目录缺失场景；模型损坏返回 503 由替身加载失败覆盖，未实际破坏真实权重文件反复修复验证。
- **长音频与多请求并发性能**：仅实测约 5 秒固定夹具；更长录音的耗时/准确度以及多路真实推理排队表现未测（默认并发上限 1，有界并发逻辑由替身验证）。
- **待用户知悉的契约补充**：`POST /api/audio/transcriptions` 成功响应新增 `language`、`duration_seconds`、`model`、`device`、`degraded`、`degraded_reason` 元数据字段（`text` 为既有契约字段）；错误码 `AUDIO_MISSING`、`AUDIO_EMPTY`、`AUDIO_TOO_LARGE`、`AUDIO_TYPE_UNSUPPORTED`、`AUDIO_INVALID`、`SPEECH_MODEL_MISSING`、`SPEECH_MODEL_UNAVAILABLE`、`SPEECH_TRANSCRIPTION_FAILED` 及 multipart 字段名 `file` 为本次实现明确约定，待用户确认或调整。
- **模型安装流程**：模型权重不随仓库提交，新机器需手动下载 `Systran/faster-whisper-small` 到 `artifacts/models/speech`；是否将下载步骤写入 `scripts/setup.ps1` 待用户决定。
- **全量 `scripts/check.ps1`**：已把 `voice.py` 追加到 Playwright 列表，并在 W04 最终集成分支完整运行通过，见第 7 节。

## 7. W04 集成交付最终全量复验（2026-12-20）

- 提交 `ce3166f` 修复了完整检查发现的转写完成后输入框聚焦时序竞态：原实现 `onComplete` 中 `setVoice(false)` 后立即用 `requestAnimationFrame` 聚焦尚未重新挂载的 textarea，偶发 `document.activeElement` 不是“出行需求”；现改为记录 `pendingFocus` 并在 `voice` 关闭后的 `useEffect` 中聚焦，`voice.py` 稳定通过。
- 全量 `scripts/check.ps1` 真实运行过程：第 1 次仅 `voice.py` 因上述聚焦竞态失败（其余全部通过）；修复后第 2 次除既有 `trips.py` 1 字节 PNG 截图抖动外全部通过，单独重跑 `frontend/tests/trips.py` 输出 `Trips OK`；第 3 次完整运行退出码 0，汇总“全部已执行检查通过”（Ruff、mypy、后端 `337 passed`、NLP/铁路实验测试、ESLint、TypeScript、Vitest 6 文件 35 用例、Vite 生产构建、preview/chat/planner/comparison/trips/studio/conversations/streaming/knowledge/voice 共 10 个 Playwright 与视觉回归脚本）。
