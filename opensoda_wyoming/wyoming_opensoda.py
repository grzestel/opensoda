#!/usr/bin/env python3
import argparse
import asyncio
import logging
import os
import re
import shutil
import tempfile
import time
import wave
from functools import partial
from pathlib import Path, PurePosixPath

from aiohttp import web
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

_LOGGER = logging.getLogger(__name__)
_PL_ROOT = Path("/share/soda_models/pl-PL")
_VERSION_RE = re.compile(r"^[0-9]+(\.[0-9]+){0,4}$")
_TRANSCRIPT_RE = re.compile(r"^\[\s*\d+(?:\.\d*)?\s+-\s+\d+(?:\.\d*)?\]\s*(.*)$")
_MAX_IMPORT_BYTES = 2 * 1024 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
_MAX_UPLOAD_REQUEST_BYTES = 10 * 1024 * 1024

HTML_PAGE = """<!doctype html>
<html lang="pl">
<head>
  <meta charset="utf-8" />
  <title>Polski model OpenSODA</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 720px; margin: 2rem auto; padding: 0 1rem; }
    .box { border: 1px solid #cbd5e1; border-radius: 8px; padding: 1rem; margin-top: 1rem; }
    label { display: block; margin: 0.75rem 0 0.25rem; font-weight: 600; }
    progress { width: 100%; height: 20px; margin-top: 0.75rem; }
    #status { border-left: 4px solid #2563eb; padding: 0.75rem; margin-top: 1rem; white-space: pre-line; }
    #status.error { border-color: #dc2626; background: #fef2f2; }
    #status.success { border-color: #16a34a; background: #f0fdf4; }
    dialog { width: min(720px, calc(100% - 2rem)); border: 1px solid #94a3b8; border-radius: 8px; }
    dialog::backdrop { background: rgb(15 23 42 / 65%); }
    #install-log { max-height: 45vh; }
    pre { background: #0f172a; color: #e2e8f0; padding: 0.75rem; border-radius: 6px; white-space: pre-wrap; max-height: 320px; overflow: auto; }
  </style>
</head>
<body>
  <h1>Polski model OpenSODA</h1>
  <p>Wybierz folder wersji (np. <code>1.3071.0</code> zawierający <code>SODAModels</code>) albo sam folder <code>SODAModels</code>. Pliki są wysyłane po kolei do <code>/share/soda_models/pl-PL</code>.</p>
  <form id="import-form" class="box">
    <label for="version">Wersja (gdy wybierzesz sam folder SODAModels)</label>
    <input id="version" name="version" type="text" value="1.3071.0" pattern="[0-9]+(\\.[0-9]+){0,4}" />

    <label for="folder">Folder modelu</label>
    <input id="folder" type="file" webkitdirectory directory multiple required />

    <div style="margin-top: 1rem;">
      <button id="submit-btn" type="submit">Importuj folder</button>
    </div>
    <progress id="prog" value="0" max="100"></progress>
    <div id="pct">0%</div>
  </form>
  <div id="status" role="status" aria-live="polite">Gotowe. Wybierz folder pakietu modelu.</div>
  <h3>Log importu i instalacji</h3>
  <p>Szczegółowy log serwera jest dostępny w Home Assistant w logach dodatku.</p>
  <pre id="log">Panel importu gotowy.</pre>
  <dialog id="install-dialog" aria-labelledby="install-title">
    <h2 id="install-title">Import i instalacja modelu</h2>
    <p id="install-phase">Przygotowuję import.</p>
    <progress id="install-progress" value="0" max="100"></progress>
    <div id="install-percent">0%</div>
    <pre id="install-log">Oczekiwanie na rozpoczęcie.</pre>
    <button id="close-install" type="button" disabled>Zamknij</button>
  </dialog>
  <script>
    const form = document.getElementById('import-form');
    const logEl = document.getElementById('log');
    const progEl = document.getElementById('prog');
    const pctEl = document.getElementById('pct');
    const btnEl = document.getElementById('submit-btn');
    const statusEl = document.getElementById('status');
    const installDialog = document.getElementById('install-dialog');
    const installPhaseEl = document.getElementById('install-phase');
    const installProgressEl = document.getElementById('install-progress');
    const installPercentEl = document.getElementById('install-percent');
    const installLogEl = document.getElementById('install-log');
    const closeInstallBtn = document.getElementById('close-install');
    const chunkSize = 8 * 1024 * 1024;
    let serverLogCount = 0;

    const log = (msg) => {
      const t = new Date().toTimeString().slice(0, 8);
      const line = `[${t}] ${msg}`;
      logEl.textContent += `\\n${line}`;
      logEl.scrollTop = logEl.scrollHeight;
      installLogEl.textContent += `\\n${line}`;
      installLogEl.scrollTop = installLogEl.scrollHeight;
    };

    const setInstallProgress = (value, message) => {
      const percent = Math.max(0, Math.min(100, Math.round(value)));
      installProgressEl.value = percent;
      installPercentEl.textContent = `${percent}%`;
      if (message) installPhaseEl.textContent = message;
    };

    const setStatus = (title, happened, notHappened, state) => {
      statusEl.textContent = `${title}\\nCo się stało: ${happened}\\nCo się nie stało: ${notHappened}`;
      statusEl.className = state || '';
      statusEl.setAttribute('role', state === 'error' ? 'alert' : 'status');
    };

    const post = async (url, options) => {
      let response;
      let body;
      try {
        response = await fetch(url, options);
        body = await response.text();
      } catch (cause) {
        const error = new Error(`Brak odpowiedzi z dodatku: ${cause.message}`);
        error.networkError = true;
        throw error;
      }

      let result;
      try {
        result = JSON.parse(body);
      } catch {
        result = { message: body || response.statusText };
      }
      if (!response.ok || result.ok === false) {
        const error = new Error(result.message || `HTTP ${response.status}`);
        error.result = result;
        error.status = response.status;
        throw error;
      }
      return result;
    };

    const syncInstallStatus = async (sessionId) => {
      const status = await post(
        `./import-status?session=${encodeURIComponent(sessionId)}`,
        { method: 'GET' }
      );
      if (!status.available) return null;
      setInstallProgress(status.progress, status.message);
      while (serverLogCount < status.logs.length) {
        log(`SERWER: ${status.logs[serverLogCount]}`);
        serverLogCount++;
      }
      return status;
    };

    closeInstallBtn.addEventListener('click', () => installDialog.close());
    installDialog.addEventListener('cancel', (event) => {
      if (btnEl.disabled) event.preventDefault();
    });

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const files = Array.from(document.getElementById('folder').files || []);
      if (!files.length) {
        const message = 'Wybrany folder nie zawiera plików.';
        setStatus('Nie rozpoczęto importu', message, 'Wysyłanie i instalacja nie zostały rozpoczęte.', 'error');
        log(`BŁĄD: ${message}`);
        return;
      }

      const version = document.getElementById('version').value.trim() || '1.3071.0';
      const sessionId = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
      const totalBytes = files.reduce((total, file) => total + file.size, 0);
      let completedBytes = 0;
      let finalizationStarted = false;
      let stopStatusPolling = false;
      let latestInstallStatus = null;
      let statusPoll = null;
      let statusPollErrorLogged = false;

      btnEl.disabled = true;
      closeInstallBtn.disabled = true;
      serverLogCount = 0;
      installLogEl.textContent = '';
      setInstallProgress(0, 'Rozpoczynam przesyłanie plików.');
      if (typeof installDialog.showModal === 'function') installDialog.showModal();
      else installDialog.setAttribute('open', '');
      progEl.value = 0;
      pctEl.textContent = '0%';
      setStatus(
        'Trwa przesyłanie plików',
        `Wybrano ${files.length} plików (${totalBytes} B).`,
        'Pakiet nie jest jeszcze instalowany ani aktywowany.',
        ''
      );
      log(`Rozpoczęto przesyłanie ${files.length} plików (sesja ${sessionId}).`);

      try {
        for (let i = 0; i < files.length; i++) {
          const file = files[i];
          const relPath = file.webkitRelativePath || file.name;
          const chunkCount = Math.max(1, Math.ceil(file.size / chunkSize));
          for (let chunkIndex = 0; chunkIndex < chunkCount; chunkIndex++) {
            const offset = chunkIndex * chunkSize;
            const chunk = file.slice(offset, Math.min(offset + chunkSize, file.size));
            const fd = new FormData();
            fd.append('session', sessionId);
            fd.append('version', version);
            fd.append('path', relPath);
            fd.append('offset', String(offset));
            fd.append('file_size', String(file.size));
            fd.append('chunk_size', String(chunk.size));
            fd.append('file', chunk, file.name);

            await post('./upload-file', { method: 'POST', body: fd });
            completedBytes += chunk.size;
            const progress = totalBytes
              ? (completedBytes / totalBytes) * 100
              : ((i + (chunkIndex + 1) / chunkCount) / files.length) * 100;
            const pct = Math.round(progress);
            progEl.value = pct;
            pctEl.textContent = `${pct}% (${i + 1}/${files.length})`;
            setInstallProgress(progress * 0.8, `Wysyłam plik ${i + 1}/${files.length}: ${relPath}`);
            log(`Wysłano fragment ${chunkIndex + 1}/${chunkCount}: ${relPath} (${chunk.size} B).`);
          }
          log(`Plik ${i + 1}/${files.length} przesłany: ${relPath}`);
        }

        log(`Przesłano ${completedBytes} B. Rozpoczynam sprawdzanie i instalację.`);
        setStatus(
          'Pliki przesłane; trwa instalacja',
          `Serwer odebrał ${completedBytes} B w ${files.length} plikach.`,
          'Wynik instalacji nie jest jeszcze potwierdzony.',
          ''
        );
        setInstallProgress(80, 'Serwer sprawdza pakiet przed instalacją.');
        finalizationStarted = true;
        statusPoll = (async () => {
          while (!stopStatusPolling) {
            try {
              latestInstallStatus = await syncInstallStatus(sessionId);
              statusPollErrorLogged = false;
              if (latestInstallStatus?.complete) return latestInstallStatus;
            } catch (statusError) {
              if (!statusPollErrorLogged) {
                log(`Nie udało się odczytać bieżącego statusu: ${statusError.message}`);
                statusPollErrorLogged = true;
              }
            }
            await new Promise((resolve) => setTimeout(resolve, 500));
          }
          return latestInstallStatus;
        })();
        const result = await post('./finalize-import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ session: sessionId, version }),
        });
        try {
          latestInstallStatus = await syncInstallStatus(sessionId);
        } catch (statusError) {
          log(`Instalacja odpowiedziała sukcesem, ale nie udało się pobrać logów serwera: ${statusError.message}`);
        }
        stopStatusPolling = true;
        if (statusPoll) await statusPoll;
        setStatus(
          'Instalacja zakończona',
          result.happened,
          result.not_happened,
          'success'
        );
        log(`INSTALACJA ZAKOŃCZONA: ${result.message}`);
        log(`Wykonano: ${result.happened}`);
        log(`Niewykonano: ${result.not_happened}`);
        setInstallProgress(100, result.message);
      } catch (err) {
        log(`BŁĄD: ${err.message}`);
        if (err.result) {
          log(`Wykonano: ${err.result.happened || 'Serwer zgłosił błąd; szczegóły są niepełne.'}`);
          log(`Niewykonano: ${err.result.not_happened || 'Sprawdź log serwera dodatku.'}`);
          if (err.result.next_step) log(`Dalej: ${err.result.next_step}`);
        }

        if (!finalizationStarted) {
          try {
            const cleanup = await post('./cancel-import', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ session: sessionId }),
            });
            const happened = err.result?.happened || err.message;
            const staged = cleanup.staging_clear
              ? cleanup.staging_removed
                ? 'Niepełne pliki tymczasowe zostały usunięte.'
                : 'Nie pozostały pliki tymczasowe z tej sesji.'
              : 'Nie udało się potwierdzić usunięcia plików tymczasowych.';
            const notHappened = cleanup.staging_clear
              ? 'Instalacja i aktywacja pakietu nie zostały rozpoczęte; aktywny model pozostał bez zmian.'
              : 'Instalacja nie została rozpoczęta; aktywny model pozostał bez zmian, ale dane tymczasowe mogą pozostać.';
            setStatus('Import przerwany', `${happened}\\n${staged}`, notHappened, 'error');
            log(staged);
            log(notHappened);
          } catch (cleanupError) {
            setStatus(
              'Nie udało się potwierdzić stanu importu',
              err.result?.happened || err.message,
              'Instalacja nie została rozpoczęta. Nie udało się potwierdzić usunięcia plików tymczasowych; sprawdź log serwera dodatku.',
              'error'
            );
            log(`BŁĄD CZYSZCZENIA: ${cleanupError.message}`);
          }
        } else if (err.result) {
          try {
            latestInstallStatus = await syncInstallStatus(sessionId);
          } catch (statusError) {
            log(`Nie udało się pobrać końcowego statusu instalacji: ${statusError.message}`);
          }
          stopStatusPolling = true;
          if (statusPoll) await statusPoll;
          setStatus(
            'Instalacja nie powiodła się',
            err.result.happened || err.message,
            err.result.not_happened || 'Sprawdź log serwera dodatku, aby potwierdzić stan aktywnego pakietu.',
            'error'
          );
        } else {
          try {
            latestInstallStatus = await syncInstallStatus(sessionId);
          } catch (statusError) {
            log(`Nie udało się pobrać końcowego statusu instalacji: ${statusError.message}`);
          }
          stopStatusPolling = true;
          if (statusPoll) await statusPoll;
          if (latestInstallStatus?.complete && !latestInstallStatus.error) {
            setStatus(
              'Instalacja zakończona; odpowiedź HTTP nie dotarła',
              latestInstallStatus.message,
              'Nie udało się potwierdzić odpowiedzi przeglądarki; serwer zapisał sukces instalacji.',
              'success'
            );
            setInstallProgress(100, latestInstallStatus.message);
          } else if (latestInstallStatus?.complete && latestInstallStatus.error) {
            setStatus(
              'Instalacja nie powiodła się',
              latestInstallStatus.message,
              'Serwer zapisał błąd instalacji; sprawdź szczegóły w logu powyżej.',
              'error'
            );
          } else {
            setStatus(
              'Brak potwierdzenia wyniku instalacji',
              'Żądanie finalizacji zostało wysłane, ale odpowiedź dodatku nie dotarła.',
              'Nie można potwierdzić, czy nowy pakiet został aktywowany. Sprawdź log serwera dodatku przed ponowną próbą.',
              'error'
            );
            log('WYNIK NIEZNANY: sprawdź log serwera dodatku przed ponowieniem instalacji.');
          }
        }
      } finally {
        stopStatusPolling = true;
        closeInstallBtn.disabled = false;
        btnEl.disabled = false;
      }
    });
  </script>
</body>
</html>
"""


