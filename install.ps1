# MONOMATTE - installazione e aggiornamento dell'ambiente Python (uv + Python 3.12 + PyTorch CUDA 12.8)
# La lancia MONOMATTE.exe al primo avvio (finestra di installazione), e l'aggiornamento automatico quando
# cambiano le dipendenze.
# A mano: tasto destro > "Esegui con PowerShell", oppure:  powershell -ExecutionPolicy Bypass -File install.ps1
# Collaudi: -ThirdPartyOnly [-ThirdPartyDir <cartella>] scarica solo il codice dei modelli;
#           -UvOnly [-ForceLocalUv] [-ToolsDir <cartella>] prepara solo uv;
#           -FFmpegOnly [-ToolsDir <cartella>] prepara solo ffmpeg/ffprobe.
param(
    [switch]$ThirdPartyOnly,
    [string]$ThirdPartyDir = '',
    [switch]$UvOnly,
    [switch]$ForceLocalUv,
    [switch]$FFmpegOnly,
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

# Codice dei modelli dai repository ufficiali, a commit fissi (non e' incluso nel pacchetto di MONOMATTE)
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
if ($ThirdPartyOnly) { Get-AllThirdParty; Write-Host 'Codice dei modelli pronto.'; exit 0 }
if ($FFmpegOnly) { $ff = Get-FFmpeg; & (Join-Path $ff 'ffmpeg.exe') -hide_banner -version | Select-Object -First 1; exit $LASTEXITCODE }

$uv = Get-Uv
Remove-Item -Force $okFile -ErrorAction SilentlyContinue
$ffBin = Get-FFmpeg

if (-not (Test-Path $py)) {
    Write-Host '== Creo il venv Python 3.12'
    & $uv venv --python 3.12 --python-preference only-managed (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) { throw "uv venv fallito ($LASTEXITCODE)" }
}

Write-Host '== PyTorch 2.8.0 + CUDA 12.8'
& $uv pip install --python $py 'torch==2.8.0+cu128' 'torchvision==0.23.0+cu128' --index-url https://download.pytorch.org/whl/cu128
if ($LASTEXITCODE -ne 0) { throw "installazione torch fallita ($LASTEXITCODE)" }

Write-Host '== Dipendenze'
& $uv pip install --python $py -r (Join-Path $root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "installazione dipendenze fallita ($LASTEXITCODE)" }

Get-AllThirdParty
Remove-ObsoleteThirdParty

Write-Host '== Codice dei modelli (MatAnyone-E, SAM 3) senza dipendenze extra'
$editable = @()
foreach ($dep in $ThirdParty) {
    if ($dep.Editable) { $editable += '-e'; $editable += (Join-Path $tp $dep.Name) }
}
& $uv pip install --python $py --no-deps @editable
if ($LASTEXITCODE -ne 0) { throw "installazione pacchetti modelli fallita ($LASTEXITCODE)" }

Write-Host '== Controllo'
& $py -c "import torch, sam3, matanyone_e, transformers; print('torch', torch.__version__, 'cuda', torch.cuda.is_available())"
if ($LASTEXITCODE -ne 0) { throw "controllo import fallito ($LASTEXITCODE)" }
& (Join-Path $ffBin 'ffprobe.exe') -hide_banner -version | Select-Object -First 1
if ($LASTEXITCODE -ne 0) { throw "controllo ffprobe fallito ($LASTEXITCODE)" }
Set-Content -Path $okFile -Value (Get-Date -Format s) -Encoding ASCII
Write-Host 'Installazione completata.'
