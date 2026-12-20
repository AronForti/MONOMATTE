# Collaudi della distribuzione in sequenza (aggiornamenti, rilascio, installazione, ffmpeg, app vera).
# Ogni collaudo scrive il suo log in tests\out_suite_<nome>.log; il riepilogo va in tests\out_suite_riepilogo.log.
# Uso: powershell -ExecutionPolicy Bypass -File tests\run_distribution_suite.ps1
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'
$suite = @(
    @{ Name = 'updater';       Args = @('tests\test_updater.py') },
    @{ Name = 'release';       Args = @('tests\test_release_script.py') },
    @{ Name = 'build_check';   Args = @('tools\build_release.py', '--check', '--allow-missing-notes') },
    @{ Name = 'ffmpeg_lookup'; Args = @('tests\test_ffmpeg_lookup.py') },
    @{ Name = 'install';       Args = @('tests\check_install_thirdparty.py') },
    @{ Name = 'server_smoke';  Args = @('tests\server_smoke.py') },
    @{ Name = 'update_e2e';    Args = @('tests\test_update_e2e.py') }
)
$summary = Join-Path $root 'tests\out_suite_riepilogo.log'
Set-Content -Path $summary -Value ("Suite distribuzione " + (Get-Date -Format s)) -Encoding UTF8
Set-Location $root
foreach ($t in $suite) {
    $log = Join-Path $root ('tests\out_suite_' + $t.Name + '.log')
    $t0 = Get-Date
    & $py @($t.Args) *> $log
    $rc = $LASTEXITCODE
    $secs = [int]((Get-Date) - $t0).TotalSeconds
    $last = (Get-Content $log -Encoding UTF8 | Where-Object { $_.Trim() } | Select-Object -Last 1)
    Add-Content -Path $summary -Value ("{0,-14} exit={1}  {2,4} s  {3}" -f $t.Name, $rc, $secs, $last) -Encoding UTF8
}
Add-Content -Path $summary -Value 'FINE' -Encoding UTF8
