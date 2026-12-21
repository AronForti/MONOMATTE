# MONOMATTE - installazione e aggiornamento dell'ambiente Python (uv + Python 3.12 + PyTorch CUDA 12.8)
# La lancia MONOMATTE.exe al primo avvio (finestra di installazione), e l'aggiornamento automatico quando
# cambiano le dipendenze.
# A mano: tasto destro > "Esegui con PowerShell", oppure:  powershell -ExecutionPolicy Bypass -File install.ps1
# PyTorch e ffmpeg gia' presenti sul PC (stessa versione) si usano invece di riscaricarli:
#   PyTorch: tools\pytorch_condiviso.py la collega dal suo ambiente (ComfyUI, altra copia di MONOMATTE...);
#            MONOMATTE_NO_PYTORCH_CONDIVISA=1 la scarica sempre.
#   ffmpeg:  quello nel PATH, se ha ffprobe, versione 6 o piu' recente ed encoder ProRes e H.264;
#            MONOMATTE_NO_FFMPEG_ESTERNO=1 scarica sempre la versione fissata.
# I modelli (pesi) non si scaricano qui: si scelgono alla prima apertura di MONOMATTE.
# Collaudi: -ThirdPartyOnly [-ThirdPartyDir <cartella>] scarica solo il codice dei motori;
#           -UvOnly [-ForceLocalUv] [-ToolsDir <cartella>] prepara solo uv;
#           -FFmpegOnly [-ToolsDir <cartella>] prepara solo ffmpeg/ffprobe (versione fissata);
#           -FFmpegSystemOnly dice se il ffmpeg del PATH va bene (stampa la cartella o niente);
#           -PyTorchUnlinkOnly toglie solo il collegamento a una PyTorch condivisa.
param(
    [switch]$ThirdPartyOnly,
    [string]$ThirdPartyDir = '',
    [switch]$UvOnly,
    [switch]$ForceLocalUv,
    [switch]$FFmpegOnly,
    [switch]$FFmpegSystemOnly,
    [switch]$PyTorchUnlinkOnly,
    [string]$ToolsDir = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$env:UV_LINK_MODE = 'copy'   # cache uv e venv su dischi diversi: niente hardlink
$root = $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
$okFile = Join-Path $root '.venv\.monomatte-ok'   # scritto solo a installazione completata (lo legge MONOMATTE.exe)
$tp = if ($ThirdPartyDir) { $ThirdPartyDir } else { Join-Path $root 'third_party' }
$tools = if ($ToolsDir) { $ToolsDir } else { Join-Path $root '.tools' }
$UvVersion = '0.12.17'
$TorchVersion = '2.8.0+cu128'
$VisionVersion = '0.23.0+cu128'
$venvDir = Join-Path $root '.venv'
$sharedTorch = Join-Path $root 'tools\pytorch_condiviso.py'
$ffExtFile = Join-Path $tools 'ffmpeg-esterno.txt'   # cartella del ffmpeg del PC usato al posto di quello fissato
# ffmpeg/ffprobe (lettura video ed export ProRes): build ufficiale gyan.dev, versione e impronta fissate
$FFmpegVersion = '8.1.2'
$FFmpegSha256 = 'db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec'
# Estrazione zip con .NET: Expand-Archive si rompe se PowerShell 5.1 parte da PowerShell 7 (modulo sbagliato)
Add-Type -AssemblyName System.IO.Compression.FileSystem

# SHA-256 con .NET: Get-FileHash manca se PowerShell 5.1 parte da PowerShell 7 (moduli sbagliati)
function Get-Sha256($file) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $fs = [System.IO.File]::OpenRead($file)
    try { return ([System.BitConverter]::ToString($sha.ComputeHash($fs))).Replace('-', '').ToLower() }
    finally { $fs.Dispose(); $sha.Dispose() }
}

function Expand-Zip($zip, $dest) {
    if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
    [System.IO.Compression.ZipFile]::ExtractToDirectory($zip, $dest)
}

