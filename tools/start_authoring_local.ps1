[CmdletBinding()]
param(
    [ValidatePattern('^cgs-authoring-[a-z0-9-]+$')][string]$Project = 'cgs-authoring-local',
    [ValidateRange(1024,65535)][int]$Port = 8010,
    [ValidatePattern('^10\.251\.\d{1,3}\.0/28$')][string]$EgressSubnet = '10.251.240.0/28',
    [ValidatePattern('^10\.251\.\d{1,3}\.0/28$')][string]$InternalSubnet = '10.251.241.0/28',
    [ValidatePattern('^cgs-authoring:[a-zA-Z0-9_.-]+$')][string]$Image = 'cgs-authoring:development',
    [switch]$Restart,
    [switch]$ReviewOnly
)

# Explicit Compose files and distinct storage avoid the original CGS installation.
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$private = Join-Path $env:LOCALAPPDATA "CGS/authoring/$Project"
$envPath = Join-Path $private 'local.env'
$overridePath = Join-Path $private 'local.yaml'
if (Get-ChildItem Env: | Where-Object { $_.Name -match '^(CGS_|COMPOSE_|DOCKER_HOST$|DOCKER_CONTEXT$)' }) {
    throw 'Use a shell without CGS, Compose or Docker endpoint overrides.'
}
$imageId = docker image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -or !$imageId) { throw 'Build the authoring image first.' }
$base = @('compose','--project-name',$Project,'--project-directory',$repo,'--env-file',$envPath,
    '-f',(Join-Path $repo 'compose.yaml'),'-f',(Join-Path $repo 'compose.authoring.yaml'),'-f',$overridePath)

function Assert-ComposeIdentity {
    $config = docker @base config --format json | ConvertFrom-Json
    if ($LASTEXITCODE -or $config.name -ne $Project -or
        $config.services.api.environment.CGS_DB_NAME -ne 'cgs_authoring' -or
        $config.services.api.environment.CGS_DB_USER -ne 'cgs_authoring_runtime' -or
        $config.services.'authoring-worker'.environment.CGS_DB_USER -ne 'cgs_authoring_runtime' -or
        $config.services.migrate.environment.CGS_DB_USER -ne 'cgs_authoring_migrator' -or
        @($config.services.api.ports).Count -ne 1 -or
        $config.services.api.ports[0].published -ne [string]$Port -or
        $config.services.api.ports[0].host_ip -ne '127.0.0.1' -or
        $config.services.api.image -ne $Image -or
        $config.services.'authoring-worker'.image -ne $Image -or
        !$config.networks.default.internal -or
        $config.volumes.'postgres-data'.name -ne "${Project}_postgres-data" -or
        $config.volumes.'wiki-media'.name -ne "${Project}_wiki-media" -or
        $config.volumes.'authoring-credentials'.name -ne "${Project}_authoring-credentials") {
        throw 'Unexpected project, role, binding, image or storage.'
    }
    foreach ($svc in @('api','db','rule-worker','migrate')) {
        if (@($config.services.$svc.networks.PSObject.Properties.Name).Count -ne 1 -or
            $config.services.$svc.networks.PSObject.Properties.Name -ne 'default') {
            throw "Unexpected network for $svc"
        }
    }
    if (!($config.services.'authoring-worker'.networks.PSObject.Properties.Name -contains 'provider-egress')) {
        throw 'Provider network unavailable.'
    }
}

function Assert-ServiceIdentity([string]$service, [string]$expectedImage, [string[]]$expectedNetworks, [string[]]$expectedMounts) {
    $ids = @(docker @base ps -a -q $service)
    if ($LASTEXITCODE -or $ids.Count -ne 1) { throw "Unexpected container count for $service" }
    $actual = (docker inspect $ids[0] | ConvertFrom-Json)[0]
    $networks = @($actual.NetworkSettings.Networks.PSObject.Properties.Name | Sort-Object)
    $mounts = @($actual.Mounts | ForEach-Object { "$($_.Type):$($_.Name):$($_.Destination)" } | Sort-Object)
    if ($LASTEXITCODE -or $actual.Config.Labels.'com.docker.compose.project' -ne $Project -or
        $actual.Config.Labels.'com.docker.compose.service' -ne $service -or
        $actual.Image -ne $expectedImage -or (($networks -join '|') -ne (($expectedNetworks | Sort-Object) -join '|')) -or
        (($mounts -join '|') -ne (($expectedMounts | Sort-Object) -join '|'))) {
        throw "Actual identity, network or mounts differ for $service"
    }
}

