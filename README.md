# MONOMATTE

**Scontorno video in locale, dal girato al matte per il compositing.** Scrivi cosa vuoi scontornare (per esempio
`person`), correggi con qualche click e MONOMATTE esporta un **matte ProRes 422 HQ** (soggetto bianco, sfondo nero)
con gli stessi frame, fps e timecode del sorgente, pronto per Nuke. Gira tutto sul tuo PC, sulla GPU, con modelli
gratuiti.

![MONOMATTE: soggetto rilevato da SAM 3 nella vista Mask](docs/img/maschera.png)

## In breve

- **Rilevamento con un prompt di testo** (SAM 3): `person`, `sunglasses lenses`, `car`… con soglia regolabile.
- **Correzioni con il mouse**: click sinistro aggiunge, destro toglie. Ogni correzione diventa un keyframe e SAM 3 la
  segue lungo il video.
- **Roto SAM** su tutto il video → `<nome>_sam.mov`.
- **Alpha rifinito** per capelli e bordi morbidi (ViTMatte, SDMatte, MatAnyone-E, MatAnyone 2, V-RMBG 3.0), con filtro
  anti-flicker → `<nome>_mask.mov`.
- **Batch**: più clip o cartelle intere con le stesse impostazioni.
- **Aggiornamenti dall'app**: quando esce una versione nuova ti avvisa, mostra le novità e si aggiorna con un clic.

## Requisiti

- Windows 10 o 11 a 64 bit (su Windows 10 serve Microsoft Edge WebView2 Runtime, di solito già presente).
- Scheda video **NVIDIA** con driver aggiornato (serve CUDA 12.8). Provato su RTX 4060 Ti 16 GB; sul 4K alcuni
  motori usano fino a ~10 GB di VRAM.
- Spazio su disco: circa 8 GB per l'ambiente (Python e PyTorch) più i modelli. SAM 3 (3,4 GB) e ViTMatte (0,4 GB)
  bastano per iniziare; gli altri sono facoltativi (SDMatte da solo ~15 GB).