# Codice dei motori dai repository ufficiali, a commit fissi (non e' incluso nel pacchetto di MONOMATTE)
$ThirdParty = @(
    @{ Name = 'MatAnyone-E'; Repo = 'Shuyun-Wang/MatAnyone-E'; Commit = 'f1c41bf2f6f05a15e32378956ffe39f643301818'; Editable = $true; Optional = $false },
    @{ Name = 'sam3';        Repo = 'facebookresearch/sam3';   Commit = 'a922b94a49a24e442a452361d1cc661bd969d2f4'; Editable = $true; Optional = $false }
)
# Codice di motori tolti da MONOMATTE (MatAnyone 2, SDMatte): si cancella se l'ha scaricato install.ps1.
# Le copie di sviluppo (git clone) non si toccano.
$Obsolete = @(
    @{ Name = 'MatAnyone2'; Package = 'matanyone2' },
    @{ Name = 'SDMatte';    Package = '' }
)

function Get-Uv {
    if (-not $ForceLocalUv) {
        $cmd = Get-Command uv -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    $dest = Join-Path $tools 'uv'
    $local = Join-Path $dest 'uv.exe'
    if (Test-Path $local) { return $local }
    Write-Host "== Scarico uv $UvVersion (gestore di Python, resta dentro la cartella di MONOMATTE)"
    $tmp = Join-Path $env:TEMP ('mm-uv-' + [guid]::NewGuid().ToString())
    $url = "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
    try {
        New-Item -ItemType Directory -Force -Path $tmp | Out-Null
        $zip = Join-Path $tmp 'uv.zip'
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip
        Expand-Zip $zip (Join-Path $tmp 'x')
        $found = Get-ChildItem -Path (Join-Path $tmp 'x') -Recurse -Filter 'uv.exe' | Select-Object -First 1
        if ($found) {
            New-Item -ItemType Directory -Force -Path $dest | Out-Null
            Copy-Item $found.FullName $local -Force
        }
    } finally {
        Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    }
    if (-not (Test-Path $local)) { throw "uv.exe non trovato dopo il download ($url)" }
    return $local
}

function Get-FFmpeg {
    $dest = Join-Path $tools 'ffmpeg'
    $bin = Join-Path $dest 'bin'
    $marker = Join-Path $dest '.monomatte-version'
    $ready = (Test-Path (Join-Path $bin 'ffmpeg.exe')) -and (Test-Path (Join-Path $bin 'ffprobe.exe'))
    if ($ready -and (Test-Path $marker) -and ((Get-Content $marker -Raw).Trim() -eq $FFmpegVersion)) { return $bin }
    Write-Host "== Scarico ffmpeg $FFmpegVersion (lettura ed export dei video, resta dentro la cartella di MONOMATTE)"
    $url = "https://github.com/GyanD/codexffmpeg/releases/download/$FFmpegVersion/ffmpeg-$FFmpegVersion-essentials_build.zip"
    $tmp = Join-Path $env:TEMP ('mm-ffmpeg-' + [guid]::NewGuid().ToString())
    try {
        New-Item -ItemType Directory -Force -Path $tmp | Out-Null
        $zip = Join-Path $tmp 'ffmpeg.zip'
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip
        $hash = Get-Sha256 $zip
        if ($hash -ne $FFmpegSha256) { throw "ffmpeg scaricato non integro (SHA-256 $hash): riprova" }
        Expand-Zip $zip (Join-Path $tmp 'x')
        $probe = Get-ChildItem -Path (Join-Path $tmp 'x') -Recurse -Filter 'ffprobe.exe' | Select-Object -First 1
        if (-not $probe) { throw 'ffprobe.exe non trovato nello zip di ffmpeg' }
        if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
        New-Item -ItemType Directory -Force -Path $bin | Out-Null
        foreach ($n in @('ffmpeg.exe', 'ffprobe.exe')) { Copy-Item (Join-Path $probe.DirectoryName $n) (Join-Path $bin $n) -Force }
        $lic = Get-ChildItem -Path (Join-Path $tmp 'x') -Recurse -Filter 'LICENSE*' | Select-Object -First 1
        if ($lic) { Copy-Item $lic.FullName (Join-Path $dest 'LICENSE.txt') -Force }
        Set-Content -Path $marker -Value $FFmpegVersion -Encoding ASCII
    } finally {
        Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    }
    return $bin
}

function Write-Utf8($file, $text) {
    [System.IO.File]::WriteAllText($file, $text, (New-Object System.Text.UTF8Encoding $false))
}

# ffmpeg gia' nel PATH: va bene se accanto c'e' ffprobe, e' la 6 o piu' recente (libavcodec 60+) e ha gli encoder
# usati da MONOMATTE (prores_ks per il matte, libx264 per l'anteprima). Restituisce la cartella o $null.
function Find-SystemFFmpeg {
    $cmd = Get-Command ffmpeg.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $cmd) { return $null }
    $dir = Split-Path -Parent $cmd.Source
    if ($dir.StartsWith($tools, [System.StringComparison]::OrdinalIgnoreCase)) { return $null }
    $ff = Join-Path $dir 'ffmpeg.exe'
    $fp = Join-Path $dir 'ffprobe.exe'
    if (-not (Test-Path -LiteralPath $fp)) { Write-Host "ffmpeg nel PATH ($dir) senza ffprobe: non lo uso"; return $null }
    try {
        $ver = (& $ff -hide_banner -version | Out-String)
        $enc = (& $ff -hide_banner -encoders | Out-String)
        $probe = (& $fp -hide_banner -version | Out-String)
    } catch {
        Write-Host "ffmpeg nel PATH ($dir) non risponde: non lo uso"
        return $null
    }
    $global:LASTEXITCODE = 0
    $m = [regex]::Match($ver, 'libavcodec\s+(\d+)\.')
    if (-not $m.Success -or [int]$m.Groups[1].Value -lt 60) { Write-Host "ffmpeg nel PATH ($dir) troppo vecchio: non lo uso"; return $null }
    foreach ($e in @('prores_ks', 'libx264')) {
        if (-not [regex]::IsMatch($enc, '\s' + $e + '\s')) { Write-Host "ffmpeg nel PATH ($dir) senza l'encoder ${e}: non lo uso"; return $null }
    }
    if ($probe -notmatch 'ffprobe version') { Write-Host "ffprobe nel PATH ($dir) non risponde: non lo uso"; return $null }
    return $dir
}

