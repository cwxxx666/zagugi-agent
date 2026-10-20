# Run interactively once. Windows DPAPI binds the encrypted key to this user on this PC.
$ErrorActionPreference = 'Stop'
$configDir = Join-Path (Split-Path $PSScriptRoot -Parent) '.zagugi/config'
New-Item -ItemType Directory -Force $configDir | Out-Null
$key = Read-Host 'Enter sudocode API key (hidden)' -AsSecureString
if ($key.Length -eq 0) { throw 'API key cannot be empty.' }
$key | ConvertFrom-SecureString | Set-Content -LiteralPath (Join-Path $configDir 'model-key.dpapi') -Encoding ascii -NoNewline
$key.Dispose()
Write-Host 'Encrypted key saved locally. Run: .\scripts\zagugi.ps1 --check-model'
