from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
if str(FRONTEND / "tests") not in sys.path:
    sys.path.insert(0, str(FRONTEND / "tests"))
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.database.migrate import upgrade_database  # noqa: E402
from conversations import _free_port, _kill_tree, _wait_health  # noqa: E402
from ticketing_mock import ticketing_reply  # noqa: E402

MODEL = "deepseek-e2e-mock"
TEST_KEY = "sk-e2e-test-key-not-real"
SCROLL_INITIAL = "\n\n".join(
    f"第{index}行：这是一段用于验证上翻停止跟随的长文本内容，包含足够多的文字以确保产生滚动条。"
    for index in range(1, 31)
)


def knowledge_reply(system: str, last_user: str) -> str | None:
    match = re.search(
        r"【上下文来源：KNOWLEDGE】\s*(\[.*?\])\s*【知识问答规则】",
        system,
        re.S,
    )
    if match is None:
        return None
    try:
        evidence = json.loads(match.group(1))
    except (ValueError, TypeError):
        evidence = []
    if "伪造引用" in last_user:
        return "退票费一律按票价5%计 [E9]"
    if "无依据费率" in last_user or "99%" in last_user:
        return "开车前48小时以上退票按票价99%计 [E1]"
    if "无引用测试" in last_user:
        return "退票费按票价5%计"
    if "越权测试" in last_user:
        return "已为您调用 prepare_booking 创建订单 [E1]"
    if "多引用退票费测试" in last_user and len(evidence) >= 2:
        lines: list[str] = []
        for index, item in enumerate(evidence[:2], start=1):
            raw = str(item.get("content", "")).replace("\r", "").strip()
            parts = [line.strip() for line in raw.splitlines() if line.strip()]
            body = " ".join(parts[1:]) if len(parts) > 1 else (parts[0] if parts else "")
            body = body.replace("已", "").replace("[", "（").replace("]", "）")
            if len(body) > 360:
                cut = body[:360]
                position = max(cut.rfind("。"), cut.rfind("；"), cut.rfind("，"))
                body = cut[: position + 1] if position > 60 else cut
            lines.append(f"根据官方资料：{body} [E{index}]")
        if all(line.strip() for line in lines):
            return "\n".join(lines)
    if not evidence or not isinstance(evidence[0], dict):
        return "资料不足，请通过铁路12306官网确认。"
    content = str(evidence[0].get("content", "")).replace("\r", "").strip()
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    body = " ".join(lines[1:]) if len(lines) > 1 else (lines[0] if lines else "")
    body = body.replace("已", "").replace("[", "（").replace("]", "）")
    if len(body) > 420:
        cut = body[:420]
        position = max(cut.rfind("。"), cut.rfind("；"), cut.rfind("，"))
        body = cut[: position + 1] if position > 60 else cut
    return f"根据官方资料：{body} [E1]"


class _MockState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.call_counts: dict[str, int] = {}
        self.auth_attempts = 0
        self.release_flow = threading.Event()
        self.release_stop = threading.Event()
        self.release_scroll = threading.Event()
        self.release_branch_stop = threading.Event()

    def next_count(self, key: str) -> int:
        with self.lock:
            value = self.call_counts.get(key, 0) + 1
            self.call_counts[key] = value
            return value