# ffmpeg per MONOMATTE: la copia fissata se e' gia' pronta, altrimenti quello del PC se va bene, altrimenti la scarico.
function Get-FFmpegForApp {
    $dest = Join-Path $tools 'ffmpeg'
    $bin = Join-Path $dest 'bin'
    $marker = Join-Path $dest '.monomatte-version'
    $ready = (Test-Path (Join-Path $bin 'ffmpeg.exe')) -and (Test-Path (Join-Path $bin 'ffprobe.exe')) -and
             (Test-Path $marker) -and ((Get-Content $marker -Raw).Trim() -eq $FFmpegVersion)
    if ($ready) { Remove-Item -LiteralPath $ffExtFile -Force -ErrorAction SilentlyContinue; return $bin }
    if ($env:MONOMATTE_NO_FFMPEG_ESTERNO -ne '1') {
        $sys = Find-SystemFFmpeg
        if ($sys) {
            Write-Host "== ffmpeg gia' sul PC ($sys): non lo scarico"
            if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }       # copia fissata vecchia: avrebbe la precedenza
            New-Item -ItemType Directory -Force -Path $tools | Out-Null
            Write-Utf8 $ffExtFile $sys
            return $sys
        }
    }
    Remove-Item -LiteralPath $ffExtFile -Force -ErrorAction SilentlyContinue
    return Get-FFmpeg
}

# Ambiente con PyTorch condivisa: restituisce la site-packages usata l'ultima volta (si riprova per prima).
function Get-SharedTorchHint {
    $info = Join-Path $venvDir '.monomatte-pytorch-condiviso'
    if (-not (Test-Path -LiteralPath $info)) { return '' }
    foreach ($line in [System.IO.File]::ReadAllLines($info)) {
        if ($line.StartsWith('site=')) { return $line.Substring(5).Trim() }
    }
    return ''
}

