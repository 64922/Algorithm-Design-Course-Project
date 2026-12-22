from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any

import httpx
from conversations import _running_service
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "frontend" / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "frontend" / "tests"))


def _valid_wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(b"\x00\x01" * 1600)
    return buffer.getvalue()


def _install_voice_stubs(page: Any) -> None:
    wav_base64 = base64.b64encode(_valid_wav_bytes()).decode("ascii")
    page.add_init_script(
        f"""
        window.__voiceHarness = {{
          getUserMediaCalls: 0,
          tracksCreated: 0,
          tracksStopped: 0,
          audioContexts: 0,
          audioClosed: 0,
          recorderStarts: 0,
          recorderStops: 0,
          mode: 'ok',
          wavBase64: {json.dumps(wav_base64)},
        }};
        function decodeWav() {{
          const binary = atob(window.__voiceHarness.wavBase64);
          const bytes = new Uint8Array(binary.length);
          for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
          return bytes;
        }}
        Object.defineProperty(navigator, 'mediaDevices', {{
          configurable: true,
          value: {{
            getUserMedia: async () => {{
              window.__voiceHarness.getUserMediaCalls += 1;
              const mode = window.__voiceHarness.mode;
              if (mode === 'deny') {{
                const error = new Error('permission denied');
                error.name = 'NotAllowedError';
                throw error;
              }}
              if (mode === 'nodevice') {{
                const error = new Error('no device');
                error.name = 'NotFoundError';
                throw error;
              }}
              const track = {{
                stopped: false,
                stop() {{
                  if (this.stopped) return;
                  this.stopped = true;
                  window.__voiceHarness.tracksStopped += 1;
                }},
              }};
              window.__voiceHarness.tracksCreated += 1;
              window.__voiceHarness.lastTrack = track;
              return {{
                getTracks: () => [track],
                getAudioTracks: () => [track],
              }};
            }},
          }},
        }});
        class FakeMediaRecorder {{
          constructor(stream, options) {{
            this.stream = stream;
            this.mimeType = (options && options.mimeType) || 'audio/webm';
            this.state = 'inactive';
            this.ondataavailable = null;
            this.onstop = null;
            this.onerror = null;
          }}
          static isTypeSupported(type) {{
            return type.startsWith('audio/webm') || type.startsWith('audio/ogg');
          }}
          start() {{
            this.state = 'recording';
            window.__voiceHarness.recorderStarts += 1;
          }}
          stop() {{
            if (this.state === 'inactive') return;
            this.state = 'inactive';
            window.__voiceHarness.recorderStops += 1;
            setTimeout(() => {{
              try {{
                if (this.ondataavailable) {{
                  const bytes = decodeWav();
                  this.ondataavailable({{data: new Blob([bytes], {{type: this.mimeType}})}});
                }}
              }} catch (error) {{}}
              try {{
                if (this.onstop) this.onstop({{}});
              }} catch (error) {{}}
            }}, 30);
          }}
        }}
        window.MediaRecorder = FakeMediaRecorder;
        class FakeAnalyser {{
          constructor() {{
            this.fftSize = 64;
            this.frequencyBinCount = 32;
            this.smoothingTimeConstant = 0.7;
            this.frame = 0;
          }}
          getByteFrequencyData(array) {{
            this.frame += 1;
            for (let i = 0; i < array.length; i++) {{
              const value = 70 + 45 * Math.sin(this.frame * 0.31 + i * 0.7) + (i % 4) * 9;
              array[i] = Math.max(0, Math.min(255, Math.floor(value)));
            }}
          }}
        }}
        class FakeAudioContext {{
          constructor() {{
            this.state = 'running';
            this.analyser = null;
            window.__voiceHarness.audioContexts += 1;
          }}
          createMediaStreamSource() {{
            return {{connect() {{}}, disconnect() {{}}}};
          }}
          createAnalyser() {{
            this.analyser = new FakeAnalyser();
            return this.analyser;
          }}
          resume() {{
            this.state = 'running';
            return Promise.resolve();
          }}
          close() {{
            this.state = 'closed';
            window.__voiceHarness.audioClosed += 1;
            return Promise.resolve();
          }}
        }}
        window.AudioContext = FakeAudioContext;
        window.webkitAudioContext = FakeAudioContext;
        """
    )


