# MONOMATTE · Manuale

Scontorno video in 2 step → **matte ProRes 422 HQ**: soggetto bianco, sfondo nero, stessi frame, fps e timecode
del sorgente. Gira tutto in locale sulla GPU, con modelli gratuiti scaricati sul PC.

- **Step 1 · Roto SAM**: in *02 // Mask* **SAM 3** rileva il soggetto da un prompt di testo; correggi con i click,
  i keyframe sono automatici; *Esporta Roto SAM* propaga la maschera su tutto il video → `<nome>_sam.mov`.
- **Step 2 · Alpha rifinito** *(facoltativo)*: in *03 // Refine* un motore di matting raffina i bordi
  (**ViTMatte** e **SDMatte** direttamente da `<nome>_sam.mov`, oppure **MatAnyone-E**, **MatAnyone 2**,
  **V-RMBG 3.0**), con filtro **anti-flicker** guidato dal flusso ottico → `<nome>_mask.mov`.

Installazione, primo avvio e aggiornamenti per chi usa l'app: vedi il [README](../README.md).

---

## Avvio

1. Doppio clic su **`Avvia_MONOMATTE.bat`**: apre MONOMATTE nella sua finestra desktop (WebView2 di Windows,
   niente tab del browser). La finestra nera del `.bat` resta aperta mentre lavori.
2. Per chiudere basta chiudere la finestra di MONOMATTE: si chiude tutto da solo.

