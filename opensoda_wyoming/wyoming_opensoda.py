#!/usr/bin/env python3
import argparse
import asyncio
import html
import logging
import os
import re
import shutil
import tempfile
import uuid
import wave
from functools import partial
from pathlib import Path, PurePosixPath

from aiohttp import web
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

_LOGGER = logging.getLogger(__name__)
_TRANSCRIPT_LINE = re.compile(r"^\[\s*\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\]\s*(.*)$")
_PACK_VERSION = re.compile(r"^\d+(?:\.\d+)*$")
_RECOGNIZER_CONFIGS = (
    "ONDEVICE_LARGE_CONTINUOUS",
    "ONDEVICE_MEDIUM_CONTINUOUS",
    "ONDEVICE_SMALL_CONTINUOUS",
)
_MAX_UPLOAD_BYTES = 2 * 1024**3
_MAX_UPLOAD_FILES = 100_000
_MODEL_VALIDATION_TIMEOUT = 120
_SHARE_ROOT = Path("/share").resolve()
_PACK_ROOT = "/share/soda_models/pl-PL"
_UPLOAD_PORT = 8099
_PACK_LOCK = asyncio.Lock()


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


def pack_root_from_path(pack_path: str) -> str:
    path = Path(pack_path)
    if path.name == "configs" and path.parent.name == "SODAModels":
        path = path.parent.parent
    elif path.name == "SODAModels":
        path = path.parent
    if _PACK_VERSION.fullmatch(path.name):
        path = path.parent
    return str(path)


def validate_model_pack_structure(pack_path: Path) -> None:
    configs_path = pack_path / "SODAModels" / "configs"
    if not configs_path.is_dir():
        raise ValueError("Brakuje folderu SODAModels/configs")

    for name in _RECOGNIZER_CONFIGS:
        config_path = configs_path / f"{name}.config"
        if config_path.is_file() and config_path.stat().st_size > 0:
            return

    raise ValueError(
        "Brakuje konfiguracji rozpoznawania mowy ONDEVICE_*_CONTINUOUS.config"
    )


