# Prepares .env and checks the speech models. Safe to run again: existing values are never changed.
# Usage:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $root '.env'
$utf8 = New-Object System.Text.UTF8Encoding($false)  # without byte-order mark

if (-not (Test-Path -LiteralPath $envFile)) {
    Copy-Item -LiteralPath (Join-Path $root '.env.example') -Destination $envFile
    Write-Host 'Created .env from .env.example'
}

function Get-EnvValue([string]$Name) {
    $value = ''
    foreach ($line in [IO.File]::ReadAllLines($envFile, $utf8)) {
        if ($line -match "^\s*(?:export\s+)?$Name\s*=\s*(.*?)\s*$") { $value = $Matches[1].Trim('"', "'") }
    }
    return $value
}

function New-Secret([int]$Bytes) {
    $buffer = New-Object byte[] $Bytes
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    $generator.GetBytes($buffer)
    $generator.Dispose()
    return -join ($buffer | ForEach-Object { $_.ToString('x2') })
}

function Add-SecretIfMissing([string]$Name, [int]$Bytes) {
    if (Get-EnvValue $Name) {
        Write-Host "$Name is already set, left unchanged"
        return
    }
    $text = [IO.File]::ReadAllText($envFile, $utf8)
    $newline = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $separator = if ($text -and -not $text.EndsWith("`n")) { $newline } else { '' }
    [IO.File]::AppendAllText($envFile, "$separator$Name=$(New-Secret $Bytes)$newline", $utf8)
    Write-Host "$Name was missing, added a random value to .env"
}

Add-SecretIfMissing 'JWT_SECRET' 32
Add-SecretIfMissing 'POSTGRES_PASSWORD' 24

$problems = 0
if ((Get-EnvValue 'GEMINI_API_KEY') -in '', 'YOUR_GEMINI_API_KEY') {
    Write-Host 'TODO: put your Gemini API key in .env as GEMINI_API_KEY=... (https://aistudio.google.com/apikey)'
    $problems++
}

$models = @(
    @('PIPER_EN_MODEL_PATH', 'models/en_US-lessac-medium.onnx', ''),
    @('PIPER_TE_MODEL_PATH', 'models/te_IN-maya-medium.onnx', ''),
    @('WHISPER_MODEL_PATH', 'models/faster-whisper-large-v3', 'model.bin')
)
foreach ($model in $models) {
    $path = Get-EnvValue $model[0]
    if (-not $path) { $path = $model[1] }
    if ($model[2]) { $path = "$path/$($model[2])" }
    if (-not [IO.Path]::IsPathRooted($path)) { $path = Join-Path $root $path }
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        Write-Host "Found $path"
    } else {
        Write-Host "TODO: missing $path - run: python scripts/download_models.py (see models/README.md)"
        $problems++
    }
}

if ($problems) {
    Write-Host "$problems item(s) left to do, see TODO above."
    exit 1
}
$gpu = if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { '-f compose.yaml -f compose.gpu.yaml ' } else { '' }
Write-Host "Ready. Start with: docker compose ${gpu}up -d --build"
