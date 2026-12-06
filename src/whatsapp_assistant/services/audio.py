"""Bounded local decoding, with no shell, network protocols, or original file names."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from whatsapp_assistant.adapters.meta import ProviderError


def preprocess_audio(content: bytes, settings, *, outbound=False) -> bytes:
    if not 0 < len(content) <= settings.media_max_bytes:
        raise ProviderError("media_size_limit")
    with TemporaryDirectory(prefix="wa-audio-") as directory:
        source = Path(directory) / "input.bin"
        target = Path(directory) / ("output.ogg" if outbound else "output.wav")
        source.write_bytes(content)
        try:
            result = subprocess.run(
                [
                    settings.ffprobe_binary,
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-format_whitelist",
                    "aac,amr,flac,mp3,mov,ogg,wav",
                    "-show_entries",
                    "format=duration:stream=codec_type",
                    "-of",
                    "json",
                    str(source),
                ],
                capture_output=True,
                timeout=10,
                check=True,
            )
            details = json.loads(result.stdout)
            duration = float(details["format"]["duration"])
            if not 0 < duration <= settings.audio_max_seconds or not details.get("streams"):
                raise ProviderError("audio_duration_limit")
            if any(stream["codec_type"] != "audio" for stream in details["streams"]):
                raise ProviderError("invalid_audio_stream")
            codec = ["-c:a", "libopus", "-b:a", "32k"] if outbound else ["-c:a", "pcm_s16le"]
            subprocess.run(
                [
                    settings.ffmpeg_binary,
                    "-nostdin",
                    "-v",
                    "error",
                    "-threads",
                    "1",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-format_whitelist",
                    "aac,amr,flac,mp3,mov,ogg,wav",
                    "-i",
                    str(source),
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-t",
                    str(settings.audio_max_seconds),
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    *codec,
                    "-y",
                    str(target),
                ],
                capture_output=True,
                timeout=30,
                check=True,
            )
            if not target.is_file() or not 0 < target.stat().st_size <= settings.media_max_bytes:
                raise ProviderError("processed_audio_size_limit")
            return target.read_bytes()
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError):
            raise ProviderError("audio_preprocessing_failed") from None
