[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$ProductCommit,
    [Parameter(Mandatory)][string]$ArchiveDirectory,
    [Parameter(Mandatory)][string]$Image,
    [ValidateRange(1024,65535)][int]$Port = 8105
)

$ErrorActionPreference = 'Stop'
$archiveRoot = (Resolve-Path -LiteralPath $ArchiveDirectory).Path
$short = $ProductCommit.Substring(0, 7)
$project = "cgs-w2-release-$short"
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
$private=Join-Path $env:TEMP "${project}-config"
if(Test-Path -LiteralPath $private){throw 'Use the existing clean fixture configuration for recovery, or a new project'}
if(docker ps -a --filter "label=com.docker.compose.project=$project" --format '{{.Names}}'){throw 'Expected a new Compose project'}
$verified=(docker image inspect $image --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
if($LASTEXITCODE -or $verified -ne $ProductCommit){throw 'Verify clean product image'}
New-Item -ItemType Directory -Path $private | Out-Null
$adminPassword=[guid]::NewGuid().ToString('N')
$migratorPassword=[guid]::NewGuid().ToString('N')
$runtimePassword=[guid]::NewGuid().ToString('N')
$accountPassword=[guid]::NewGuid().ToString('N')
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
services:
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
  $checked.services.api.ports[0].published -ne [string]$Port){throw 'Wrong clean project, roles or port'}
$watch=[Diagnostics.Stopwatch]::StartNew()
docker @base up -d --wait --no-build db
if($LASTEXITCODE){throw 'Clean database startup failed'}
@"
DO `$`$
BEGIN
 IF current_database() <> '$db' OR current_user <> '$admin' THEN RAISE EXCEPTION 'Wrong disposable database or administrator'; END IF;
END
`$`$;
CREATE ROLE $migrator LOGIN NOSUPERUSER CREATEROLE CREATEDB PASSWORD '$migratorPassword';
CREATE ROLE $runtime LOGIN NOSUPERUSER NOINHERIT NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS PASSWORD '$runtimePassword';
CREATE ROLE $retired NOLOGIN;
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
@"
from django.conf import settings
from django.contrib.auth import get_user_model
assert settings.DATABASES['default']['NAME']=='cgs_w2_clean'
assert settings.DATABASES['default']['USER']=='cgs_w2_clean_runtime'
get_user_model().objects.create_user(username='w2-clean-owner',password='$accountPassword')
"@ | docker @base exec -T api python manage.py shell
if($LASTEXITCODE){throw 'Clean account failed'}
docker @base exec -T api python manage.py verify_history_runtime
if($LASTEXITCODE){throw 'Clean runtime fence failed'}
docker @base exec -T api python manage.py check
if($LASTEXITCODE){throw 'Clean Django checks failed'}
docker @base ps -a
'HOST_SECONDS='+$watch.Elapsed.TotalSeconds.ToString('F3')
