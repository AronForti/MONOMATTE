"""Aggiornamenti di MONOMATTE dalle release GitHub (repository pubblico AronForti/MONOMATTE).

- check(): legge le release pubblicate e trova quelle più nuove della versione installata.
- download_and_stage(): scarica lo zip della release, verifica SHA-256 e MANIFEST.json e lo estrae in _update/.
- launch_apply(): avvia tools/apply_update.py in una console separata. Lo script aspetta che MONOMATTE si
  chiuda, salva un backup in _backup/, sostituisce solo i file del codice (mai .venv, models, config.json,
  output, temp, third_party) e riapre l'app.

Variabili d'ambiente per i collaudi:
  MONOMATTE_UPDATE_API      base dell'API (default https://api.github.com), es. un server finto in locale
  MONOMATTE_UPDATE_CHECK=0  spegne il controllo automatico
  MONOMATTE_FAKE_VERSION    finge una versione installata diversa (vale solo per il confronto)
  MONOMATTE_UPDATE_HIDDEN=1 lancia lo script di installazione senza finestra (collaudi headless)
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from . import __version__
from .config import CFG, ROOT, save_user_config

REPO = "AronForti/MONOMATTE"
REPO_URL = f"https://github.com/{REPO}"
DEFAULT_API = "https://api.github.com"
APPLY_PROTOCOL = 1                      # contratto con tools/apply_update.py (argomenti stabili)
CHECK_INTERVAL_S = 6 * 3600             # nuovo controllo ogni 6 ore se l'app resta aperta
MAX_ZIP_BYTES = 300 * 1024 * 1024
# Cartelle e file dell'utente che un aggiornamento non tocca mai (stesso elenco in tools/apply_update.py)
PROTECTED_TOP = frozenset({
    ".venv", "models", "output", "temp", "third_party", ".tools", "_update", "_backup", ".git",
    "config.json", "monomatte.log", "MANIFEST.json",
})
_GITHUB_HOSTS = ("github.com", "api.github.com", "codeload.github.com")
_VER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
_SHA_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")


class UpdateError(RuntimeError):
    """Errore da mostrare all'utente così com'è (in italiano)."""


# --------------------------------------------------------------------------------------------- versioni

def api_base() -> str:
    return (os.environ.get("MONOMATTE_UPDATE_API") or DEFAULT_API).strip().rstrip("/")


def installed_version() -> str:
    return (os.environ.get("MONOMATTE_FAKE_VERSION") or __version__).strip()


def parse_version(text: str):
    """'v1.2.3' / '1.2.3-beta.1' -> tupla confrontabile; None se non è una versione."""
    m = _VER_RE.match(str(text or "").strip())
    if not m:
        return None
    major, minor, patch, pre = m.groups()
    # una versione finale viene dopo le sue pre-release (0.2.0-beta.1 < 0.2.0)
    return (int(major), int(minor), int(patch), 0 if pre else 1, pre or "")


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return bool(a and b and a > b)


# --------------------------------------------------------------------------------------------- release

@dataclass
class ReleaseInfo:
    version: str
    tag: str
    title: str
    notes: str
    published_at: str
    html_url: str
    prerelease: bool = False
    zip_name: str = ""
    zip_url: str = ""
    zip_size: int = 0
    sha256: str = ""
    sha256_url: str = ""

    @property
    def date_it(self) -> str:
        """'2026-12-21T10:00:00Z' -> '21/12/2026'."""
        try:
            y, m, d = self.published_at[:10].split("-")
            return f"{d}/{m}/{y}"
        except ValueError:
            return ""

    @property
    def installable(self) -> bool:
        return bool(self.zip_url and (self.sha256 or self.sha256_url))


def parse_release(raw: dict) -> ReleaseInfo | None:
    if not isinstance(raw, dict) or raw.get("draft"):
        return None
    tag = str(raw.get("tag_name") or "").strip()
    if not parse_version(tag):
        return None
    version = tag[1:] if tag[:1] in ("v", "V") else tag
    rel = ReleaseInfo(
        version=version, tag=tag, title=str(raw.get("name") or tag), notes=str(raw.get("body") or "").strip(),
        published_at=str(raw.get("published_at") or ""), html_url=str(raw.get("html_url") or ""),
        prerelease=bool(raw.get("prerelease")),
    )
    want = f"MONOMATTE-v{version}.zip"
    for a in raw.get("assets") or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")
        if name == want:
            rel.zip_name = name
            rel.zip_url = str(a.get("browser_download_url") or "")
            rel.zip_size = int(a.get("size") or 0)
            digest = str(a.get("digest") or "")
            if digest.lower().startswith("sha256:"):
                rel.sha256 = digest.split(":", 1)[1].strip().lower()
        elif name == want + ".sha256":
            rel.sha256_url = str(a.get("browser_download_url") or "")
    return rel


def _request(url: str, accept: str = "application/vnd.github+json") -> urllib.request.Request:
    return urllib.request.Request(url, headers={
        "Accept": accept,
        "User-Agent": f"MONOMATTE-updater/{__version__}",
        "X-GitHub-Api-Version": "2022-11-28",
    })


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener()      # proxy di sistema come il browser (reti aziendali)


def fetch_releases(timeout: float = 8.0) -> list:
    url = f"{api_base()}/repos/{REPO}/releases?per_page=30"
    try:
        with _opener().open(_request(url), timeout=timeout) as r:
            data = json.loads(r.read(5_000_000).decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            raise UpdateError("GitHub ha limitato le richieste da questa rete: riprovo più tardi.") from e
        if e.code == 404:
            raise UpdateError(f"Repository {REPO} non trovato su GitHub.") from e
        raise UpdateError(f"GitHub ha risposto con l'errore {e.code}.") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UpdateError("Nessuna connessione a GitHub (PC offline o proxy).") from e
    except ValueError as e:
        raise UpdateError("Risposta di GitHub non leggibile.") from e
    if not isinstance(data, list):
        raise UpdateError("Risposta di GitHub inattesa.")
    return data


@dataclass
class CheckResult:
    current: str
    newer: list = field(default_factory=list)       # ReleaseInfo più nuove dell'installata, dalla più recente
    error: str = ""
    checked_at: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def latest(self) -> ReleaseInfo | None:
        return self.newer[0] if self.newer else None


def check(current: str | None = None, include_prerelease: bool | None = None, timeout: float = 8.0) -> CheckResult:
    cur = current or installed_version()
    pre = bool(CFG.get("update_prerelease", False)) if include_prerelease is None else include_prerelease
    res = CheckResult(current=cur, checked_at=time.time())
    try:
        raw = fetch_releases(timeout=timeout)
    except UpdateError as e:
        res.error = str(e)
        return res
    rels = [r for r in (parse_release(x) for x in raw) if r and (pre or not r.prerelease)]
    newer = [r for r in rels if is_newer(r.version, cur)]
    newer.sort(key=lambda r: parse_version(r.version), reverse=True)
    res.newer = newer
    return res


def combined_notes(newer: list) -> str:
    """Note di tutte le versioni più nuove dell'installata, dalla più recente (chi salta un giro le vede tutte)."""
    parts = []
    for r in newer:
        head = f"## v{r.version}" + (f" · {r.date_it}" if r.date_it else "")
        parts.append(head + "\n\n" + (r.notes or "_Nessuna nota di rilascio._"))
    return "\n\n".join(parts)


