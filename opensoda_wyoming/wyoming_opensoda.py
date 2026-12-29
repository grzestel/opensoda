#!/usr/bin/env python3
import argparse
import asyncio
import html
import logging
import os
import re
import shutil
import socket
import tempfile
import time
import uuid
import wave
from functools import partial
from pathlib import Path, PurePosixPath

import aiohttp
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
_UPLOAD_CHUNK_BYTES = 8 * 1024**2
_MODEL_VALIDATION_TIMEOUT = 120
# Supervisor sets the container hostname to the add-on DNS name, which
# includes a repository-specific prefix.
_WYOMING_HOST = socket.gethostname()
_WYOMING_DISCOVERY_URI = f"tcp://{_WYOMING_HOST}:10300"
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
    elif len(path.parts) == 1:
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
<p>Wybierz folder <code>pl-PL</code> z pakietami Chrome. Dodatek sam wybierze
najnowszą wersję zawierającą <code>SODAModels</code> i pominie pozostałe.</p>
<p><strong>Folder modelu Chrome w Windows:</strong><br>
<code>%LOCALAPPDATA%\Google\Chrome\User Data\SODALanguagePacks\pl-PL</code></p>
<p>Wybierz w panelu właśnie folder <code>pl-PL</code>, nie sam folder
<code>SODAModels</code>. Jeśli folder <code>pl-PL</code> nie istnieje, Chrome
nie pobrał jeszcze polskiego modelu.</p>
<form id="upload-form">
  <label for="model-folder">Folder pl-PL z pakietami Chrome: </label>
  <input id="model-folder" type="file" webkitdirectory directory multiple required>
  <button type="submit">Importuj folder</button>
</form>
<progress id="upload-progress" max="100" value="0" aria-label="Postęp przesyłania"
  style="display:block;width:100%;height:1.2rem;margin:1rem 0;accent-color:#176b35" hidden></progress>
<p id="progress" role="status" aria-live="polite"></p>
<dialog id="install-dialog" style="width:min(42rem,calc(100% - 2rem))">
  <h2>Import i instalacja modelu</h2>
  <p id="install-phase">Przygotowuję import.</p>
  <progress id="install-progress" max="100" value="0"
    aria-label="Postęp importu i instalacji"
    style="display:block;width:100%;height:1.2rem;accent-color:#176b35"></progress>
  <p id="install-percent">0%</p>
  <pre id="install-log" role="log" aria-live="polite"
    style="max-height:45vh;overflow:auto;white-space:pre-wrap;background:#f6f8fa;padding:0.75rem"></pre>
  <button id="close-install" type="button" disabled>Zamknij</button>
</dialog>
<h2>Log działania dodatku</h2>
<pre id="activity-log" role="log" aria-live="polite"
  style="max-height:12rem;overflow:auto;white-space:pre-wrap;background:#f6f8fa;padding:0.75rem"></pre>
<dialog id="verified-dialog">
  <h2>Model zweryfikowany</h2>
  <p id="verified-message"></p>
  <p>Dodaj teraz integrację <strong>Wyoming Protocol</strong>, używając hosta
  <code>__WYOMING_HOST__</code> i portu <code>10300</code>.</p>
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
  wybierz folder
  <code>~/Library/Application Support/Google/Chrome/SODALanguagePacks/pl-PL</code>.</p>
  <p><strong>Linux:</strong>
  wybierz folder <code>~/.config/google-chrome/SODALanguagePacks/pl-PL</code>.</p>