function Assert-ProviderWorkerStopped([switch]$AllowMissing) {
    $ids = @(docker @base ps -a -q authoring-worker)
    if ($LASTEXITCODE -or $ids.Count -gt 1) { throw 'Unable to identify the dedicated authoring worker.' }
    if ($ids.Count -eq 0 -and $AllowMissing) { return }
    if ($ids.Count -ne 1) { throw 'The dedicated authoring worker is missing.' }
    $actual = (docker inspect $ids[0] | ConvertFrom-Json)[0]
    if ($LASTEXITCODE -or $actual.Config.Labels.'com.docker.compose.project' -ne $Project -or
        $actual.Config.Labels.'com.docker.compose.service' -ne 'authoring-worker') {
        throw 'Unable to attest the dedicated authoring worker.'
    }
    if ($actual.State.Running -or $actual.State.Restarting -or $actual.State.Paused -or
        $actual.State.Status -notin @('created','exited')) {
        throw 'Review-only startup requires the dedicated authoring worker to be stopped. Pause active work, let admitted requests finish, then stop that worker before restarting. No services were stopped by this check.'
    }
}

function Start-LocalServices {
    if ($ReviewOnly) {
        Assert-ProviderWorkerStopped -AllowMissing
        docker @base up -d --no-build db migrate api rule-worker
        if ($LASTEXITCODE) { throw 'Review-only service startup failed.' }
        Assert-ProviderWorkerStopped -AllowMissing
        # Compose can create/recreate the exact worker container without
        # executing its command or starting its dependencies.
        docker @base up --no-start --no-deps --no-build authoring-worker
        if ($LASTEXITCODE) { throw 'Review-only worker creation failed.' }
        Assert-ProviderWorkerStopped
    } else {
        if ($Restart) { docker @base up -d --no-build }
        else { docker @base up -d --no-build migrate api rule-worker authoring-worker }
        if ($LASTEXITCODE) { throw 'Authoring startup failed.' }
    }
}

function Assert-RunningServices {
    $configuration = docker @base config --format json | ConvertFrom-Json
    $databaseImage = docker image inspect $configuration.services.db.image --format '{{.Id}}'
    if ($LASTEXITCODE -or !$databaseImage) { throw 'Unable to attest database image.' }
    Assert-ServiceIdentity 'db' $databaseImage @("${Project}_default") @("volume:${Project}_postgres-data:/var/lib/postgresql/data")
    Assert-ServiceIdentity 'api' $imageId @("${Project}_default") @("volume:${Project}_wiki-media:/workspace/backend/media")
    Assert-ServiceIdentity 'rule-worker' $imageId @("${Project}_default") @("volume:${Project}_wiki-media:/workspace/backend/media")
    Assert-ServiceIdentity 'authoring-worker' $imageId @("${Project}_default","${Project}_provider-egress") @("volume:${Project}_authoring-credentials:/private/authoring-credentials")
    if ($ReviewOnly) { Assert-ServiceIdentity 'migrate' $imageId @("${Project}_default") @() }
    $runningServices = @('db','api','rule-worker')
    if (!$ReviewOnly) { $runningServices += 'authoring-worker' }
    foreach ($svc in $runningServices) {
        $serviceId = docker @base ps -a -q $svc
        $state = docker inspect $serviceId --format '{{json .State}}' | ConvertFrom-Json
        if ($LASTEXITCODE -or !$state.Running -or ($svc -eq 'db' -and $state.Health.Status -ne 'healthy')) {
            throw "Service $svc is not ready. Check Compose status."
        }
    }
    $migration = docker @base ps -a -q migrate
    $state = docker inspect $migration --format '{{json .State}}' | ConvertFrom-Json
    if ($LASTEXITCODE -or $state.Running -or $state.ExitCode -ne 0) { throw 'Migration did not finish successfully.' }
    if ($ReviewOnly) { Assert-ProviderWorkerStopped }
}

