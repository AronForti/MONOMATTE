"""Collaudo degli aggiornamenti senza rete: confronto versioni, pacchetto di release, controllo delle release
su un finto server GitHub locale, download verificato (SHA-256, manifest, percorsi sospetti), installazione
con backup e ripristino, aggiornamento dell'ambiente, lancio dello script in un processo separato e pulizia.
Uso: .venv\\Scripts\\python.exe tests\\test_updater.py
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tests", ROOT / "tools"):
    sys.path.insert(0, str(p))
for k in ("MONOMATTE_FAKE_VERSION", "MONOMATTE_UPDATE_API", "MONOMATTE_UPDATE_CHECK"):
    os.environ.pop(k, None)

import apply_update  # noqa: E402
import build_release  # noqa: E402
from mock_github import MockGitHub  # noqa: E402
from monomatte import updater as upd  # noqa: E402

RESULTS: list = []


def check(name: str, cond, detail: str = "") -> None:
    RESULTS.append(bool(cond))
    print(f"[{'OK ' if cond else 'KO '}] {name}" + (f"  ({detail})" if detail and not cond else ""), flush=True)


def write_tree(base: Path, files: dict) -> None:
    for rel, content in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8", newline="")


def make_src(tmp: Path, version: str, extra: dict | None = None, drop: tuple = ()) -> Path:
    src = tmp / f"src_{version}_{len(list(tmp.iterdir()))}"
    files = {
        "app.py": f"print('MONOMATTE {version}')\n",
        "monomatte/__init__.py": f'"""MONOMATTE di prova."""\n__version__ = "{version}"\n',
        "monomatte/updater.py": "# updater di prova\n",
        "tools/apply_update.py": (ROOT / "tools" / "apply_update.py").read_text(encoding="utf-8"),
        "MONOMATTE.exe": b"MZ launcher di prova",
        "install.ps1": "exit 0\r\n",
        "requirements.txt": "numpy\n",
        "CHANGELOG.md": (f"# Changelog\n\n## [Non rilasciato]\n\n## [{version}] - 2026-12-21\n\n"
                         f"### Novità\n- versione di prova {version}\n"),
    }
    files.update(extra or {})
    for rel in drop:
        files.pop(rel, None)
    write_tree(src, files)
    return src


def tree_hashes(base: Path, skip=("_update", "_backup")) -> dict:
    out = {}
    for p in sorted(base.rglob("*")):
        if p.is_file():
            rel = p.relative_to(base).as_posix()
            if rel.split("/", 1)[0] not in skip:
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


USER_FILES = {
    "config.json": '{"models_dir": "Z:\\\\NAS\\\\models"}\n',
    "models/sam3.pt": b"\x00pesi" * 100,
    "output/scena_mask.mov": b"matte",
    "temp/lavoro.raw": b"temp",
    ".venv/Scripts/marker.txt": "venv",
    "third_party/sam3/x.py": "# codice terzo\n",
    "monomatte.log": "log\n",
    "note_mie.txt": "file dell'utente nella cartella\n",
}


def install_package(zip_path: Path, dest: Path) -> Path:
    """Simula l'installazione di un collega: estrae lo zip della release e aggiunge i suoi file."""
    upd.safe_extract(zip_path, dest)
    write_tree(dest, USER_FILES)
    return dest


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="mm_upd_test_"))
    srv = None
    try:
        # ---------------------------------------------------------------- versioni
        cases = [("0.2.0", "0.1.0", True), ("0.10.0", "0.9.9", True), ("0.2.0", "0.2.0-beta.1", True),
                 ("0.2.0-beta.1", "0.2.0", False), ("v1.0.0", "0.9.0", True), ("0.1.0", "0.1.0", False),
                 ("abc", "0.1.0", False), ("0.1.0", "0.2.0", False)]
        check("confronto versioni (semver, pre-release, prefisso v)",
              all(upd.is_newer(a, b) == exp for a, b, exp in cases),
              str([(a, b) for a, b, exp in cases if upd.is_newer(a, b) != exp]))

        # ---------------------------------------------------------------- pacchetto di release
        dist = tmp / "dist"
        src1 = make_src(tmp, "0.1.0", extra={"monomatte/old_mod.py": "OLD = 1\n"})
        info1 = build_release.build_package(src1, dist, "0.1.0")
        src2 = make_src(tmp, "0.2.0", extra={"monomatte/new_mod.py": "NEW = 2\n",
                                             "app.py": "print('MONOMATTE 0.2.0 nuova')\n"})
        info2 = build_release.build_package(src2, dist, "v0.2.0"[1:])
        zip2 = info2["zip"]
        sha_line = (dist / "MONOMATTE-v0.2.0.zip.sha256").read_text(encoding="utf-8")
        with zipfile.ZipFile(zip2) as zf:
            names = zf.namelist()
            man = json.loads(zf.read("MONOMATTE/MANIFEST.json"))
        check("pacchetto: zip, .sha256 e note dal CHANGELOG",
              zip2.is_file() and sha_line.split()[0] == hashlib.sha256(zip2.read_bytes()).hexdigest()
              and info2["notes"] == "### Novità\n- versione di prova 0.2.0", info2["notes"])
        check("pacchetto: cartella MONOMATTE/ e manifest con SHA-256 di ogni file",
              all(n.startswith("MONOMATTE/") for n in names) and man["version"] == "0.2.0"
              and man["files"]["app.py"] == hashlib.sha256((src2 / "app.py").read_bytes()).hexdigest()
              and "monomatte/new_mod.py" in man["files"] and "MANIFEST.json" not in man["files"])
        try:
            build_release.build_package(src2, tmp / "dist_bad", "0.3.0")
            bad_ver = False
        except build_release.BuildError:
            bad_ver = True
        src_nonotes = make_src(tmp, "0.5.0", extra={"CHANGELOG.md": "# Changelog\n\n## [Non rilasciato]\n"})
        try:
            build_release.build_package(src_nonotes, tmp / "dist_bad2", "0.5.0")
            no_notes = False
        except build_release.BuildError:
            no_notes = True
        check("pacchetto: rifiuta versione diversa dal codice e note mancanti", bad_ver and no_notes)
        check("note: estratte solo dalla sezione della versione",
              build_release.release_notes("## [Non rilasciato]\n- x\n\n## [1.1.0] - d\n- a\n- b\n\n## [1.0.0]\n- z\n",
                                          "1.1.0") == "- a\n- b")

        # ---------------------------------------------------------------- controllo release (server finto)
        srv = MockGitHub(dist).start()
        os.environ["MONOMATTE_UPDATE_API"] = srv.base_url
        srv.add_release("0.1.0", "### Novità\n- prima", "MONOMATTE-v0.1.0.zip", published_at="2026-12-20T10:00:00Z")
        srv.add_release("0.2.0", "### Novità\n- seconda", "MONOMATTE-v0.2.0.zip", published_at="2026-12-21T10:00:00Z")
        srv.add_release("0.3.0-beta.1", "beta", None, prerelease=True, published_at="2026-12-22T10:00:00Z")
        srv.add_release("0.4.0", "bozza", None, draft=True, published_at="2026-12-23T10:00:00Z")
        res = upd.check(current="0.1.0", include_prerelease=False)
        check("check: trova solo v0.2.0 (scarta bozze e pre-release)",
              res.ok and [r.version for r in res.newer] == ["0.2.0"], f"{res.error} {[r.version for r in res.newer]}")
        rel2 = res.latest
        check("check: asset zip con SHA-256 dal digest dell'API",
              rel2 is not None and rel2.installable and rel2.sha256 == info2["sha256"] and rel2.date_it == "21/12/2026")
        res_pre = upd.check(current="0.1.0", include_prerelease=True)
        check("check: con pre-release attive le include in ordine",
              [r.version for r in res_pre.newer] == ["0.3.0-beta.1", "0.2.0"])
        check("check: già aggiornato = nessuna release più nuova", upd.check(current="0.2.0").newer == [])
        notes = upd.combined_notes(res_pre.newer)
        check("note combinate: dalla più recente, con data",
              notes.index("## v0.3.0-beta.1") < notes.index("## v0.2.0 · 21/12/2026") and "- seconda" in notes)
        srv.status_override = 403
        r403 = upd.check(current="0.1.0")
        srv.status_override = None
        check("check: limite richieste GitHub -> messaggio, nessuna eccezione",
              not r403.ok and "limitato" in r403.error, r403.error)
        os.environ["MONOMATTE_UPDATE_API"] = "http://127.0.0.1:9"
        roff = upd.check(current="0.1.0", timeout=3)
        os.environ["MONOMATTE_UPDATE_API"] = srv.base_url
        check("check: offline -> messaggio, nessuna eccezione", not roff.ok and "connessione" in roff.error, roff.error)

        # ---------------------------------------------------------------- download verificato
        root_dl = tmp / "dl_root"
        root_dl.mkdir()
        seen = []
        staging = upd.download_and_stage(rel2, progress=lambda d, t: seen.append((d, t)), root=root_dl)
        check("download: zip verificato ed estratto in _update/staging-v0.2.0",
              staging == root_dl / "_update" / "staging-v0.2.0" and (staging / "app.py").is_file()
              and (staging / "MANIFEST.json").is_file() and seen and seen[-1][0] == info2["size"])
        bad = upd.ReleaseInfo(**{**rel2.__dict__, "sha256": "0" * 64})
        try:
            upd.download_and_stage(bad, root=root_dl)
            tamper = False
        except upd.UpdateError as e:
            tamper = "SHA-256" in str(e)
        check("download: impronta diversa -> annullato e zip cancellato",
              tamper and not (root_dl / "_update" / "MONOMATTE-v0.2.0.zip").exists())
        srv2 = MockGitHub(dist, digest_in_api=False).start()
        os.environ["MONOMATTE_UPDATE_API"] = srv2.base_url
        srv2.add_release("0.2.0", "x", "MONOMATTE-v0.2.0.zip")
        rel_nodig = upd.check(current="0.1.0").latest
        st2 = upd.download_and_stage(rel_nodig, root=tmp / "dl_root2")
        srv2.stop()
        os.environ["MONOMATTE_UPDATE_API"] = srv.base_url
        check("download: senza digest usa il file .sha256 della release",
              rel_nodig.sha256 == "" and rel_nodig.sha256_url and (st2 / "app.py").is_file())
        evil = tmp / "evil.zip"
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr("MONOMATTE/app.py", "x")
            zf.writestr("MONOMATTE/../../fuori.txt", "x")
        try:
            upd.safe_extract(evil, tmp / "evil_out")
            slip = False
        except upd.UpdateError:
            slip = True
        check("estrazione: rifiuta percorsi che escono dalla cartella", slip and not (tmp / "fuori.txt").exists())
        prot_src = make_src(tmp, "0.2.0", extra={"models/x.bin": "pesi"})
        prot_dist = tmp / "dist_prot"
        build_release.build_package(prot_src, prot_dist, "0.2.0", include=build_release.INCLUDE + ["models/*"])
        st_prot = upd.safe_extract(prot_dist / "MONOMATTE-v0.2.0.zip", tmp / "prot_out")
        try:
            upd.validate_staging(st_prot, "0.2.0")
            prot = False
        except upd.UpdateError as e:
            prot = "protetto" in str(e)
        check("manifest: rifiuta file in cartelle protette (models/)", prot)
        (staging / "app.py").write_text("manomesso", encoding="utf-8")
        try:
            upd.validate_staging(staging, "0.2.0")
            corrupt = False
        except upd.UpdateError:
            corrupt = True
        check("manifest: rifiuta file modificati dopo l'estrazione", corrupt)
        os.environ.pop("MONOMATTE_UPDATE_API")
        check("indirizzi ammessi: solo https di GitHub",
              upd._allowed_url("https://github.com/AronForti/MONOMATTE/releases/download/v1/x.zip")
              and upd._allowed_url("https://release-assets.githubusercontent.com/x")
              and not upd._allowed_url("http://github.com/x") and not upd._allowed_url("https://evil.example.com/x.zip")
              and not upd._allowed_url("http://127.0.0.1:8000/x.zip"))
        os.environ["MONOMATTE_UPDATE_API"] = srv.base_url

        # ---------------------------------------------------------------- installazione con backup
        inst = install_package(info1["zip"], tmp / "inst_ok")
        user_before = {k: v for k, v in tree_hashes(inst).items() if k in USER_FILES}
        st = upd.safe_extract(zip2, inst / "_update" / "staging-v0.2.0")
        upd.validate_staging(st, "0.2.0")
        rc = apply_update.main(["--root", str(inst), "--staging", str(st), "--from-version", "0.1.0",
                                "--to-version", "0.2.0", "--no-pause"])
        rec = json.loads((inst / "_update" / "last_update.json").read_text(encoding="utf-8"))
        backups = list((inst / "_backup").iterdir())
        check("installazione: codice aggiornato, file nuovo aggiunto, file tolto rimosso",
              rc == 0 and (inst / "app.py").read_text(encoding="utf-8") == "print('MONOMATTE 0.2.0 nuova')\n"
              and (inst / "monomatte" / "new_mod.py").is_file() and not (inst / "monomatte" / "old_mod.py").exists())
        check("installazione: file dell'utente intatti (.venv, models, output, temp, config, log, extra)",
              {k: v for k, v in tree_hashes(inst).items() if k in USER_FILES} == user_before)
        check("installazione: backup dei file sostituiti e tolti",
              len(backups) == 1 and (backups[0] / "app.py").read_text(encoding="utf-8") == "print('MONOMATTE 0.1.0')\n"
              and (backups[0] / "monomatte" / "old_mod.py").is_file() and (backups[0] / "MANIFEST.json").is_file())
        check("installazione: MANIFEST nuovo, esito ok registrato, lock tolto",
              json.loads((inst / "MANIFEST.json").read_text(encoding="utf-8"))["version"] == "0.2.0"
              and rec["status"] == "ok" and rec["from"] == "0.1.0" and rec["to"] == "0.2.0"
              and not (inst / "_update" / "apply.lock").exists())
        lu = upd.read_last_update(inst)
        check("riavvio: esito letto una volta sola",
              lu and lu["status"] == "ok" and upd.read_last_update(inst) is None
              and (inst / "_update" / "last_update.shown.json").is_file())

        # ---------------------------------------------------------------- errore a metà -> ripristino
        inst_rb = install_package(info1["zip"], tmp / "inst_rb")
        before = tree_hashes(inst_rb)
        st_rb = upd.safe_extract(zip2, inst_rb / "_update" / "staging-v0.2.0")
        real_replace = apply_update.os.replace
        calls = {"n": 0}

        def flaky_replace(a, b):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("errore simulato a metà copia")
            return real_replace(a, b)

        apply_update.os.replace = flaky_replace
        try:
            rc_rb = apply_update.main(["--root", str(inst_rb), "--staging", str(st_rb), "--from-version", "0.1.0",
                                       "--to-version", "0.2.0", "--no-pause"])
        finally:
            apply_update.os.replace = real_replace
        after = {k: v for k, v in tree_hashes(inst_rb).items() if not k.endswith(".mmupd")}
        rec_rb = json.loads((inst_rb / "_update" / "last_update.json").read_text(encoding="utf-8"))
        check("errore a metà copia: tutti i file tornano alla versione precedente",
              rc_rb == 1 and after == before and rec_rb["status"] == "failed",
              f"rc={rc_rb} diff={set(after.items()) ^ set(before.items())}")

        if os.name == "nt":
            # ------------------------------------------------------------ requirements cambiati -> install.ps1
            src3 = make_src(tmp, "0.2.0", extra={"requirements.txt": "numpy\nscipy\n", "install.ps1": "exit 1\r\n"})
            dist3 = tmp / "dist3"
            build_release.build_package(src3, dist3, "0.2.0")
            inst_i = install_package(info1["zip"], tmp / "inst_install_ko")
            before_i = tree_hashes(inst_i)
            st_i = upd.safe_extract(dist3 / "MONOMATTE-v0.2.0.zip", inst_i / "_update" / "staging-v0.2.0")
            rc_i = apply_update.main(["--root", str(inst_i), "--staging", str(st_i), "--from-version", "0.1.0",
                                      "--to-version", "0.2.0", "--no-pause"])
            check("install.ps1 fallito: torna la versione precedente",
                  rc_i == 1 and tree_hashes(inst_i) == before_i)
            src4 = make_src(tmp, "0.2.0", extra={"requirements.txt": "numpy\nscipy\n",
                                                 "install.ps1": "Set-Content -Path ok_install.txt -Value 1\r\nexit 0\r\n"})
            dist4 = tmp / "dist4"
            build_release.build_package(src4, dist4, "0.2.0")
            inst_j = install_package(info1["zip"], tmp / "inst_install_ok")
            st_j = upd.safe_extract(dist4 / "MONOMATTE-v0.2.0.zip", inst_j / "_update" / "staging-v0.2.0")
            rc_j = apply_update.main(["--root", str(inst_j), "--staging", str(st_j), "--from-version", "0.1.0",
                                      "--to-version", "0.2.0", "--no-pause"])
            check("requirements cambiati: install.ps1 eseguito e aggiornamento completato",
                  rc_j == 0 and (inst_j / "ok_install.txt").is_file()
                  and (inst_j / "requirements.txt").read_text(encoding="utf-8") == "numpy\nscipy\n")

        # ---------------------------------------------------------------- attesa dei processi
        p1 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
        t0 = time.time()
        ok_wait = apply_update.wait_pid(p1.pid, 15)
        dt = time.time() - t0
        p2 = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        timeout_ok = apply_update.wait_pid(p2.pid, 0.5) is False
        p2.kill()
        p2.wait(10)
        check("attesa processi: aspetta la chiusura, rispetta il timeout",
              ok_wait and 1.0 <= dt < 14 and timeout_ok and apply_update.wait_pid(p2.pid, 1))

        # ---------------------------------------------------------------- script in un processo separato
        inst_l = install_package(info1["zip"], tmp / "inst_launch")
        st_l = upd.safe_extract(zip2, inst_l / "_update" / "staging-v0.2.0")
        dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
        os.environ["MONOMATTE_UPDATE_HIDDEN"] = "1"
        proc = upd.launch_apply(st_l, "0.2.0", relaunch=False, root=inst_l, wait_pids=[dummy.pid],
                                extra_args=["--no-pause", "--skip-install"])
        os.environ.pop("MONOMATTE_UPDATE_HIDDEN")
        rc_l = proc.wait(90)
        log_txt = (inst_l / "_update" / "update_log.txt").read_text(encoding="utf-8")
        check("processo separato: aspetta il PID, installa e scrive il log",
              rc_l == 0 and (inst_l / "monomatte" / "new_mod.py").is_file() and "Aspetto che MONOMATTE" in log_txt
              and "aggiornato a v0.2.0" in log_txt, f"rc={rc_l}")

        # ---------------------------------------------------------------- exe in uso e launcher
        ping = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "PING.EXE"
        busy_dir = tmp / "exe_in_uso"
        busy_dir.mkdir()
        busy = busy_dir / "MONOMATTE.exe"
        shutil.copy2(ping, busy)
        runner = subprocess.Popen([str(busy), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            time.sleep(0.5)
            new_exe = busy_dir / "MONOMATTE.exe.mmupd"
            new_exe.write_bytes(b"MZ nuovo launcher")
            apply_update._replace(new_exe, busy)
            olds = list(busy_dir.glob("MONOMATTE.exe.old-*"))
            check("exe in esecuzione: quello vecchio rinominato .old-*, quello nuovo al suo posto",
                  busy.read_bytes() == b"MZ nuovo launcher" and len(olds) == 1 and not new_exe.exists(),
                  str([x.name for x in busy_dir.iterdir()]))
        finally:
            runner.kill()
            runner.wait(10)
        txt = busy_dir / "nota.txt"
        txt.write_text("vecchio", encoding="utf-8")
        (busy_dir / "nota.txt.mmupd").write_text("nuovo", encoding="utf-8")
        apply_update._replace(busy_dir / "nota.txt.mmupd", txt)
        check("file normale: sostituito direttamente", txt.read_text(encoding="utf-8") == "nuovo")

        os.environ["MONOMATTE_LAUNCHER_PID"] = str(os.getpid())       # non è MONOMATTE.exe: va ignorato
        pids_fake = upd._launcher_pids()
        os.environ.pop("MONOMATTE_LAUNCHER_PID")
        check("PID del launcher: ignorato se il processo non è MONOMATTE.exe", os.getpid() not in pids_fake,
              str(pids_fake))

        # ---------------------------------------------------------------- pulizia
        cl = tmp / "cleanup_root"
        (cl / "_update" / "staging-v9.9.9").mkdir(parents=True)
        (cl / "_update" / "MONOMATTE-v9.9.9.zip").write_bytes(b"z")
        (cl / "_update" / "MONOMATTE-v9.9.9.zip.part").write_bytes(b"z")
        (cl / "_update" / "last_update.shown.json").write_text("{}", encoding="utf-8")
        for i in range(5):
            d = cl / "_backup" / f"v0.{i}.0_x"
            d.mkdir(parents=True)
            os.utime(d, (time.time() - 1000 + i * 100, time.time() - 1000 + i * 100))
        upd.cleanup(cl, keep_backups=3)
        left = sorted(d.name for d in (cl / "_backup").iterdir())
        check("pulizia: via pacchetti e cartelle temporanee, restano gli ultimi 3 backup",
              not (cl / "_update" / "staging-v9.9.9").exists() and not list((cl / "_update").glob("*.zip*"))
              and (cl / "_update" / "last_update.shown.json").exists() and left == ["v0.2.0_x", "v0.3.0_x", "v0.4.0_x"],
              str(left))

        # ---------------------------------------------------------------- servizio per la UI
        os.environ["MONOMATTE_FAKE_VERSION"] = "0.1.0"
        svc = upd.UpdateService()
        r = svc.check_now()
        first = svc.should_prompt()
        svc.mark_prompted("0.2.0")
        check("servizio: propone v0.2.0 una volta sola", r.ok and first and first.version == "0.2.0"
              and svc.should_prompt() is None and svc.latest().version == "0.2.0")
        svc2 = upd.UpdateService()
        svc2.check_now()
        svc2.dismiss("0.2.0")
        old_skip = upd.CFG.get("update_skip", "")
        upd.CFG["update_skip"] = "0.2.0"
        svc3 = upd.UpdateService()
        svc3.check_now()
        skipped = svc3.should_prompt() is None
        upd.CFG["update_skip"] = old_skip
        check("servizio: «Più tardi» e «Salta questa versione» non ripropongono", svc2.should_prompt() is None and skipped)
        srv.status_override = 500
        r_err = svc.check_now()
        srv.status_override = None
        check("servizio: rete in errore dopo un controllo riuscito tiene l'ultima release nota",
              not r_err.ok and svc.latest() is not None and svc.result.error)
        os.environ.pop("MONOMATTE_FAKE_VERSION")
    finally:
        if srv is not None:
            srv.stop()
        os.environ.pop("MONOMATTE_UPDATE_API", None)
        shutil.rmtree(tmp, ignore_errors=True)

    ok = sum(RESULTS)
    print(f"\n{ok}/{len(RESULTS)} controlli superati")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