- Internet al primo avvio, per l'installazione e i modelli.
- Un account gratuito su [Hugging Face](https://huggingface.co), per scaricare SAM 3.

## Installazione

1. Scarica **`MONOMATTE-vX.Y.Z.zip`** dall'[ultima release](https://github.com/AronForti/MONOMATTE/releases/latest)
   (sezione *Assets*).
2. Tasto destro sullo zip → **Proprietà** → spunta **Annulla blocco** → **OK**. Così Windows non blocca i file
   scaricati da internet.
3. Estrai lo zip in una cartella tua, per esempio `D:\MONOMATTE`. Meglio evitare `C:\Programmi` e le cartelle
   sincronizzate (OneDrive, Dropbox).
4. Doppio clic su **`Avvia_MONOMATTE.bat`**. La prima volta installa da solo Python 3.12, PyTorch, ffmpeg e il
   codice dei modelli: circa 8 GB, da 10 minuti a mezz'ora secondo la connessione. Se si interrompe, rilancia il `.bat` e
   riprende. Dalla volta dopo parte in pochi secondi.
5. Nell'app apri **⚙** in alto a destra: incolla il token Hugging Face, premi **Salva**, poi **Download** su SAM 3 e
   sui motori che ti servono. Se in ufficio c'è una cartella condivisa con i modelli, indicala in *Cartella modelli*
   e salti i download.

### Token Hugging Face (una volta sola)

1. Crea un account su [huggingface.co](https://huggingface.co) e chiedi l'accesso a
   [facebook/sam3](https://huggingface.co/facebook/sam3) (e a [briaai/VRMBG-3.0](https://huggingface.co/briaai/VRMBG-3.0)
   se ti serve V-RMBG).
2. Crea un token di tipo **Read** in [Settings → Access Tokens](https://huggingface.co/settings/tokens).
3. In MONOMATTE: **⚙** → *Token Hugging Face* → incolla → **Salva**. Resta salvato sul tuo PC, mai nella cartella
   del programma.

![Impostazioni: cartella modelli, token Hugging Face, modelli e aggiornamenti](docs/img/impostazioni.png)

## Come si usa

![Schermata iniziale: le 4 card a sinistra, il viewer a destra](docs/img/avvio.png)

1. **Importa.** Trascina un video nella finestra (o premi **+** in *01 // Import*). MONOMATTE legge i metadati e
   rileva subito il soggetto con il prompt scritto in *02 // Mask* (`person` di default).
2. **Maschera.** Scrivi cosa scontornare e la soglia, poi **Rileva**. Correggi con il mouse sul viewer:
   - click sinistro aggiunge una zona (`+`), click destro la toglie (`−`);
   - click su un punto `+`/`−` lo elimina; click sul pallino numerato accende o spegne quell'oggetto.

   Ogni correzione salva un keyframe: scorrendo la timeline SAM 3 segue la tua selezione. *Mask Filters* pulisce la
   maschera (Despot, Erode, Dilate, Smooth bordo). Per i dettagli piccoli abbassa la soglia (es. `sunglasses lenses`
   con `0.35`).
3. **Roto SAM.** **Esporta Roto SAM** propaga la maschera su tutto il video e salva `<nome>_sam.mov` accanto
   all'originale (**Traccia Roto SAM** fa lo stesso tracking senza scrivere file, per controllarlo prima). Se la roto
   ti basta, hai finito.
4. **Rifinitura (facoltativa).** Scegli il motore in *03 // Refine* e premi **Esporta Alpha rifinito**: nasce
   `<nome>_mask.mov`. Le viste sopra il viewer aiutano a controllare: **Trimap** (zone certe e banda da calcolare),
   **Refine** (alpha in bianco e nero), **Cutout** (soggetto su scacchiera).

   | Trimap | Refine | Cutout |
   |---|---|---|
   | ![Vista Trimap con i suoi parametri](docs/img/trimap.png) | ![Vista Refine dopo Esporta Alpha rifinito](docs/img/refine.png) | ![Vista Cutout](docs/img/cutout.png) |

5. **Batch.** Per più clip trascinale (o una cartella intera) sulla card *04 // Export*, poi **Avvia batch**: usa le
   impostazioni correnti di Mask e Refine e salva ogni `<nome>_mask.mov` accanto al suo originale.

   ![Lista Batch con tre clip in attesa](docs/img/batch.png)

Un nuovo export non sovrascrive mai: diventa `<nome>_mask_v002.mov`, `_v003`… Scorciatoie, viste, trimap, motori e
riga di comando sono nel [manuale completo](docs/MANUALE.md).

*Le immagini usano la clip di esempio del repository [MatAnyone-E](https://github.com/Shuyun-Wang/MatAnyone-E).*

### In Nuke

Read del `.mov` con **raw** spuntato (senza, Nuke linearizza il file e i bordi morbidi si assottigliano) →
`Shuffle` o `Copy` del rosso nell'alpha → `Premult`.

## Aggiornamenti

Quando esce una versione nuova MONOMATTE se ne accorge all'avvio (e ogni 6 ore) e mostra le note di rilascio
(nell'immagine una versione e delle note di esempio):

![Finestra di aggiornamento con le note della nuova versione (esempio)](docs/img/aggiornamento.png)

- **Aggiorna e riavvia**: scarica il pacchetto da GitHub, ne controlla l'integrità, salva una copia della versione
  attuale in `_backup\`, sostituisce solo i file del programma e riapre MONOMATTE. Modelli, impostazioni, token ed
  export non vengono toccati. Se qualcosa va storto torna da solo alla versione precedente.
- **Più tardi**: resta il pulsante verde in alto, per aggiornare quando vuoi.
- **Salta questa versione**: non te la ripropone; ti avviserà alla prossima.
- Se hai saltato più versioni, la finestra mostra le novità di tutte.
- In **⚙** → *04 // Aggiornamenti* trovi **Controlla ora** e l'opzione per spegnere il controllo automatico.
- Per ricevere anche una mail: su GitHub **Watch → Custom → Releases** (serve un account GitHub).
- A mano: scarica lo zip dell'ultima release ed estrailo sopra la cartella esistente, sovrascrivendo.

## Modelli e licenze

| Modello | A cosa serve | Download | Licenza |
|---|---|---|---|
| **SAM 3** (Meta) | rilevamento, click e Roto SAM. **Obbligatorio** | ~3,4 GB, accesso su Hugging Face | SAM License: uso commerciale consentito, con restrizioni |
| **ViTMatte** | rifinitura veloce dalla Roto SAM | ~387 MB | Apache 2.0 |
| **SDMatte** | rifinitura più fine (capelli, trasparenze), lenta | ~12 GB + 2,6 GB al primo uso | MIT |
| **MatAnyone-E** | attori e capelli, fino al 4K | ~140 MB | S-Lab 1.0, **non commerciale** |
| **MatAnyone 2** | attori, a 720p | ~140 MB | S-Lab 1.0, **non commerciale** |
| **V-RMBG 3.0** (Bria) | scontorno automatico senza maschera | ~850 MB, accesso su Hugging Face | Bria, **non commerciale** |

> ⚠️ MatAnyone-E, MatAnyone 2 e V-RMBG 3.0 si possono usare solo per lavori **non commerciali**: per un lavoro
> commerciale serve un accordo con i titolari (S-Lab/NTU per MatAnyone, Bria per V-RMBG). Prima di usare un modello
> su un lavoro commerciale leggi la sua licenza.

Il codice dei modelli non è incluso in questo repository: l'installazione lo scarica dai repository ufficiali
([MatAnyone-E](https://github.com/Shuyun-Wang/MatAnyone-E), [MatAnyone 2](https://github.com/pq-yang/MatAnyone2),
[SAM 3](https://github.com/facebookresearch/sam3), [SDMatte](https://github.com/vivoCameraResearch/SDMatte)) a
versioni fissate; i pesi si scaricano dall'app. Anche ffmpeg (build ufficiale [gyan.dev](https://www.gyan.dev/ffmpeg/builds/),
licenza GPL v3) viene scaricato dall'installazione.

## Problemi comuni

| Problema | Cosa fare |
|---|---|
| «Modello SAM 3 non scaricato» | **⚙** → token Hugging Face → **Download** su SAM 3 |
| L'installazione si ferma con un errore | controlla la connessione e rilancia `Avvia_MONOMATTE.bat` |
| L'installazione si ferma al «Controllo» con un errore su una DLL (es. `c10.dll`, `fbgemm.dll`) | installa [Microsoft Visual C++ Redistributable x64](https://aka.ms/vs/17/release/vc_redist.x64.exe) e rilancia `Avvia_MONOMATTE.bat` |
| «ffprobe non trovato» | tasto destro su `install.ps1` nella cartella di MONOMATTE → **Esegui con PowerShell**, poi riapri |
| Memoria della GPU (VRAM) piena | chiudi Nuke e le altre app che usano la GPU, oppure in *03 // Refine → Avanzate* scegli una risoluzione più bassa (il matte esce comunque a piena risoluzione) |
| «GitHub ha limitato le richieste» nel controllo aggiornamenti | riprova più tardi: l'app funziona lo stesso |
| Altro | apri una segnalazione in [Issues](https://github.com/AronForti/MONOMATTE/issues) allegando `monomatte.log` (nella cartella di MONOMATTE) e, dopo un aggiornamento, `_update\update_log.txt` |

## Documentazione

- [Manuale completo](docs/MANUALE.md): viste, scorciatoie, trimap, motori, file di uscita, riga di comando,
  configurazione, collaudi.
- [Novità di ogni versione](CHANGELOG.md).
- [Come si pubblica una versione](docs/RILASCI.md), per chi mantiene MONOMATTE.

## Licenza

Codice di MONOMATTE: © 2026 Aron Forti, tutti i diritti riservati (vedi [LICENSE](LICENSE)). Il repository è
pubblico solo per permettere installazione e aggiornamenti: l'uso è riservato a chi ha ricevuto il programma
dall'autore. Modelli, codice di terze parti scaricato da `install.ps1` e ffmpeg hanno le proprie licenze (vedi
[Modelli e licenze](#modelli-e-licenze)).
