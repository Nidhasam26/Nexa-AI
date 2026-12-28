<#
.SYNOPSIS
Creates API-key authenticated, encrypted Qdrant collection snapshots over the internal network.
#>
[CmdletBinding()]
param(
    [string]$EnvFile = ".env.production",
    [string]$ComposeNetwork = "",
    [string]$QdrantUrl = "http://qdrant:6333",
    [string]$BackupDir = "C:\backups\nexa-ai\qdrant",
    [int]$RetentionDays = 14,
    [string]$BackendImage = "nexa-ai-backend:prod",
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

$pyCode = @'
import os, json, hashlib, subprocess, httpx

url = os.environ["NEXA_QDRANT_URL"].rstrip("/")
key = os.environ.get("NEXA_QDRANT_API_KEY", "").strip()
headers = {"api-key": key} if key else {}

with httpx.Client(base_url=url, headers=headers, timeout=120.0) as client:
    cols_r = client.get("/collections")
    cols_r.raise_for_status()
    cols = [c["name"] for c in cols_r.json().get("result", {}).get("collections", [])]
    exported = []
    for col in cols:
        snap_r = client.post(f"/collections/{col}/snapshots")
        snap_r.raise_for_status()
        snap_name = snap_r.json()["result"]["name"]
        base_name = f"{col}__{snap_name}"
        raw_path = f"/bkp/{base_name}"
        enc_path = f"{raw_path}.enc"
        try:
            sha_plain = hashlib.sha256()
            with client.stream("GET", f"/collections/{col}/snapshots/{snap_name}") as dl_r:
                dl_r.raise_for_status()
                with open(raw_path, "wb") as fh:
                    for chunk in dl_r.iter_bytes(chunk_size=65536):
                        if chunk:
                            fh.write(chunk)
                            sha_plain.update(chunk)
            with open(f"{raw_path}.sha256", "w", encoding="ascii") as sh:
                sh.write(f"{sha_plain.hexdigest()}  {base_name}")
            subprocess.run(
                [
                    "openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "600000",
                    "-salt", "-pass", "env:NEXA_BACKUP_ENCRYPTION_KEY",
                    "-in", raw_path, "-out", enc_path,
                ],
                check=True,
            )
            sha_enc = hashlib.sha256()
            with open(enc_path, "rb") as efh:
                for block in iter(lambda: efh.read(65536), b""):
                    sha_enc.update(block)
            enc_hex = sha_enc.hexdigest()
            with open(f"{enc_path}.sha256", "w", encoding="ascii") as esh:
                esh.write(f"{enc_hex}  {base_name}.enc")
            exported.append({"collection": col, "snapshot": snap_name, "enc_sha256": enc_hex})
        finally:
            if os.path.exists(raw_path):
                os.remove(raw_path)
            client.delete(f"/collections/{col}/snapshots/{snap_name}")
    print("QDRANT_BACKUP_OK=" + json.dumps(exported))
'@

$pyB64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($pyCode))

$qdrantKey = if (-not [string]::IsNullOrWhiteSpace($env:NEXA_QDRANT_API_KEY)) {
    $env:NEXA_QDRANT_API_KEY
} elseif (Test-Path $EnvFile) {
    $line = Get-Content $EnvFile | Where-Object { $_ -match '^NEXA_QDRANT_API_KEY=' } | Select-Object -First 1
    if ($line) { ($line -split '=', 2)[1].Trim() } else { "" }
} else {
    ""
}

$prevKey = $env:NEXA_BACKUP_ENCRYPTION_KEY
$prevQKey = $env:NEXA_QDRANT_API_KEY
$env:NEXA_BACKUP_ENCRYPTION_KEY = $effectiveKey
$env:NEXA_QDRANT_API_KEY = $qdrantKey
try {
    $dockerArgs = @("run", "--rm", "-v", "${resolvedBackupDir}:/bkp", "-e", "NEXA_QDRANT_URL=$QdrantUrl", "-e", "NEXA_QDRANT_API_KEY", "-e", "NEXA_BACKUP_ENCRYPTION_KEY")
    if (-not [string]::IsNullOrWhiteSpace($ComposeNetwork)) {
        $dockerArgs += @("--network", $ComposeNetwork)
    }
    $dockerArgs += @($BackendImage, "python", "-c", "import sys,base64;exec(base64.b64decode(sys.argv[1]).decode())", $pyB64)
    & docker @dockerArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Qdrant snapshot backup failed."
    }
} finally {
    $env:NEXA_BACKUP_ENCRYPTION_KEY = $prevKey
    $env:NEXA_QDRANT_API_KEY = $prevQKey
}

$cutoff = (Get-Date).AddDays(-$RetentionDays)
Get-ChildItem -Path $resolvedBackupDir -File | Where-Object {
    ($_.Name -like "*.snapshot.enc*" -or $_.Name -like "*.snapshot.sha256") -and $_.LastWriteTime -lt $cutoff
} | Remove-Item -Force
