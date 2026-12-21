# Pubblicare una versione di MONOMATTE

Per chi mantiene MONOMATTE. I colleghi non devono fare nulla: la loro app vede la versione nuova al controllo
successivo (all'avvio e ogni 6 ore) e propone l'aggiornamento con le note.

## Come funziona

```
modifiche ──► CHANGELOG «Non rilasciato» ──► commit + push su main      (backup, nessun avviso)
                                                     │
                                   «rilascia» ──► tools/release.py ──► tag vX.Y.Z
                                                     │
                       GitHub Actions (.github/workflows/release.yml) ──► Release con exe + zip + note
                                                     │
                                  app dei colleghi ──► finestra «Nuova versione» ──► Aggiorna e riavvia
```

- **Ogni modifica** finisce su GitHub con un commit su `main`: è un backup, non avvisa nessuno.
- **Ogni modifica che i colleghi notano** aggiunge una riga in `CHANGELOG.md`, sezione `## [Non rilasciato]`.
- **Un rilascio** parte solo quando lo decidi tu. `tools/release.py` sposta le note sotto la nuova versione, aggiorna
  `monomatte/__init__.py`, esegue i controlli, fa commit e tag `vX.Y.Z` e spinge tutto su GitHub.
- **GitHub Actions** riceve il tag e, su una macchina Windows (`windows-latest`, serve il `csc.exe` di .NET
  Framework), lancia `tools/build_release.py`, che costruisce:
  - `MONOMATTE-vX.Y.Z.zip`, con solo il codice, l'avvio `MONOMATTE.exe` e `MANIFEST.json` (gli SHA-256 di ogni file):
    è il pacchetto che scaricano gli aggiornamenti dall'app;
  - `MONOMATTE-vX.Y.Z.zip.sha256`;
  - `MONOMATTE.exe` (l'installatore: lo stesso exe con dentro lo zip), per chi installa da zero dal link fisso
    `releases/latest/download/MONOMATTE.exe`.

  Poi pubblica la Release con i tre file e le note della sezione del CHANGELOG come testo. Il checkout usa
  `core.autocrlf false`: i file del pacchetto restano come nel repository (`install.ps1` con fine riga CRLF).

## Con Claude (il modo normale)

1. Lavora come sempre: per ogni modifica Claude fa commit e push e aggiunge le note per i colleghi in
   `## [Non rilasciato]`.
2. Quando vuoi pubblicare, scrivi **«rilascia»**. Claude ti mostra il numero di versione proposto e le note.
3. Dopo il tuo OK lancia `tools/release.py`, aspetta che la Release compaia su GitHub, prova l'aggiornamento dal
   GitHub vero (`tests\check_github_update.py`) e ti dà il link.

Claude può proporti un rilascio quando le modifiche si accumulano, ma non pubblica mai senza il tuo OK.

## A mano

Dalla cartella di MONOMATTE, con il repository pulito e aggiornato:

```bat
.venv\Scripts\python.exe tools\release.py --bump minor --dry-run   :: mostra versione e note, non tocca nulla
.venv\Scripts\python.exe tools\release.py --bump minor             :: chiede conferma e pubblica
```

| Opzione | Effetto |
|---|---|
| `--bump patch` | `1.2.3 → 1.2.4`: solo correzioni |
| `--bump minor` | `1.2.3 → 1.3.0`: novità |
| `--bump major` | `1.2.3 → 2.0.0`: cambiamenti grossi (es. serve reinstallare o cambia il modo di lavorare) |
| `--version X.Y.Z` | versione esatta; uguale all'attuale solo se non è mai uscita (primo rilascio) |
| `--dry-run` | prova senza modificare nulla |
| `--yes` | non chiede conferma |
| `--no-wait` | non aspetta che la Release compaia su GitHub |
| `--trailer "…"` | riga in fondo al messaggio di commit |

Prima di pubblicare lo script controlla che:

- sei su `main`, senza modifiche non salvate e non indietro rispetto a GitHub;
- il tag non esiste già e la sezione `## [Non rilasciato]` contiene delle note;
- `tests\test_updater.py` passa e il pacchetto si costruisce.

Se un controllo fallisce non fa nessun commit e rimette CHANGELOG e versione com'erano.

Serve [GitHub CLI](https://cli.github.com) (`gh`) solo per aspettare e mostrare la Release; il resto usa git.

## Scrivere le note

Le leggono i colleghi nella finestra di aggiornamento: frasi brevi, in italiano, che dicono cosa cambia per loro
(non come è fatto). Tre sezioni, solo quelle che servono:

```markdown
## [Non rilasciato]

### Novità
- Vista **Cutout** con sfondo a scacchi per controllare i bordi.

### Miglioramenti
- Il rilevamento SAM 3 è più rapido sui video lunghi.

### Correzioni
- **Stop** interrompe subito anche il batch.
```

Se un collega salta più versioni, la finestra mostra le note di tutte, dalla più recente.

## Dopo il rilascio

- Controlla la pagina [Releases](https://github.com/AronForti/MONOMATTE/releases) (o `gh release view vX.Y.Z`): ci
  devono essere lo zip, il file `.sha256` e `MONOMATTE.exe`. Se mancano, guarda la scheda **Actions** del repository.
- Prova l'aggiornamento dal GitHub vero: `.venv\Scripts\python.exe tests\check_github_update.py` (circa 2 minuti).
  Un'installazione finta 0.0.9 deve proporre la release appena uscita, scaricarla, installarla e riaprirsi con
  `MONOMATTE.exe`; lo script controlla anche che lo zip sia stato costruito dal tag, che contenga `MONOMATTE.exe`, che
  `install.ps1` abbia il fine riga di Windows e che la Release abbia l'asset `MONOMATTE.exe`.
- Le app dei colleghi la propongono al prossimo avvio o entro 6 ore (oppure subito con **⚙ → Controlla ora**).
- Se `requirements.txt` o `install.ps1` sono cambiati, l'aggiornamento rilancia l'installazione dell'ambiente sul PC
  del collega: dura qualche minuto in più.

## Se qualcosa va storto

- **Rilascio sbagliato** (note o file): pubblica subito una versione di correzione (`--bump patch`). Non riusare mai un
  numero già uscito e non sostituire lo zip di una Release esistente: le app controllano lo SHA-256.
- **Release da ritirare prima che la installino tutti**: `gh release delete vX.Y.Z --cleanup-tag`, poi pubblica la
  correzione.
- **Un collega vuole tornare indietro**: in `_backup\` c'è la copia dei file sostituiti (ultime 3 versioni). Con
  MONOMATTE chiuso si ricopiano a mano nella cartella di MONOMATTE (`%LOCALAPPDATA%\Programs\MONOMATTE`), oppure si
  estrae lo zip della versione precedente dalla pagina Releases.
- **Aggiornamento fallito sul PC di un collega**: MONOMATTE ripristina da solo la versione precedente e lo dice al
  riavvio. Il resoconto è in `_update\update_log.txt`.

## Collaudi del sistema di aggiornamento

| Script | Cosa prova |
|---|---|
| `tests\test_updater.py` | logica senza rete: versioni, pacchetto, download verificato, installazione, rollback |
| `tests\test_update_e2e.py` | aggiornamento completo con l'app vera e un finto GitHub, fino al riavvio con `MONOMATTE.exe` |
| `tests\test_update_migrazione.py` | una 0.1.0 avviata dal `.bat` passa alla versione corrente con `MONOMATTE.exe`, collegamenti e voce di disinstallazione |
| `tests\test_launcher.py` | `MONOMATTE.exe`: installazione, collegamenti, avvio, secondo avvio, disinstallazione |
| `tests\check_github_update.py` | dopo ogni release: l'ultima release pubblicata, scaricata e installata dal GitHub vero |
| `tests\test_release_script.py` | `tools\release.py` su un repository finto: rilasci, rifiuti, tag e note |
| `tests\check_install_thirdparty.py` | `install.ps1` su un PC nuovo (codice dei motori, uv e ffmpeg) |
| `tests\check_install_condivisa.py` | installazione vera con l'installatore, con PyTorch e ffmpeg già sul PC, rilancio di `install.ps1` e disinstallazione |
| `tests\test_pytorch_condiviso.py` | PyTorch già sul PC: ricerca, collegamento e scollegamento senza toccare l'altro programma |
| `tests\test_ffmpeg_lookup.py` | l'app trova il proprio ffmpeg anche senza ffmpeg nel PATH; `install.ps1` riconosce un ffmpeg adatto nel PATH |

Per provare l'app contro un finto GitHub: `tests\mock_github.py` e la variabile `MONOMATTE_UPDATE_API`.
