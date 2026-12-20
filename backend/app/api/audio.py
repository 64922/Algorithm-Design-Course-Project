from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse

from app.api.errors import error_response
from app.speech.errors import AudioValidationError, SpeechError
from app.speech.schemas import TranscriptionResponse
from app.speech.service import SpeechService

router = APIRouter(tags=["audio"])


@router.post(
    "/audio/transcriptions",
    response_model=TranscriptionResponse,
    summary="将音频转写为可编辑文字",
)
async def transcribe_audio(
    request: Request,
    file: Annotated[UploadFile | None, File()] = None,
) -> TranscriptionResponse | JSONResponse:
    service = cast(SpeechService, request.app.state.speech_service)
    if file is None:
        error = AudioValidationError(
            "AUDIO_MISSING", "请通过 multipart 表单字段 file 上传音频文件"
        )
        return error_response(
            request,
            422,
            code=error.code,
            message=error.message,
            retryable=error.retryable,
        )
    content_type = file.content_type
    try:
        data = await file.read(service.max_audio_bytes + 1)
    finally:
        await file.close()
    try:
        result = await service.transcribe(data, content_type=content_type)
    except SpeechError as error:
        status = 422 if isinstance(error, AudioValidationError) else 503
        return error_response(
            request,
            status,
            code=error.code,
            message=error.message,
            retryable=error.retryable,
        )
    return TranscriptionResponse.from_result(result)
