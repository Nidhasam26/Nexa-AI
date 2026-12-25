<#
.SYNOPSIS
Decrypts, verifies mandatory SHA-256 digests, and restores an encrypted PostgreSQL backup into Compose.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$EncryptedDumpPath,
    [string]$ComposeFile = "docker-compose.prod.yml",
    [string]$EnvFile = ".env.production",
    [string]$ProjectName = "",
    [string]$EncryptImage = "nexa-ai-backend:prod",
    [string]$EncryptionKey = "",
    [switch]$AllowMissingChecksum,
    [switch]$RestartBackend
)

$ErrorActionPreference = "Stop"

$effectiveKey = if (-not [string]::IsNullOrWhiteSpace($EncryptionKey)) {
    $EncryptionKey
} else {
    $env:NEXA_BACKUP_ENCRYPTION_KEY
}
if ([string]::IsNullOrWhiteSpace($effectiveKey) -or $effectiveKey.Length -lt 32) {
    throw "NEXA_BACKUP_ENCRYPTION_KEY must be provided (env or -EncryptionKey)."
}
if (-not (Test-Path $EncryptedDumpPath)) {
    throw "Encrypted backup not found: $EncryptedDumpPath"
}

$resolvedEnc = (Resolve-Path $EncryptedDumpPath).Path
$backupDir = Split-Path -Parent $resolvedEnc
$encName = Split-Path -Leaf $resolvedEnc
$plainShaPath = ($resolvedEnc -replace '\.enc$', '') + ".sha256"
$encShaPath = "$resolvedEnc.sha256"

function Assert-Sha256Match([string]$TargetPath, [string]$ShaPath, [string]$Label) {
    if (-not (Test-Path $ShaPath)) {
        if ($AllowMissingChecksum) {
            return
        }
        throw "Missing required $Label checksum file: $ShaPath"
    }
    $expected = (Get-Content $ShaPath -Raw).Trim().Split()[0].ToLowerInvariant()
    $actual = (Get-FileHash $TargetPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($expected) -or $expected -ne $actual) {
        throw "$Label SHA-256 verification failed!"
    }
}

Assert-Sha256Match $resolvedEnc $encShaPath "Encrypted archive"

$composeArgs = @("-f", $ComposeFile, "--env-file", $EnvFile)
if (-not [string]::IsNullOrWhiteSpace($ProjectName)) {
    $composeArgs += @("-p", $ProjectName)
}
$composePrefix = ($composeArgs | ForEach-Object { "`"$_`"" }) -join " "

$pgUser = (& docker compose @composeArgs exec -T postgres printenv POSTGRES_USER).Trim()
$pgDb = (& docker compose @composeArgs exec -T postgres printenv POSTGRES_DB).Trim()
if ($pgUser -notmatch '^[A-Za-z0-9_-]+$' -or $pgDb -notmatch '^[A-Za-z0-9_-]+$') {
    throw "Failed to resolve valid POSTGRES_USER or POSTGRES_DB."
}

$decName = "restore_tmp_$([Guid]::NewGuid().ToString('N').Substring(0,8)).dump"
$decFile = Join-Path $backupDir $decName
$prevKey = $env:NEXA_BACKUP_ENCRYPTION_KEY
$env:NEXA_BACKUP_ENCRYPTION_KEY = $effectiveKey

try {
    docker run --rm -v "${backupDir}:/bkp" -e NEXA_BACKUP_ENCRYPTION_KEY $EncryptImage `
        openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:NEXA_BACKUP_ENCRYPTION_KEY `
        -in "/bkp/$encName" -out "/bkp/$decName"
    if ($LASTEXITCODE -ne 0) {
        throw "OpenSSL decryption failed."
    }

    Assert-Sha256Match $decFile $plainShaPath "Decrypted archive"

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & docker compose @composeArgs stop backend 2>&1 | Out-Null
    } finally {
        $ErrorActionPreference = $prevEap
    }

    cmd /c "docker compose $composePrefix exec -T postgres pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error -U `"$pgUser`" -d `"$pgDb`" < `"$decFile`""
    if ($LASTEXITCODE -ne 0) {
        throw "pg_restore exited with code $LASTEXITCODE."
    }

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & docker compose @composeArgs --profile migrate run --rm --no-deps migrate alembic -c /app/alembic.ini current 2>&1
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Alembic current verification failed after restore."
    }

    if ($RestartBackend) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & docker compose @composeArgs up -d --no-build backend 2>&1 | Out-Null
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to restart backend after restore."
        }
    }
    Write-Output "RESTORE_OK file=$resolvedEnc"
} finally {
    $env:NEXA_BACKUP_ENCRYPTION_KEY = $prevKey
    if (Test-Path $decFile) {
        Remove-Item -Path $decFile -Force -ErrorAction SilentlyContinue
    }
}
