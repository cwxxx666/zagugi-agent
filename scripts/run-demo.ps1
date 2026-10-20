param([switch]$Live)
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$python = Join-Path $repo '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Install the project virtual environment first.' }
if (-not $env:ZAGUGI_DOCKER_EXECUTABLE) {
    $env:ZAGUGI_DOCKER_EXECUTABLE = if (Test-Path -LiteralPath 'D:/Docker/resources/bin/docker.exe') { 'D:/Docker/resources/bin/docker.exe' } else { 'docker' }
}
if (-not $env:ZAGUGI_EXECUTION_IMAGE) { $env:ZAGUGI_EXECUTION_IMAGE = 'zagugi-python:0.1' }
$runDir = Join-Path $repo ('.zagugi/demo-' + [guid]::NewGuid().ToString('N'))
$arguments = @('-m', 'zagugi.evaluation', '--suite', (Join-Path $repo 'benchmark/cases.json'), '--output', $runDir)
if ($Live) { $arguments += '--live' }
& $python @arguments
$code = $LASTEXITCODE
Write-Host "Report: $runDir/report.json"
exit $code
