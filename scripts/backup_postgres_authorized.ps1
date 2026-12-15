param(
    [Parameter(Mandatory=$true)][string]$OutputFile,
    [switch]$Authorized
)
$ErrorActionPreference = 'Stop'
if (-not $Authorized) { throw 'Requiere -Authorized después de autorización explícita de la administradora' }
foreach ($name in @('PGHOST','PGPORT','PGDATABASE','PGUSER','PGPASSFILE')) {
    if (-not [Environment]::GetEnvironmentVariable($name)) { throw "Falta la variable $name" }
}
if (-not (Test-Path -LiteralPath $env:PGPASSFILE)) { throw 'PGPASSFILE no existe' }
$resolved = [IO.Path]::GetFullPath($OutputFile)
if ([IO.Path]::GetExtension($resolved) -ne '.dump') { throw 'OutputFile debe terminar en .dump' }

Write-Host 'Versión PostgreSQL del origen:'
psql --no-password --tuples-only --no-align --command 'SHOW server_version;'
pg_dump --no-password --format=custom --no-owner --no-acl --file $resolved
pg_restore --list $resolved | Out-Null
$hash = Get-FileHash -Algorithm SHA256 -LiteralPath $resolved
Write-Host "Backup verificado: $resolved"
Write-Host "SHA256: $($hash.Hash)"