- Puoi trascinare video o cartelle **sopra `Avvia_MONOMATTE.bat`** o dentro la finestra già aperta.
- Se l'app è già aperta, un nuovo doppio clic riporta in primo piano la finestra esistente.
- Per aprirla nel browser: `set MONOMATTE_BROWSER=1` prima di lanciare `app.py`.
- Primo avvio: il `.bat` lancia `install.ps1`, che scarica uv, Python 3.12, PyTorch 2.8 con CUDA 12.8, le
  dipendenze di `requirements.txt` (versioni fissate), ffmpeg 8.1.2 (build ufficiale gyan.dev, impronta SHA-256
  verificata, in `.tools\ffmpeg\`) e il codice dei modelli dai repository ufficiali a commit fissati. Circa 8 GB.
  MONOMATTE usa il proprio ffmpeg e, se manca, quello nel PATH. A installazione completata scrive `.venv\.monomatte-ok`: se manca (installazione
  interrotta), il doppio clic successivo riprende l'installazione.

## Impostazioni (`⚙`)

L'icona **`⚙`** in alto a destra apre **Impostazioni // Modelli e percorsi**:

- **01 // Cartella modelli** (locale o NAS condiviso): di default `MONOMATTE\models\`, modificabile con
  *Sfoglia…* + *Applica* (salvata in `config.json`). Puntando una cartella NAS i colleghi condividono gli stessi pesi.
- **02 // Token Hugging Face (`Read`)**: serve solo per i 2 modelli gated (**SAM 3** e **V-RMBG 3.0**), con i link
  alle pagine di richiesta accesso e di creazione token. Il token resta nella cache utente del PC
  (`huggingface_hub`), **mai** nella cartella di MONOMATTE.
- **03 // Modelli scaricabili**: per ognuno dei 6 modelli `● PRONTO` (dimensione e origine) oppure `○ MANCANTE`
  con il tasto **Download**.
- **04 // Aggiornamenti**: versione installata, ultimo controllo, **Controlla ora** e l'opzione
  *Controlla gli aggiornamenti all'avvio (e ogni 6 ore)*. Vedi [Aggiornamenti](#aggiornamenti).

## Le 4 card (`Import → Mask → Refine → Export`)

A sinistra 4 card, a destra il viewer con le viste in alto, la barra di trasporto e la timeline. Finché non carichi
un video, *02 // Mask*, *03 // Refine* e l'export singolo restano attenuati (il Batch funziona sempre).

### 01 // Import

Il tasto **`+`** sceglie un video; in alternativa trascinalo nella finestra (nessuna copia in `Temp`). Appena caricato
compaiono **File**, **Codec**, **Container**, **Frames**, **FPS** e **Durata**.

- Un video trascinato sostituisce quello aperto.
- **2 o più file**, **una cartella**, oppure qualsiasi file rilasciato sopra la card *04 // Export* finiscono nel
  **Batch**, senza toccare la clip aperta.

### 02 // Mask

- **Prompt e soglia** di SAM 3 (es. `person` / `0.50`, `sunglasses lenses` / `0.35`), poi **Rileva** (o Invio).
  Il rilevamento testuale parte solo al caricamento e con *Rileva*: scorrendo la timeline non sovrascrive mai le
  tue correzioni.
- **Click sul viewer** (vista *Mask*):
  - **sinistro** = aggiungi zona (`+`), anche sopra un oggetto spento (es. gli occhiali sul volto);
  - **destro** = togli zona (`−`);
  - **sinistro o destro su un punto `+`/`−`** = elimina il punto e ricalcola la maschera;
  - **sinistro sul pallino numerato** (`1`, `2`…) = accende o spegne l'intero oggetto.
- **Keyframe automatici e tracking live**: ogni correzione salva il frame corrente come keyframe (tacche colorate
  sulla timeline). Spostando il frame, SAM 3 segue in anteprima la selezione attiva (~0,25–0,30 s a salto, istantaneo
  sui frame già visti). Se più avanti la maschera perde un dettaglio, correggi lì: nasce un altro keyframe, usato
  sia dal tracking live sia dall'export.
- **Cancella tutto** svuota la maschera del frame corrente (annullabile con `Ctrl+Z`).
- **Mask Filters**, applicati in quest'ordine: **Despot** (chiude buchi e fessure strette), **Erode** e **Dilate**
  (px), **Smooth bordo** (px).
- **Traccia Roto SAM** propaga la maschera su tutto il video in cache, senza scrivere file accanto al sorgente, e
  sblocca *Esporta Alpha rifinito*. Il successivo *Esporta Roto SAM* riusa il tracking se nulla è cambiato.

### 03 // Refine

- **Motore**: `ViTMatte (da SAM)`, `SDMatte (da SAM)`, `MatAnyone-E (attori)`, `MatAnyone 2 (720p)`, `V-RMBG 3.0`.
- **Avanzate**: *Risoluzione* di lavoro, *Anti-flicker bordi* (raggio in frame, default `2`), *Erode*, *Dilate*,
  *Warmup* (MatAnyone).
- **Trimap (ViTMatte / SDMatte)**: vedi [Trimap](#trimap-vitmatte--sdmatte).

### 04 // Export

- **Esporta Roto SAM** → `<nome>_sam.mov` accanto al video originale; sblocca il secondo pulsante (attivo da subito
  se `<nome>_sam.mov` esiste già). Se la roto ti basta, hai finito.
- **Esporta Alpha rifinito** → `<nome>_mask.mov` accanto al video, con il motore di *03 // Refine* (ViTMatte raffina
  direttamente `<nome>_sam.mov` senza rifare SAM 3: fino a ~43 fps e 0,26 GB di VRAM sulle lenti).
- **Stop** interrompe export singolo o batch; **Apri** apre la cartella del video attivo o dell'ultimo output.
- **Batch** (`+ File`, `+ Cartella`, `✕`, lista e **Avvia batch (N)**): processa in sequenza tutte le clip con le
  impostazioni correnti di *02 // Mask* (prompt, soglia, filtri) e *03 // Refine*. Con ViTMatte o SDMatte esegue la
  catena completa `SAM 3 → ViTMatte/SDMatte`. Ogni clip produce `<nome>_mask.mov` accanto al suo originale; un errore
  su una clip non ferma le altre. Nelle cartelle vengono ignorati i file già esportati (`*_mask.mov`, `*_sam.mov`,
  `*_vNNN.mov`, `*_preview.mp4`).

## Viewer

### Viste

| Vista | Cosa mostra |
|---|---|
| **Original** | il frame pulito |
| **Mask** | overlay interattivo SAM 3: oggetti colorati, contorni, pallini numerati e punti `+`/`−` vettoriali, sempre nitidi a ogni zoom (qui si clicca) |
| **Alpha** | la maschera SAM in bianco e nero |
| **Overlay** | la maschera in rosso sopra l'immagine |
| **Trimap** | il trimap di ViTMatte/SDMatte: blu = primo piano certo, arancio = banda incerta (solo con quei motori) |
| **Refine** | l'alpha rifinito in bianco e nero (dall'export, oppure calcolato sul frame corrente con il motore scelto) |
| **Cutout** | il soggetto rifinito su sfondo a scacchi |

Dopo *Esporta Roto SAM* il viewer torna su *Mask*, dopo *Esporta Alpha rifinito* passa a *Refine*.

### Zoom, pan e trasporto

- **Rotella**: zoom 1×–12× centrato sul cursore; le coordinate dei click restano esatte al pixel.
- **Tasto centrale trascinato** (o **Alt + sinistro**): pan.
- **`F`** (cursore sul viewer) o **RESET**: torna al 100%. Lo zoom si conserva passando da una vista all'altra.
- **Barra di trasporto**: inizio, keyframe precedente, frame precedente, play/pausa, frame successivo, keyframe
  successivo, fine.

### Scorciatoie

Attive fuori dai campi di testo e a finestre chiuse:

| Tasto | Azione |
|---|---|
| `Spazio` | play / pausa |
| `←` `→` (o `,` `.`) | frame −1 / +1 (con `Shift` ±10) |
| `Home` / `End` | primo / ultimo frame |
| `Ctrl+Z` | annulla l'ultima correzione sul frame |
| `Ctrl+Y` o `Ctrl+Shift+Z` | ripeti |
| `F` | zoom al 100% |
| `Esc` | chiude Impostazioni o la finestra di aggiornamento (= *Più tardi*) |

## Tempi misurati (RTX 4060 Ti 16 GB, VRAM libera)

| Motore e risoluzione | Velocità |
|---|---|
| MatAnyone-E, 1080p | ~9–10 fps |
| MatAnyone-E, 4K nativo | ~2,2 fps (289 frame 4K in 3 min 38 s, picco VRAM 7,5 GB) |
| MatAnyone-E, 4K a 1440p | ~4,9 fps |
| MatAnyone 2, 720p | ~10 fps |
| SAM 3 (video), 1080p (con ROI auto su lenti) | ~3,5 fps (picco VRAM 4,6 GB) |
| ViTMatte (Step 2 da `_sam.mov`), lenti / attore 1080p | **~43 fps (0,26 GB VRAM)** / **~7–10 fps (1,8–2,6 GB)** |
| SAM 3 → ViTMatte (CLI passo unico), lenti / attore 1080p | ~3,3 fps (4,8 GB) / ~2,6 fps (5,2 GB) |
| SDMatte (Step 2 da `_sam.mov`), attore 1080p | ~0,3–0,5 fps (~3 s/frame, picco VRAM ~10 GB); primo uso: +~1 min per la copia fp16 |
| SAM 3 → SDMatte (batch/CLI, 2 passaggi in sequenza), attore 1080p, 96 frame | 245 s (~0,4 fps complessivi, picco 10,4 GB) |

## Trimap (ViTMatte / SDMatte)

ViTMatte e SDMatte non usano la maschera SAM così com'è: da `<nome>_sam.mov` (o dalla maschera corrente) si
costruisce un **trimap** a 3 livelli: primo piano certo (nucleo), banda incerta dove il modello calcola l'alpha
morbido, sfondo certo. La vista **Trimap** lo mostra sul frame corrente e si aggiorna subito quando cambi i parametri.

| Parametro | Dove | Effetto |
|---|---|---|
| **Erode** (px) | *Avanzate* | raggio del nucleo certo: più alto = meno area da ricalcolare all'interno |
| **Dilate** (px) | *Avanzate* | larghezza della banda incerta verso l'esterno (capelli/peli `8–12`, lenti/montature `2–4`) |
| **Banda adattiva** (% oggetto, default `0`) | *Trimap* | aggiunge a Erode e Dilate una % del lato maggiore dell'oggetto: la banda segue la dimensione del soggetto |
| **Banda minima** (px, default `2`) | *Trimap* | banda incerta minima garantita anche con Dilate `0` |
| **Nucleo max** (% spessore, default `45`) | *Trimap* | il nucleo certo non supera questa % dello spessore dell'oggetto: protegge gli oggetti sottili (aste, montature) |
| **Vincola al trimap** (default sì) | *Trimap* | forza alpha `1` nel nucleo e `0` fuori dalla banda; spento lascia al modello tutto il ritaglio |
| **Trasparente (SDMatte)** (default no) | *Trimap* | dice a SDMatte che l'oggetto è trasparente (vetro, lenti, veli) |

I parametri valgono per l'export singolo, il batch e la CLI (`--trimap-*`).

## Motori

| Motore | Quando | Licenza |
|---|---|---|
| **ViTMatte (da SAM)** *(Step 2)* | raffina `<nome>_sam.mov` senza rifare SAM 3; veloce e leggero (~0,3–2,6 GB VRAM, 387 MB da scaricare) | **Apache 2.0** *(pesi addestrati su Distinctions-646)* |
| **SDMatte (da SAM)** *(Step 2)* | come ViTMatte ma con un modello Stable Diffusion 2 a passo singolo (vivo, ICCV 2025): più fine su capelli, bordi complessi e trasparenze, molto più lento e pesante (12 GB da scaricare + copia fp16 da 2,6 GB al primo uso) | **MIT** (codice e pesi; base Stable Diffusion 2) |
| **MatAnyone-E** | qualità massima sui capelli degli attori, a piena risoluzione fino al 4K | S-Lab 1.0, **non commerciale** |
| **MatAnyone 2** | confronto; con 16 GB lavora a 720p e riporta il matte a piena risoluzione | S-Lab 1.0, **non commerciale** |
| **V-RMBG 3.0** (Bria) | automatico, senza maschera né click; lavora a 1024×1024 | Bria VRMBG-3.0, **non commerciale** |
| **SAM 3** *(Step 1 e rilevamento)* | rilevamento, click, tracking e Roto SAM (`<nome>_sam.mov`, ROI auto sui dettagli piccoli e keyframe multipli) | SAM License: uso commerciale consentito, con restrizioni |
| **SAM 3 → ViTMatte / SDMatte** *(CLI e batch)* | passo unico: tracking SAM 3 + rifinitura (`--engine sam3_vitmatte` / `sam3_sdmatte`) | come i due modelli |

> ⚠️ **Licenze.** MatAnyone-E, MatAnyone 2 e V-RMBG 3.0 si possono usare solo per lavori **non commerciali**.
> Per un lavoro commerciale serve un accordo con i titolari: S-Lab/NTU per MatAnyone, Bria per V-RMBG.

V-RMBG 3.0 segue alla lettera il codice d'esempio della scheda ufficiale.

### Attivare SAM 3 e V-RMBG 3.0 (modelli gated su Hugging Face)

1. Accedi a https://huggingface.co e chiedi l'accesso a https://huggingface.co/facebook/sam3 (obbligatorio) e, se ti
   serve, a https://huggingface.co/briaai/VRMBG-3.0.
2. Crea un token di tipo **Read** su https://huggingface.co/settings/tokens.
3. In MONOMATTE: **`⚙`** → incolla il token → **Salva** → **Download** sui modelli che ti servono (per V-RMBG 3.0
   c'è anche `scarica_vrmbg.ps1`).

## Cosa esce (accanto al video originale)

| File | Dove | Contenuto |
|---|---|---|
| `scena01_sam.mov` | accanto al video (*Esporta Roto SAM*) | maschera ProRes 422 HQ 10 bit propagata da SAM 3 (stessi frame, fps e timecode) |
| `scena01_mask.mov` | accanto al video (*Esporta Alpha rifinito* e Batch) | matte ProRes 422 HQ 10 bit; stessa risoluzione, fps, numero di frame e **timecode** del sorgente |
| `scena01_mask_preview.mp4` | `MONOMATTE\output\` (non sporca la cartella delle riprese) | anteprima affiancata: soggetto su grigio \| matte |
| `scena01_mask_f00048.png` | `MONOMATTE\output\` | maschera del frame di riferimento (qui il 48), riutilizzabile |
| `scena01_mask_png16\` | accanto a `scena01_mask.mov` (solo CLI con `--keep-png`) | sequenza PNG 16 bit |

- Un nuovo export non sovrascrive mai: se `scena01_mask.mov` esiste, nasce `scena01_mask_v002.mov`, poi `_v003`…
- Livelli: nero = codice 64, bianco = 940 (10 bit video range), cioè 0,0 e 1,0 esatti una volta decodificati.

## In Nuke: spunta «raw» nel Read

Verificato in Nuke 13.2 su un matte 4K di prova: 289 frame, TC 01:00:00:00, valori esatti tra 0,0 e 1,0.

1. Read del `.mov` → spunta **raw** (Raw Data). Con il colorspace di default (es. *Gamma2.2*) Nuke linearizza il file
   e le sfumature dei capelli si assottigliano: in prova un 50% è diventato 0,22.
2. `Shuffle` (o `Copy`) del canale rosso nell'alpha del plate, poi `Premult`.

## Avanzate

- **Frame di riferimento**: lo scontorno parte da lì, va avanti fino alla fine e torna indietro fino al frame 0. Per il
  ritorno tiene in `temp\` i frame fino al riferimento (in 4K circa 25 MB a frame; l'app controlla prima lo spazio).
- **Anti-flicker bordi** (consigliato `2` sugli attori, `1` sui dettagli): confronta ogni frame con i vicini `t±1..t±r`
  riallineati con il flusso ottico (OpenCV DIS). Dove l'immagine è ferma non sposta nulla; dove c'è un'occlusione o un
  movimento veloce scarta i vicini incoerenti, evitando scie. Su un test verticale 1080×1920 il tremolio sui capelli
  cala di oltre il 50%.
- **Warmup** (10): iterazioni di MatAnyone sul frame di riferimento prima di partire.
- **Erode / Dilate** di *Avanzate*: su MatAnyone puliscono la maschera iniziale (su dettagli piccoli come le lenti
  conviene `0 / 0`); su ViTMatte e SDMatte controllano il trimap (bordi scuri su scuro come lente/montatura `2–4 px`,
  capelli/peli `8–12 px`).
- **Risoluzione di lavoro**: *Nativa* = qualità massima. In 4K con poca VRAM usa *1440p*, circa due volte più veloce.
  Il matte esce comunque alla risoluzione piena del sorgente.
- **Maschera personalizzata**: un PNG bianco/nero del frame di riferimento (da Nuke, Photoshop…) al posto di SAM 3,
  dalla CLI con `--mask`.

## VRAM

Nuke e altre app GPU possono tenere occupati 9–11 GB. MatAnyone-E in 4K nativo ne vuole circa 6–9, SDMatte ~10. L'app
avvisa quando la VRAM libera è poca: chiudi le altre app GPU o abbassa la *Risoluzione*. Durante lo scontorno SAM 3
viene spostato in RAM.

## Limiti da sapere

- **Chi entra in campo dopo il frame di riferimento non viene scontornato** da MatAnyone, che segue solo chi è nella
  maschera iniziale: scegli un frame in cui ci sono tutti, oppure fai due passate e uniscile in Nuke.
- **Stacchi di montaggio nello stesso file**: conviene dividere il file per inquadratura.
- Cambi di risoluzione o di frame rate a metà file non sono gestiti.

## Riga di comando (anche a lotti)

```bat
.venv\Scripts\python.exe cli.py "D:\riprese\scena01.mov" "D:\riprese\scena02.mov" --out D:\matte
```

| Opzione | Effetto |
|---|---|
| `--engine matanyone_e\|matanyone2\|sam3\|vitmatte\|sam3_vitmatte\|sdmatte\|sam3_sdmatte\|vrmbg3` | motore (`sam3` esporta `<nome>_sam.mov`, `vitmatte`/`sdmatte` raffinano `_sam.mov` senza SAM 3, gli altri `<nome>_mask.mov`) |
| `--sam-video scena01_sam.mov` | Roto SAM in ingresso per `vitmatte`/`sdmatte` (default: `<nome>_sam.mov` accanto al video) |
| `--prompt person`, `--threshold 0.5` | rilevamento SAM 3 |
| `--ref 48` | frame di riferimento |
| `--mask maschera.png` | salta SAM 3 |
| `--keyframe 80:mask_f80.png` | keyframe aggiuntivo (ripetibile; con `sam3`, `sam3_vitmatte`, `sam3_sdmatte`) |
| `--work native\|1440\|1080\|720` | risoluzione di lavoro |
| `--stabilize 0\|1\|2\|3` | anti-flicker (default `2`, `0` = spento) |
| `--export-unfiltered` | esporta anche la copia `_senza_filtro.mov` |
| `--out <cartella>` | cartella di uscita (default: accanto al video originale) |
| `--close-gaps 0` | chiude fessure strette nella maschera iniziale (px a piena risoluzione) |
| `--warmup`, `--erode`, `--dilate`, `--keep-png` | come in *Avanzate* |
| `--trimap-adaptive 0`, `--trimap-min-band 2`, `--trimap-core-max 45`, `--no-trimap-clamp` | parametri trimap di ViTMatte/SDMatte |
| `--transparent` | SDMatte: oggetto trasparente (vetro, lenti, veli) |

Senza click, la CLI prende tutte le persone trovate. Un file in errore non ferma il lotto.

### Stabilizzare un matte già esportato

Applica solo il filtro anti-flicker a un `.mov` esistente (serve anche il video sorgente per il flusso ottico):

```bat
.venv\Scripts\python.exe stabilizza.py "D:\riprese\scena01_mask.mov" "D:\riprese\scena01.mov"
```

Opzioni: `--raggio 2` (1 leggero, 2 consigliato, 3 forte), `--uscita D:\matte`. L'originale non viene toccato: nasce
`<nome>_stab.mov` con la sua anteprima.

## Aggiornamenti

MONOMATTE legge le release pubblicate su GitHub (`AronForti/MONOMATTE`) all'avvio e ogni 6 ore, senza account né
token. Se c'è una versione più recente mostra le note di tutte le versioni nuove e propone *Aggiorna e riavvia*,
*Più tardi* o *Salta questa versione*.

Cosa succede con *Aggiorna e riavvia*:

1. scarica `MONOMATTE-vX.Y.Z.zip` in `_update\` e ne verifica lo SHA-256 (asset `.sha256` e impronta di GitHub);
2. estrae il pacchetto e controlla ogni file contro `MANIFEST.json`;
3. chiude MONOMATTE e lancia `tools\apply_update.py`, che attende la chiusura, salva i file che cambiano in
   `_backup\v<vecchia>_<data>\` (tiene gli ultimi 3), sostituisce e rimuove solo i file del programma elencati nel
   manifest;
4. se sono cambiati `requirements.txt` o `install.ps1` rilancia `install.ps1`; se fallisce, rimette tutto com'era;
5. riapre MONOMATTE, che mostra «MONOMATTE aggiornato a vX.Y.Z». Il resoconto è in `_update\update_log.txt`.

Non vengono mai toccati: `.venv\`, `models\`, `output\`, `temp\`, `third_party\`, `.tools\`, `_update\`, `_backup\`,
`config.json`, `monomatte.log`. Con un export in corso l'aggiornamento non parte: MONOMATTE chiede di riprovare a
export finito (o dopo *Stop*).

In una copia di sviluppo (cartella con `.git`) il controllo automatico è spento e l'installazione dall'app è bloccata:
si aggiorna con git. Pubblicare una versione: vedi [RILASCI.md](RILASCI.md).

## Configurazione (`config.json`, facoltativa)

La finestra **`⚙`** scrive `config.json` da sola. A mano si possono usare queste chiavi:

```json
{ "models_dir": "Z:\\VFX\\MONOMATTE_Models", "port": 7865 }
```

| Chiave | Effetto |
|---|---|
| `models_dir` | cartella dei pesi (default `MONOMATTE\models`) |
| `sam3_checkpoint`, `matanyone2_checkpoint`, `matanyone_e_checkpoint`, `vitmatte_model`, `sdmatte_model`, `vrmbg_model` | percorso esplicito di un singolo modello |
| `vitmatte_repo` | repository Hugging Face di ViTMatte |
| `comfyui_dir` | cartella di un'installazione ComfyUI che ha già i pesi di SAM 3 / MatAnyone 2 (usata solo con `models_dir` di default) |
| `output_dir`, `work_dir` | anteprime e file di servizio / file temporanei |
| `port`, `proxy_max_side` | porta del server locale / lato massimo del proxy del viewer |
| `update_check`, `update_skip`, `update_prerelease` | controllo aggiornamenti, versione saltata, accetta anche le pre-release |

Variabili d'ambiente: `MONOMATTE_MODELS_DIR`, `MONOMATTE_COMFYUI_DIR`, `MONOMATTE_UPDATE_CHECK=0` (niente controllo
aggiornamenti), `MONOMATTE_BROWSER=1` (apre nel browser).

## Cartelle

- `monomatte\`: codice dell'app (video, SAM 3, motori, pipeline, export ProRes, aggiornamenti).
- `tools\`: `apply_update.py` (installa gli aggiornamenti), `build_release.py` e `release.py` (pubblicazione).
- `third_party\`: codice di MatAnyone-E, MatAnyone 2, SAM 3 e SDMatte, scaricato da `install.ps1` (non modificato).
- `models\`: pesi. `output\`: anteprime e maschere di servizio. `temp\`: file di lavoro, svuotata a ogni avvio.
- `_update\`, `_backup\`: download e copie di sicurezza degli aggiornamenti. `.tools\`: ffmpeg e uv (se non era già
  installato).
- `monomatte.log`: log dell'app.
- `tests\`: collaudi. `docs\`: questo manuale, le istruzioni di rilascio e gli screenshot.

## Collaudi (`tests\`)

Le clip private usate da alcuni collaudi non sono nel repository: si indicano con `MONOMATTE_TEST_SUNGLASSES` /
`MONOMATTE_TEST_PRORES` oppure in `tests\test_media.local.json` (escluso da git).

| Script | Cosa verifica |
|---|---|
| `test_updater.py` | logica degli aggiornamenti senza rete: versioni, pacchetto, download verificato, estrazione sicura, installazione con backup, rollback |
| `test_update_e2e.py` | aggiornamento completo con l'app vera e un finto GitHub: finestra, download, installazione, riavvio |
| `check_github_update.py` | dopo ogni release: la stessa prova con la release vera su GitHub, più pacchetto uguale al tag e fine riga di `.bat`/`.ps1` |
| `check_install_thirdparty.py [--solo-ffmpeg]` | `install.ps1` su un PC nuovo: codice dei modelli identico ai commit fissati, uv portatile, ffmpeg verificato (encoder ProRes e x264) |
| `test_ffmpeg_lookup.py` | senza ffmpeg nel PATH l'app usa quello in `.tools\ffmpeg`; senza nessun ffmpeg dà un messaggio chiaro |
| `test_release_script.py` | `tools\release.py` su un repository finto: rilasci, rifiuti, tag e note |
| `make_readme_screenshots.py [--stage-dir X:\MONOMATTE]` | rigenera gli screenshot del README in `docs\img\`: installazione di prova temporanea (default `D:\MONOMATTE`) con SAM 3 e ViTMatte collegati, finto GitHub; nessuna immagine viene salvata se nella pagina compaiono percorsi di questo PC |
| `test_check_sensitive.py` | `tools\check_sensitive.py`: termini come parole intere, percorsi utente veri sì e segnaposto no |
| `test_app_flow.py` | flusso completo dell'interfaccia: carica, click, keyframe multipli, coda e scontorno con tutti i motori |
| `test_live_track_sunglasses.py` | tracking live sulla timeline, auto-keyframe e *Cancella tutto* su una clip con occhiali da sole |
| `test_roi_kf_vitmatte.py` | `read_frames_exact`, `AutoROI`, keyframe multipli SAM 3 e `SAM 3 → ViTMatte` su lenti e attore |
| `diag_remove.py` | i click `+`/`−` cambiano solo la zona cliccata |
| `test_trimap_params.py` | trimap parametrico: identico al precedente con i default, effetto di banda adattiva, banda minima e nucleo max |
| `test_trimap_view.py [--sdmatte]` | vista **Trimap**, controlli dedicati, ricalcolo live di ViTMatte e (con `--sdmatte`) inferenza SDMatte |
| `server_smoke.py` | server vero: pagina, API, secondo avvio, chiusura e porta libera |
| `test_models_settings.py` | gestore modelli, download HTTP atomico, errori 404/gated, cartella NAS e finestra Impostazioni |
| `test_zoom_cdp.py` | zoom con la rotella, pan, coordinate dei click e reset (Edge headless) |
| `test_desktop_smoke.py` | finestra desktop `pywebview` (WebView2, drag & drop e chiusura) |
| `test_prores_range.py` | livelli esatti del ProRes (0 / 50% / 100%) |
| `test_stabilizza_identita.py` | round-trip LUT 10 bit, raggio 0 e raggio predefinito di `stabilizza.py` |
| `check_output.py`, `check_seam.py` | formato, frame, timecode e assenza di salti al frame di riferimento |
| `nuke_check.py` | lettura in Nuke 13.2 headless (`Nuke13.2.exe -i -t`) |