def _sanitize_rel_path(raw: str) -> PurePosixPath:
    norm = raw.replace("\\", "/").lstrip("/")
    p = PurePosixPath(norm)
    if not p.parts or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError(f"Nieprawidłowa ścieżka: {raw}")
    return p


def _session_stage_dir(session: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", session)
    if not safe:
        raise ValueError("Nieprawidłowy identyfikator sesji.")
    base = _PL_ROOT / ".staging"
    base.mkdir(parents=True, exist_ok=True)
    return base / safe


def _cleanup_abandoned_staging() -> None:
    base = _PL_ROOT / ".staging"
    if not base.exists():
        return
    cutoff = time.time() - (24 * 60 * 60)
    for stage_dir in base.iterdir():
        if stage_dir.is_dir() and stage_dir.stat().st_mtime < cutoff:
            shutil.rmtree(stage_dir, ignore_errors=True)


def _directory_has_nonempty_file(directory: Path) -> bool:
    return any(
        path.is_file() and not path.is_symlink() and path.stat().st_size > 0
        for path in directory.rglob("*")
    )


def _discard_import_session(request: web.Request, session: str) -> bool:
    staging_clear = True
    if session:
        try:
            stage_dir = _session_stage_dir(session)
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            staging_clear = not stage_dir.exists()
            if not staging_clear:
                _LOGGER.warning("Staging directory remains for import session %s", session)
        except ValueError:
            staging_clear = False
        except OSError:
            _LOGGER.exception("Could not clear staging directory for session %s", session)
            staging_clear = False
        request.app["session_bytes"].pop(session, None)
        for key in [key for key in request.app["session_files"] if key[0] == session]:
            del request.app["session_files"][key]
    return staging_clear


def _error_response(
    status: int,
    stage: str,
    message: str,
    happened: str,
    not_happened: str,
    next_step: str,
    details: dict | None = None,
) -> web.Response:
    result = {
        "ok": False,
        "stage": stage,
        "message": message,
        "happened": happened,
        "not_happened": not_happened,
        "next_step": next_step,
    }
    if details:
        result.update(details)
    return web.json_response(result, status=status)


def _record_install_status(
    app: web.Application,
    session: str,
    stage: str,
    progress: int,
    message: str,
    *,
    complete: bool = False,
    error: bool = False,
) -> None:
    statuses = app["install_status"]
    now = time.time()
    for key in [key for key, value in statuses.items()
                if value["complete"] and now - value["updated_at"] > 3600]:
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
        _LOGGER.warning("Install session %s [%s]: %s", session, stage, message)
    else:
        _LOGGER.info("Install session %s [%s]: %s", session, stage, message)


def _resolve_soda_source(stage_dir: Path, fallback_version: str) -> tuple[str, Path]:
    entries = [x for x in stage_dir.iterdir() if not x.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir():
        top = entries[0]
        if top.name == "SODAModels":
            if not _VERSION_RE.match(fallback_version):
                raise ValueError("Podaj poprawną wersję numeryczną, np. 1.3071.0.")
            return fallback_version, top
        if _VERSION_RE.match(top.name) and (top / "SODAModels").is_dir():
            return top.name, top / "SODAModels"
    raise ValueError("Oczekiwano katalogu <wersja>/SODAModels albo SODAModels.")


async def handle_index(request: web.Request) -> web.Response:
    return web.Response(text=HTML_PAGE, content_type="text/html")


async def handle_upload_file(request: web.Request) -> web.Response:
    _cleanup_abandoned_staging()
    reader = await request.multipart()
    session = ""
    version = "1.3071.0"
    rel_path: PurePosixPath | None = None
    offset: int | None = None
    file_size: int | None = None
    chunk_size: int | None = None
    file_received = False
    written = 0
    session_bytes = request.app["session_bytes"]
    session_files = request.app["session_files"]

    try:
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name == "session":
                session = (await part.text()).strip()
            elif part.name == "version":
                version = (await part.text()).strip()
            elif part.name == "path":
                rel_path = _sanitize_rel_path(await part.text())
            elif part.name == "offset":
                offset = int(await part.text())
            elif part.name == "file_size":
                file_size = int(await part.text())
            elif part.name == "chunk_size":
                chunk_size = int(await part.text())
            elif part.name == "file":
                if file_received:
                    raise ValueError("Jedno żądanie może zawierać tylko jeden fragment.")
                if rel_path is None or offset is None or file_size is None or chunk_size is None:
                    raise ValueError("Brak metadanych fragmentu przed plikiem.")
                if offset < 0 or file_size < 0 or chunk_size < 0:
                    raise ValueError("Nieprawidłowy rozmiar fragmentu.")
                if chunk_size > _UPLOAD_CHUNK_BYTES or offset + chunk_size > file_size:
                    raise ValueError("Nieprawidłowy rozmiar fragmentu.")
                if file_size > _MAX_IMPORT_BYTES:
                    raise ValueError("Plik przekracza limit importu 2 GiB.")

                key = (session, rel_path.as_posix())
                upload = session_files.get(key)
                if upload is None:
                    if offset != 0:
                        raise ValueError("Import fragmentu musi zaczynać się od offsetu 0.")
                    if session_bytes.get(session, 0) + file_size > _MAX_IMPORT_BYTES:
                        raise ValueError("Import przekroczył limit 2 GiB.")
                    upload = {"size": file_size, "offset": 0}
                    session_files[key] = upload
                elif upload["size"] != file_size or upload["offset"] != offset:
                    raise ValueError("Fragment nie jest zgodny z oczekiwaną kolejnością.")

                stage_dir = _session_stage_dir(session)
                dest = (stage_dir / Path(*rel_path.parts)).resolve()
                if stage_dir.resolve() not in dest.parents:
                    raise ValueError("Niedozwolona ścieżka.")
                if dest.is_symlink():
                    raise ValueError("Symlinki są niedozwolone.")
                dest.parent.mkdir(parents=True, exist_ok=True)
                current_size = dest.stat().st_size if dest.exists() else 0
                if current_size != offset:
                    raise ValueError("Rozmiar pliku nie zgadza się z offsetem fragmentu.")
                with dest.open("wb" if offset == 0 else "ab") as out:
                    while True:
                        chunk = await part.read_chunk(size=1024 * 1024)
                        if not chunk:
                            break
                        if written + len(chunk) > chunk_size:
                            raise ValueError("Fragment jest większy niż zadeklarowano.")
                        if session_bytes.get(session, 0) + written + len(chunk) > _MAX_IMPORT_BYTES:
                            raise ValueError("Import przekroczył limit 2 GiB.")
                        out.write(chunk)
                        written += len(chunk)
                if written != chunk_size:
                    raise ValueError("Otrzymano niepełny fragment.")
                session_bytes[session] = session_bytes.get(session, 0) + written
                upload["offset"] += written
                os.utime(stage_dir, None)
                file_received = True

        if not file_received or rel_path is None:
            raise ValueError("Nie przesłano pliku.")
        _LOGGER.info(
            "Import session %s received %s bytes %d-%d",
            session,
            rel_path,
            offset,
            offset + written,
        )
        return web.json_response(
            {
                "ok": True,
                "stage": "upload",
                "message": f"Odebrano fragment pliku {rel_path}.",
                "offset": offset + written,
            }
        )
    except ValueError as exc:
        _discard_import_session(request, session)
        _LOGGER.warning("Upload failed for session %s: %s", session, exc)
        return _error_response(
            400,
            "upload",
            str(exc),
            "Serwer odrzucił fragment i usunął pliki tymczasowe tej sesji.",
            "Instalacja nie została rozpoczęta; aktywny model nie został zmieniony.",
            "Sprawdź wybrany pakiet i ponów import.",
        )
    except web.HTTPRequestEntityTooLarge:
        _discard_import_session(request, session)
        _LOGGER.warning("Upload request exceeded the request limit for session %s", session)
        return _error_response(
            413,
            "upload",
            "Żądanie przekracza limit rozmiaru.",
            "Serwer odrzucił fragment i usunął pliki tymczasowe tej sesji.",
            "Instalacja nie została rozpoczęta; aktywny model nie został zmieniony.",
            "Odśwież panel i ponów import.",
        )
    except OSError as exc:
        _discard_import_session(request, session)
        _LOGGER.exception("Failed writing uploaded file")
        return _error_response(
            500,
            "upload",
            f"Błąd zapisu pliku: {exc}",
            "Zapis fragmentu nie powiódł się; pliki tymczasowe tej sesji zostały usunięte.",
            "Instalacja nie została rozpoczęta; aktywny model nie został zmieniony.",
            "Sprawdź wolne miejsce i logi dodatku, a następnie ponów import.",
        )


async def handle_cancel_import(request: web.Request) -> web.Response:
    try:
        data = await request.json()
        session = str(data.get("session", "")).strip()
        stage_dir = _session_stage_dir(session)
    except (ValueError, TypeError) as exc:
        return _error_response(
            400,
            "cancel",
            f"Nieprawidłowe żądanie czyszczenia importu: {exc}",
            "Żądanie czyszczenia nie zostało wykonane.",
            "Nie można potwierdzić usunięcia danych tymczasowych.",
            "Odśwież panel i sprawdź logi dodatku.",
        )

    staging_existed = stage_dir.is_dir()
    staging_clear = _discard_import_session(request, session)
    staging_removed = staging_existed and staging_clear
    _record_install_status(
        request.app,
        session,
        "cancel",
        0,
        "Import przerwany; pliki tymczasowe wyczyszczono.",
        complete=True,
        error=True,
    )
    _LOGGER.info(
        "Cancelled import session %s; staging removed=%s",
        session,
        staging_removed,
    )
    return web.json_response(
        {
            "ok": True,
            "stage": "cancel",
            "message": "Sesja importu została wyczyszczona.",
            "staging_removed": staging_removed,
            "happened": (
                "Dane tymczasowe sesji zostały usunięte."
                if staging_clear
                else "Nie udało się potwierdzić usunięcia danych tymczasowych."
            ),
            "not_happened": "Instalacja nie została uruchomiona; aktywny model nie został zmieniony.",
            "staging_clear": staging_clear,
        }
    )


async def handle_import_status(request: web.Request) -> web.Response:
    session = request.query.get("session", "").strip()
    status = request.app["install_status"].get(session)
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


async def handle_finalize_import(request: web.Request) -> web.Response:
    session = ""
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Oczekiwano obiektu JSON.")
        session = str(data.get("session", "")).strip()
        version = str(data.get("version", "1.3071.0")).strip()
        stage_dir = _session_stage_dir(session)
    except (ValueError, TypeError) as exc:
        if session:
            _record_install_status(
                request.app,
                session,
                "request",
                80,
                f"Nieprawidłowe żądanie finalizacji: {exc}",
                complete=True,
                error=True,
            )
        return _error_response(
            400,
            "finalize",
            f"Nieprawidłowe żądanie finalizacji: {exc}",
            "Pakiet nie został sprawdzony ani zainstalowany.",
            "Aktywny model nie został zmieniony.",
            "Odśwież panel i rozpocznij import ponownie.",
        )

    _record_install_status(
        request.app,
        session,
        "validate",
        80,
        "Rozpoczynam sprawdzanie przesłanego folderu.",
    )
    await asyncio.sleep(0)

    if not stage_dir.is_dir():
        _discard_import_session(request, session)
        _record_install_status(
            request.app,
            session,
            "staging",
            80,
            "Brak folderu tymczasowego; instalacja nie została rozpoczęta.",
            complete=True,
            error=True,
        )
        _LOGGER.warning("No staging folder found for import session %s", session)
        return _error_response(
            404,
            "finalize",
            "Nie znaleziono folderu tymczasowego importu.",
            "Serwer nie ma danych tej sesji.",
            "Pakiet nie został sprawdzony ani zainstalowany; aktywny model pozostał bez zmian.",
            "Wybierz folder pakietu i ponów import.",
        )

    try:
        has_uploaded_files = await asyncio.to_thread(_directory_has_nonempty_file, stage_dir)
    except OSError as exc:
        _discard_import_session(request, session)
        _record_install_status(
            request.app,
            session,
            "validate",
            80,
            f"Nie udało się odczytać folderu tymczasowego: {exc}",
            complete=True,
            error=True,
        )
        return _error_response(
            500,
            "validate",
            f"Nie udało się odczytać folderu importu: {exc}",
            "Serwer napotkał błąd podczas sprawdzania przesłanych plików.",
            "Instalacja nie została rozpoczęta; aktywny model pozostał bez zmian.",
            "Sprawdź logi dodatku i uprawnienia do folderu share.",
        )
    if not has_uploaded_files:
        _discard_import_session(request, session)
        _record_install_status(
            request.app,
            session,
            "staging",
            80,
            "Folder importu jest pusty; instalacja nie została rozpoczęta.",
            complete=True,
            error=True,
        )
        _LOGGER.warning("Empty staging folder for import session %s", session)
        return _error_response(
            400,
            "finalize",
            "Folder importu jest pusty.",
            "Nie znaleziono żadnego niepustego pliku; dane tymczasowe usunięto.",
            "Pakiet nie został zainstalowany; aktywny model pozostał bez zmian.",
            "Wybierz folder zawierający pliki modelu.",
        )

    active_pack_before = request.app["app_state"]["pack_path"]
    backup_dir: Path | None = None
    backup_soda: Path | None = None
    preserve_backup = False
    try:
        _record_install_status(
            request.app,
            session,
            "validate",
            82,
            "Sprawdzam kompletność fragmentów i strukturę pakietu.",
        )
        await asyncio.sleep(0)
        for (upload_session, _), upload in request.app["session_files"].items():
            if upload_session == session and upload["offset"] != upload["size"]:
                raise ValueError("Nie wszystkie fragmenty importu zostały odebrane.")
        resolved_version, soda_src = _resolve_soda_source(stage_dir, version)
        if not (soda_src / "configs").is_dir() and not (soda_src / "SODAModels.config").exists():
            raise ValueError("Brak konfiguracji SODAModels w folderze pakietu.")
        _record_install_status(
            request.app,
            session,
            "validate",
            86,
            f"Struktura pakietu {resolved_version} jest poprawna.",
        )
        await asyncio.sleep(0)

        target_ver_dir = _PL_ROOT / resolved_version
        target_soda_dir = target_ver_dir / "SODAModels"
        target_ver_dir.mkdir(parents=True, exist_ok=True)

        if target_soda_dir.exists():
            _record_install_status(
                request.app,
                session,
                "backup",
                90,
                "Zachowuję poprzedni pakiet przed podmianą.",
            )
            await asyncio.sleep(0)
            backup_dir = Path(tempfile.mkdtemp(prefix="soda_bak_", dir=str(_PL_ROOT)))
            backup_soda = backup_dir / "SODAModels"
            shutil.move(str(target_soda_dir), str(backup_soda))
            _record_install_status(
                request.app,
                session,
                "backup",
                93,
                "Poprzedni pakiet zabezpieczono.",
            )
            await asyncio.sleep(0)

        try:
            _record_install_status(
                request.app,
                session,
                "install",
                96,
                f"Przenoszę pakiet {resolved_version} do folderu docelowego.",
            )
            await asyncio.sleep(0)
            shutil.move(str(soda_src), str(target_soda_dir))
            target_is_valid = target_soda_dir.is_dir() and await asyncio.to_thread(
                _directory_has_nonempty_file,
                target_soda_dir,
            )
            if not target_is_valid:
                raise OSError("Folder docelowy nie zawiera zainstalowanych plików pakietu.")
        except Exception as install_exc:
            _LOGGER.exception("Package install failed for session %s", session)
            _record_install_status(
                request.app,
                session,
                "rollback",
                96,
                "Instalacja nie powiodła się; przywracam poprzedni pakiet.",
                error=True,
            )
            await asyncio.sleep(0)
            if target_soda_dir.exists():
                shutil.rmtree(target_soda_dir, ignore_errors=True)
            if backup_soda and backup_soda.is_dir():
                try:
                    shutil.move(str(backup_soda), str(target_soda_dir))
                    _LOGGER.info("Previous package restored to %s", target_soda_dir)
                except Exception:
                    preserve_backup = True
                    _LOGGER.exception("Package rollback failed; backup preserved at %s", backup_soda)
                    _record_install_status(
                        request.app,
                        session,
                        "rollback",
                        98,
                        f"Przywrócenie nie powiodło się; kopia zachowana w {backup_soda}.",
                        complete=True,
                        error=True,
                    )
                    return _error_response(
                        500,
                        "install",
                        f"Instalacja nie powiodła się: {install_exc}",
                        f"Poprzedni pakiet zachowano w kopii {backup_soda}, ale nie udało się go przywrócić.",
                        "Nowy pakiet nie został aktywowany; ścieżka aktywnego pakietu nie została zmieniona.",
                        "Sprawdź log dodatku i przywróć kopię ręcznie przed ponowną instalacją.",
                    )
            return _error_response(
                500,
                "install",
                f"Instalacja nie powiodła się: {install_exc}",
                "Nie udało się przenieść pakietu do folderu docelowego.",
                f"Nowy pakiet nie został aktywowany; aktywna ścieżka pozostała bez zmian ({active_pack_before}).",
                "Sprawdź miejsce na dysku i logi dodatku, a następnie ponów import.",
            )

        request.app["pack_path"] = str(target_soda_dir)
        request.app["app_state"]["pack_path"] = str(target_soda_dir)
        _LOGGER.info("Package version %s installed and activated at %s", resolved_version, target_soda_dir)
        backup_status = "Poprzedni pakiet nie wymagał zastąpienia."
        if backup_soda:
            try:
                shutil.rmtree(backup_dir)
                backup_status = "Poprzedni pakiet został zastąpiony; kopię zapasową usunięto."
            except OSError:
                preserve_backup = True
                _LOGGER.exception("Installed package but could not remove old backup %s", backup_soda)
                backup_status = f"Nowy pakiet jest aktywny; poprzednia kopia pozostała w {backup_soda}."
        _record_install_status(
            request.app,
            session,
            "complete",
            100,
            f"Pakiet {resolved_version} jest zainstalowany i aktywny.",
            complete=True,
        )
        return web.json_response(
            {
                "ok": True,
                "stage": "install",
                "message": f"Pakiet {resolved_version} jest zainstalowany i aktywny.",
                "happened": f"Pakiet zapisano w {target_soda_dir} i przełączono usługę na tę wersję. {backup_status}",
                "not_happened": "Nie wykryto błędów instalacji.",
            }
        )
    except ValueError as exc:
        _record_install_status(
            request.app,
            session,
            "validate",
            86,
            f"Walidacja nie powiodła się: {exc}",
            complete=True,
            error=True,
        )
        return _error_response(
            400,
            "validate",
            str(exc),
            "Walidacja pakietu nie powiodła się; pliki tymczasowe zostaną usunięte.",
            f"Instalacja i aktywacja nowego pakietu nie nastąpiły; aktywna ścieżka pozostała bez zmian ({active_pack_before}).",
            "Sprawdź, czy folder zawiera kompletny pakiet SODAModels, i ponów import.",
        )
    except OSError as exc:
        _LOGGER.exception("Filesystem error while finalizing import session %s", session)
        _record_install_status(
            request.app,
            session,
            "install",
            96,
            f"Błąd systemu plików: {exc}",
            complete=True,
            error=True,
        )
        if backup_soda and backup_soda.is_dir() and not (target_ver_dir / "SODAModels").exists():
            try:
                shutil.move(str(backup_soda), str(target_ver_dir / "SODAModels"))
                _LOGGER.info("Previous package restored after filesystem error")
            except OSError:
                preserve_backup = True
                _LOGGER.exception("Could not restore previous package; backup preserved at %s", backup_soda)
                _record_install_status(
                    request.app,
                    session,
                    "rollback",
                    98,
                    f"Przywrócenie nie powiodło się; kopia zachowana w {backup_soda}.",
                    complete=True,
                    error=True,
                )
                return _error_response(
                    500,
                    "install",
                    f"Błąd systemu plików: {exc}",
                    f"Poprzedni pakiet zachowano w kopii {backup_soda}, ale nie udało się go przywrócić.",
                    "Nowy pakiet nie został aktywowany; ścieżka usługi może wskazywać na brakujący folder.",
                    "Sprawdź log dodatku i przywróć kopię ręcznie.",
                )
        return _error_response(
            500,
            "install",
            f"Błąd systemu plików: {exc}",
            "Operacja zapisu lub podmiany pakietu nie powiodła się.",
            f"Nowy pakiet nie został aktywowany; aktywna ścieżka pozostała bez zmian ({active_pack_before}).",
            "Sprawdź miejsce i uprawnienia na dysku oraz logi dodatku.",
        )
    finally:
        if backup_dir and backup_dir.exists() and not preserve_backup:
            shutil.rmtree(backup_dir, ignore_errors=True)
        _discard_import_session(request, session)


class OpenSodaEventHandler(AsyncEventHandler):
    def __init__(self, binary: str, default_lang: str, app_state: dict, domain: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.binary = binary
        self.default_lang = default_lang
        self.app_state = app_state
        self.domain = domain
        self.audio_bytes = bytearray()
        self.sample_rate = 16000
        self.sample_width = 2
        self.channels = 1

    async def handle_event(self, event: Event) -> bool:
        pack_path = self.app_state["pack_path"]
        if Describe.is_type(event.type):
            info = Info(
                asr=[
                    AsrProgram(
                        name="opensoda",
                        description="On-device SODA speech recognition (pl-PL)",
                        attribution=Attribution(name="opensoda", url="https://github.com/grzestel/opensoda"),
                        installed=True,
                        version="0.1.2",
                        models=[
                            AsrModel(
                                name="soda-pl-PL",
                                description="Chrome SODA Polish pack",
                                attribution=Attribution(name="Google Chrome SODA pack", url="https://www.google.com/chrome/"),
                                installed=os.path.isdir(pack_path) and os.path.isdir(os.path.join(pack_path, "configs")),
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
            text = await self._run_transcribe(pack_path)
            await self.write_event(Transcript(text=text).event())
            self.audio_bytes.clear()
            return True

        return True

    async def _run_transcribe(self, pack_path: str) -> str:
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

            proc = await asyncio.create_subprocess_exec(
                self.binary,
                "--pack",
                pack_path,
                "--domain",
                self.domain,
                wav_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                _LOGGER.error("soda_transcribe error (%s): %s", proc.returncode, stderr.decode(errors="ignore"))
                return ""
            transcripts = []
            for line in stdout.decode("utf-8", errors="ignore").splitlines():
                match = _TRANSCRIPT_RE.match(line.strip())
                if match and match.group(1).strip():
                    transcripts.append(match.group(1).strip())
            return " ".join(transcripts).strip()
        finally:
            if os.path.exists(wav_path):
                os.unlink(wav_path)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--uri", required=True)
    parser.add_argument("--language", default="pl-PL")
    parser.add_argument("--pack", required=True)
    parser.add_argument("--domain", default="CAPTION")
    parser.add_argument("--binary", required=True)
    parser.add_argument("--web-port", type=int, default=8099)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    app_state = {"pack_path": args.pack}

    web_app = web.Application(client_max_size=_MAX_UPLOAD_REQUEST_BYTES)
    web_app["pack_path"] = args.pack
    web_app["app_state"] = app_state
    web_app["session_bytes"] = {}
    web_app["session_files"] = {}
    web_app["install_status"] = {}
    web_app.router.add_get("/", handle_index)
    web_app.router.add_get("/import-status", handle_import_status)
    web_app.router.add_post("/upload-file", handle_upload_file)
    web_app.router.add_post("/cancel-import", handle_cancel_import)
    web_app.router.add_post("/finalize-import", handle_finalize_import)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", args.web_port)
    await site.start()

    server = AsyncServer.from_uri(args.uri)
    handler = partial(OpenSodaEventHandler, args.binary, args.language, app_state, args.domain)
    await server.run(handler)


if __name__ == "__main__":
    asyncio.run(main())