function Initialize-AuthoringAccounts {
    $secure = Get-Content -LiteralPath (Join-Path $private 'owner.dpapi') | ConvertTo-SecureString
    $password = [PSCredential]::new('cgs-author', $secure).GetNetworkCredential().Password
    # Generated password is hex. Send only through stdin to the isolated service.
    if ($password -notmatch '^[a-f0-9]{32}$') { throw 'Unexpected local account credential.' }
    @"
from django.conf import settings
from django.contrib.auth import get_user_model
from cgs.authoring.models import AuthoringInstallation
assert settings.DATABASES['default']['NAME']=='cgs_authoring'
assert settings.DATABASES['default']['USER']=='cgs_authoring_runtime'
if not get_user_model().objects.filter(username='cgs-author').exists():
    get_user_model().objects.create_user(username='cgs-author',password='$password')
AuthoringInstallation.objects.get_or_create(pk=1)
"@ | docker @base exec -T api python manage.py shell
    if ($LASTEXITCODE) { throw 'Account initialization failed.' }
    docker @base exec -T api python manage.py verify_history_runtime
    if ($LASTEXITCODE) { throw 'Runtime fence verification failed.' }
}

function Confirm-LocalBrowser {
    $url = "http://127.0.0.1:$Port/authoring/"
    $expected = docker @base exec -T api python -c "from pathlib import Path; import hashlib; print(hashlib.sha256(Path('/workspace/frontend/dist/index.html').read_bytes()).hexdigest())"
    if ($LASTEXITCODE -or !$expected) { throw 'Unable to attest the API browser assets.' }
    $fingerprint = docker @base exec -T api python manage.py shell -c "from cgs.authoring.models import AuthoringInstallation; from hashlib import sha256; print(sha256(('CGS installation '+str(AuthoringInstallation.objects.get(pk=1).host_id)).encode()).hexdigest())" | Select-Object -Last 1
    if ($LASTEXITCODE -or $fingerprint -notmatch '^[a-f0-9]{64}$') { throw 'Unable to attest the local installation.' }
    $download = Join-Path $private 'browser-index.html'
    function Test-BrowserIdentity {
        $status = curl.exe --noproxy '*' --max-time 20 --silent --output $download --write-out '%{http_code}' $url
        if ($LASTEXITCODE -ne 0 -or $status -ne '200') { return $false }
        if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected.Trim()) {
            throw 'The browser address serves a different application build.'
        }
        $actual = curl.exe --noproxy '*' --max-time 20 --silent --fail "http://127.0.0.1:$Port/authoring/installation-check"
        if ($LASTEXITCODE) { return $false }
        if ($actual -ne $fingerprint) { throw 'The browser address serves a different installation.' }
        return $true
    }
    if (Test-BrowserIdentity) {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
        Write-Output "Browser port $Port serves the attested API index. Listener PID(s): $($listeners.OwningProcess -join ', ')"
        return
    }
    $relayLog = Join-Path $private 'relay.log'
    $relayError = Join-Path $private 'relay-error.log'
    $script = Join-Path $PSScriptRoot 'authoring-loopback-relay.cjs'
    $relay = Start-Process -FilePath 'node.exe' -ArgumentList @('"' + $script + '"', "${Project}-api-1", "$Port") -WindowStyle Hidden -RedirectStandardOutput $relayLog -RedirectStandardError $relayError -PassThru
    $relay.Id | Set-Content -LiteralPath (Join-Path $private 'relay.pid')
    for ($attempt = 0; $attempt -lt 15; $attempt++) {
        if ($relay.HasExited) { throw 'The local browser relay stopped.' }
        if (Test-BrowserIdentity) {
            Write-Output "Browser relay PID $($relay.Id), port $Port"
            return
        }
        Start-Sleep -Seconds 1
    }
    throw 'The local browser endpoint is unavailable.'
}

