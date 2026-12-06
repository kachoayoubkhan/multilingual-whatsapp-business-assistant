import io
import shutil
import wave

import pytest
from test_whatsapp import synthetic_wav

from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.services.audio import preprocess_audio


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="Local FFmpeg/FFprobe not on PATH; also available in the Docker image",
)
def test_actual_local_ffmpeg_normalizes_generated_synthetic_audio():
    normalized = preprocess_audio(synthetic_wav(), Settings(_env_file=None))
    with wave.open(io.BytesIO(normalized), "rb") as stream:
        assert stream.getnchannels() == 1
        assert stream.getframerate() == 16000
        assert stream.getsampwidth() == 2
    encoded = preprocess_audio(normalized, Settings(_env_file=None), outbound=True)
    assert encoded.startswith(b"OggS")