# Toglie il collegamento a una PyTorch condivisa (stessi nomi di tools\pytorch_condiviso.py). Solo i collegamenti:
# Directory.Delete non ricorsivo su una junction toglie la junction, mai i file dell'altro programma.
function Remove-SharedTorch {
    $shim = Join-Path $venvDir 'monomatte-pytorch'
    $site = Join-Path $venvDir 'Lib\site-packages'
    if (Test-Path -LiteralPath $shim) {
        foreach ($e in @(Get-ChildItem -LiteralPath $shim -Force)) {
            if ($e.PSIsContainer) { [System.IO.Directory]::Delete($e.FullName, $false) }
            else { [System.IO.File]::Delete($e.FullName) }
        }
        [System.IO.Directory]::Delete($shim, $false)
    }
    if (Test-Path -LiteralPath $site) {
        foreach ($d in @(Get-ChildItem -LiteralPath $site -Directory -Filter '*.dist-info' -Force)) {
            if (Test-Path -LiteralPath (Join-Path $d.FullName 'MONOMATTE-CONDIVISO')) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
        }
        Remove-Item -LiteralPath (Join-Path $site 'monomatte_pytorch_condiviso.pth') -Force -ErrorAction SilentlyContinue
    }
    $cache = Join-Path $venvDir 'monomatte-pycache'      # cache .pyc del venv (cartella normale di MONOMATTE)
    if (Test-Path -LiteralPath $cache) { Remove-Item -LiteralPath $cache -Recurse -Force -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath (Join-Path $venvDir '.monomatte-pytorch-condiviso') -Force -ErrorAction SilentlyContinue
}

function Get-ThirdParty($dep) {
    $dest = Join-Path $tp $dep.Name
    if (Test-Path (Join-Path $dest '.git')) { return }        # copia di sviluppo (git clone): non la tocco
    $marker = Join-Path $dest '.monomatte-commit'
    if ((Test-Path $marker) -and ((Get-Content $marker -Raw).Trim() -eq $dep.Commit)) { return }
    Write-Host ('== Codice ' + $dep.Name + ' (' + $dep.Repo + ' @ ' + $dep.Commit.Substring(0, 7) + ')')
    $tmp = Join-Path $env:TEMP ('mm-' + [guid]::NewGuid().ToString())
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    try {
        $zip = Join-Path $tmp 'src.zip'
        Invoke-WebRequest -UseBasicParsing -Uri ('https://codeload.github.com/' + $dep.Repo + '/zip/' + $dep.Commit) -OutFile $zip
        $out = Join-Path $tmp 'x'
        Expand-Zip $zip $out
        $inner = Get-ChildItem -Path $out -Directory | Select-Object -First 1
        if (-not $inner) { throw ('archivio di ' + $dep.Name + ' vuoto') }
        New-Item -ItemType Directory -Force -Path $tp | Out-Null
        if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
        Move-Item -Path $inner.FullName -Destination $dest
        Set-Content -Path $marker -Value $dep.Commit -Encoding ASCII
    } finally {
        Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    }
}

function Get-AllThirdParty {
    foreach ($dep in $ThirdParty) {
        try {
            Get-ThirdParty $dep
        } catch {
            if ($dep.Optional) {
                Write-Host ('ATTENZIONE: codice ' + $dep.Name + ' non scaricato: il motore resta non disponibile. ' + $_.Exception.Message)
            } else {
                throw
            }
        }
    }
}

function Remove-ObsoleteThirdParty {
    foreach ($old in $Obsolete) {
        $dest = Join-Path $tp $old.Name
        if (-not (Test-Path $dest)) { continue }
        if (Test-Path (Join-Path $dest '.git')) { continue }
        if (-not (Test-Path (Join-Path $dest '.monomatte-commit'))) { continue }
        Write-Host ('== Tolgo il codice di ' + $old.Name + ' (motore non piu presente in MONOMATTE)')
        if ($old.Package -and (Test-Path $py)) {
            & $uv pip uninstall --python $py $old.Package
            $global:LASTEXITCODE = 0
        }
        Remove-Item -Recurse -Force $dest -ErrorAction SilentlyContinue
    }
}

if ($UvOnly) { $uv = Get-Uv; Write-Host "uv: $uv"; & $uv --version; exit $LASTEXITCODE }
if ($ThirdPartyOnly) { Get-AllThirdParty; Write-Host 'Codice dei motori pronto.'; exit 0 }
if ($FFmpegOnly) {
    $ff = Get-FFmpeg
    $verOut = @(& (Join-Path $ff 'ffmpeg.exe') -hide_banner -version)
    $code = $LASTEXITCODE
    Write-Host ($verOut | Select-Object -First 1)
    exit $code
}
if ($FFmpegSystemOnly) { $sys = Find-SystemFFmpeg; if ($sys) { Write-Host "FFMPEG_DI_SISTEMA=$sys" }; exit 0 }
if ($PyTorchUnlinkOnly) { Remove-SharedTorch; Write-Host 'Collegamento a PyTorch tolto.'; exit 0 }

$uv = Get-Uv
Remove-Item -Force $okFile -ErrorAction SilentlyContinue
# Prima di toccare il venv: via il collegamento a una PyTorch condivisa (uv non deve mai scriverci dentro)
$torchHint = Get-SharedTorchHint
Remove-SharedTorch
$ffBin = Get-FFmpegForApp

if (-not (Test-Path $py)) {
    Write-Host '== Creo il venv Python 3.12'
    & $uv venv --python 3.12 --python-preference only-managed $venvDir
    if ($LASTEXITCODE -ne 0) { throw "uv venv fallito ($LASTEXITCODE)" }
}

$torchLinked = $false
if ($env:MONOMATTE_NO_PYTORCH_CONDIVISA -ne '1') {
    Write-Host "== Cerco PyTorch $TorchVersion gia' installata sul PC"
    $linkArgs = @($sharedTorch, 'collega', '--senza-prova', '--venv', $venvDir, '--torch', $TorchVersion,
                  '--torchvision', $VisionVersion)
    if ($torchHint) { $linkArgs += @('--suggerito', $torchHint) }
    & $py @linkArgs
    $torchLinked = ($LASTEXITCODE -eq 0)
    if (-not $torchLinked) { Remove-SharedTorch }   # 3 = non collegata, altro = errore: uv la scarica qui sotto
    $global:LASTEXITCODE = 0
}

function Install-Torch {
    & $uv pip install --python $py "torch==$TorchVersion" "torchvision==$VisionVersion" --index-url https://download.pytorch.org/whl/cu128
    if ($LASTEXITCODE -ne 0) { throw "installazione torch fallita ($LASTEXITCODE)" }
}

# Con PyTorch collegata uv installa solo le piccole librerie da cui dipende; poi si prova l'import
Write-Host "== PyTorch $TorchVersion"
Install-Torch
if ($torchLinked) {
    & $py $sharedTorch prova --venv $venvDir --torch $TorchVersion
    if ($LASTEXITCODE -ne 0) {
        Remove-SharedTorch
        Write-Host "== PyTorch $TorchVersion (la scarico)"
        Install-Torch
    }
    $global:LASTEXITCODE = 0
}

Write-Host '== Dipendenze'
& $uv pip install --python $py -r (Join-Path $root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "installazione dipendenze fallita ($LASTEXITCODE)" }

Get-AllThirdParty
Remove-ObsoleteThirdParty

Write-Host '== Codice dei motori (MatAnyone-E, SAM 3) senza dipendenze extra'
$editable = @()
foreach ($dep in $ThirdParty) {
    if ($dep.Editable) { $editable += '-e'; $editable += (Join-Path $tp $dep.Name) }
}
& $uv pip install --python $py --no-deps @editable
if ($LASTEXITCODE -ne 0) { throw "installazione del codice dei motori fallita ($LASTEXITCODE)" }

Write-Host '== Controllo'
& $py -c "import torch, sam3, matanyone_e, transformers; print('torch', torch.__version__, 'cuda', torch.cuda.is_available())"
if ($LASTEXITCODE -ne 0) { throw "controllo import fallito ($LASTEXITCODE)" }
# Tutto l'output e poi la prima riga: Select-Object -First 1 interromperebbe ffprobe a meta' (codice -1)
$probeOut = @(& (Join-Path $ffBin 'ffprobe.exe') -hide_banner -version)
if ($LASTEXITCODE -ne 0) { throw "controllo ffprobe fallito ($LASTEXITCODE)" }
Write-Host ($probeOut | Select-Object -First 1)
Set-Content -Path $okFile -Value (Get-Date -Format s) -Encoding ASCII
Write-Host 'Installazione completata.'