function Stop-OwnedBrowserRelay {
    $pidPath = Join-Path $private 'relay.pid'
    if (!(Test-Path -LiteralPath $pidPath)) { return }
    $recorded = (Get-Content -LiteralPath $pidPath -Raw).Trim()
    if ($recorded -notmatch '^\d+$') { throw 'Invalid recorded relay process ID.' }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$recorded"
    if (!$process) { return }
    $script = Join-Path $PSScriptRoot 'authoring-loopback-relay.cjs'
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Where-Object OwningProcess -eq ([int]$recorded))
    if (!$listeners.Count) { return }
    if ($process.Name -ne 'node.exe' -or !$process.CommandLine.Contains($script) -or
        !$process.CommandLine.Contains("${Project}-api-1")) {
        throw 'The recorded listener is not the dedicated authoring relay.'
    }
    Stop-Process -Id ([int]$recorded) -ErrorAction Stop
    Wait-Process -Id ([int]$recorded) -ErrorAction SilentlyContinue -Timeout 10
}

if ($Restart) {
    if (!(Test-Path -LiteralPath $envPath) -or !(Test-Path -LiteralPath $overridePath)) { throw 'Local configuration unavailable.' }
    Assert-ComposeIdentity
    foreach ($volume in @('postgres-data','wiki-media','authoring-credentials')) {
        $actual = docker volume inspect "${Project}_$volume" --format '{{json .Labels}}' | ConvertFrom-Json
        if ($LASTEXITCODE -or $actual.'com.docker.compose.project' -ne $Project -or $actual.'com.docker.compose.volume' -ne $volume) {
            throw "Persistent volume $volume is missing or owned by another installation. Recover its storage before restarting."
        }
    }
    # Reject a running or restarting provider worker before changing the
    # browser relay or starting/recreating any services.
    if ($ReviewOnly) { Assert-ProviderWorkerStopped -AllowMissing }
    Stop-OwnedBrowserRelay
    Start-LocalServices
    Assert-RunningServices
    Initialize-AuthoringAccounts
    Confirm-LocalBrowser
    if ($ReviewOnly) {
        Assert-ProviderWorkerStopped
        Write-Output 'Review-only startup verified. The authoring worker is stopped.'
    }
    docker @base ps -a
    return
}

if (Test-Path -LiteralPath $private) { throw 'Local configuration exists. Use -Restart to reopen it.' }
$containers = @(docker ps -a --filter "label=com.docker.compose.project=$Project" --format '{{.Names}}')
if ($LASTEXITCODE -or $containers.Count) {
    throw 'Project containers already exist.'
}
$volumes = @(docker volume ls --format '{{.Name}}')
if ($LASTEXITCODE -or ($volumes | Where-Object { $_ -in @("${Project}_postgres-data","${Project}_wiki-media","${Project}_authoring-credentials") })) {
    throw 'Project storage already exists.'
}
$networks = @(docker network ls --format '{{.Name}}')
if ($LASTEXITCODE -or ($networks | Where-Object { $_ -in @("${Project}_default","${Project}_provider-egress") })) {
    throw 'Project network already exists.'
}
$postgres = docker image inspect postgres:17 --format '{{range .RepoDigests}}{{println .}}{{end}}' |
    Where-Object { $_ -match '^postgres@sha256:[0-9a-f]{64}$' } | Select-Object -First 1
