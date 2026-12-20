from __future__ import annotations


class SpeechError(Exception):
    code: str = "SPEECH_ERROR"
    retryable: bool = False

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AudioValidationError(SpeechError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = False


class SpeechModelMissingError(SpeechError):
    code = "SPEECH_MODEL_MISSING"
    retryable = False

    def __init__(self) -> None:
        super().__init__(
            "本地语音模型尚未安装，请运行 scripts/setup.ps1 或按文档下载模型到 "
            "artifacts/models/speech 后重试"
        )


class SpeechModelUnavailableError(SpeechError):
    code = "SPEECH_MODEL_UNAVAILABLE"
    retryable = False

    def __init__(self) -> None:
        super().__init__("本地语音模型无法加载，请重新安装或修复模型文件后重试")


class SpeechTranscriptionError(SpeechError):
    code = "SPEECH_TRANSCRIPTION_FAILED"
    retryable = True

    def __init__(
        self,
        message: str = "语音转写失败，请稍后重试；若持续失败请检查本地语音模型文件",
    ) -> None:
        super().__init__(message)
