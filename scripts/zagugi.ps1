# Explicit trusted launcher; never loads configuration from the analyzed project.
$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$configDir = Join-Path $repo '.zagugi/config'
$config = Get-Content -LiteralPath (Join-Path $configDir 'model.json') -Raw | ConvertFrom-Json
$keyFile = Join-Path $configDir 'model-key.dpapi'
if (-not (Test-Path -LiteralPath $keyFile)) { throw 'Run .\scripts\set-model-key.ps1 first.' }
$names = @('ZAGUGI_LLM_BASE_URL','ZAGUGI_LLM_MODEL','ZAGUGI_LLM_API_KEY','ZAGUGI_LLM_PROXY_URL','ZAGUGI_DATA_DIR','ZAGUGI_DOCKER_EXECUTABLE','ZAGUGI_EXECUTION_IMAGE')
$previous = @{}
foreach ($name in $names) { $previous[$name] = [Environment]::GetEnvironmentVariable($name,'Process') }
# Set-Content from earlier versions added a newline; DPAPI hex parsing rejects it.
$encrypted = (Get-Content -LiteralPath $keyFile -Raw).Trim()
$secure = ConvertTo-SecureString -String $encrypted
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $env:ZAGUGI_LLM_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    $env:ZAGUGI_LLM_BASE_URL = $config.base_url
    $env:ZAGUGI_LLM_MODEL = $config.model
    if ($config.proxy_url) { $env:ZAGUGI_LLM_PROXY_URL = $config.proxy_url }
    $env:ZAGUGI_DATA_DIR = 'D:/zagugi-data'
    $env:ZAGUGI_DOCKER_EXECUTABLE = 'D:/Docker/resources/bin/docker.exe'
    $env:ZAGUGI_EXECUTION_IMAGE = 'zagugi-python:0.1'
    $python = Join-Path $repo '.venv/Scripts/python.exe'
    if ($args.Count -eq 1 -and $args[0] -eq '--check-model') {
        & $python (Join-Path $repo 'scripts/check-model.py')
    } else {
        & $python -m zagugi.cli @args
    }
    $code = $LASTEXITCODE
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    $secure.Dispose()
    foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name,$previous[$name],'Process') }
}
exit $code