if (!$postgres -or $LASTEXITCODE) { throw 'A verified local PostgreSQL 17 image is required.' }
New-Item -ItemType Directory -Path $private | Out-Null
$adminPassword = [guid]::NewGuid().ToString('N')
$migratorPassword = [guid]::NewGuid().ToString('N')
$runtimePassword = [guid]::NewGuid().ToString('N')
$testPassword = [guid]::NewGuid().ToString('N')
$ownerPassword = [guid]::NewGuid().ToString('N')
@(
    "CGS_SECRET_KEY=$([guid]::NewGuid().ToString('N'))",
    'CGS_DB_NAME=cgs_authoring','CGS_DB_USER=cgs_authoring_admin',"CGS_DB_PASSWORD=$adminPassword",
    'CGS_MIGRATION_DB_USER=cgs_authoring_migrator',"CGS_MIGRATION_DB_PASSWORD=$migratorPassword",
    'CGS_RUNTIME_DB_USER=cgs_authoring_runtime',"CGS_RUNTIME_DB_PASSWORD=$runtimePassword",
    'CGS_COMPATIBLE_RUNTIME_ROLE=cgs_authoring_runtime','CGS_RETIRED_RUNTIME_ROLES=cgs_authoring_retired',
    'CGS_SYMBOLIC_HISTORY_WRITES=1',"CGS_AUTHORING_PORT=$Port","CGS_AUTHORING_IMAGE=$Image",
    "CGS_AUTHORING_EGRESS_SUBNET=$EgressSubnet"
) | Set-Content -LiteralPath $envPath -Encoding ascii
ConvertTo-SecureString $ownerPassword -AsPlainText -Force | ConvertFrom-SecureString |
    Set-Content -LiteralPath (Join-Path $private 'owner.dpapi')
ConvertTo-SecureString $testPassword -AsPlainText -Force | ConvertFrom-SecureString |
    Set-Content -LiteralPath (Join-Path $private 'test-db.dpapi')
@"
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
  db:
    image: $postgres
  api:
    environment: *w2-writer
  rule-worker:
    environment: *w2-writer
networks:
  default:
    ipam:
      config:
        - subnet: $InternalSubnet
"@ | Set-Content -LiteralPath $overridePath -Encoding ascii
Assert-ComposeIdentity
docker @base up -d --no-build --wait db
if ($LASTEXITCODE) { throw 'Database startup failed.' }
$databaseImage = docker image inspect $postgres --format '{{.Id}}'
if ($LASTEXITCODE) { throw 'Unable to attest database image.' }
Assert-ServiceIdentity 'db' $databaseImage @("${Project}_default") @("volume:${Project}_postgres-data:/var/lib/postgresql/data")
@"
DO `$`$
BEGIN
 IF current_database() <> 'cgs_authoring' OR current_user <> 'cgs_authoring_admin' THEN
    RAISE EXCEPTION 'Wrong local database or role';
 END IF;
END
`$`$;
CREATE ROLE cgs_authoring_migrator LOGIN NOSUPERUSER CREATEROLE CREATEDB PASSWORD '$migratorPassword';
CREATE ROLE cgs_authoring_runtime LOGIN NOSUPERUSER NOINHERIT NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS PASSWORD '$runtimePassword';
CREATE ROLE cgs_authoring_retired NOLOGIN;
CREATE ROLE cgs_authoring_test_admin LOGIN NOSUPERUSER CREATEROLE CREATEDB PASSWORD '$testPassword';
ALTER DATABASE cgs_authoring OWNER TO cgs_authoring_migrator;
ALTER SCHEMA public OWNER TO cgs_authoring_migrator;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE cgs_authoring TO cgs_authoring_runtime;
GRANT USAGE ON SCHEMA public TO cgs_authoring_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE cgs_authoring_migrator IN SCHEMA public GRANT SELECT,INSERT,UPDATE,DELETE ON TABLES TO cgs_authoring_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE cgs_authoring_migrator IN SCHEMA public GRANT USAGE,SELECT ON SEQUENCES TO cgs_authoring_runtime;
"@ | docker @base exec -T db psql -X -v ON_ERROR_STOP=1 -U cgs_authoring_admin -d cgs_authoring
if ($LASTEXITCODE) { throw 'Database role initialization failed.' }
Start-LocalServices
Assert-RunningServices
Initialize-AuthoringAccounts
Confirm-LocalBrowser
if ($ReviewOnly) {
    Assert-ProviderWorkerStopped
    Write-Output 'Review-only startup verified. The authoring worker is stopped.'
}
docker @base ps -a
if ($LASTEXITCODE) { throw 'Status check failed.' }
Write-Output "CGS authoring: http://127.0.0.1:$Port/"
Write-Output "Private configuration: $private"
