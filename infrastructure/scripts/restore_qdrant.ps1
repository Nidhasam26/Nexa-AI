<#
.SYNOPSIS
Decrypts, verifies mandatory SHA-256 checksums, and restores an encrypted Qdrant collection snapshot.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$EncryptedSnapshotPath,
    [Parameter(Mandatory = $true)]
    [string]$CollectionName,
    [string]$EnvFile = ".env.production",
    [string]$ComposeNetwork = "",
    [string]$QdrantUrl = "http://qdrant:6333",
    [string]$BackendImage = "nexa-ai-backend:prod",
    [string]$EncryptionKey = "",
    [switch]$AllowMissingChecksum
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
if (-not (Test-Path $EncryptedSnapshotPath)) {
    throw "Encrypted snapshot not found: $EncryptedSnapshotPath"
}
if ($CollectionName -notmatch '^[A-Za-z0-9._-]+$') {
    throw "Invalid Qdrant collection name: $CollectionName"
}

$resolvedEnc = (Resolve-Path $EncryptedSnapshotPath).Path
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

Assert-Sha256Match $resolvedEnc $encShaPath "Encrypted snapshot"

$qdrantKey = if (-not [string]::IsNullOrWhiteSpace($env:NEXA_QDRANT_API_KEY)) {
    $env:NEXA_QDRANT_API_KEY
} elseif (Test-Path $EnvFile) {
    $line = Get-Content $EnvFile | Where-Object { $_ -match '^NEXA_QDRANT_API_KEY=' } | Select-Object -First 1
    if ($line) { ($line -split '=', 2)[1].Trim() } else { "" }
} else {
    ""
}

$decName = "qdrant_restore_tmp_$([Guid]::NewGuid().ToString('N').Substring(0,8)).snapshot"
$decFile = Join-Path $backupDir $decName
$prevKey = $env:NEXA_BACKUP_ENCRYPTION_KEY
$prevQKey = $env:NEXA_QDRANT_API_KEY
$env:NEXA_BACKUP_ENCRYPTION_KEY = $effectiveKey
$env:NEXA_QDRANT_API_KEY = $qdrantKey

$pyCode = @'
import os, httpx
url = os.environ["NEXA_QDRANT_URL"].rstrip("/")
col = os.environ["NEXA_QDRANT_COL"]
dec_path = os.environ["NEXA_QDRANT_DEC_PATH"]
key = os.environ.get("NEXA_QDRANT_API_KEY", "").strip()
headers = {"api-key": key} if key else {}
with open(dec_path, "rb") as fh:
    snap_bytes = fh.read()
with httpx.Client(base_url=url, headers=headers, timeout=120.0) as client:
    up = client.post(
        f"/collections/{col}/snapshots/upload?wait=true",
        files={"snapshot": ("restore.snapshot", snap_bytes, "application/octet-stream")},
    )
    up.raise_for_status()
    info = client.get(f"/collections/{col}").json().get("result", {})
    print(f"QDRANT_RESTORE_OK collection={col} points={info.get('points_count')}")
'@
$pyB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($pyCode))

try {
    docker run --rm -v "${backupDir}:/bkp" -e NEXA_BACKUP_ENCRYPTION_KEY $BackendImage `
        openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:NEXA_BACKUP_ENCRYPTION_KEY `
        -in "/bkp/$encName" -out "/bkp/$decName"
    if ($LASTEXITCODE -ne 0) {
        throw "OpenSSL decryption failed."
    }

    Assert-Sha256Match $decFile $plainShaPath "Decrypted snapshot"

    $dockerArgs = @(
        "run", "--rm", "-v", "${backupDir}:/bkp",
        "-e", "NEXA_QDRANT_URL=$QdrantUrl",
        "-e", "NEXA_QDRANT_API_KEY",
        "-e", "NEXA_QDRANT_COL=$CollectionName",
        "-e", "NEXA_QDRANT_DEC_PATH=/bkp/$decName"
    )
    if (-not [string]::IsNullOrWhiteSpace($ComposeNetwork)) {
        $dockerArgs += @("--network", $ComposeNetwork)
    }
    $dockerArgs += @($BackendImage, "python", "-c", "import sys,base64;exec(base64.b64decode(sys.argv[1]).decode())", $pyB64)
    & docker @dockerArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Qdrant snapshot restore failed."
    }
} finally {
    $env:NEXA_BACKUP_ENCRYPTION_KEY = $prevKey
    $env:NEXA_QDRANT_API_KEY = $prevQKey
    if (Test-Path $decFile) {
        Remove-Item -Path $decFile -Force -ErrorAction SilentlyContinue
    }
}
