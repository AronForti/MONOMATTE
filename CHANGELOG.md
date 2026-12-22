# Novità di MONOMATTE

Le modifiche che si notano usando MONOMATTE, dalla più recente. Le stesse note compaiono nella finestra
di aggiornamento dell'app e nella pagina [Releases](https://github.com/AronForti/MONOMATTE/releases).
Numeri di versione: `x.Y.0` porta novità, `x.y.Z` solo correzioni.

## [Non rilasciato]

### Miglioramenti
- Con **MatAnyone-E** non serve più tracciare la Roto SAM: **Esporta Alpha rifinito** si sblocca appena c'è la maschera su un frame. Con ViTMatte la Roto SAM resta necessaria.

## [0.3.0] - 2026-12-22

### Novità
- Clic destro sul numero per aggiungere e togliere punti solo a quell'oggetto, anche cambiando fotogramma.

### Miglioramenti
- La finestra si apre subito: mentre MONOMATTE si prepara vedi l'interfaccia oscurata, non ancora cliccabile, con i passi in corso (PyTorch, scheda grafica, modelli…).
- Ripetendo **Rileva** con lo stesso testo aggiorni i contorni degli oggetti attivi in un nuovo keyframe senza moltiplicare i numeri. Puoi annullare con Ctrl+Z.
- Anteprima più nitida anche scorrendo la timeline. Per le clip UHD si passa da 720p a 1080p senza ulteriore compressione con perdita. I file temporanei del video occupano 2,25 volte lo spazio precedente.
- I dati del video in **01 // Import** e la lista del Batch in **04 // Export** hanno gli stessi margini degli altri riquadri.
- **03 // Refine** più semplice: **Banda adattiva** è in **Avanzate**, accanto a Erode e Dilate, e il riquadro *Trimap* non c'è più. *Banda minima*, *Nucleo max* e *Vincola al trimap*, quasi sempre senza effetto visibile, restano fissi ai valori predefiniti.
- I tasti di navigazione della timeline stanno nella riga alta del riquadro **Frame**, centrati sopra lo slider tra l'etichetta e il numero del frame, e i tasti per il keyframe precedente/successivo usano un'icona a forma di chiave al posto di «KF».
- La finestra, la barra delle applicazioni e la scheda del browser mostrano l'icona di MONOMATTE, la stessa del collegamento sul Desktop, al posto di quella di Python.

## [0.2.0] - 2026-12-21

### Novità
- **MONOMATTE.exe** al posto di `Avvia_MONOMATTE.bat`: chi parte da zero scarica solo `MONOMATTE.exe` dalla Release e con un doppio clic lo installa in `%LOCALAPPDATA%\Programs\MONOMATTE`, con una finestra di avanzamento al posto della finestra nera. Niente zip da estrarre né da sbloccare.
- Collegamento **MONOMATTE** sul Desktop e nel menu Start; MONOMATTE si apre senza finestra nera e, se è già aperto, porta davanti la finestra esistente.
- Si disinstalla da **Impostazioni → App → App installate → MONOMATTE**: toglie programma, ambiente Python e modelli, lascia gli export.
- Chi ha la 0.1.0 non deve reinstallare nulla: con l'aggiornamento il `.bat` lascia il posto a `MONOMATTE.exe` e i collegamenti si creano da soli al primo avvio.
- Alla prima apertura MONOMATTE ti fa scegliere i modelli da scaricare: **SAM 3** (obbligatorio) e **ViTMatte** già spuntati, **MatAnyone-E** a scelta, con il token Hugging Face, la cartella condivisa dell'ufficio e lo spazio necessario nella stessa finestra. L'installazione non scarica più modelli.

### Miglioramenti
- L'installazione usa **PyTorch** e **ffmpeg** già presenti sul PC nella versione giusta (per esempio quelli di ComfyUI) invece di riscaricarli: con PyTorch già installata si scarica circa mezzo GB invece di 4. Se un giorno l'altro programma li toglie, MONOMATTE li prepara di nuovo da solo.
- Se l'installazione dell'ambiente si interrompe, la finestra mostra il motivo con i pulsanti **Riprova** e **Apri registro**; se MONOMATTE si chiude per un errore, compare un messaggio con le ultime righe del log.
- Restano i motori che danno i risultati migliori: **SAM 3** per la roto, **ViTMatte** e **MatAnyone-E** per l'alpha rifinito. **SDMatte**, **MatAnyone 2** e **V-RMBG 3.0** non ci sono più: erano pesanti da scaricare e i loro risultati erano inferiori a quelli di ViTMatte.
- All'avvio MONOMATTE cancella da solo i pesi dei motori tolti rimasti nella cartella modelli (fino a circa 16 GB). Una cartella modelli in rete non viene mai toccata.
- L'installazione scarica meno codice e non chiede più l'accesso a V-RMBG su Hugging Face: il token serve solo per SAM 3.

## [0.1.0] - 2026-12-21

### Novità
- Prima versione distribuita su GitHub. Scontorno video in 2 step: **Roto SAM 3** (click `+`/`−`, keyframe, ROI automatica sui dettagli piccoli) e rifinitura dell'alpha con **ViTMatte**, **SDMatte**, **MatAnyone-E**, **MatAnyone 2** o **V-RMBG 3.0**; export ProRes 422 HQ con lo stesso timecode del sorgente e batch di più clip.
- **Aggiornamenti dall'app**: all'avvio (e ogni 6 ore) MONOMATTE controlla se è uscita una versione nuova e ne mostra le note di rilascio con tre scelte: **Aggiorna e riavvia**, **Più tardi**, **Salta questa versione**.
- **Aggiorna e riavvia** scarica la versione nuova, ne verifica l'integrità, salva un backup e sostituisce solo il codice: modelli, impostazioni e file esportati restano dove sono.
- In **⚙ Impostazioni** il riquadro **04 // Aggiornamenti** mostra la versione installata, il pulsante **Controlla ora** e l'interruttore del controllo automatico.

### Miglioramenti
- Il primo avvio su un PC nuovo prepara tutto da solo: scarica `uv`, Python 3.12, PyTorch, ffmpeg e il codice dei modelli dai repository ufficiali (non serve installare prima git, uv o ffmpeg).
- Se l'installazione del primo avvio si interrompe (rete, spegnimento), il doppio clic successivo su `Avvia_MONOMATTE.bat` la riprende.
- Le librerie Python hanno versioni fissate: tutti installano lo stesso ambiente, quello provato.
- Chi ha già i pesi di SAM 3 e MatAnyone 2 in ComfyUI può indicarne la cartella in `config.json` (`comfyui_dir`) invece di riscaricarli.