# --------------------------------------------------------------------------------------------- impostazioni

def is_dev_checkout(root: Path = ROOT) -> bool:
    """Copia di sviluppo (clone git): si aggiorna con git, non dall'app."""
    return (root / ".git").exists()


def auto_check_enabled() -> bool:
    if os.environ.get("MONOMATTE_UPDATE_CHECK", "").strip() == "0":
        return False
    return bool(CFG.get("update_check", True))


def set_auto_check(enabled: bool) -> None:
    save_user_config({"update_check": bool(enabled)})


def skipped_version() -> str:
    return str(CFG.get("update_skip") or "")


def set_skipped_version(version: str) -> None:
    save_user_config({"update_skip": version or None})


def install_block_reason(root: Path = ROOT) -> str:
    """'' se l'installazione con un clic è possibile, altrimenti il motivo."""
    if is_dev_checkout(root):
        return "Questa è una copia di sviluppo (git): aggiornala con `git pull`, non dall'app."
    if not os.access(root, os.W_OK):
        return "La cartella di MONOMATTE è in sola lettura: scarica l'aggiornamento dalla pagina GitHub."
    return ""


# --------------------------------------------------------------------------------------------- download

def _allowed_url(url: str) -> bool:
    p = urllib.parse.urlparse(url)
    host = (p.hostname or "").lower()
    if api_base() != DEFAULT_API and host in ("127.0.0.1", "localhost"):
        return p.scheme in ("http", "https")          # collaudo con server finto locale
    if p.scheme != "https":
        return False
    return host in _GITHUB_HOSTS or host.endswith(".githubusercontent.com")


