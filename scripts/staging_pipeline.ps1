param(
    [Parameter(Mandatory=$true)]
    [ValidateSet('preflight','up-db','restore','verify','migrate','dry-run','apply','reconcile','test','up','smoke')]
    [string]$Action,
    [string]$BackupFile = '',
    [string]$Confirmation = ''
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Compose = Join-Path $Root 'deploy/staging/compose.yml'
$EnvFile = Join-Path $Root 'deploy/staging/.env.staging'
if (-not (Test-Path -LiteralPath $EnvFile)) { throw "Falta $EnvFile; copiar .env.example y cambiar secretos" }
$dc = @('compose','--env-file',$EnvFile,'-f',$Compose)

switch ($Action) {
    'preflight' { docker @dc config --quiet }
    'up-db' { docker @dc up -d postgres }
    'restore' {
        if (-not $BackupFile -or $BackupFile -notmatch '^[A-Za-z0-9_.-]+$') { throw 'BackupFile debe ser solo un nombre dentro de /backups' }
        docker @dc exec -T postgres pg_restore --list "/backups/$BackupFile" | Out-Null
        docker @dc exec -T postgres sh -c 'test "$(psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname=''public''")" = "0"'
        docker @dc exec -T postgres sh -c "pg_restore --exit-on-error --no-owner --no-privileges -U `$POSTGRES_USER -d `$POSTGRES_DB /backups/$BackupFile"
    }
    'verify' { docker @dc run --rm backend python scripts/analytics_staging_audit.py --output evidence/staging-audit.json }
    'migrate' { docker @dc run --rm backend python -c 'from api.db import run_migrations; run_migrations()' }
    'dry-run' { docker @dc run --rm backend python scripts/analytics_backfill.py --raw-dir data/raw }
    'apply' {
        if ($Confirmation -ne 'APLICAR_SOLO_EN_STAGING') { throw 'Se exige -Confirmation APLICAR_SOLO_EN_STAGING' }
        docker @dc run --rm backend python scripts/analytics_backfill.py --raw-dir data/raw --apply
    }
    'reconcile' { docker @dc run --rm backend python scripts/analytics_reconcile.py --raw-dir data/raw --output evidence/reconciliation.json }
    'test' { docker @dc run --rm backend python -m unittest discover -s tests -v }
    'up' { docker @dc up -d --build }
    'smoke' {
        docker @dc exec -T backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/health').read().decode())"
        docker @dc exec -T backend python scripts/analytics_api_smoke.py
        Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:55173/" | Select-Object StatusCode
    }
}