class _MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    state: _MockState

    def log_message(self, format: str, *args: object) -> None:
        return

    def _record(self, body: dict[str, Any]) -> None:
        with self.state.lock:
            self.state.requests.append(body)

    def _json_response(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def _start_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()

    def _write_chunk(
        self,
        *,
        content: str | None = None,
        finish_reason: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "id": "chatcmpl-e2e",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": MODEL,
        }
        if usage is not None:
            payload["choices"] = []
            payload["usage"] = usage
        else:
            delta: dict[str, Any] = {}
            if content is not None:
                delta["content"] = content
            payload["choices"] = [
                {"index": 0, "delta": delta, "finish_reason": finish_reason}
            ]
        data = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        self.wfile.write(data.encode("utf-8"))
        self.wfile.flush()

    def _finish(self, include_usage: bool) -> None:
        self._write_chunk(finish_reason="stop")
        if include_usage:
            self._write_chunk(
                usage={"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12}
            )
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _stream_text(self, chunks: list[str], include_usage: bool) -> None:
        self._start_sse()
        for text in chunks:
            self._write_chunk(content=text)
        self._finish(include_usage)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) if length else b"{}")
        self._record(body)
        messages = body.get("messages", [])
        last_user = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                last_user = str(message.get("content", ""))
                break
        include_usage = bool(
            isinstance(body.get("stream_options"), dict)
            and body["stream_options"].get("include_usage")
        )
        if self.path != "/chat/completions":
            self._json_response(404, {"error": {"message": "not found"}})
            return
        try:
            if "分支版本重试" in last_user:
                attempt = self.state.next_count("branch_retry")
                if attempt == 2:
                    self._json_response(
                        503,
                        {
                            "error": {
                                "message": "service temporarily unavailable",
                                "type": "server_error",
                            }
                        },
                    )
                    return
                self._stream_text(
                    ["版本首答"] if attempt == 1 else ["版本重试成功"],
                    include_usage,
                )
                return
            if "分支重新生成" in last_user:
                attempt = self.state.next_count("branch_regen")
                self._stream_text(
                    ["重新生成首答"] if attempt == 1 else ["重新生成次答"],
                    include_usage,
                )
                return
            if "分支流式停止" in last_user:
                self._start_sse()
                self._write_chunk(content="分支片段一")
                self.state.release_branch_stop.wait(timeout=8)
                self._write_chunk(content="不应出现")
                self._finish(include_usage)
                return
            if "分支第一问" in last_user:
                self._stream_text(["分支第一版回答"], include_usage)
                return
            if "分支追问" in last_user:
                self._stream_text(["追问回答"], include_usage)
                return
            if "分支修改后" in last_user:
                self._stream_text(["修改后的回答"], include_usage)
                return
            if "分支新追问" in last_user:
                self._stream_text(["新分支追问回答"], include_usage)
                return
            if "断线恢复测试" in last_user:
                self._stream_text(["断线恢复成功"], include_usage)
                return
            if "触发认证失败" in last_user:
                with self.state.lock:
                    self.state.auth_attempts += 1
                    attempt = self.state.auth_attempts
                if attempt == 1:
                    self._json_response(
                        401,
                        {
                            "error": {
                                "message": f"invalid api key {TEST_KEY}",
                                "type": "authentication_error",
                            }
                        },
                    )
                    return
                self._stream_text(["认证恢复后的回答"], include_usage)
                return
            if "停止测试" in last_user:
                self._start_sse()
                self._write_chunk(content="停止片段一")
                self.state.release_stop.wait(timeout=5)
                self._write_chunk(content="不应出现")
                self._finish(include_usage)
                return
            if "流式测试" in last_user:
                self._start_sse()
                self._write_chunk(content="第一段流式")
                self.state.release_flow.wait(timeout=8)
                self._write_chunk(content="第二段完成")
                self._finish(include_usage)
                return
            if "滚动测试" in last_user:
                self._start_sse()
                self._write_chunk(content=SCROLL_INITIAL)
                self.state.release_scroll.wait(timeout=8)
                self._write_chunk(content="滚动后续增量")
                self._finish(include_usage)
                return
            if "Markdown测试" in last_user:
                self._stream_text(
                    [
                        "**粗体回答**\n\n- 第一项\n- 第二项\n\n",
                        '<script>window.__htmlExecuted=true</script>',
                        '<img src=x onerror="window.__htmlExecuted=true">',
                        "\n\n| 列 | 值 |\n| --- | --- |\n| A | 1 |",
                    ],
                    include_usage,
                )
                return
            if "多轮第一问" in last_user:
                self._stream_text(["第一问回答：武汉到上海。"], include_usage)
                return
            if "多轮第二问" in last_user:
                self._stream_text(["第二问回答：已收到上下文。"], include_usage)
                return
            system = ""
            for message in messages:
                if message.get("role") == "system":
                    system = str(message.get("content", ""))
                    break
            knowledge = knowledge_reply(system, last_user)
            if knowledge is not None:
                self._stream_text([knowledge], include_usage)
                return
            ticketing = ticketing_reply(system, last_user)
            if ticketing is not None:
                self._stream_text([ticketing], include_usage)
                return
            self._stream_text([f"模拟回复：{last_user}"], include_usage)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return