def _fetch_sha256(url: str, timeout: float = 15.0) -> str:
    if not _allowed_url(url):
        raise UpdateError("Indirizzo dell'impronta SHA-256 non riconosciuto: aggiornamento annullato.")
    try:
        with _opener().open(_request(url, accept="application/octet-stream"), timeout=timeout) as r:
            text = r.read(4096).decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UpdateError("Impronta SHA-256 del pacchetto non scaricabile: riprova più tardi.") from e
    m = _SHA_RE.search(text)
    if not m:
        raise UpdateError("Impronta SHA-256 del pacchetto non valida: aggiornamento annullato.")
    return m.group(1).lower()


def _download(url: str, dest: Path, expected_size: int = 0,
              progress: Callable[[int, int], None] | None = None, timeout: float = 30.0) -> str:
    """Scarica url in dest (passando da .part) e restituisce lo SHA-256 dei byte scaricati."""
    if not _allowed_url(url):
        raise UpdateError("Indirizzo di download non riconosciuto: aggiornamento annullato.")
    h = hashlib.sha256()
    tmp = dest.with_name(dest.name + ".part")
    done = 0
    try:
        with _opener().open(_request(url, accept="application/octet-stream"), timeout=timeout) as r:
            if not _allowed_url(r.geturl()):
                raise UpdateError("Il download è stato deviato verso un indirizzo non riconosciuto: annullato.")
            total = int(r.headers.get("Content-Length") or expected_size or 0)
            if total > MAX_ZIP_BYTES:
                raise UpdateError("Il pacchetto di aggiornamento è troppo grande: annullato.")
            with open(tmp, "wb") as f:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > MAX_ZIP_BYTES:
                        raise UpdateError("Il pacchetto di aggiornamento è troppo grande: annullato.")
                    f.write(chunk)
                    h.update(chunk)
                    if progress:
                        progress(done, total)
        os.replace(tmp, dest)
    except UpdateError:
        tmp.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        tmp.unlink(missing_ok=True)
        raise UpdateError(f"Download non riuscito ({e.__class__.__name__}): riprova più tardi.") from e
    return h.hexdigest()