async def validate_model_pack(binary: str, domain: str, pack_path: Path) -> None:
    validate_model_pack_structure(pack_path)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as temp_wav:
        wav_path = temp_wav.name

    try:
        with wave.open(wav_path, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\x00\x00" * 1600)

        process = await asyncio.create_subprocess_exec(
            binary,
            "--pack",
            str(pack_path),
            "--domain",
            domain,
            wav_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(
                process.communicate(), timeout=_MODEL_VALIDATION_TIMEOUT
            )
        except asyncio.TimeoutError as err:
            process.kill()
            await process.wait()
            raise ValueError("Weryfikacja modelu przekroczyła limit czasu") from err

        if process.returncode:
            detail = stderr.decode("utf-8", errors="replace").strip()
            if len(detail) > 500:
                detail = detail[:500] + "…"
            message = f"OpenSODA nie może załadować tego modelu (kod {process.returncode})"
            if detail:
                message = f"{message}: {detail}"
            raise ValueError(message)
    finally:
        if os.path.exists(wav_path):
            os.unlink(wav_path)


def parse_model_file_path(
    filename: str, requested_version: str
) -> tuple[str, PurePosixPath, tuple[str, ...]] | None:
    path = PurePosixPath(filename)
    if (
        "__MACOSX" in path.parts
        or path.name.lower() in {".ds_store", "desktop.ini", "thumbs.db"}
        or path.name.startswith("._")
    ):
        return None
    if (
        "\\" in filename
        or "\x00" in filename
        or any(ord(char) < 32 for char in filename)
        or path.is_absolute()
        or any(part in ("..", "") for part in path.parts)
        or re.match(r"^[A-Za-z]:", filename)
    ):
        raise ValueError("Wybrany folder zawiera niebezpieczną ścieżkę")

    model_indexes = [index for index, part in enumerate(path.parts) if part == "SODAModels"]
    if len(model_indexes) > 1:
        raise ValueError("Ścieżka zawiera więcej niż jeden folder SODAModels")

    if model_indexes:
        model_index = model_indexes[0]
        relative_parts = path.parts[model_index:]
        if model_index == 0:
            version = requested_version
            prefix = ()
        else:
            version = path.parts[model_index - 1]
            prefix = path.parts[: model_index - 1]
            if prefix and prefix[-1] != "pl-PL":
                raise ValueError("Wybierz tylko polski folder pl-PL lub jeden folder wersji")
            if requested_version and requested_version != version:
                raise ValueError("Podana wersja nie zgadza się z wybranym folderem")
    elif path.parts and path.parts[0] == "configs":
        version = requested_version
        prefix = ()
        relative_parts = ("SODAModels", *path.parts)
    else:
        raise ValueError("Wybrany folder musi zawierać katalog SODAModels")

    if not _PACK_VERSION.fullmatch(version):
        raise ValueError("Wersja musi być liczbowa, na przykład 1.3071.0")
    if len(relative_parts) < 2:
        raise ValueError("Wybrany folder nie zawiera plików SODAModels")

    return version, PurePosixPath(*relative_parts), prefix


def _upload_page(pack_root: str) -> str:
    try:
        current_version = Path(find_latest_pack(pack_root)).name
        current_status = f"Zainstalowany model: pl-PL {current_version}"
    except FileNotFoundError:
        current_status = (
            "Nie znaleziono jeszcze polskiego modelu. Po imporcie usługa Wyoming "
            "uruchomi się automatycznie."
        )

    page = r"""<!doctype html>
<html lang="pl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OpenSODA — wgraj model</title>
<body style="font:16px sans-serif;max-width:42rem;margin:2rem auto;padding:0 1rem">
<h1>Polski model OpenSODA</h1>
<p id="model-status">__CURRENT_STATUS__</p>
<p>Wybierz pojedynczy folder wersji (np. <code>1.3071.0</code>) albo sam
folder <code>SODAModels</code>. Wersja zostanie wykryta automatycznie;
przy wyborze samego SODAModels wpisz ją poniżej.</p>
<p><strong>Folder modelu Chrome w Windows:</strong><br>
<code>%LOCALAPPDATA%\Google\Chrome\User Data\SODALanguagePacks\pl-PL</code></p>
<p>Otwórz tę lokalizację w Eksploratorze plików, a w panelu wybierz folder
konkretnej wersji, np. <code>1.3071.0</code>. Jeśli folder <code>pl-PL</code>
nie istnieje, Chrome nie pobrał jeszcze polskiego modelu.</p>
<form id="upload-form">
  <input id="model-folder" type="file" webkitdirectory directory multiple required>
  <label>Wersja, jeśli wybrano sam folder SODAModels:
    <input id="model-version" type="text" placeholder="1.3071.0">
  </label>
  <button type="submit">Importuj folder</button>
</form>
<progress id="upload-progress" max="100" value="0" aria-label="Postęp przesyłania"
  style="display:block;width:100%;height:1.2rem;margin:1rem 0;accent-color:#176b35" hidden></progress>
<p id="progress" role="status" aria-live="polite"></p>
<h2>Log działania dodatku</h2>
<pre id="activity-log" role="log" aria-live="polite"
  style="max-height:12rem;overflow:auto;white-space:pre-wrap;background:#f6f8fa;padding:0.75rem"></pre>
<dialog id="verified-dialog">
  <h2>Model zweryfikowany</h2>
  <p id="verified-message"></p>
  <p>Dodaj teraz integrację <strong>Wyoming Protocol</strong>, używając hosta
  <code>core-opensoda-wyoming</code> i portu <code>10300</code>.</p>
  <p>W ustawieniach Asystenta wybierz usługę STT <code>OpenSODA</code> i język
  polski. Jeśli integracja była już skonfigurowana, przeładuj ją, aby odświeżyć
  listę obsługiwanych języków.</p>
  <form method="dialog"><button>Kontynuuj</button></form>
</dialog>
<dialog id="error-dialog">
  <h2>Nie udało się zaimportować modelu</h2>
  <p id="error-message"></p>
  <form method="dialog"><button>Wróć do wyboru folderu</button></form>
</dialog>
<details>
  <summary>Ścieżki dla macOS i Linux</summary>
  <p><strong>macOS:</strong>
  <code>~/Library/Application Support/Google/Chrome/SODALanguagePacks/pl-PL</code>.</p>
  <p><strong>Linux:</strong>
  <code>~/.config/google-chrome/SODALanguagePacks/pl-PL</code>.</p>
</details>
<p>Limit 2 GiB. Model zostanie zapisany w
<code>/share/soda_models/pl-PL/&lt;wersja&gt;/SODAModels</code>.
Wybierz folder jednej wersji w <code>pl-PL</code> albo
<code>SODAModels</code>, nie folder zawierający wiele wersji. Dodatek nie
pobiera modeli z internetu.</p>
<script>
const form = document.getElementById("upload-form");
const folderInput = document.getElementById("model-folder");
const versionInput = document.getElementById("model-version");
const progressBar = document.getElementById("upload-progress");
const progress = document.getElementById("progress");
const activityLog = document.getElementById("activity-log");
const modelStatus = document.getElementById("model-status");
const verifiedDialog = document.getElementById("verified-dialog");
const verifiedMessage = document.getElementById("verified-message");
const errorDialog = document.getElementById("error-dialog");
const errorMessage = document.getElementById("error-message");
function logActivity(message) {
  const timestamp = new Date().toLocaleTimeString("pl-PL");
  activityLog.textContent += `[${timestamp}] ${message}\n`;
  activityLog.scrollTop = activityLog.scrollHeight;
}
function showError(message) {
  errorMessage.textContent = message;
  errorDialog.showModal();
}
logActivity("Panel importu gotowy.");
logActivity(modelStatus.textContent);
form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!folderInput.files.length) {
    progress.textContent = "Najpierw wybierz folder modelu.";
    logActivity("Nie rozpoczęto importu: nie wybrano folderu.");
    showError("Najpierw wybierz folder modelu z Chrome.");
    return;
  }
  const data = new FormData();
  data.append("version", versionInput.value.trim());
  for (const file of folderInput.files) {
    data.append("paths", file.webkitRelativePath);
    data.append("files", file, file.name);
  }
  progressBar.hidden = false;
  progressBar.value = 0;
  let lastLoggedPercent = -10;
  progress.textContent = `Wysyłanie ${folderInput.files.length} plików…`;
  logActivity(`Rozpoczęto przesyłanie ${folderInput.files.length} plików.`);
  const request = new XMLHttpRequest();
  request.open("POST", new URL("upload-folder", window.location.href).toString());
  request.upload.onprogress = (uploadEvent) => {
    if (uploadEvent.lengthComputable) {
      const percent = Math.floor(uploadEvent.loaded * 100 / uploadEvent.total);
      progressBar.value = percent;
      progress.textContent = `Wysyłanie: ${percent}%`;
      if (percent >= lastLoggedPercent + 10 || percent === 100) {
        logActivity(`Przesyłanie: ${percent}%.`);
        lastLoggedPercent = percent;
      }
    }
  };
  request.upload.onload = () => {
    progressBar.removeAttribute("value");
    progress.textContent = "Pliki przesłano. Sprawdzanie i ładowanie modelu…";
    logActivity("Pliki przesłano; sprawdzam konfigurację i ładuję model.");
  };
  request.onload = () => {
    let result;
    try {
      result = JSON.parse(request.responseText);
    } catch {
      progressBar.hidden = true;
      progress.textContent = "Nie udało się odczytać odpowiedzi dodatku.";
      logActivity("Błąd: nie udało się odczytać odpowiedzi dodatku.");
      showError("Nie udało się odczytać odpowiedzi dodatku.");
      return;
    }
    progress.textContent = result.message;
    progress.style.color = request.status < 400 ? "#176b35" : "#a61b1b";
    if (request.status < 400) {
      progressBar.value = 100;
      logActivity(result.message);
      logActivity("Pliki modelu zostały zweryfikowane i załadowane.");
      verifiedMessage.textContent = result.message;
      verifiedDialog.showModal();
    } else {
      progressBar.hidden = true;
      logActivity(`Błąd importu: ${result.message}`);
      showError(result.message);
    }
  };
  request.onerror = () => {
    progressBar.hidden = true;
    progress.textContent = "Błąd połączenia. Spróbuj ponownie.";
    logActivity("Błąd połączenia podczas importu.");
    showError("Błąd połączenia podczas importu. Spróbuj ponownie.");
  };
  request.send(data);
});
</script>
</body>
</html>"""
    return page.replace("__CURRENT_STATUS__", html.escape(current_status))


async def upload_page(request: web.Request) -> web.Response:
    pack_root = request.app["pack_root"]
    return web.Response(text=_upload_page(pack_root), content_type="text/html")


async def upload_pack(request: web.Request) -> web.Response:
    pack_root = request.app["pack_root"]
    try:
        reader = await request.multipart()
        version_field = await reader.next()
        if version_field is None or version_field.name != "version":
            raise ValueError("Nie podano wersji modelu")
        requested_version = (await version_field.text()).strip()
        if requested_version and not _PACK_VERSION.fullmatch(requested_version):
            raise ValueError("Wersja musi mieć format liczbowy, np. 1.3071.0")

        root = Path(pack_root)
        root.mkdir(parents=True, exist_ok=True)
        root = root.resolve()
        if not root.is_relative_to(_SHARE_ROOT):
            raise ValueError("Model destination must stay inside the Home Assistant share")

        version = None
        selected_prefix = None
        seen_paths = set()
        upload_size = 0
        file_count = 0
        has_configs = False
        with tempfile.TemporaryDirectory(prefix=".opensoda-upload-", dir=root) as temp_dir:
            staged_root = Path(temp_dir)
            while path_field := await reader.next():
                if path_field.name != "paths" or path_field.filename:
                    raise ValueError("Nieprawidłowe dane przesyłania folderu")
                uploaded_path = (await path_field.text()).strip()
                file_field = await reader.next()
                if file_field is None or file_field.name != "files" or not file_field.filename:
                    raise ValueError("Brakuje pliku dla jednej ze ścieżek")
                file_count += 1
                if file_count > _MAX_UPLOAD_FILES:
                    raise ValueError("Wybrany folder zawiera zbyt wiele plików")

                parsed_path = parse_model_file_path(uploaded_path, requested_version)
                if parsed_path is None:
                    while await file_field.read_chunk(1024 * 1024):
                        pass
                    continue
                file_version, relative_path, prefix = parsed_path
                if PurePosixPath(file_field.filename).name != PurePosixPath(uploaded_path).name:
                    raise ValueError("Plik nie zgadza się ze ścieżką wybranego folderu")
                if version is not None and (file_version != version or prefix != selected_prefix):
                    raise ValueError("Wybierz dokładnie jeden folder wersji polskiego modelu")
                version = file_version
                selected_prefix = prefix
                if len(relative_path.parts) > 2 and relative_path.parts[1] == "configs":
                    has_configs = True

                if relative_path in seen_paths:
                    raise ValueError("Wybrany folder zawiera powtórzone ścieżki")
                seen_paths.add(relative_path)
                output_path = staged_root / version
                output_path = output_path.joinpath(*relative_path.parts)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with output_path.open("wb") as output_file:
                    while chunk := await file_field.read_chunk(1024 * 1024):
                        upload_size += len(chunk)
                        if upload_size > _MAX_UPLOAD_BYTES:
                            raise ValueError("Folder przekracza limit przesyłania 2 GiB")
                        output_file.write(chunk)

            if version is None or not has_configs:
                raise ValueError("Wybrany folder musi zawierać SODAModels/configs")

            staged_pack = staged_root / version
            configs_path = staged_pack / "SODAModels" / "configs"
            if not configs_path.is_dir() or not any(configs_path.iterdir()):
                raise ValueError("Nie znaleziono plików konfiguracyjnych w SODAModels/configs")
            await validate_model_pack(
                request.app["binary"],
                request.app["domain"],
                staged_pack,
            )

            destination = root / version
            async with _PACK_LOCK:
                if destination.is_symlink():
                    raise ValueError("Docelowy folder modelu nie może być dowiązaniem")
                if destination.exists():
                    backup = root / f".opensoda-backup-{uuid.uuid4().hex}"
                    os.replace(destination, backup)
                    try:
                        os.replace(staged_pack, destination)
                    except OSError:
                        os.replace(backup, destination)
                        raise
                    shutil.rmtree(backup)
                else:
                    os.replace(staged_pack, destination)

        _LOGGER.info(
            "Pliki modelu pl-PL %s zostały zweryfikowane i załadowane",
            version,
        )
        message = f"Zaimportowano i zweryfikowano polski model SODA pl-PL {version}."
        return web.json_response({"message": message})
    except (ValueError, OSError) as err:
        _LOGGER.warning("Import modelu nie powiódł się: %s", err)
        return web.json_response({"message": str(err)}, status=400)
    except web.HTTPRequestEntityTooLarge:
        return web.json_response({"message": "Folder przekracza limit przesyłania 2 GiB."}, status=413)


async def run_upload_webui(pack_root: str, port: int, binary: str, domain: str) -> None:
    app = web.Application(client_max_size=_MAX_UPLOAD_BYTES + 32 * 1024 * 1024)
    app["pack_root"] = pack_root
    app["binary"] = binary
    app["domain"] = domain
    app.router.add_get("/", upload_page)
    app.router.add_post("/upload-folder", upload_pack)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    _LOGGER.info("Model upload panel started on ingress port %s", port)
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


async def run_wyoming_when_pack_available(
    server: AsyncServer, handler, pack_root: str
) -> None:
    waiting_logged = False
    while True:
        async with _PACK_LOCK:
            try:
                pack_path = find_latest_pack(pack_root)
            except FileNotFoundError:
                pack_path = None

        if pack_path is None:
            if not waiting_logged:
                _LOGGER.info(
                    "Brak polskiego pakietu SODA; zaimportuj go przez panel OpenSODA"
                )
                waiting_logged = True
            await asyncio.sleep(2)
            continue

        _LOGGER.info(
            "Znaleziono polski pakiet SODA w %s; uruchamiam serwer Wyoming",
            pack_path,
        )
        await server.run(handler)
        return


class OpenSodaEventHandler(AsyncEventHandler):
    def __init__(self, binary: str, default_lang: str, pack_root: str, domain: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.binary = binary
        self.default_lang = default_lang
        self.pack_root = pack_root
        self.domain = domain
        self.audio_bytes = bytearray()
        self.sample_rate = 16000
        self.sample_width = 2
        self.channels = 1

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            async with _PACK_LOCK:
                try:
                    pack_path = find_latest_pack(self.pack_root)
                except FileNotFoundError:
                    pack_path = None
            models_path = os.path.join(pack_path, "SODAModels") if pack_path else ""
            if pack_path and not os.path.isdir(models_path):
                models_path = pack_path
            info = Info(
                asr=[
                    AsrProgram(
                        name="OpenSODA",
                        description="On-device SODA speech recognition",
                        attribution=Attribution(
                            name="opensoda",
                            url="https://github.com/AuroraWright/opensoda",
                        ),
                        installed=True,
                        version="0.2.9",
                        models=[
                            AsrModel(
                                name=f"soda-{self.default_lang}",
                                description=f"Chrome SODA pack ({self.default_lang})",
                                attribution=Attribution(
                                    name="Google Chrome SODA pack (local)",
                                    url="https://www.google.com/chrome/",
                                ),
                                installed=bool(
                                    pack_path
                                    and os.path.isdir(
                                        os.path.join(models_path, "configs")
                                    )
                                ),
                                languages=[
                                    self.default_lang.split("-", 1)[0],
                                    self.default_lang,
                                ],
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
        async with _PACK_LOCK:
            try:
                pack_path = find_latest_pack(self.pack_root)
            except FileNotFoundError as err:
                raise RuntimeError(str(err)) from err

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
                    pack_path,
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
    parser.add_argument("--language", choices=("pl-PL",), default="pl-PL")
    pack_group = parser.add_mutually_exclusive_group(required=True)
    pack_group.add_argument("--pack-root")
    pack_group.add_argument("--pack")
    parser.add_argument("--domain", default="CAPTION")
    parser.add_argument("--binary", required=True)
    parser.add_argument("--web-port", type=int, default=_UPLOAD_PORT)
    args = parser.parse_args()

    if not 1 <= args.web_port <= 65535:
        parser.error("--web-port must be between 1 and 65535")
    pack_root = args.pack_root or pack_root_from_path(args.pack)
    logging.basicConfig(level=logging.INFO)
    server = AsyncServer.from_uri(args.uri)
    handler = partial(
        OpenSodaEventHandler,
        args.binary,
        args.language,
        pack_root,
        args.domain,
    )
    await asyncio.gather(
        run_wyoming_when_pack_available(server, handler, pack_root),
        run_upload_webui(pack_root, args.web_port, args.binary, args.domain),
    )


if __name__ == "__main__":
    asyncio.run(main())
