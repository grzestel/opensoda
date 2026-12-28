#!/usr/bin/env python3
import argparse
import asyncio
import logging
import os
import re
import tempfile
import wave
from functools import partial
from pathlib import Path

from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

_LOGGER = logging.getLogger(__name__)
_TRANSCRIPT_LINE = re.compile(r"^\[\s*\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\]\s*(.*)$")
_PACK_VERSION = re.compile(r"^\d+(?:\.\d+)*$")


def find_latest_pack(pack_root: str) -> str:
    candidates = []
    for configs_path in Path(pack_root).glob("*/SODAModels/configs"):
        if not configs_path.is_dir():
            continue

        pack_path = configs_path.parent.parent
        version = pack_path.name
        if _PACK_VERSION.fullmatch(version):
            version_key = tuple(int(part) for part in version.split("."))
            candidates.append((version_key, pack_path))

    if not candidates:
        raise FileNotFoundError(
            f"No Polish SODA pack found under {pack_root}; expected "
            "<version>/SODAModels/configs"
        )

    return str(max(candidates, key=lambda candidate: candidate[0])[1])


class OpenSodaEventHandler(AsyncEventHandler):
    def __init__(self, binary: str, default_lang: str, pack_path: str, domain: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.binary = binary
        self.default_lang = default_lang
        self.pack_path = pack_path
        self.domain = domain
        self.audio_bytes = bytearray()
        self.sample_rate = 16000
        self.sample_width = 2
        self.channels = 1

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            models_path = os.path.join(self.pack_path, "SODAModels")
            if not os.path.isdir(models_path):
                models_path = self.pack_path
            info = Info(
                asr=[
                    AsrProgram(
                        name="opensoda",
                        description="On-device SODA speech recognition",
                        attribution=Attribution(
                            name="opensoda",
                            url="https://github.com/AuroraWright/opensoda",
                        ),
                        installed=True,
                        version="0.1.0",
                        models=[
                            AsrModel(
                                name=f"soda-{self.default_lang}",
                                description=f"Chrome SODA pack ({self.default_lang})",
                                attribution=Attribution(
                                    name="Google Chrome SODA pack (local)",
                                    url="https://www.google.com/chrome/",
                                ),
                                installed=os.path.isdir(os.path.join(models_path, "configs")),
                                languages=[self.default_lang],
                                version="local",
                            )
                        ],
                    )
                ]
            )
            await self.write_event(info.event())
            return True

        if Transcribe.is_type(event.type):
            self.audio_bytes.clear()
            return True

        if AudioStart.is_type(event.type):
            audio_start = AudioStart.from_event(event)
            self.sample_rate = audio_start.rate
            self.sample_width = audio_start.width
            self.channels = audio_start.channels
            self.audio_bytes.clear()
            return True

        if AudioChunk.is_type(event.type):
            chunk = AudioChunk.from_event(event)
            self.audio_bytes.extend(chunk.audio)
            return True

        if AudioStop.is_type(event.type):
            try:
                text = await self._run_transcribe()
                await self.write_event(Transcript(text=text).event())
            except (OSError, RuntimeError) as err:
                _LOGGER.exception("OpenSODA transcription failed")
                await self.write_event(Error(text=str(err)).event())
            finally:
                self.audio_bytes.clear()
            return True

        return True

    async def _run_transcribe(self) -> str:
        if not self.audio_bytes:
            return ""

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            wav_path = tmp.name

        try:
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(self.channels)
                wf.setsampwidth(self.sample_width)
                wf.setframerate(self.sample_rate)
                wf.writeframes(self.audio_bytes)

            cmd = [
                self.binary,
                "--pack",
                self.pack_path,
                "--domain",
                self.domain,
                wav_path,
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                detail = stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"soda_transcribe exited with {proc.returncode}: {detail}")

            output = stdout.decode("utf-8", errors="replace").strip()
            transcript = [
                match.group(1).strip()
                for line in output.splitlines()
                if (match := _TRANSCRIPT_LINE.match(line))
            ]
            if output and not transcript:
                raise RuntimeError(f"Unexpected soda_transcribe output: {output}")
            return " ".join(text for text in transcript if text)
        finally:
            if os.path.exists(wav_path):
                os.unlink(wav_path)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--uri", required=True)
    parser.add_argument("--pack-root", required=True)
    parser.add_argument("--domain", default="CAPTION")
    parser.add_argument("--binary", required=True)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    try:
        pack_path = find_latest_pack(args.pack_root)
    except FileNotFoundError as err:
        parser.error(str(err))

    _LOGGER.info("Using Polish SODA pack at %s", pack_path)
    server = AsyncServer.from_uri(args.uri)
    handler = partial(
        OpenSodaEventHandler,
        args.binary,
        "pl-PL",
        pack_path,
        args.domain,
    )
    await server.run(handler)


if __name__ == "__main__":
    asyncio.run(main())