</details>
<p>Limit 2 GiB. Model zostanie zapisany w
<code>/share/soda_models/pl-PL/&lt;wersja&gt;/SODAModels</code>.
Dodatek wybiera najwyższą wersję numeryczną z wybranego folderu
<code>pl-PL</code>. Nie pobiera modeli z internetu.</p>
<script>
const form = document.getElementById("upload-form");
const folderInput = document.getElementById("model-folder");
const progressBar = document.getElementById("upload-progress");
const progress = document.getElementById("progress");
const submitButton = form.querySelector('button[type="submit"]');
const installDialog = document.getElementById("install-dialog");
const installPhase = document.getElementById("install-phase");
const installProgress = document.getElementById("install-progress");
const installPercent = document.getElementById("install-percent");
const installLog = document.getElementById("install-log");
const closeInstallButton = document.getElementById("close-install");
const activityLog = document.getElementById("activity-log");
const modelStatus = document.getElementById("model-status");
const verifiedDialog = document.getElementById("verified-dialog");
const verifiedMessage = document.getElementById("verified-message");
const errorDialog = document.getElementById("error-dialog");
const errorMessage = document.getElementById("error-message");
const chunkSize = 8 * 1024 * 1024;
let importSucceeded = false;
function compareModelVersions(left, right) {
  const a = left.split(".").map(Number);
  const b = right.split(".").map(Number);
  for (let index = 0; index < Math.max(a.length, b.length); index++) {
    const difference = (a[index] || 0) - (b[index] || 0);
    if (difference) return difference;
  }
  return 0;
}
function selectLatestModelFiles(files) {
  const versionedFiles = files.map((file) => {
    const path = file.webkitRelativePath || file.name;
    const parts = path.split("/").filter(Boolean);
    const modelIndex = parts.indexOf("SODAModels");
    const version = modelIndex > 0 ? parts[modelIndex - 1] : "";
    return {
      file,
      path,
      version: /^\d+(?:\.\d+)*$/.test(version) ? version : "",
    };
  }).filter((entry) => entry.version);
  if (!versionedFiles.length) return null;
  const versions = [...new Set(versionedFiles.map((entry) => entry.version))];
  const version = versions.sort(compareModelVersions)[versions.length - 1];
  return {
    version,
    files: versionedFiles.filter((entry) => entry.version === version),
  };
}
function logActivity(message) {
  const timestamp = new Date().toLocaleTimeString("pl-PL");
  const line = `[${timestamp}] ${message}\n`;
  activityLog.textContent += line;
  activityLog.scrollTop = activityLog.scrollHeight;
  installLog.textContent += line;
  installLog.scrollTop = installLog.scrollHeight;
}
function setInstallProgress(value, message) {
  const percent = Math.max(0, Math.min(100, Math.round(value)));
  installProgress.value = percent;
  installPercent.textContent = `${percent}%`;
  if (message) installPhase.textContent = message;
}
function showError(message) {
  errorMessage.textContent = message;
  errorDialog.showModal();
}
closeInstallButton.addEventListener("click", () => {
  installDialog.close();
  if (importSucceeded) verifiedDialog.showModal();
});
installDialog.addEventListener("cancel", (event) => {
  if (submitButton.disabled) event.preventDefault();
});
async function postJson(url, options) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (cause) {
    throw new Error(`Błąd połączenia z dodatkiem: ${cause.message}`);
  }
  const body = await response.text();
  let result;
  try {
    result = JSON.parse(body);
  } catch {
    throw new Error(`Nie udało się odczytać odpowiedzi dodatku (HTTP ${response.status}).`);
  }
  if (!response.ok) {
    const error = new Error(result.message || `Błąd HTTP ${response.status}.`);
    error.result = result;
    throw error;
  }
  return result;
}
async function readInstallStatus(session) {
  const url = new URL("upload-status", window.location.href);
  url.searchParams.set("session", session);
  return postJson(url, { method: "GET" });
}
logActivity("Panel importu gotowy.");
logActivity(modelStatus.textContent);
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!folderInput.files.length) {
    progress.textContent = "Najpierw wybierz folder modelu.";
    logActivity("Nie rozpoczęto importu: nie wybrano folderu.");
    showError("Najpierw wybierz folder pl-PL z Chrome.");
    return;
  }
  const selectedModel = selectLatestModelFiles(Array.from(folderInput.files));
  if (!selectedModel) {
    const message = "Wybierz folder pl-PL, który zawiera foldery wersji z katalogiem SODAModels. Nie wybieraj samego SODAModels.";
    progress.textContent = message;
    logActivity(`Nie rozpoczęto importu: ${message}`);
    showError(message);
    return;
  }
  const { version, files: selectedFiles } = selectedModel;
  const session = `${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
  const totalBytes = selectedFiles.reduce((total, entry) => total + entry.file.size, 0);
  let completedBytes = 0;
  let finalizationStarted = false;
  let stopStatusPolling = false;
  let latestInstallStatus = null;
  let statusPoll = null;
  let serverLogCount = 0;
  let statusPollErrorLogged = false;
  submitButton.disabled = true;
  closeInstallButton.disabled = true;
  importSucceeded = false;
  installLog.textContent = "";
  setInstallProgress(0, "Rozpoczynam przesyłanie plików.");
  if (typeof installDialog.showModal === "function") installDialog.showModal();
  else installDialog.setAttribute("open", "");
  progressBar.hidden = false;
  progressBar.value = 0;
  progress.style.color = "";
  logActivity(`Wybrana wersja: pl-PL ${version}.`);
  logActivity(`Rozpoczęto przesyłanie ${selectedFiles.length} plików (${totalBytes} B).`);
  try {
    for (let fileIndex = 0; fileIndex < selectedFiles.length; fileIndex++) {
      const { file, path } = selectedFiles[fileIndex];
      const chunkCount = Math.max(1, Math.ceil(file.size / chunkSize));
      for (let chunkIndex = 0; chunkIndex < chunkCount; chunkIndex++) {
        const offset = chunkIndex * chunkSize;
        const chunk = file.slice(offset, Math.min(offset + chunkSize, file.size));
        const data = new FormData();
        data.append("session", session);
        data.append("version", version);
        data.append("path", path);
        data.append("offset", String(offset));
        data.append("file_size", String(file.size));
        data.append("chunk_size", String(chunk.size));
        data.append("file", chunk, file.name);
        await postJson(new URL("upload-chunk", window.location.href), {
          method: "POST",
          body: data,
        });
        completedBytes += chunk.size;
        const percent = totalBytes
          ? Math.floor(completedBytes * 100 / totalBytes)
          : Math.floor((fileIndex + (chunkIndex + 1) / chunkCount) * 100 / selectedFiles.length);
        progressBar.value = percent;
        progress.textContent = `Wysyłanie: ${percent}% (${fileIndex + 1}/${selectedFiles.length} plików)`;
        setInstallProgress(percent * 0.8, `Wysyłam plik ${fileIndex + 1}/${selectedFiles.length}: ${path}`);
        logActivity(`Wysłano fragment ${chunkIndex + 1}/${chunkCount}: ${path}.`);
      }
      logActivity(`Przesłano plik ${fileIndex + 1}/${selectedFiles.length}: ${path}.`);
    }

    logActivity(`Przesłano ${completedBytes} B. Sprawdzam i instaluję model.`);
    progressBar.removeAttribute("value");
    progress.textContent = "Pliki przesłano. Sprawdzanie i ładowanie modelu…";
    setInstallProgress(80, "Serwer sprawdza pakiet przed instalacją.");
    finalizationStarted = true;
    statusPoll = (async () => {
      while (!stopStatusPolling) {
        try {
          latestInstallStatus = await readInstallStatus(session);
          statusPollErrorLogged = false;
          if (latestInstallStatus.available) {
            setInstallProgress(latestInstallStatus.progress, latestInstallStatus.message);
            while (serverLogCount < latestInstallStatus.logs.length) {
              logActivity(`SERWER: ${latestInstallStatus.logs[serverLogCount]}`);
              serverLogCount++;
            }
            if (latestInstallStatus.complete) return latestInstallStatus;
          }
        } catch (statusError) {
          if (!statusPollErrorLogged) {
            logActivity(`Nie udało się odczytać statusu instalacji: ${statusError.message}`);
            statusPollErrorLogged = true;
          }
        }
        await new Promise((resolve) => setTimeout(resolve, 500));
      }
      return latestInstallStatus;
    })();
    const result = await postJson(new URL("finalize-upload", window.location.href), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session }),
    });
    stopStatusPolling = true;
    if (statusPoll) latestInstallStatus = await statusPoll;
    progress.textContent = result.message;
    progress.style.color = "#176b35";
    progressBar.value = 100;
    modelStatus.textContent = `Zainstalowany model: pl-PL ${version}`;
    setInstallProgress(100, result.message);
    logActivity(result.message);
    logActivity("Pliki modelu zostały zweryfikowane i załadowane.");
    verifiedMessage.textContent = result.message;
    importSucceeded = true;
  } catch (error) {
    progressBar.hidden = true;
    progress.textContent = error.message;
    progress.style.color = "#a61b1b";
    logActivity(`Błąd importu: ${error.message}`);
    if (error.result) {
      logActivity(`Co się stało: ${error.result.happened || error.message}`);
      logActivity(`Co się nie stało: ${error.result.not_happened || "Sprawdź log dodatku."}`);
    }
    let visibleError = error.message;
    if (finalizationStarted) {
      stopStatusPolling = true;
      if (statusPoll) {
        try {
          latestInstallStatus = await statusPoll;
        } catch (statusError) {
          logActivity(`Nie udało się pobrać końcowego statusu instalacji: ${statusError.message}`);
        }
      }
    }
    if (!finalizationStarted) {
      try {
        const cleanup = await postJson(new URL("cancel-upload", window.location.href), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session }),
        });
        logActivity(cleanup.message);
        logActivity("Instalacja nie została rozpoczęta; aktywny model pozostał bez zmian.");
      } catch (cleanupError) {
        logActivity(`Nie udało się potwierdzić usunięcia danych tymczasowych: ${cleanupError.message}`);
        logActivity("Instalacja nie została rozpoczęta; aktywny model pozostał bez zmian.");
      }
    } else if (!error.result) {
      if (latestInstallStatus?.complete && !latestInstallStatus.error) {
        importSucceeded = true;
        progress.textContent = latestInstallStatus.message;
        progress.style.color = "#176b35";
        progressBar.value = 100;
        setInstallProgress(100, latestInstallStatus.message);
        logActivity("Serwer potwierdził zakończenie instalacji mimo braku odpowiedzi HTTP.");
        visibleError = "";
      } else {
        const uncertainty = "Nie można potwierdzić wyniku instalacji. Sprawdź log dodatku przed ponowieniem importu.";
        logActivity(uncertainty);
        visibleError = `${error.message} ${uncertainty}`;
      }
    }
    if (visibleError) {
      installPhase.textContent = "Import lub instalacja nie powiodły się.";
      logActivity(`BŁĄD: ${visibleError}`);
      showError(visibleError);
    }
  } finally {
    stopStatusPolling = true;
    submitButton.disabled = false;
    closeInstallButton.disabled = false;
  }
});
</script>
</body>
</html>"""
    return page.replace("__WYOMING_HOST__", html.escape(_WYOMING_HOST)).replace(
        "__CURRENT_STATUS__", html.escape(current_status)
    )


async def upload_page(request: web.Request) -> web.Response:
    pack_root = request.app["pack_root"]
    return web.Response(text=_upload_page(pack_root), content_type="text/html")


def _upload_stage_root(pack_root: str) -> Path:
    root = Path(pack_root)
    root.mkdir(parents=True, exist_ok=True)
    root = root.resolve()
    if not root.is_relative_to(_SHARE_ROOT):
        raise ValueError("Model destination must stay inside the Home Assistant share")
    stage_root = root / ".opensoda-staging"
    if stage_root.is_symlink():
        raise ValueError("Katalog tymczasowy importu nie może być dowiązaniem")
    stage_root.mkdir(exist_ok=True)
    return stage_root


def _discard_upload_session(app: web.Application, session: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session):
        return False
    app["upload_sessions"].pop(session, None)
    try:
        stage_root = _upload_stage_root(app["pack_root"])
        stage_dir = stage_root / session
        if stage_dir.is_symlink():
            stage_dir.unlink()
        elif stage_dir.exists():
            shutil.rmtree(stage_dir)
        return not stage_dir.exists()
    except (OSError, ValueError):
        _LOGGER.exception("Could not remove temporary upload for session %s", session)
        return False


def _cleanup_abandoned_uploads(pack_root: str) -> None:
    stage_root = _upload_stage_root(pack_root)
    cutoff = time.time() - 24 * 60 * 60
    for stage_dir in stage_root.iterdir():
        try:
            if stage_dir.is_dir() and stage_dir.stat().st_mtime < cutoff:
                shutil.rmtree(stage_dir)
        except OSError:
            _LOGGER.warning("Could not remove abandoned upload directory %s", stage_dir)


def _record_upload_status(
    app: web.Application,
    session: str,
    stage: str,
    progress: int,
    message: str,
    *,
    complete: bool = False,
    error: bool = False,
) -> None:
    statuses = app["upload_status"]
    now = time.time()
    for key, status in list(statuses.items()):
        if status["complete"] and now - status["updated_at"] > 3600:
            del statuses[key]

    status = statuses.setdefault(session, {"logs": [], "complete": False})
    status.update(
        {
            "stage": stage,
            "progress": progress,
            "message": message,
            "complete": complete,
            "error": error,
            "updated_at": now,
        }
    )
    status["logs"].append(message)
    status["logs"] = status["logs"][-100:]
    if error:
        _LOGGER.warning("Import session %s [%s]: %s", session, stage, message)
    else:
        _LOGGER.info("Import session %s [%s]: %s", session, stage, message)


async def upload_status(request: web.Request) -> web.Response:
    session = request.query.get("session", "").strip()
    status = request.app["upload_status"].get(session)
    if status is None:
        return web.json_response({"ok": True, "available": False, "logs": []})
    return web.json_response(
        {
            "ok": True,
            "available": True,
            "stage": status["stage"],
            "progress": status["progress"],
            "message": status["message"],
            "complete": status["complete"],
            "error": status["error"],
            "logs": status["logs"],
        }
    )


async def upload_chunk(request: web.Request) -> web.Response:
    session = ""
    try:
        reader = await request.multipart()
        fields = {}
        file_field = None
        while part := await reader.next():
            if part.name == "file":
                if file_field is not None or not part.filename:
                    raise ValueError("Jedno żądanie może zawierać tylko jeden plik-fragment")
                file_field = part
                break
            else:
                if part.filename or part.name in fields:
                    raise ValueError("Nieprawidłowe dane fragmentu")
                fields[part.name] = (await part.text()).strip()

        session = fields.get("session", "")
        if file_field is None or set(fields) != {
            "session", "version", "path", "offset", "file_size", "chunk_size"
        }:
            raise ValueError("Brakuje metadanych lub pliku fragmentu")

        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session):
            raise ValueError("Nieprawidłowy identyfikator sesji importu")
        requested_version = fields["version"]
        if requested_version and not _PACK_VERSION.fullmatch(requested_version):
            raise ValueError("Wersja musi mieć format liczbowy, np. 1.3071.0")
        try:
            offset = int(fields["offset"])
            file_size = int(fields["file_size"])
            chunk_size = int(fields["chunk_size"])
        except ValueError as err:
            raise ValueError("Nieprawidłowe rozmiary fragmentu") from err
        if (
            offset < 0
            or file_size < 0
            or chunk_size < 0
            or chunk_size > _UPLOAD_CHUNK_BYTES
            or offset + chunk_size > file_size
            or file_size > _MAX_UPLOAD_BYTES
        ):
            raise ValueError("Nieprawidłowy rozmiar fragmentu")

        uploaded_path = fields["path"]
        parsed_path = parse_model_file_path(uploaded_path, requested_version)
        if parsed_path is None:
            while await file_field.read_chunk(1024 * 1024):
                pass
            if await reader.next() is not None:
                raise ValueError("Żądanie zawiera nieoczekiwane dane po pliku-fragmencie")
            return web.json_response({"ok": True, "skipped": True})

        version, relative_path, prefix = parsed_path
        if PurePosixPath(file_field.filename).name != PurePosixPath(uploaded_path).name:
            raise ValueError("Plik nie zgadza się ze ścieżką wybranego folderu")

        stage_root = _upload_stage_root(request.app["pack_root"])
        uploads = request.app["upload_sessions"]
        state = uploads.get(session)
        if state is None:
            if offset != 0:
                raise ValueError("Import fragmentu musi zaczynać się od offsetu 0")
            stage_dir = stage_root / session
            if stage_dir.exists() or stage_dir.is_symlink():
                raise ValueError("Identyfikator sesji importu jest już zajęty")
            stage_dir.mkdir()
            state = {
                "stage_dir": stage_dir,
                "version": version,
                "prefix": prefix,
                "files": {},
                "declared_bytes": 0,
                "received_bytes": 0,
            }
            uploads[session] = state
        elif state["version"] != version or state["prefix"] != prefix:
            raise ValueError("Wybierz dokładnie jeden folder wersji polskiego modelu")

        path_key = relative_path.as_posix()
        file_state = state["files"].get(path_key)
        if file_state is None:
            if offset != 0:
                raise ValueError("Nowy plik musi zaczynać się od offsetu 0")
            if len(state["files"]) >= _MAX_UPLOAD_FILES:
                raise ValueError("Wybrany folder zawiera zbyt wiele plików")
            if state["declared_bytes"] + file_size > _MAX_UPLOAD_BYTES:
                raise ValueError("Folder przekracza limit przesyłania 2 GiB")
            file_state = {"size": file_size, "offset": 0}
            state["files"][path_key] = file_state
            state["declared_bytes"] += file_size
        elif file_state["size"] != file_size or file_state["offset"] != offset:
            raise ValueError("Fragment nie jest zgodny z oczekiwaną kolejnością")

        stage_dir = state["stage_dir"]
        output_path = stage_dir / version
        output_path = output_path.joinpath(*relative_path.parts)
        if output_path.is_symlink():
            raise ValueError("Symlinki są niedozwolone")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if stage_dir.resolve() not in output_path.resolve().parents:
            raise ValueError("Nieprawidłowa ścieżka pliku")
        current_size = output_path.stat().st_size if output_path.exists() else 0
        if current_size != offset:
            raise ValueError("Rozmiar pliku nie zgadza się z offsetem fragmentu")

        written = 0
        with output_path.open("wb" if offset == 0 else "ab") as output_file:
            while chunk := await file_field.read_chunk(1024 * 1024):
                written += len(chunk)
                if written > chunk_size or state["received_bytes"] + written > _MAX_UPLOAD_BYTES:
                    raise ValueError("Fragment przekracza zadeklarowany rozmiar lub limit 2 GiB")
                output_file.write(chunk)
        if await reader.next() is not None:
            raise ValueError("Żądanie zawiera nieoczekiwane dane po pliku-fragmencie")
        if written != chunk_size:
            raise ValueError("Otrzymano niepełny fragment")

        state["received_bytes"] += written
        file_state["offset"] += written
        os.utime(stage_dir, None)
        return web.json_response(
            {"ok": True, "message": f"Odebrano fragment pliku {relative_path}."}
        )
    except ValueError as err:
        cleared = _discard_upload_session(request.app, session) if session else True
        _LOGGER.warning("Import fragmentu nie powiódł się: %s", err)
        return web.json_response(
            {
                "ok": False,
                "message": str(err),
                "happened": (
                    "Odrzucono fragment; dane tymczasowe sesji usunięto."
                    if cleared
                    else "Fragment został odrzucony; nie udało się potwierdzić usunięcia danych tymczasowych."
                ),
                "not_happened": "Instalacja nie została rozpoczęta; aktywny model nie został zmieniony.",
            },
            status=400,
        )
    except (OSError, web.HTTPRequestEntityTooLarge) as err:
        cleared = _discard_upload_session(request.app, session) if session else True
        _LOGGER.exception("Upload fragmentu nie powiódł się")
        status = 413 if isinstance(err, web.HTTPRequestEntityTooLarge) else 500
        message = (
            "Żądanie przekracza limit rozmiaru."
            if status == 413
            else f"Błąd zapisu fragmentu: {err}"
        )
        return web.json_response(
            {
                "ok": False,
                "message": message,
                "happened": (
                    "Odrzucono fragment; dane tymczasowe sesji usunięto."
                    if cleared
                    else "Nie udało się potwierdzić usunięcia danych tymczasowych."
                ),
                "not_happened": "Instalacja nie została rozpoczęta; aktywny model nie został zmieniony.",
            },
            status=status,
        )


async def cancel_upload(request: web.Request) -> web.Response:
    try:
        data = await request.json()
        session = str(data.get("session", "")).strip()
    except (ValueError, AttributeError) as err:
        return web.json_response({"message": f"Nieprawidłowe żądanie anulowania: {err}"}, status=400)
    cleared = _discard_upload_session(request.app, session)
    _record_upload_status(
        request.app,
        session,
        "cancel",
        0,
        "Import anulowano; instalacja nie została rozpoczęta.",
        complete=True,
        error=True,
    )
    return web.json_response(
        {
            "ok": cleared,
            "message": (
                "Dane tymczasowe importu usunięto; instalacja nie została rozpoczęta."
                if cleared
                else "Nie udało się potwierdzić usunięcia danych tymczasowych."
            ),
            "happened": "Aktywny model pozostał bez zmian.",
            "not_happened": "Instalacja nie została rozpoczęta.",
        },
        status=200 if cleared else 500,
    )


async def finalize_upload(request: web.Request) -> web.Response:
    session = ""
    status_stage = "validate"
    status_progress = 80
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Oczekiwano obiektu JSON")
        session = str(data.get("session", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session):
            raise ValueError("Nieprawidłowy identyfikator sesji importu")
        _record_upload_status(
            request.app,
            session,
            status_stage,
            status_progress,
            "Rozpoczynam sprawdzanie przesłanego folderu.",
        )
        state = request.app["upload_sessions"].get(session)
        if state is None:
            raise ValueError("Nie znaleziono danych tymczasowych importu")
        if not state["files"] or any(
            uploaded["offset"] != uploaded["size"] for uploaded in state["files"].values()
        ):
            raise ValueError("Nie wszystkie fragmenty importu zostały odebrane")

        root = Path(request.app["pack_root"]).resolve()
        if not root.is_relative_to(_SHARE_ROOT):
            raise ValueError("Model destination must stay inside the Home Assistant share")
        stage_dir = state["stage_dir"]
        staged_pack = stage_dir / state["version"]
        configs_path = staged_pack / "SODAModels" / "configs"
        _record_upload_status(
            request.app,
            session,
            status_stage,
            84,
            "Sprawdzam kompletność i pliki konfiguracyjne modelu.",
        )
        if not configs_path.is_dir() or not any(configs_path.iterdir()):
            raise ValueError("Nie znaleziono plików konfiguracyjnych w SODAModels/configs")
        status_progress = 86
        _record_upload_status(
            request.app,
            session,
            status_stage,
            status_progress,
            "Weryfikuję, czy silnik OpenSODA może załadować model.",
        )
        await validate_model_pack(
            request.app["binary"],
            request.app["domain"],
            staged_pack,
        )

        status_progress = 93
        _record_upload_status(
            request.app,
            session,
            status_stage,
            status_progress,
            "Model zweryfikowano; przygotowuję aktywację.",
        )
        destination = root / state["version"]
        backup_warning = None
        status_stage = "install"
        status_progress = 96
        _record_upload_status(
            request.app,
            session,
            status_stage,
            status_progress,
            f"Aktywuję model pl-PL {state['version']}.",
        )
        async with _PACK_LOCK:
            if destination.is_symlink():
                raise ValueError("Docelowy folder modelu nie może być dowiązaniem")
            if destination.exists():
                backup = root / f".opensoda-backup-{uuid.uuid4().hex}"
                os.replace(destination, backup)
                try:
                    os.replace(staged_pack, destination)
                except OSError as install_error:
                    try:
                        os.replace(backup, destination)
                    except OSError as rollback_error:
                        _LOGGER.exception("Nie udało się przywrócić poprzedniego pakietu")
                        cleared = _discard_upload_session(request.app, session)
                        _record_upload_status(
                            request.app,
                            session,
                            "rollback",
                            status_progress,
                            f"Nie udało się przywrócić poprzedniego pakietu: {rollback_error}.",
                            complete=True,
                            error=True,
                        )
                        return web.json_response(
                            {
                                "ok": False,
                                "message": (
                                    f"Instalacja nie powiodła się ({install_error}); "
                                    f"poprzedni pakiet zachowano w {backup}, ale nie udało się go przywrócić ({rollback_error})."
                                ),
                                "happened": f"Poprzedni pakiet pozostaje w kopii {backup}.",
                                "not_happened": (
                                    "Nowy pakiet nie został aktywowany; sprawdź ścieżkę docelową "
                                    "i przywróć kopię ręcznie."
                                    if cleared
                                    else "Nie udało się potwierdzić usunięcia danych tymczasowych."
                                ),
                            },
                            status=500,
                        )
                    raise
                try:
                    shutil.rmtree(backup)
                except OSError:
                    _LOGGER.warning("Nowy model działa, ale kopia zapasowa pozostała w %s", backup)
                    backup_warning = f" Poprzednia kopia pozostała w {backup}."
            else:
                os.replace(staged_pack, destination)

        cleared = _discard_upload_session(request.app, session)
        message = f"Zaimportowano i zweryfikowano polski model SODA pl-PL {state['version']}."
        if backup_warning:
            message += backup_warning
        if not cleared:
            message += " Dane tymczasowe nie zostały w pełni usunięte."
        _record_upload_status(
            request.app,
            session,
            "complete",
            100,
            message,
            complete=True,
        )
        _LOGGER.info(message)
        return web.json_response(
            {
                "ok": True,
                "message": message,
                "happened": "Pakiet zweryfikowano i aktywowano.",
                "not_happened": (
                    "Dane tymczasowe nie zostały w pełni usunięte."
                    if not cleared
                    else "Brak."
                ),
            }
        )
    except (ValueError, OSError) as err:
        cleared = _discard_upload_session(request.app, session) if session else True
        if session:
            _record_upload_status(
                request.app,
                session,
                status_stage,
                status_progress,
                f"Import lub instalacja nie powiodły się: {err}",
                complete=True,
                error=True,
            )
        _LOGGER.warning("Finalizacja importu nie powiodła się: %s", err)
        return web.json_response(
            {
                "ok": False,
                "message": str(err),
                "happened": (
                    "Dane importu odrzucono i usunięto."
                    if cleared
                    else "Nie udało się potwierdzić usunięcia danych importu."
                ),
                "not_happened": "Pakiet nie został aktywowany; poprzedni model nie został celowo zmieniony.",
            },
            status=500 if isinstance(err, OSError) else 400,
        )
    except web.HTTPRequestEntityTooLarge:
        cleared = _discard_upload_session(request.app, session) if session else True
        if session:
            _record_upload_status(
                request.app,
                session,
                status_stage,
                status_progress,
                "Żądanie finalizacji przekracza limit rozmiaru.",
                complete=True,
                error=True,
            )
        return web.json_response(
            {
                "ok": False,
                "message": "Żądanie przekracza limit rozmiaru.",
                "happened": "Dane importu odrzucono i usunięto." if cleared else "Nie udało się potwierdzić czyszczenia.",
                "not_happened": "Pakiet nie został aktywowany.",
            },
            status=413,
        )


async def run_upload_webui(pack_root: str, port: int, binary: str, domain: str) -> None:
    root = Path(pack_root)
    root.mkdir(parents=True, exist_ok=True)
    root = root.resolve()
    if not root.is_relative_to(_SHARE_ROOT):
        raise ValueError("Model destination must stay inside the Home Assistant share")
    _cleanup_abandoned_uploads(str(root))

    app = web.Application(client_max_size=_UPLOAD_CHUNK_BYTES + 1024 * 1024)
    app["pack_root"] = str(root)
    app["binary"] = binary
    app["domain"] = domain
    app["upload_sessions"] = {}
    app["upload_status"] = {}
    app.router.add_get("/", upload_page)
    app.router.add_get("/upload-status", upload_status)
    app.router.add_post("/upload-chunk", upload_chunk)
    app.router.add_post("/finalize-upload", finalize_upload)
    app.router.add_post("/cancel-upload", cancel_upload)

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
    server: AsyncServer, handler, pack_root: str, discovery_uri: str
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
        await server.start(handler)
        try:
            retry_delay = 30
            while not await send_wyoming_discovery(discovery_uri):
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 300)
            await asyncio.Event().wait()
        finally:
            await server.stop()


async def send_wyoming_discovery(uri: str) -> bool:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        _LOGGER.error(
            "Brak SUPERVISOR_TOKEN; usługa Wyoming nie może zostać automatycznie wykryta"
        )
        return False

    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10)
        ) as session:
            async with session.post(
                "http://supervisor/discovery",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "service": "wyoming",
                    "config": {"uri": uri},
                },
            ) as response:
                body = await response.text()
                if response.status >= 400:
                    _LOGGER.error(
                        "Supervisor odrzucił odkrywanie Wyoming (HTTP %s): %s",
                        response.status,
                        body,
                    )
                    return False
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        _LOGGER.error("Nie udało się zgłosić odkrywania Wyoming: %s", err)
        return False

    _LOGGER.info("Wysłano do Home Assistant zgłoszenie odkrywania Wyoming")
    return True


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
                        version="0.2.18",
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
    parser.add_argument(
        "--discovery-uri", default=_WYOMING_DISCOVERY_URI
    )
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
        run_wyoming_when_pack_available(
            server, handler, pack_root, args.discovery_uri
        ),
        run_upload_webui(pack_root, args.web_port, args.binary, args.domain),
    )


if __name__ == "__main__":
    asyncio.run(main())
