<#
.SYNOPSIS
Creates an encrypted, checksum-verified custom-format PostgreSQL backup from Docker Compose.
#>
[CmdletBinding()]
param(
    [string]$ComposeFile = "docker-compose.prod.yml",
    [string]$EnvFile = ".env.production",
    [string]$ProjectName = "",
    [string]$BackupDir = "C:\backups\nexa-ai",
    [int]$RetentionDays = 14,
    [string]$EncryptImage = "nexa-ai-backend:prod",
    [string]$EncryptionKey = ""
)

$ErrorActionPreference = "Stop"

$effectiveKey = if (-not [string]::IsNullOrWhiteSpace($EncryptionKey)) {
    $EncryptionKey
} else {
    $env:NEXA_BACKUP_ENCRYPTION_KEY
}
if ([string]::IsNullOrWhiteSpace($effectiveKey) -or $effectiveKey.Length -lt 32) {
    throw "NEXA_BACKUP_ENCRYPTION_KEY must be provided (env or -EncryptionKey) with at least 32 characters."
}
if ($RetentionDays -lt 1) {
    throw "RetentionDays must be >= 1."
}

New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$resolvedBackupDir = (Resolve-Path $BackupDir).Path

$operator = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls $resolvedBackupDir /inheritance:r /grant:r "${operator}:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Failed to apply restrictive NTFS ACLs to $resolvedBackupDir."
}

$composeArgs = @("-f", $ComposeFile, "--env-file", $EnvFile)
if (-not [string]::IsNullOrWhiteSpace($ProjectName)) {
    $composeArgs += @("-p", $ProjectName)
}
$composePrefix = ($composeArgs | ForEach-Object { "`"$_`"" }) -join " "

$pgUser = (& docker compose @composeArgs exec -T postgres printenv POSTGRES_USER).Trim()
if ($LASTEXITCODE -ne 0 -or $pgUser -notmatch '^[A-Za-z0-9_-]+$') {
    throw "Failed to resolve valid POSTGRES_USER from postgres container."
}
$pgDb = (& docker compose @composeArgs exec -T postgres printenv POSTGRES_DB).Trim()
if ($LASTEXITCODE -ne 0 -or $pgDb -notmatch '^[A-Za-z0-9_-]+$') {
    throw "Failed to resolve valid POSTGRES_DB from postgres container."
}

$ts = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$baseName = "nexa_ai_${ts}.dump"
$dumpFile = Join-Path $resolvedBackupDir $baseName
$encFile = "$dumpFile.enc"
$prevKey = $env:NEXA_BACKUP_ENCRYPTION_KEY
$env:NEXA_BACKUP_ENCRYPTION_KEY = $effectiveKey

try {
    cmd /c "docker compose $composePrefix exec -T postgres pg_dump -U `"$pgUser`" -d `"$pgDb`" -Fc > `"$dumpFile`""
    if ($LASTEXITCODE -ne 0) {
        throw "pg_dump exited with code $LASTEXITCODE."
    }
    if ((Get-Item $dumpFile).Length -le 0) {
        throw "pg_dump produced an empty archive: $dumpFile"
    }

    cmd /c "docker compose $composePrefix exec -T postgres pg_restore --list < `"$dumpFile`" > NUL"
    if ($LASTEXITCODE -ne 0) {
        throw "pg_restore --list TOC verification failed."
    }

    $plainHash = (Get-FileHash $dumpFile -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -Path "$dumpFile.sha256" -Value "$plainHash  $baseName" -NoNewline

    docker run --rm -v "${resolvedBackupDir}:/bkp" -e NEXA_BACKUP_ENCRYPTION_KEY $EncryptImage `
        openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt -pass env:NEXA_BACKUP_ENCRYPTION_KEY `
        -in "/bkp/$baseName" -out "/bkp/${baseName}.enc"
    if ($LASTEXITCODE -ne 0) {
        throw "OpenSSL encryption failed."
    }

    $magic = New-Object byte[] 5
    $fs = [System.IO.File]::OpenRead($encFile)
    try {
        $bytesRead = $fs.Read($magic, 0, 5)
    } finally {
        $fs.Dispose()
    }
    if ($bytesRead -lt 5 -or [System.Text.Encoding]::ASCII.GetString($magic, 0, $bytesRead) -eq "PGDMP") {
        throw "Encrypted output header check failed."
    }

    $encHash = (Get-FileHash $encFile -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -Path "$encFile.sha256" -Value "$encHash  ${baseName}.enc" -NoNewline
} finally {
    $env:NEXA_BACKUP_ENCRYPTION_KEY = $prevKey
    if (Test-Path $dumpFile) {
        Remove-Item -Path $dumpFile -Force -ErrorAction SilentlyContinue
    }
}

$cutoff = (Get-Date).AddDays(-$RetentionDays)
$pruned = 0
Get-ChildItem -Path $resolvedBackupDir -File | Where-Object {
    ($_.Name -like "nexa_ai_*.dump.enc*" -or $_.Name -like "nexa_ai_*.dump.sha256") -and $_.LastWriteTime -lt $cutoff
} | ForEach-Object {
    Remove-Item -Path $_.FullName -Force
    $pruned += 1
}

Write-Output "BACKUP_OK file=$encFile enc_sha256=$encHash plain_sha256=$plainHash pruned=$pruned"
