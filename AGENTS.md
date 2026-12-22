# MONOMATTE · regole per chi sviluppa (persone e assistenti AI)

App desktop Windows per lo scontorno video: Gradio 6 + finestra pywebview (WebView2), SAM 3 per maschera e
tracking, ViTMatte / MatAnyone-E per l'alpha, export ProRes con ffmpeg/PyAV. Si distribuisce ai colleghi tramite le
Release di GitHub (`AronForti/MONOMATTE`, repository **pubblico**): `MONOMATTE.exe` installa in
`%LOCALAPPDATA%\Programs\MONOMATTE` e fa da avvio; gli aggiornamenti arrivano dall'app. Manuale: `docs/MANUALE.md`.
Rilasci: `docs/RILASCI.md`.

## Lingua

Testi dell'interfaccia, note di rilascio, documentazione e messaggi ad Aron in **italiano**.

## Ambiente

- Python del progetto: `.venv\Scripts\python.exe` (3.12, torch 2.8.0+cu128). Avvio: `.venv\Scripts\python.exe app.py`,
  oppure `MONOMATTE.exe` dopo `.venv\Scripts\python.exe tools\build_launcher.py --dev` (l'exe non è nel repository).
- Questa cartella è una copia di sviluppo (`.git`): l'app non si aggiorna da sola, si aggiorna con git; la pulizia
  automatica dei pesi dei motori tolti e la disinstallazione qui non agiscono.
- `third_party\` (cloni git di MatAnyone-E e sam3) e `models\` non vanno mai nel repository né nel pacchetto:
  `install.ps1` scarica il codice dei motori a commit fissati, i pesi si scaricano dall'app (finestra della prima
  apertura «Scegli i modelli», poi ⚙).
- Media privati dei collaudi: `MONOMATTE_TEST_SUNGLASSES`, `MONOMATTE_TEST_PRORES` o `tests\test_media.local.json`
  (escluso da git). Mai percorsi o nomi di clienti nel codice, nei test o nei commit.

## Flusso di lavoro con git

1. Dopo ogni modifica verificata: commit su `main` e push (backup su GitHub, non avvisa i colleghi).
2. Se la modifica si nota usando l'app, aggiungi una riga in `CHANGELOG.md` sotto `## [Non rilasciato]`
   (`### Novità`, `### Miglioramenti`, `### Correzioni`): frase breve, per i colleghi, cosa cambia per loro.
3. **Mai** creare tag `v*` né lanciare `tools/release.py` senza che Aron abbia scritto «rilascia» (o un OK esplicito
   al rilascio). Il tag avvisa subito tutti i colleghi.
4. Quando le voci in `## [Non rilasciato]` si accumulano (indicativamente una decina, o una correzione importante),
   proponi un rilascio ad Aron con versione e note.
5. Al «rilascia»: proponi `patch` (solo correzioni), `minor` (novità) o `major`, mostra le note, e dopo l'OK:
   `.venv\Scripts\python.exe tools\release.py --bump <parte> --yes --trailer "Co-Authored-By: …"`.
   Poi verifica con `gh release view vX.Y.Z` che ci siano lo zip, il `.sha256` e `MONOMATTE.exe`, lancia
   `.venv\Scripts\python.exe tests\check_github_update.py` (aggiornamento dal GitHub vero) e dai il link ad Aron.
6. Prima di ogni push lancia `.venv\Scripts\python.exe tools\check_sensitive.py`: non devono entrare token,
   credenziali, percorsi personali (`C:\Users\<nome>`), nomi di clienti o media privati. I termini riservati da
   cercare stanno in `tools\sensitive_terms.local.txt` (solo locale, escluso da git).

## Regole del codice che toccano la distribuzione

- I file del pacchetto sono elencati in `INCLUDE` di `tools/build_release.py`: un nuovo file da distribuire va
  aggiunto lì (e controllato con `tools\build_release.py --check --allow-missing-notes`).
- `requirements.txt` ha versioni **fissate**: cambiarne una fa rilanciare `install.ps1` sul PC dei colleghi
  all'aggiornamento.
- `tools/apply_update.py` resta **solo libreria standard**. Le app già installate lanciano lo script della versione
  nuova con gli argomenti del protocollo 1: per cambiarli aumenta `PROTOCOL` / `APPLY_PROTOCOL` mantenendo il
  supporto ai protocolli precedenti.
- Percorsi che l'aggiornamento non tocca mai: `.venv`, `models`, `output`, `temp`, `third_party`, `.tools`,
  `_update`, `_backup`, `config.json`, `monomatte.log` (`PROTECTED_TOP` in `monomatte/updater.py`).
- `install.ps1`: fine riga CRLF, solo ASCII, compatibile con PowerShell 5.1 anche quando parte da PowerShell 7
  (niente `Expand-Archive` / `Get-FileHash`: si usa .NET). Scrive `.venv\.monomatte-ok` solo a installazione
  completata. Lo lancia `MONOMATTE.exe` con output reindirizzato: le righe `== …` sono i passi della barra di
  avanzamento.
- `launcher\MONOMATTE.cs`: un solo sorgente C# 5 (compilato con il `csc.exe` di .NET Framework 4, nessuna dipendenza)
  per l'avvio (`MONOMATTE.exe` nel pacchetto) e l'installatore (stesso exe con lo zip come risorsa, asset della
  Release). `tools\build_release.py` li costruisce entrambi; la CI di rilascio gira su `windows-latest`. Dopo ogni
  modifica: `tests\test_launcher.py`.
- `monomatte\avvio.py` apre la finestra prima di importare torch e gradio e mostra i passi: solo libreria standard
  in testa al file, e niente import pesanti in `app.py` prima della chiamata ad `avvio.main()`. La copia statica
  dell'interfaccia (`_OVERLAY_HTML`) va ritoccata se cambia il layout. Dopo ogni modifica:
  `tests\test_avvio_finestra.py`.
- ffmpeg/ffprobe: `monomatte/video_io.py` usa prima `.tools\ffmpeg\bin` (versione e SHA-256 fissati in
  `install.ps1`), poi la cartella in `.tools\ffmpeg-esterno.txt` (ffmpeg del PC controllato da `install.ps1`), poi
  il PATH.
- PyTorch già sul PC: `tools\pytorch_condiviso.py` (solo libreria standard, output ASCII) la collega con junction e un
  `.pth`; la scheda dist-info copiata ha un RECORD che elenca solo sé stessa e le cache `.pyc` vanno in
  `.venv\monomatte-pycache`, così nulla scrive nella cartella dell'altro programma. `install.ps1` toglie il
  collegamento (`Remove-SharedTorch`) prima di ogni operazione di uv sul venv: i nomi di file e cartelle sono gli
  stessi nei due file e in `launcher\MONOMATTE.cs` (`Shared.Missing`). Mai `Remove-Item -Recurse` o `rmtree` su
  una cartella che può contenere junction senza averle tolte prima. Dopo ogni modifica:
  `tests\test_pytorch_condiviso.py`.

## Collaudi

| Comando | Quando |
|---|---|
| `.venv\Scripts\python.exe tests\test_updater.py` | modifiche ad aggiornamenti, pacchetto, `apply_update.py` |
| `.venv\Scripts\python.exe tests\test_update_e2e.py` | aggiornamento completo con l'app vera (Edge headless, porte 7894/9234) |
| `.venv\Scripts\python.exe tests\test_launcher.py` | modifiche a `launcher\MONOMATTE.cs` o `tools\build_launcher.py` (porta 7897) |
| `.venv\Scripts\python.exe tests\test_avvio_finestra.py` | modifiche a `monomatte\avvio.py` o all'avvio in `app.py`: finestra vera, passi, chiusura a metà, errore (porta 7893) |
| `.venv\Scripts\python.exe tests\test_update_migrazione.py` | modifiche ad aggiornamento o avvio: una 0.1.0 col `.bat` deve passare all'exe (stesse porte di `test_update_e2e`: non insieme) |
| `.venv\Scripts\python.exe tests\test_cleanup_modelli.py` | modifiche alla pulizia dei pesi dei motori tolti (`monomatte/models.py`) |
| `.venv\Scripts\python.exe tests\check_github_update.py` | dopo ogni release: aggiornamento dal GitHub vero fino al riavvio (stesse porte di `test_update_e2e`: non insieme) |
| `.venv\Scripts\python.exe tests\test_release_script.py` | modifiche a `tools/release.py` |
| `.venv\Scripts\python.exe tests\check_install_thirdparty.py` | modifiche a `install.ps1` (`--solo-ffmpeg` per la sola parte ffmpeg) |
| `.venv\Scripts\python.exe tests\test_pytorch_condiviso.py` | modifiche a `tools\pytorch_condiviso.py` o alla pulizia in `install.ps1` |
| `.venv\Scripts\python.exe tests\check_install_condivisa.py` | modifiche a `install.ps1`, all'installatore o all'avvio: installazione vera in una cartella temporanea con PyTorch e ffmpeg del PC, avvio, disinstallazione (porta 7899, qualche minuto) |
| `.venv\Scripts\python.exe tests\test_benvenuto_modelli.py` | modifiche alla finestra «Scegli i modelli» (porte 7898/9238) |
| `.venv\Scripts\python.exe tests\test_matanyone_senza_roto.py` | modifiche allo sblocco di *Esporta Alpha rifinito* (`_step2_updates`, eventi in `build_ui`): export veri e pagina in Edge headless, cartelle temporanee proprie |
| `.venv\Scripts\python.exe tests\test_ffmpeg_lookup.py` | modifiche alla ricerca di ffmpeg in `video_io.py` |
| `.venv\Scripts\python.exe tests\make_readme_screenshots.py` | rigenera gli screenshot del README dopo cambi all'interfaccia (copia di prova temporanea in `D:\MONOMATTE`; le immagini da riprese di clienti vanno in `tests\out\readme_shots\da_approvare`, in `docs\img` solo con l'OK di Aron) |
| `.venv\Scripts\python.exe tests\test_check_sensitive.py` | modifiche a `tools/check_sensitive.py` |
| `.venv\Scripts\python.exe tests\server_smoke.py` | avvio, pagina e chiusura del server |

I collaudi con l'app vera usano Edge headless via CDP e chiudono solo i processi che hanno avviato (per PID).
Output lunghi: reindirizza su file (`tests\out_*.log`, esclusi da git).

Prova in app reale: l'installatore lo costruisci sempre tu, Aron non lancia comandi di build. Dopo ogni modifica che
finisce nel pacchetto: `.venv\Scripts\python.exe tools\build_release.py` (scrive `dist\MONOMATTE.exe`, escluso da
git), poi nella checklist dai il percorso di `dist\MONOMATTE.exe` da aprire con doppio clic.