def rel_path_ok(rel: str) -> bool:
    """Percorso relativo di un file del pacchetto: niente assoluti, '..', unità o cartelle protette."""
    if not rel or "\\" in rel or ":" in rel or rel.startswith("/"):
        return False
    parts = PurePosixPath(rel).parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        return False
    return parts[0] not in PROTECTED_TOP


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_extract(zip_path: Path, dest: Path) -> Path:
    """Estrae lo zip in dest togliendo l'eventuale cartella radice unica (MONOMATTE/) e rifiutando
    percorsi che uscirebbero dalla cartella."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        raise UpdateError("Il pacchetto scaricato non è uno zip valido.") from e
    with zf:
        infos = [i for i in zf.infolist() if i.filename.strip("/")]
        for i in infos:
            n = i.filename
            if "\\" in n or n.startswith("/") or ":" in n or ".." in PurePosixPath(n).parts:
                raise UpdateError("Pacchetto di aggiornamento non valido (percorsi sospetti).")
        tops = {PurePosixPath(i.filename).parts[0] for i in infos}
        strip = len(tops) == 1 and all(len(PurePosixPath(i.filename).parts) > 1 or i.is_dir() for i in infos)
        for i in infos:
            parts = PurePosixPath(i.filename).parts[1:] if strip else PurePosixPath(i.filename).parts
            if not parts:
                continue
            target = dest.joinpath(*parts)
            if i.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(i) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    return dest


def validate_staging(staging: Path, version: str) -> dict:
    """Controlla che la cartella estratta sia davvero MONOMATTE `version` e integra rispetto al manifest."""
    man_p = staging / "MANIFEST.json"
    if not man_p.is_file():
        raise UpdateError("Il pacchetto non contiene MANIFEST.json: aggiornamento annullato.")
    try:
        man = json.loads(man_p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise UpdateError("MANIFEST.json del pacchetto non leggibile.") from e
    if str(man.get("version")) != version:
        raise UpdateError(f"Il pacchetto dichiara la versione {man.get('version')} invece di {version}.")
    files = man.get("files")
    if not isinstance(files, dict) or "app.py" not in files or "monomatte/__init__.py" not in files:
        raise UpdateError("MANIFEST.json del pacchetto incompleto.")
    for rel, sha in files.items():
        if not rel_path_ok(rel):
            raise UpdateError(f"Il pacchetto prova a scrivere in un percorso protetto ({rel}): annullato.")
        p = staging / rel
        if not p.is_file() or _sha256_file(p) != str(sha).lower():
            raise UpdateError(f"Pacchetto corrotto: {rel} non corrisponde al manifest.")
    init = (staging / "monomatte" / "__init__.py").read_text(encoding="utf-8", errors="replace")
    m = re.search(r"__version__\s*=\s*[\"']([^\"']+)[\"']", init)
    if not m or m.group(1) != version:
        raise UpdateError("La versione nel codice del pacchetto non corrisponde alla release.")
    return man


def download_and_stage(rel: ReleaseInfo, progress: Callable[[int, int], None] | None = None,
                       root: Path = ROOT) -> Path:
    """Scarica, verifica (SHA-256 + manifest) ed estrae la release in <root>/_update/staging-vX.Y.Z."""
    if not rel.zip_url:
        raise UpdateError("Questa release non ha il pacchetto per l'aggiornamento automatico: "
                          "scaricala dalla pagina GitHub.")
    upd = root / "_update"
    upd.mkdir(parents=True, exist_ok=True)
    expected = rel.sha256 or (_fetch_sha256(rel.sha256_url) if rel.sha256_url else "")
    if not re.fullmatch(r"[0-9a-f]{64}", expected or ""):
        raise UpdateError("Manca l'impronta SHA-256 del pacchetto: aggiornamento automatico annullato.")
    zip_path = upd / (rel.zip_name or f"MONOMATTE-v{rel.version}.zip")
    got = _download(rel.zip_url, zip_path, rel.zip_size, progress)
    if got != expected:
        zip_path.unlink(missing_ok=True)
        raise UpdateError("Il file scaricato non corrisponde all'impronta SHA-256 pubblicata: annullato.")
    staging = safe_extract(zip_path, upd / f"staging-v{rel.version}")
    validate_staging(staging, rel.version)
    return staging


# --------------------------------------------------------------------------------------------- installazione

def _launcher_pids() -> list:
    """PID del launcher che ha avviato l'app (MONOMATTE.exe, o il cmd.exe di un vecchio Avvia_MONOMATTE.bat):
    l'installazione li aspetta prima di sostituire i file (un exe in esecuzione non si può sovrascrivere)."""
    pids: list = []
    try:
        import psutil
    except ImportError:
        return pids
    raw = os.environ.get("MONOMATTE_LAUNCHER_PID", "").strip()
    if raw.isdigit():
        try:
            if psutil.Process(int(raw)).name().lower() == "monomatte.exe":
                pids.append(int(raw))
        except Exception:  # noqa: BLE001
            pass
    try:
        q = psutil.Process(os.getpid())
        for _ in range(3):              # il python.exe del .venv di uv avvia l'interprete come processo figlio
            q = q.parent()
            if q is None:
                break
            name = q.name().lower()
            if name == "monomatte.exe" or (name == "cmd.exe" and any("avvia_monomatte" in a.lower()
                                                                      for a in q.cmdline())):
                if q.pid not in pids:
                    pids.append(q.pid)
                break
    except Exception:  # noqa: BLE001
        pass
    return pids


def apply_script(staging: Path, root: Path = ROOT) -> Path:
    """Usa lo script della versione nuova (conosce la sua struttura); in mancanza, una copia del proprio."""
    cand = staging / "tools" / "apply_update.py"
    if cand.is_file():
        return cand
    own = root / "tools" / "apply_update.py"
    if not own.is_file():
        raise UpdateError("Manca tools/apply_update.py: aggiornamento automatico non possibile.")
    dst = root / "_update" / "apply_update_fallback.py"
    shutil.copy2(own, dst)
    return dst


def launch_apply(staging: Path, to_version: str, relaunch: bool = True, root: Path = ROOT,
                 python: str | None = None, wait_pids: list | None = None,
                 extra_args: list | None = None) -> subprocess.Popen:
    """Avvia l'installazione in un processo separato che sopravvive alla chiusura dell'app.
    Di default aspetta la chiusura di questo processo e del launcher che l'ha avviato (MONOMATTE.exe)."""
    script = apply_script(staging, root)
    cmd = [python or sys.executable, str(script), "--protocol", str(APPLY_PROTOCOL), "--root", str(root),
           "--staging", str(staging), "--from-version", installed_version(), "--to-version", to_version]
    if wait_pids is None:
        wait_pids = [os.getpid()] + _launcher_pids()
    for pid in wait_pids:
        cmd += ["--wait-pid", str(pid)]
    if relaunch:
        cmd.append("--relaunch")
    cmd += list(extra_args or [])
    env = dict(os.environ, PYTHONUTF8="1")
    if os.name != "nt":
        return subprocess.Popen(cmd, cwd=str(root), env=env, start_new_session=True, close_fds=True)
    hidden = os.environ.get("MONOMATTE_UPDATE_HIDDEN") == "1"
    flags = (subprocess.CREATE_NO_WINDOW if hidden else subprocess.CREATE_NEW_CONSOLE) | \
        subprocess.CREATE_NEW_PROCESS_GROUP
    breakaway = 0x01000000                                   # CREATE_BREAKAWAY_FROM_JOB
    try:
        return subprocess.Popen(cmd, cwd=str(root), env=env, creationflags=flags | breakaway, close_fds=True)
    except OSError:
        return subprocess.Popen(cmd, cwd=str(root), env=env, creationflags=flags, close_fds=True)