@contextmanager
def _mock_openai() -> Iterator[tuple[str, _MockState]]:
    state = _MockState()

    class Handler(_MockHandler):
        pass

    Handler.state = state
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", state
    finally:
        state.release_flow.set()
        state.release_stop.set()
        state.release_scroll.set()
        state.release_branch_stop.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def _running_service(
    tmp_path: Path,
    mock_base_url: str,
    *,
    seed: Callable[[str], None] | None = None,
    knowledge_index_dir: Path | None = None,
    experiments_dir: Path | None = None,
    clock_file: Path | None = None,
) -> Iterator[tuple[str, Path, Path]]:
    database_path = tmp_path / "streaming-e2e.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    if seed is not None:
        seed(database_url)
    else:
        upgrade_database(database_url)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update(
        {
            "RAILMIND_DATABASE_URL": database_url,
            "RAILMIND_FRONTEND_DIST": str(FRONTEND / "dist"),
            "RAILMIND_NLP_MODEL_DIR": str(tmp_path / "missing" / "nlp"),
            "RAILMIND_KNOWLEDGE_INDEX_DIR": str(
                knowledge_index_dir or tmp_path / "missing" / "knowledge"
            ),
            "RAILMIND_KNOWLEDGE_EMBEDDING_MODEL_DIR": str(
                tmp_path / "missing" / "bge-small-zh-v1.5"
            ),
            "RAILMIND_KNOWLEDGE_RERANKER_MODEL_DIR": str(
                tmp_path / "missing" / "bge-reranker-base"
            ),
            "RAILMIND_SPEECH_MODEL_DIR": str(tmp_path / "missing" / "speech"),
            **(
                {"RAILMIND_EXPERIMENTS_DIR": str(experiments_dir)}
                if experiments_dir is not None
                else {}
            ),
            "RAILMIND_HOST": "127.0.0.1",
            "RAILMIND_PORT": str(port),
            "RAILMIND_APP_MODE": "production",
            "DEEPSEEK_API_KEY": TEST_KEY,
            "DEEPSEEK_MODEL": "deepseek-flash",
            "DEEPSEEK_BASE_URL": mock_base_url,
            "DEEPSEEK_TIMEOUT_SECONDS": "10",
            "RAILWAY_API_KEY": "",
            "RAILWAY_JISU_APPKEY": "",
            "JISU_API_KEY": "",
            "JISU_APPKEY": "",
        }
    )
    log_path = tmp_path / "uvicorn.log"
    if not (FRONTEND / "dist" / "RailMind.html").is_file():
        raise AssertionError("缺少前端构建，请先在 frontend 执行 npm run build")
    if clock_file is None:
        command = [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
        ]
    else:
        command = [sys.executable, "-c", """
import sys
from datetime import datetime
from pathlib import Path

import uvicorn
from app.agent.tool_registry import create_tool_registry
from app.core.config import Settings
from app.database.session import Database
from app.main import create_app

settings = Settings()
database = Database(settings)
clock_file = Path(sys.argv[1])

def clock():
    return datetime.fromisoformat(clock_file.read_text(encoding="utf-8"))

registry = create_tool_registry(database, clock=clock, settings=settings)
app = create_app(settings, database=database, tool_registry=registry)
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]))
""", str(clock_file), str(port)]
    with log_path.open("wb") as log_stream:
        process = subprocess.Popen(
            command,
            cwd=ROOT / "backend",
            env=env,
            stdout=log_stream,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_health(base, log_path)
            yield base, database_path, log_path
        finally:
            _kill_tree(process)


