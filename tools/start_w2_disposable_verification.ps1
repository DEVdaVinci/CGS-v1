[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$ProductCommit,
    [Parameter(Mandatory)][string]$ArchiveDirectory,
    [Parameter(Mandatory)][string]$Image,
    [ValidateRange(1024,65535)][int]$Port = 8105,
    [ValidatePattern('^[0-9a-f]{12}$')][string]$RunId = ([guid]::NewGuid().ToString('N').Substring(0, 12)),
    [ValidatePattern('^postgres@sha256:[0-9a-f]{64}$')][string]$PostgresImage
)

$ErrorActionPreference = 'Stop'
$archiveRoot = (Resolve-Path -LiteralPath $ArchiveDirectory).Path
$short = $ProductCommit.Substring(0, 7)
$project = "cgs-w2-lab-$short-$RunId"
$network = "$($project)_default"
$databaseVolume = "$($project)_postgres-data"
$mediaVolume = "$($project)_wiki-media"
# Compose prioritizes host variables over the generated environment file.
if (Get-ChildItem Env: | Where-Object { $_.Name -match '^(CGS_|COMPOSE_|DOCKER_HOST$|DOCKER_CONTEXT$)' }) {
    throw 'Run this lab in a shell without CGS, Compose, or Docker endpoint overrides'
}
if (!$PostgresImage) {
    $PostgresImage = docker image inspect postgres:17 --format '{{range .RepoDigests}}{{println .}}{{end}}' |
        Where-Object { $_ -match '^postgres@sha256:[0-9a-f]{64}$' } | Select-Object -First 1
    if ($LASTEXITCODE -or !$PostgresImage) { throw 'Pin a local Postgres image with -PostgresImage' }
}
foreach ($localPath in @('.git', '.env', 'backend/media', 'frontend/node_modules', 'frontend/dist', 'frontend/test-results')) {
    if (Test-Path -LiteralPath (Join-Path $archiveRoot $localPath)) {
        throw "Use a clean product archive without $localPath"
    }
}
$db='cgs_w2_clean'
$admin='cgs_w2_clean_admin'
$migrator='cgs_w2_clean_migrator'
$runtime='cgs_w2_clean_runtime'
$retired='cgs_w2_clean_legacy'
$fixture='cgs_w2_clean_fixture'
$testAdmin='cgs_w2_clean_test_admin'
$private=Join-Path $env:TEMP "${project}-config"
if(Test-Path -LiteralPath $private){throw 'Use the existing clean fixture configuration for recovery, or a new project'}
$containers = @(docker ps -a --filter "label=com.docker.compose.project=$project" --format '{{.Names}}')
if ($LASTEXITCODE -or $containers.Count) { throw 'Expected a new Compose project' }
$networks = @(docker network ls --format '{{.Name}}')
if ($LASTEXITCODE -or $networks -contains $network) { throw 'Expected a new lab network' }
$volumes = @(docker volume ls --format '{{.Name}}')
if ($LASTEXITCODE -or $volumes -contains $databaseVolume -or $volumes -contains $mediaVolume) {
    throw 'Expected new database and media volumes'
}
$verified=(docker image inspect $image --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
if($LASTEXITCODE -or $verified -ne $ProductCommit){throw 'Verify clean product image'}
New-Item -ItemType Directory -Path $private | Out-Null
$adminPassword=[guid]::NewGuid().ToString('N')
$migratorPassword=[guid]::NewGuid().ToString('N')
$runtimePassword=[guid]::NewGuid().ToString('N')
$accountPassword=[guid]::NewGuid().ToString('N')
$fixturePassword=[guid]::NewGuid().ToString('N')
$testAdminPassword=[guid]::NewGuid().ToString('N')
ConvertTo-SecureString $testAdminPassword -AsPlainText -Force | ConvertFrom-SecureString |
    Set-Content -LiteralPath (Join-Path $private 'test-admin-db.dpapi')
$envPath=Join-Path $private 'fixture.env'
@(
 "CGS_SECRET_KEY=$([guid]::NewGuid().ToString('N'))",
 "CGS_DB_NAME=$db","CGS_DB_USER=$admin","CGS_DB_PASSWORD=$adminPassword",
 "CGS_MIGRATION_DB_USER=$migrator","CGS_MIGRATION_DB_PASSWORD=$migratorPassword",
 "CGS_RUNTIME_DB_USER=$runtime","CGS_RUNTIME_DB_PASSWORD=$runtimePassword",
 "CGS_COMPATIBLE_RUNTIME_ROLE=$runtime","CGS_RETIRED_RUNTIME_ROLES=$retired",
 'CGS_SYMBOLIC_HISTORY_WRITES=1'
) | Set-Content -LiteralPath $envPath -Encoding ascii
$fixturePasswordFile=Join-Path $private 'fixture-account.dpapi'
ConvertTo-SecureString $accountPassword -AsPlainText -Force | ConvertFrom-SecureString | Set-Content -LiteralPath $fixturePasswordFile
$overridePath=Join-Path $private 'verification.yaml'
@"
x-verification-image: &verification-image
  image: $image
x-w2-writer: &w2-writer
  CGS_SCOPED_AUTHORITY_WRITES: "1"
  CGS_AUTHORITY_RUNTIME_EPOCH: author-knowledge-v24
  CGS_AUTHORITY_ENACTMENT_WRITES: "1"
  CGS_AUTHORITY_KNOWLEDGE_WRITES: "1"
  CGS_PROPERTY_POLICY_WRITES: "1"
  CGS_WORLD_LAW_WRITES: "1"
  CGS_CONTINUITY_WRITES: "1"
  CGS_RESPONSE_MODEL_WRITES: "1"
  CGS_MODIFIER_SUPPORT_WRITES: "1"
  CGS_POSITION_WRITES: "1"
  CGS_SIGNAL_WRITES: "1"
networks:
  default:
    internal: true
services:
  db:
    image: $PostgresImage
  migrate:
    <<: *verification-image
  api:
    <<: *verification-image
    ports: !override ["127.0.0.1:${Port}:8000"]
    environment: *w2-writer
  rule-worker:
    <<: *verification-image
    environment: *w2-writer
"@ | Set-Content -LiteralPath $overridePath -Encoding ascii
$base=@('compose','--project-name',$project,'--project-directory',$archiveRoot,'--env-file',$envPath,'-f',(Join-Path $archiveRoot 'compose.yaml'),'-f',$overridePath)
$checked=(docker @base config --format json | ConvertFrom-Json)
if($LASTEXITCODE -or $checked.name -ne $project -or $checked.services.api.environment.CGS_DB_NAME -ne $db -or
  $checked.services.api.environment.CGS_DB_USER -ne $runtime -or $checked.services.migrate.environment.CGS_DB_USER -ne $migrator -or
  $checked.services.db.environment.POSTGRES_USER -ne $admin -or @($checked.services.api.ports).Count -ne 1 -or
  $checked.services.api.ports[0].published -ne [string]$Port -or
  $checked.services.api.ports[0].host_ip -ne '127.0.0.1' -or
  $checked.services.'rule-worker'.environment.CGS_DB_USER -ne $runtime -or
  $checked.services.db.image -ne $PostgresImage -or
  $checked.networks.default.name -ne $network -or !$checked.networks.default.internal -or
  $checked.volumes.'postgres-data'.name -ne $databaseVolume -or
  $checked.volumes.'wiki-media'.name -ne $mediaVolume) { throw 'Wrong lab, roles, or port' }
foreach ($service in $checked.services.psobject.Properties) {
    $serviceNetwork = @($service.Value.networks.psobject.Properties.Name)
    if ($serviceNetwork.Count -ne 1 -or $serviceNetwork[0] -ne 'default') { throw 'Unexpected lab network' }
    $expectedMount = switch ($service.Name) {
        db { @('postgres-data', '/var/lib/postgresql/data') }
        { $_ -in 'api', 'rule-worker' } { @('wiki-media', '/workspace/backend/media') }
    }
    $mounts = @($service.Value.volumes | Where-Object { $null -ne $_ })
    if (!$expectedMount) {
        if ($mounts.Count) { throw 'Unexpected mounted lab service' }
    } elseif ($mounts.Count -ne 1 -or $mounts[0].type -ne 'volume' -or
        $mounts[0].source -ne $expectedMount[0] -or $mounts[0].target -ne $expectedMount[1]) {
        throw 'Unexpected lab storage'
    }
}
$verifiedImageId = docker image inspect $image --format '{{.Id}}'
if ($LASTEXITCODE -or !$verifiedImageId) { throw 'Missing verified product image ID' }
$verifiedDatabaseImageId = docker image inspect $PostgresImage --format '{{.Id}}'
if ($LASTEXITCODE -or !$verifiedDatabaseImageId) { throw 'Missing verified database image ID' }

function Assert-LabService($name, $imageId, $volumeName, $destination) {
    $ids = @(docker @base ps -a -q $name)
    if ($LASTEXITCODE -or $ids.Count -ne 1) { throw "Expected exactly one lab container for $name" }
    $raw = docker inspect $ids[0]
    if ($LASTEXITCODE) { throw "Unable to attest lab container $name" }
    $actual = ($raw | ConvertFrom-Json)[0]
    $actualNetworks = @($actual.NetworkSettings.Networks.psobject.Properties.Name)
    $actualMounts = @($actual.Mounts | Where-Object { $null -ne $_ })
    if ($actual.Config.Labels.'com.docker.compose.project' -ne $project -or
        $actual.Image -ne $imageId -or $actualNetworks.Count -ne 1 -or $actualNetworks[0] -ne $network -or
        $actualMounts.Count -ne 1 -or $actualMounts[0].Type -ne 'volume' -or
        $actualMounts[0].Name -ne $volumeName -or $actualMounts[0].Destination -ne $destination) {
        throw "Actual lab container identity, network, or storage mismatch for $name"
    }
}

$watch=[Diagnostics.Stopwatch]::StartNew()
docker @base up -d --wait --no-build db
if($LASTEXITCODE){throw 'Clean database startup failed'}
Assert-LabService db $verifiedDatabaseImageId $databaseVolume '/var/lib/postgresql/data'
@"
DO `$`$
BEGIN
 IF current_database() <> '$db' OR current_user <> '$admin' THEN RAISE EXCEPTION 'Wrong disposable database or administrator'; END IF;
END
`$`$;
CREATE ROLE $migrator LOGIN NOSUPERUSER CREATEROLE CREATEDB PASSWORD '$migratorPassword';
CREATE ROLE $runtime LOGIN NOSUPERUSER NOINHERIT NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS PASSWORD '$runtimePassword';
CREATE ROLE $retired NOLOGIN;
CREATE ROLE $fixture LOGIN NOSUPERUSER INHERIT NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS PASSWORD '$fixturePassword';
CREATE ROLE $testAdmin LOGIN NOSUPERUSER CREATEROLE CREATEDB NOREPLICATION NOBYPASSRLS PASSWORD '$testAdminPassword';
GRANT $runtime TO $fixture;
ALTER DATABASE $db OWNER TO $migrator;
ALTER SCHEMA public OWNER TO $migrator;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE $db TO $runtime;
GRANT USAGE ON SCHEMA public TO $runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE $migrator IN SCHEMA public GRANT SELECT,INSERT,UPDATE,DELETE ON TABLES TO $runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE $migrator IN SCHEMA public GRANT USAGE,SELECT ON SEQUENCES TO $runtime;
"@ | docker @base exec -T db psql -X -v ON_ERROR_STOP=1 -U $admin -d $db
if($LASTEXITCODE){throw 'Clean roles failed'}
docker @base up -d --no-build migrate api rule-worker
if($LASTEXITCODE){throw 'Clean services failed'}
Assert-LabService api $verifiedImageId $mediaVolume '/workspace/backend/media'
Assert-LabService rule-worker $verifiedImageId $mediaVolume '/workspace/backend/media'
@"
from django.conf import settings
from django.contrib.auth import get_user_model
assert settings.DATABASES['default']['NAME']=='cgs_w2_clean'
assert settings.DATABASES['default']['USER']=='cgs_w2_clean_fixture'
for username in ('w2-clean-owner', 'e2e-owner', 'e2e-other'):
    get_user_model().objects.create_user(username=username, password='$accountPassword')
"@ | docker @base exec -T -e "CGS_DB_USER=$fixture" -e "CGS_DB_PASSWORD=$fixturePassword" api python manage.py shell
if($LASTEXITCODE){throw 'Clean account failed'}
docker @base exec -T api python manage.py verify_history_runtime
if($LASTEXITCODE){throw 'Clean runtime fence failed'}
docker @base exec -T api python manage.py check
if($LASTEXITCODE){throw 'Clean Django checks failed'}
docker @base ps -a
if ($LASTEXITCODE) { throw 'Lab status check failed' }
'LAB_PROJECT='+$project
'LAB_CONFIG_DIRECTORY='+$private
'LAB_DATABASE_IMAGE='+$PostgresImage
'HOST_SECONDS='+$watch.Elapsed.TotalSeconds.ToString('F3')