def read_last_update(root: Path = ROOT) -> dict | None:
    """Esito dell'ultimo aggiornamento (scritto da apply_update.py), letto una volta sola al riavvio."""
    p = root / "_update" / "last_update.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    try:
        p.replace(p.with_name("last_update.shown.json"))
    except OSError:
        pass
    return data if isinstance(data, dict) else None


def cleanup(root: Path = ROOT, keep_backups: int = 3) -> None:
    """Toglie pacchetti e cartelle temporanee di aggiornamenti già conclusi; tiene gli ultimi backup."""
    upd = root / "_update"
    lock = upd / "apply.lock"
    if lock.exists() and time.time() - lock.stat().st_mtime < 900:
        return                                              # installazione ancora in corso
    if upd.is_dir():
        for p in upd.iterdir():
            if p.name.startswith("staging-") or p.suffix in (".zip", ".part") or p.name == "apply_update_fallback.py":
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
    bk = root / "_backup"
    if bk.is_dir():
        dirs = sorted((d for d in bk.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)
        for d in dirs[keep_backups:]:
            shutil.rmtree(d, ignore_errors=True)


# --------------------------------------------------------------------------------------------- servizio per la UI

class UpdateService:
    """Stato condiviso con l'interfaccia: controllo in background all'avvio e poi ogni 6 ore."""

    def __init__(self):
        self._lock = threading.Lock()
        self.result: CheckResult | None = None
        self.first_done = threading.Event()
        self.dismissed: set[str] = set()       # «Più tardi» in questa sessione
        self.prompted: set[str] = set()        # finestra già aperta in automatico per questa versione
        self.last_update: dict | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self, log: Callable[[str], None] | None = None) -> None:
        self.last_update = read_last_update()
        try:
            cleanup()
        except OSError:
            pass
        test_api = api_base() != DEFAULT_API
        if not auto_check_enabled() or (is_dev_checkout() and not test_api):
            self.first_done.set()
            return

        def _loop():
            while not self._stop.is_set():
                res = self.check_now()
                if log:
                    if res.error:
                        log(f"[update] controllo aggiornamenti non riuscito: {res.error}")
                    elif res.latest:
                        log(f"[update] disponibile MONOMATTE v{res.latest.version} (installata v{res.current})")
                    else:
                        log(f"[update] MONOMATTE v{res.current} è aggiornato")
                if self._stop.wait(CHECK_INTERVAL_S):
                    break

        self._thread = threading.Thread(target=_loop, name="monomatte-update-check", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def check_now(self, timeout: float = 8.0) -> CheckResult:
        res = check(timeout=timeout)
        with self._lock:
            if res.ok or self.result is None:
                self.result = res
            else:                               # rete caduta: teniamo l'ultimo esito valido, con l'errore
                self.result = dataclasses.replace(self.result, error=res.error, checked_at=res.checked_at)
        self.first_done.set()
        return res

    def wait_first(self, timeout: float) -> CheckResult | None:
        self.first_done.wait(timeout)
        return self.result

    def latest(self) -> ReleaseInfo | None:
        r = self.result
        return r.latest if r else None

    def notes_markdown(self) -> str:
        r = self.result
        return combined_notes(r.newer) if r else ""

    def should_prompt(self) -> ReleaseInfo | None:
        """Release da proporre in automatico (non saltata, non rimandata, non già proposta)."""
        rel = self.latest()
        if rel is None or rel.version == skipped_version():
            return None
        if rel.version in self.dismissed or rel.version in self.prompted:
            return None
        return rel

    def mark_prompted(self, version: str) -> None:
        self.prompted.add(version)

    def dismiss(self, version: str) -> None:
        self.dismissed.add(version)


UPDATER = UpdateService()
