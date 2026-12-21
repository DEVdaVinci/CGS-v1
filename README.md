# CGS v1

## Open CGS with Docker Compose

Start Docker Desktop and open PowerShell in this repository. If you already set up the backend, use your existing .env file and Django account.

```powershell
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item .env.example .env }
docker compose up --build -d
```

On a fresh database, create a Django account once.

```powershell
docker compose exec api python manage.py createsuperuser
```

Open [CGS](http://127.0.0.1:8000/), sign in, and select **Create world**. Open the world and select **Open Wiki**. Start from the overview or use the sidebar to reach **Characters**, **Places**, **Items**, **Vehicles**, **Maps**, or **Timeline**. On a narrow screen, open **Menu**.

In **Build**, use **Search this world** to find an article by name. Use the section's creation button or **New entry**. Open **History** to inspect dated facts and events, choose a time or preview a character's knowledge. Catalog links open **Overview**. Links from a dated event or fact open the applicable history. On **Timeline**, use **Filter events by time** to narrow the event list and **State and viewpoint** to choose the time for a character preview.

In **Maps → New map**, enter a name and choose a PNG or JPEG. Open the map and select **Add pin**. Click the image to set the position or enter percentages, and optionally choose a **Linked place**. Select a saved pin to open its Place, edit it, or remove it. For a map reference already in the Wiki, open it and select **Attach map image**. The original locator is available in **History**. For a measured room plan, open its Place, choose a date in History, and use **Place layout**.

The world page also offers **Edit draft** for the dungeon draft.

1. In **Entries**, create places, roles, characters, and items and link the related records.
2. In **Layout & facts**, stage room bounds, points, paths, and facts. Select **Save layout and facts** to save the group. A secret path and its revealing fact can go in the same group.
3. In **Rules**, configure action and progression rules. Return to **Entries** to grant those rules and set character behavior.
4. In **Starting state**, place characters and items, set stats and initial knowledge, and save the encounter.

Use **Previous revision** to review an earlier snapshot. Use [Django admin](http://127.0.0.1:8000/admin/) to manage accounts.

The Compose setup is for local development. It builds the browser app, starts PostgreSQL, and applies migrations before starting Django. Run `docker compose ps -a` to check startup. Expect `api` to be running, `db` to be healthy, and `migrate` to have exited with code 0. Run `docker compose down` to stop the services and retain the database and uploaded-map volumes.

### Starting an upgraded W2 installation

Use the same Compose command from this directory. Keep the machine-local `compose.override.yaml`, its referenced credential files and the original `.env` with the installation. The override selects separate logins for migrations and the API. The worker shares the API's restricted role. A previous binary using the retired login cannot write newer Wiki history. Keep these files private and include them in protected recovery backups.

After restarting, check that `rule-worker` is running and run `docker compose exec api python manage.py verify_history_runtime`. Expect the compatible role and zero retired sessions. If the override or credentials are missing, recover them before starting services. Using only the base Compose file would select the retired login. Existing worlds keep conservative checking until an author rebuilds their indexes from **Build → Definitions → Rule checking**.

## Local automatic authoring

The Windows authoring launcher creates a dedicated persistent CGS installation with an isolated PostgreSQL database, Wiki media volume, and provider credential volume. Start Docker Desktop, then run the following from the repository in PowerShell.

```powershell
docker build -f backend/Dockerfile -t cgs-authoring:development .
& .\tools\start_authoring_local.ps1
```

Open [Automatic authoring](http://127.0.0.1:8010/authoring/). The launcher creates a local `cgs-author` account. Retrieve its generated password securely for sign-in through PowerShell on the machine and Windows account that created the installation.

```powershell
$config = Join-Path $env:LOCALAPPDATA 'CGS/authoring/cgs-authoring-local'
$secure = Get-Content -LiteralPath (Join-Path $config 'owner.dpapi') | ConvertTo-SecureString
$credential = [PSCredential]::new('cgs-author', $secure)
$credential.GetNetworkCredential().Password | Set-Clipboard
```

Paste the password into the local CGS sign-in form, then clear the clipboard. The dedicated machine-local configuration and Docker volumes should be included in protected recovery planning. Keep account credentials separate from project data exports.

Select **Continue with ChatGPT** to connect an account through the official sign-in flow. A supported plan with the app usage permission is required for analysis. Review the provider's [usage settings](https://chatgpt.com/settings/usage) and confirm the app credit controls in CGS before sending any material. Refresh the model list after connecting if needed. CGS displays source selection and optional project context before submission. You can create and edit material manually with no connected account.

Create an authoring session in the personal inbox or a world. Add a UTF-8 text file or paste a transcript and add any background or clarification sources. Choose the source set and interpretation method. After a first analysis, you can explicitly reuse grounded readings of identical source regions with the same model and method when compatible with the current interpretation contract. The analysis can also retain a compatible earlier candidate inventory when its selected source history and permitted project context remain valid. Changes are mapped to affected evidence and dependencies, with broader mapping when their scope is uncertain or extensive. Coverage, audit selection, mapping scope and recorded usage are shown in Review. Review the grounded proposals, classifications, typed attributes and links, then save your approved selection into the authoring draft. Saved material can be searched and corrected with revision history, including without a connected model. A separate publication review shows the supported mapping into the existing Wiki. Unmapped material remains accessible in the authoring project.

When comparing against saved material or the Wiki, choose individual context records if the task has a narrower scope. Read-only references can support identity and relationship reasoning while their exact draft and canonical identities are protected from proposed changes. Editable saved material needs its selected linked records to preserve existing references. Rejected unsaved proposals from sources outside the current selection are excluded from comparison.

The local synthesis transport is pinned when an analysis is submitted. The default `standard` uses ordinary compact mapping requests. The optional local `CGS_AUTHORING_SYNTHESIS_TRANSPORT=schema` or `packed` settings and the explicit experimental packed analysis choice use factored response schemas or a reversible compact mapping representation. Source reading and exact evidence validation retain their ordinary contracts. The decoded representation has offline equivalence tests. Equivalent live interpretation quality and actual token savings remain to be qualified before changing the default. Standard checkpoint recovery retains its existing behavior. A separate experimental Packed recovery is available through the checkpoint recovery API for the latest author-paused, budgeted `packed-v1` checkpoint with exact pending-request and independently verified structural-root fingerprints. It starts paused, preserves the original checkpoint and shared budget lineage, and permits at most one bounded mapping partition and one independent reconciliation after explicit resume. Invalid or oversized requests remain held without automatic retries or broader remapping.

For disposable qualification, `CGS_AUTHORING_EXPERIMENTAL_OPTIMIZATIONS_ENABLED=1` exposes an additional opt-in under Packed transport. It pins a choice of two or three concurrent independent requests, support-aware batching, compact support updates, scoped repair, typed graph checks and grounded open questions to that analysis. Concurrent source reads share the cumulative admission controls and fall back to serial processing when a full wave cannot be admitted. Structural checks identify invalid links for bounded review without inventing replacement meanings. Submission requires a current preview and positive cumulative token budget. Changing the pinned optimizations can require fresh mapping even when source readings remain eligible for reuse. This profile is disabled by default and has not established full-session live equivalence or processing-time savings.

A separate opt-in within that profile uses compact source responses for extraction and independent audit. Every source cell preserves the exact original characters. New compact runs use complete exact quotations, optionally labelled by the starting cell, while earlier boundary-fragment requests retain their original pinned protocol. Decoded readings retain the ordinary typed content and evidence schema. Each compact protocol has its own source interpretation basis, so previous ordinary or differently encoded requests do not count as equivalent compact readings. Source rereads continue using the established contextual response format. This transport requires live qualification before broad use.

An ordinary mapping opt-in groups related extraction and independent audit readings together before the first sequential mapping pass. Each partition continues to use the verified earlier candidate inventory so it can augment or revise existing provisional identities. The ordered batch scope is persisted, and later targeted repairs retain their ordinary scope rules. The option requires the experimental Packed profile and live qualification.

Unassigned authoring without selected saved context can also explicitly opt in to experimental parallel mapping of grouped source readings. Related extraction and audit evidence is grouped where the batch limit permits. Every grounded reading must support one or more typed drafts or have an explicit open disposition. Independent mapping batches share the run's cumulative budget and chosen concurrency limit. A separate global reconciliation reviews cross-batch links, identities, context requests and unresolved meanings. Earlier experimental protocols remain pinned on existing runs. The ordinary proposal review and saving controls continue to apply. Full-session live equivalence and performance remain to be qualified.

If the response to an authoring write is interrupted, reopen the session and inspect the recovered request receipt. Retrying the identical form reuses the recorded request identity. The browser retains the pending key, path and payload digest; the original text stays with the form and saved source. A write requiring retry identity is held if the browser cannot preserve that identity across reloads. For publication requiring background Wiki validation, the Saved tab displays the exact pending receipt, progress and cancellation. The draft remains private until canonical activation and independent readback succeed. Larger linked publications that need multiple queued writer commands remain held for explicit review.

Saved notes can be developed into typed draft records while preserving their original evidence and note revision. Reused personal material can be compared with its pinned upstream revision and current upstream and local values. Published Wiki articles and timeline occurrences can lead back to an authorized saved record, its historical decision and original passages. The world Saved tab also supports reviewed import of eligible public legacy scenario places, items, roles and compatible links; held or unmapped values remain in the original scenario revision, and reimporting an unchanged snapshot preserves local edits.

The provider worker processes one independently grounded source operation at a time by default. The optional private local configuration setting `CGS_AUTHORING_SOURCE_WORKERS` accepts 1–4 independent source operations per run, subject to account capability and allowance. Only change this setting when no analysis is queued or running, then reopen the dedicated installation. A plan-limit response pauses additional queued work on that connection. Check account usage settings before resuming; no paid fallback is selected automatically.

Use **Pause after current work** to finish admitted operations and retain their completed checkpoints before stopping further dispatch. Resume when ready to continue. Analysis may also pause before a substantial full remapping of previously interpreted material. Review the exact planned scope, reason and estimated usage, then resume the retained plan if further reconsideration is warranted. Unresolved context questions remain available in the coverage report.

An optional **Token budget** provides a cumulative admission limit for an analysis and its checkpoint recoveries. Submission preflights the first request when its shape is already known. Every inference reserves a conservative input estimate and an explicit output-token cap before sending the request. Concurrent source operations share the same durable budget. Provider-reported usage replaces the reservation, including unsuccessful structured outputs. Interrupted attempts with unknown usage retain the conservative charge and require explicit review, as does unexpectedly high reported usage. The budget panel shows the limit, charges, active reservations, remaining tokens and any pending reservation estimate. A reservation can exceed the final provider charge; provider-reported usage remains authoritative. A paused analysis can retain completed work, acknowledge accounted usage within the existing ceiling when sufficient, or explicitly approve a higher cumulative limit. Select Resume separately once the recovery chain is inactive. Leaving the optional budget blank preserves the established unbudgeted workflow and connected-plan controls.

In a completed analysis, select **Check relationship structure** in Review to check the current pending proposals against the saved draft. The panel identifies root relationship issues, dependent holds, structurally admissible proposals and their original source evidence. Open a root proposal to make an explicit correction. If a separate supporting identity is needed, select the relevant original evidence and use **Add supporting proposal** to create pending author-authored material in the same run. Edits preserve the original proposal and review history. The graph review refreshes as the relevant proposal revisions change. Review and approve the resulting proposals individually or through the ordinary eligible review controls, then save your chosen coherent selection. The selected graph is validated again at save.

Use **Review sets** to browse related proposals without changing their individual decisions. **Inspect this set's save requirements** and **Inspect selected save requirements** explain additional linked proposals, joint groups and outstanding decisions before saving. An optional **Author clarification** on a correction retains the exact author statement alongside the original proposal, evidence and review revision.

For a paused analysis with a compatible completed mapping checkpoint, the authenticated checkpoint recovery endpoint supports an explicitly reviewed local follow-up. It requires the exact checkpoint fingerprint and selected outstanding context request fingerprints, retains the original analysis and its history, and creates a separate bounded analysis with independent usage and review records. Any newly requested full mapping or source reread remains visible for further review.

Reopen the same installation with `& .\tools\start_authoring_local.ps1 -Restart`. This starts the provider worker and can resume queued analyses. To review or edit previously generated material while keeping model processing stopped, use:

```powershell
& .\tools\start_authoring_local.ps1 -Restart -ReviewOnly
```

Review-only startup runs the database, migration, API and rule worker and verifies that the dedicated authoring worker is stopped. If the worker is already running, the launcher refuses to restart. Pause active analysis, wait for admitted work to finish, and stop the dedicated worker before retrying. The same `-ReviewOnly` switch can create a new installation with its provider worker stopped. For a custom project, port or image, pass the same options used when creating it. To stop the default local installation while retaining its project data, run:

```powershell
$project = 'cgs-authoring-local'
$config = Join-Path $env:LOCALAPPDATA "CGS/authoring/$project"
docker compose --project-name $project --env-file (Join-Path $config 'local.env') -f compose.yaml -f compose.authoring.yaml -f (Join-Path $config 'local.yaml') stop
```

### Recovering saved authoring material

Back up PostgreSQL and the Wiki media volume to protected machine-local storage. Pause analysis and finish or reconcile pending Wiki saves before making the backup. Stop the API, authoring worker and rule worker while taking a coordinated backup. Leave the database running for `pg_dump`.

Use a custom-format `pg_dump` with `--no-owner --no-acl` and these table-data exclusions: `authoring_authoringconsent`, `authoring_authoringconnectionaction`, `authoring_authoringinstallation`, and `django_session`. For example, with the default dedicated database container:

```powershell
docker exec cgs-authoring-local-db-1 pg_dump -U cgs_authoring_admin -d cgs_authoring -Fc --no-owner --no-acl --exclude-table-data=authoring_authoringconsent --exclude-table-data=authoring_authoringconnectionaction --exclude-table-data=authoring_authoringinstallation --exclude-table-data=django_session -f /tmp/cgs-authoring.dump
```

Copy the archive to your protected backup directory using `docker cp`. Archive the contents of `cgs-authoring-local_wiki-media` separately. The provider credential volume is excluded from the project backup. The database archive contains private project text and account metadata. Keep it private.

Rehearse recovery into a new, empty database and media volume. Restore using `pg_restore --no-owner --no-acl --exit-on-error` under the migration role, reestablish the restricted runtime grants, and keep both workers stopped. Disable all restored provider connections, reset their generations, clear model catalogs and pause queued or running authoring work. Create a fresh installation identity. Review any pending Wiki work before resuming the rule worker. A pending authoring publication requires a compatible rule worker that recognizes its linked authoring receipt. Verify source digests, referenced protected media bytes and access, record identities, relationships, revisions and Wiki publication receipts before allowing new writes. Reconnect your account only when ready to authorize new analysis.

## Alternative setup with native PostgreSQL 17

Use these steps to run CGS directly on Windows. Install Python 3.14 and Node.js 24, then create a dedicated CGS database and a PostgreSQL login that owns it. To run Django's tests, give the development login permission to create databases. The database login belongs to PostgreSQL. You sign in to CGS with a Django account created in that database.

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
py -3.14 -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -r backend/requirements.txt

$env:CGS_SECRET_KEY = [guid]::NewGuid().ToString()
$env:CGS_DB_HOST = '127.0.0.1'
$env:CGS_DB_PORT = '5432'
$env:CGS_DB_NAME = 'cgs'
$env:CGS_DB_USER = 'cgs'
$env:CGS_DB_PASSWORD = Read-Host 'Development database password' -MaskInput
$env:CGS_DEBUG = '1'

& ./.venv/Scripts/python.exe backend/manage.py migrate
& ./.venv/Scripts/python.exe backend/manage.py createsuperuser
& ./.venv/Scripts/python.exe backend/manage.py runserver
```

Run `createsuperuser` once for each fresh database. Open the same local CGS URL once Django is running. Native Django stores uploaded files in `backend/media` by default. Set `CGS_MEDIA_ROOT` to use a different local directory.

## Developer checks

Run the backend tests with `docker compose exec api python manage.py test`. Django uses a separate test database for this command.

For the browser tests, use a disposable CGS instance with two ordinary Django test accounts named `e2e-owner` and `e2e-other` and a shared test password. With Chrome installed, run `npm.cmd --prefix frontend ci`, set `CGS_E2E_URL` to the instance URL and `CGS_E2E_PASSWORD` to the test password, then run `npm.cmd --prefix frontend run test:e2e`.

Use the published Docker port for `CGS_E2E_URL` when it is reachable. For a fixture that needs a relay, set `CGS_E2E_URL` to its explicit loopback address (for example, `http://127.0.0.1:8076`) and `CGS_E2E_RELAY_SCRIPT` to the absolute path of the fixture's CommonJS relay script. The script must print `RELAY_PORT=<port>` once it starts listening and keep any helper processes tied to its stdio. Run the same test command to let Playwright own and stop the relay. Clear `CGS_E2E_RELAY_SCRIPT` when switching back to a published port.

## Exercise the API

1. `GET /api/v1/session` returns the current session and a masked CSRF token. Preserve the response cookie.
2. `POST /api/v1/session/login` with JSON `username` and `password` and the current `X-CSRFToken` header. Preserve the updated cookies and token returned by login.
3. `POST /api/v1/worlds` with JSON `{"name":"My dungeon"}`, the updated CSRF token, and a new UUID in `Idempotency-Key`. Resend the same body and key to recover the original creation result.
4. `GET /api/v1/worlds` lists worlds granted to the signed-in account. `GET /api/v1/worlds/{world_id}` retrieves one visible world. An unassigned world is absent from the list and returns the same response as a missing world by direct lookup.
5. `POST /api/v1/session/logout` with the current CSRF token ends the session.