def _ok_payload(text: str, *, degraded: bool = False) -> dict[str, Any]:
    return {
        "text": text,
        "language": "zh",
        "duration_seconds": 1.2,
        "model": "faster-whisper-small",
        "device": "cpu" if degraded else "cuda",
        "degraded": degraded,
        "degraded_reason": (
            "未检测到可用的 CUDA GPU，当前已降级到 CPU 转写" if degraded else None
        ),
    }


def _error_payload(code: str, message: str, retryable: bool) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "retryable": retryable,
            "request_id": "voice-e2e-request",
        }
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-voice-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _running_service(tmp_path) as (base, _db, _log):
            with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="msedge")
                    page = browser.new_page(
                        viewport={"width": 1440, "height": 900},
                        reduced_motion="reduce",
                    )
                    _install_voice_stubs(page)
                    page.set_default_timeout(8000)
                    errors: list[str] = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    upload_requests: list[dict[str, Any]] = []
                    hanging_routes: list[Any] = []
                    state = {"mode": "success"}
                    message_posts: list[dict[str, Any]] = []

                    def handle_upload(route: Any) -> None:
                        request = route.request
                        upload_requests.append(
                            {
                                "content_type": request.headers.get("content-type", ""),
                                "body": request.post_data_buffer or b"",
                            }
                        )
                        mode = state["mode"]
                        if mode == "passthrough":
                            route.continue_()
                            return
                        if mode == "hang":
                            hanging_routes.append(route)
                            return
                        if mode == "success":
                            route.fulfill(
                                status=200,
                                content_type="application/json",
                                body=json.dumps(
                                    _ok_payload("两个人从武汉去上海，坐高铁二等座。"),
                                    ensure_ascii=False,
                                ),
                            )
                            return
                        if mode == "degraded":
                            route.fulfill(
                                status=200,
                                content_type="application/json",
                                body=json.dumps(
                                    _ok_payload("降级转写文字", degraded=True),
                                    ensure_ascii=False,
                                ),
                            )
                            return
                        if mode == "invalid":
                            route.fulfill(
                                status=422,
                                content_type="application/json",
                                body=json.dumps(
                                    _error_payload(
                                        "AUDIO_INVALID", "音频内容无效或已损坏", False
                                    ),
                                    ensure_ascii=False,
                                ),
                            )
                            return
                        if mode == "error503":
                            route.fulfill(
                                status=503,
                                content_type="application/json",
                                body=json.dumps(
                                    _error_payload(
                                        "SPEECH_TRANSCRIPTION_FAILED",
                                        "语音转写失败，请稍后重试",
                                        True,
                                    ),
                                    ensure_ascii=False,
                                ),
                            )
                            return
                        route.abort()

                    page.route("**/api/audio/transcriptions", handle_upload)

                    def on_request(request: Any) -> None:
                        if (
                            request.method == "POST"
                            and request.url.endswith("/messages")
                            and "/api/conversations/" in request.url
                        ):
                            try:
                                message_posts.append(json.loads(request.post_data or "{}"))
                            except json.JSONDecodeError:
                                pass

                    page.on("request", on_request)
                    loc = page.locator
                    textarea = loc("textarea[aria-label='出行需求']")

                    page.goto(f"{base}/", wait_until="networkidle")

                    def harness() -> dict[str, Any]:
                        return dict(page.evaluate("window.__voiceHarness"))

                    def start_recording() -> None:
                        page.get_by_label("语音听写", exact=True).click()
                        expect(loc(".voice")).to_be_visible()
                        expect(page.get_by_label("停止录音并转写")).to_be_visible()

                    def stop_transcribing() -> None:
                        page.get_by_label("停止录音并转写").click()

                    # 1. 授权后真实录音界面：波形、计时、停止转写、填入草稿可编辑且不自动发送。
                    textarea.fill("原有草稿：")
                    before = harness()
                    start_recording()
                    page.wait_for_function(
                        "() => /语音听写\\s+00:0[1-9]/.test("
                        "document.querySelector('.voice > span')?.textContent || '')",
                        timeout=4000,
                    )
                    levels_a = loc(".wave.live i").evaluate_all(
                        "els => els.map(el => el.getAttribute('data-level'))"
                    )
                    page.wait_for_function(
                        """previous => {
                          const current = Array.from(
                            document.querySelectorAll('.wave.live i')
                          ).map(el => el.getAttribute('data-level'));
                          return current.length === previous.length &&
                            current.some((value, index) => value !== previous[index]);
                        }""",
                        arg=levels_a,
                        timeout=4000,
                    )
                    levels_b = loc(".wave.live i").evaluate_all(
                        "els => els.map(el => el.getAttribute('data-level'))"
                    )
                    assert len(levels_a) == 23
                    assert len(set(levels_a)) > 1
                    assert levels_a != levels_b
                    after_start = harness()
                    assert after_start["getUserMediaCalls"] == before["getUserMediaCalls"] + 1
                    assert after_start["tracksCreated"] == before["tracksCreated"] + 1
                    assert after_start["audioContexts"] == before["audioContexts"] + 1
                    assert after_start["tracksStopped"] == before["tracksStopped"]
                    assert loc(".thread .question").count() == 0

                    state["mode"] = "success"
                    upload_count = len(upload_requests)
                    stop_transcribing()
                    expect(textarea).to_be_visible()
                    expect(textarea).to_have_value(
                        "原有草稿：两个人从武汉去上海，坐高铁二等座。"
                    )
                    page.wait_for_timeout(80)
                    assert (
                        page.evaluate("document.activeElement?.getAttribute('aria-label')")
                        == "出行需求"
                    )
                    assert loc(".thread .question").count() == 0
                    assert api.get("/api/conversations").json()["items"] == []
                    assert len(upload_requests) == upload_count + 1
                    upload = upload_requests[-1]
                    assert "multipart/form-data" in upload["content_type"]
                    assert b'name="file"' in upload["body"]
                    assert b"filename=" in upload["body"]
                    after_stop = harness()
                    assert after_stop["tracksStopped"] == after_start["tracksStopped"] + 1
                    assert after_stop["audioClosed"] == after_start["audioClosed"] + 1

                    # 2. 编辑草稿后手动发送，消息来源为 voice；随后发送恢复为 text。
                    page.keyboard.press("End")
                    page.keyboard.type("，靠窗")
                    edited = "原有草稿：两个人从武汉去上海，坐高铁二等座。，靠窗"
                    expect(textarea).to_have_value(edited)
                    page.get_by_label("发送消息").click()
                    expect(loc(".thread .question")).to_have_count(1)
                    expect(page.get_by_label("发送消息")).to_be_visible(timeout=10000)
                    assert message_posts[-1]["source"] == "voice"
                    assert message_posts[-1]["content"] == edited
                    textarea.fill("下一条文字消息")
                    page.get_by_label("发送消息").click()
                    expect(loc(".thread .question")).to_have_count(2)
                    expect(page.get_by_label("发送消息")).to_be_visible(timeout=10000)
                    assert message_posts[-1]["source"] == "text"
                    assert message_posts[-1]["content"] == "下一条文字消息"

                    # 3. 降级提示：保留草稿并提示当前已降级到 CPU 转写。
                    page.get_by_title("新建对话").click()
                    textarea = loc("textarea[aria-label='出行需求']")
                    textarea.fill("保留草稿：")
                    state["mode"] = "degraded"
                    start_recording()
                    stop_transcribing()
                    expect(textarea).to_be_visible()
                    expect(textarea).to_have_value("保留草稿：降级转写文字")
                    expect(loc(".voiceStatus")).to_contain_text("当前已降级到 CPU 转写")
                    textarea.fill("")

                    # 4. 取消录音：保留草稿、释放麦克风、不上传。
                    textarea.fill("取消保留草稿")
                    state["mode"] = "success"
                    before_cancel = harness()
                    uploads_before = len(upload_requests)
                    start_recording()
                    page.wait_for_timeout(120)
                    page.get_by_label("取消听写").click()
                    expect(textarea).to_be_visible()
                    expect(textarea).to_have_value("取消保留草稿")
                    assert len(upload_requests) == uploads_before
                    after_cancel = harness()
                    assert after_cancel["tracksStopped"] == before_cancel["tracksStopped"] + 1
                    assert after_cancel["audioClosed"] == before_cancel["audioClosed"] + 1

                    # 5. 转写请求期间取消：保留草稿、不写入识别文字。
                    textarea.fill("转写取消保留草稿")
                    state["mode"] = "hang"
                    start_recording()
                    stop_transcribing()
                    expect(loc(".voice")).to_contain_text("正在转写")
                    page.get_by_label("取消听写").click()
                    expect(textarea).to_be_visible()
                    expect(textarea).to_have_value("转写取消保留草稿")
                    for route in hanging_routes:
                        try:
                            route.abort()
                        except Exception:
                            pass

                    # 6. 拒权与无设备：中文反馈且保留原草稿。
                    for mode, expected_text in (
                        ("deny", "麦克风权限被拒绝"),
                        ("nodevice", "未检测到可用的麦克风"),
                    ):
                        textarea.fill(f"{mode}-保留草稿")
                        page.evaluate("mode => { window.__voiceHarness.mode = mode }", mode)
                        page.get_by_label("语音听写", exact=True).click()
                        expect(loc(".voice [role='alert']")).to_contain_text(expected_text)
                        page.get_by_label("取消听写").click()
                        expect(textarea).to_be_visible()
                        expect(textarea).to_have_value(f"{mode}-保留草稿")
                    page.evaluate("() => { window.__voiceHarness.mode = 'ok' }")

                    # 7. 无效音频、转写错误、模型缺失（真实后端 503）均保留草稿。
                    for mode, expected_text in (
                        ("invalid", "音频无效"),
                        ("error503", "语音转写失败"),
                        ("passthrough", "本地语音模型尚未安装"),
                    ):
                        textarea.fill(f"{mode}-保留草稿")
                        state["mode"] = mode
                        start_recording()
                        stop_transcribing()
                        expect(loc(".voice [role='alert']")).to_contain_text(expected_text)
                        page.get_by_label("取消听写").click()
                        expect(textarea).to_be_visible()
                        expect(textarea).to_have_value(f"{mode}-保留草稿")

                    # 8. 退出页面（切换到我的行程）释放麦克风与音频上下文，草稿保留。
                    state["mode"] = "success"
                    textarea.fill("退出释放草稿")
                    before_exit = harness()
                    start_recording()
                    page.get_by_title("我的行程", exact=True).click()
                    expect(loc(".voice")).to_have_count(0)
                    after_exit = harness()
                    assert after_exit["tracksStopped"] == before_exit["tracksStopped"] + 1
                    assert after_exit["audioClosed"] == before_exit["audioClosed"] + 1
                    page.get_by_title("智能出行", exact=True).click()
                    expect(loc("textarea[aria-label='出行需求']")).to_have_value("退出释放草稿")
                    assert page.evaluate("Object.keys(localStorage).length") == 0
                    assert not errors, errors
                    browser.close()
                    print(
                        "OK: voice recording permission, real waveform and timer, stop "
                        "transcription fills editable draft without auto-send, voice message "
                        "source, degraded notice, cancel/draft release, denied/no-device, "
                        "invalid/error/missing-model preserve draft, page exit releases mic"
                    )


if __name__ == "__main__":
    main()
