"""Opt-in disposable proof using an actual older image and real DB logins.

No installed container is changed. Generated credentials are passed through
environment names and are never included in the evidence output.
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="cgs-w2-grant-ui-api-1")
    parser.add_argument("--administrator-container", help="Separate migration container for an already unprivileged deployment")
    parser.add_argument("--compatible-image", required=True)
    parser.add_argument("--legacy-image", default="cgs-backend:local")
    parser.add_argument("--output", default="frontend/test-results/history-runtime-probe.json")
    args = parser.parse_args()
    if os.environ.get("CGS_E2E_ALLOW_FIXTURES") != "1" or not args.api.startswith("cgs-w2-"):
        raise SystemExit("Explicitly opt in to disposable W2 fixtures.")
    root = Path(__file__).resolve().parents[1]
    output = (root / args.output).resolve()
    if not output.is_relative_to(root):
        raise SystemExit("Keep probe evidence inside this checkout.")

    def docker(*parts, **kwargs):
        return subprocess.run(["docker", *parts], text=True, capture_output=True, **kwargs)

    metadata = json.loads(docker("inspect", args.api, check=True).stdout)[0]
    networks = list(metadata["NetworkSettings"]["Networks"])
    ports = metadata["NetworkSettings"]["Ports"].get("8000/tcp", [])
    if len(networks) != 1 or not networks[0].startswith("cgs-w2-") or not any(p["HostPort"] == "8076" for p in ports):
        raise SystemExit("Choose only the disposable W2 API on 8076.")
    images = {key: docker("image", "inspect", image, "--format", "{{.Id}}", check=True).stdout.strip()
              for key, image in (("compatible", args.compatible_image), ("legacy", args.legacy_image))}
    if images["compatible"] == images["legacy"]:
        raise SystemExit("The legacy probe must use a different, older image.")
    base = dict(item.split("=", 1) for item in metadata["Config"]["Env"] if item.startswith("CGS_"))
    if args.administrator_container:
        if not args.administrator_container.startswith("cgs-w2-"):
            raise SystemExit("Choose only a disposable W2 migration administrator.")
        administrator = json.loads(docker("inspect", args.administrator_container, check=True).stdout)[0]
        labels = administrator["Config"]["Labels"]
        if (labels.get("com.docker.compose.service") != "migrate"
                or labels.get("com.docker.compose.project") != metadata["Config"]["Labels"].get("com.docker.compose.project")
                or set(administrator["NetworkSettings"]["Networks"]) != set(networks)):
            raise SystemExit("Keep the administrator on this exact disposable Compose deployment.")
        administrative_env = dict(item.split("=", 1) for item in administrator["Config"]["Env"] if item.startswith("CGS_"))
        if any(administrative_env.get(key) != base.get(key) for key in ("CGS_DB_HOST", "CGS_DB_NAME")):
            raise SystemExit("The administrator must target the same disposable database server.")
        base.update({key: administrative_env[key] for key in ("CGS_DB_USER", "CGS_DB_PASSWORD")})
    base["CGS_SYMBOLIC_HISTORY_WRITES"] = "0"
    suffix = uuid4().hex[:16]
    database, old, current = "w2_fence_" + suffix, "w2_old_" + suffix, "w2_current_" + suffix
    old_name = "cgs-w2-fence-old-" + suffix
    control = {"W2_PROBE_DATABASE": database, "W2_PROBE_OLD": old, "W2_PROBE_CURRENT": current,
               "W2_PROBE_OLD_PASSWORD": secrets.token_hex(24), "W2_PROBE_CURRENT_PASSWORD": secrets.token_hex(24)}

    def container_args(image, values):
        return ["--network", networks[0], *[part for key in values for part in ("--env", key)], image]

    def run(program, values, *, image=None, check=True):
        result = docker("run", "--rm", "--init", "-i", *container_args(image or args.compatible_image, values),
                        "python", "manage.py", "shell", input=program, env={**os.environ, **values})
        if check and result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        return result

    def tagged(result, tag):
        return json.loads(next(line[len(tag):] for line in result.stdout.splitlines() if line.startswith(tag)))

    provision = """import os
from psycopg import sql
from django.db import connection
database,old,current=[os.environ[k] for k in ('W2_PROBE_DATABASE','W2_PROBE_OLD','W2_PROBE_CURRENT')]
with connection.cursor() as c:
 for role,key in ((old,'W2_PROBE_OLD_PASSWORD'),(current,'W2_PROBE_CURRENT_PASSWORD')):
  c.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS').format(sql.Identifier(role),sql.Literal(os.environ[key])))
 c.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(database)))
print('PROBE_PROVISIONED')
"""
    cleanup = """import os,re
from psycopg import sql
from django.db import connection
database,old,current=[os.environ[k] for k in ('W2_PROBE_DATABASE','W2_PROBE_OLD','W2_PROBE_CURRENT')]
assert re.fullmatch('w2_fence_[a-f0-9]{16}',database)
assert re.fullmatch('w2_old_[a-f0-9]{16}',old) and re.fullmatch('w2_current_[a-f0-9]{16}',current)
assert database != connection.settings_dict['NAME']
with connection.cursor() as c:
 c.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(database)))
 for role in (current,old):
  c.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))
print('PROBE_CLEANED')
"""
    started, created_old, result = time.monotonic(), False, {}
    try:
        run(provision, {**base, **control})
        admin = {**base, **control, "CGS_DB_NAME": database}
        migration = docker("run", "--rm", "--init", *container_args(args.compatible_image, admin),
                           "python", "manage.py", "migrate", "--noinput", env={**os.environ, **admin})
        if migration.returncode:
            raise RuntimeError(migration.stdout + migration.stderr)
        seed = tagged(run("""import json,os
from psycopg import sql
from django.db import connection
from cgs.worlds.test_wiki_temporal_authoring import TemporalAuthoringTests
from django.conf import settings
settings.ALLOWED_HOSTS=[*settings.ALLOWED_HOSTS,'testserver']
t=TemporalAuthoringTests('test_default_off_and_live_old_session_block_the_real_writer_before_native_history_saves')
try:
 t.setUp()
 command=t.corpus()
 print('SEED='+json.dumps({'world':t.world,'owner':str(t.owner.pk),'head':t.edit,'command':command,'departure':t.departure}))
finally:
 t.doCleanups()
with connection.cursor() as c:
 for role in (os.environ['W2_PROBE_OLD'],os.environ['W2_PROBE_CURRENT']):
  for template in ('GRANT USAGE ON SCHEMA public TO {}','GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}','GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO {}'):
   c.execute(sql.SQL(template).format(sql.Identifier(role)))
""", admin), "SEED=")
        old_env = {**admin, "CGS_DB_USER": old, "CGS_DB_PASSWORD": control["W2_PROBE_OLD_PASSWORD"]}
        live = """import os
os.environ.setdefault('DJANGO_SETTINGS_MODULE','cgs.settings')
import django
django.setup()
from django.db import connection
from cgs.worlds.models import WikiEntry
WikiEntry.objects.filter(pk=""" + repr(seed["command"]["entry_id"]) + """).update(overview='Older image wrote before cutover')
with connection.cursor() as c:
 c.execute('SELECT pg_backend_pid()')
 print('OLD_CONNECTION_READY='+str(c.fetchone()[0]),flush=True)
 c.execute('SELECT pg_sleep(60)')
print('OLD_CONNECTION_SURVIVED',flush=True)
"""
        launched = docker("run", "--detach", "--name", old_name, *container_args(args.legacy_image, old_env),
                          "python", "-c", live, env={**os.environ, **old_env}, check=True)
        created_old = bool(re.fullmatch(r"[a-f0-9]{64}", launched.stdout.strip()))
        if not created_old:
            raise RuntimeError("The older-image probe did not start.")
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            logs = docker("logs", old_name).stdout
            if "OLD_CONNECTION_READY=" in logs:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("The older image did not establish its pre-cutover write/session.")
        retired = tagged(run("""import json,os
from django.db import connection
from cgs.worlds.wiki_temporal_runtime import retire_runtime_logins
print('RETIRED='+json.dumps(retire_runtime_logins(connection,retired_roles=[os.environ['W2_PROBE_OLD']],database=connection.settings_dict['NAME'])))
""", admin), "RETIRED=")
        old_exit = int(docker("wait", old_name, check=True).stdout.strip())
        old_logs = docker("logs", old_name)
        if old_exit == 0 or "OLD_CONNECTION_SURVIVED" in old_logs.stdout or retired["terminated_sessions"] != 1:
            raise RuntimeError("The old binary's existing session was not excluded.")
        denied = run("from django.db import connection\nconnection.ensure_connection()\n", old_env, image=args.legacy_image, check=False)
        if denied.returncode == 0 or "not permitted to log in" not in denied.stdout + denied.stderr:
            raise RuntimeError("The old binary did not reject a new connection with its retired credentials.")
        compatible = {**admin, "CGS_DB_USER": current, "CGS_DB_PASSWORD": control["W2_PROBE_CURRENT_PASSWORD"],
                      "CGS_SYMBOLIC_HISTORY_WRITES": "1", "CGS_COMPATIBLE_RUNTIME_ROLE": current,
                      "CGS_RETIRED_RUNTIME_ROLES": old, "W2_PROBE_SEED": json.dumps(seed)}
        saved = tagged(run("""import json,os
from uuid import uuid4
from django.db import connection
from cgs.worlds.models import WikiAssertion,WikiEntry,WikiEvent
from cgs.worlds.wiki_schema import WikiWriteInput
from cgs.worlds.wiki_writes import save_wiki_change
from cgs.worlds.wiki_temporal_reads import read_author_direct_temporal_slot
from cgs.worlds.wiki_temporal_runtime import verify_runtime_exclusion
s=json.loads(os.environ['W2_PROBE_SEED']); head=s['head']; command=s['command']
before=WikiAssertion.objects.filter(pk=command['end_assertion_id']).values().get()
basis={k:command[k] for k in ('basis','source_id')}
commands=[command,{**basis,'op':'record_event_order','before_id':command['event_id'],'after_id':s['departure']},
 {**basis,'op':'record_history_coverage','entry_id':command['entry_id'],'field':'status','selection':'slot',
  'scope':'all_producers','initial_state_complete':False,'from':{'kind':'event','event_id':command['event_id']},'through':{'kind':'event','event_id':s['departure']}}]
records=[]
for item in commands:
 form=WikiWriteInput(data={'expected_edit':head,'command':item}); form.is_valid(raise_exception=True)
 receipt=save_wiki_change(s['world'],s['owner'],uuid4(),form.validated_data)
 head=receipt['edit_counter']; records.append(receipt['record_id'])
state,_=read_author_direct_temporal_slot(s['world'],s['owner'],command['entry_id'],'status',source_edit=head,occurrence_id=s['departure'])
assert state.state=='value' and json.loads(state.value_json)['value']=='Open'
assert WikiAssertion.objects.filter(pk=command['end_assertion_id']).values().get()==before
assert WikiEntry.objects.get(pk=command['entry_id']).overview=='Older image wrote before cutover'
assert WikiEvent.objects.get(pk=command['event_id']).tick is None
assert WikiAssertion.objects.get(pk=records[0]).from_tick is None
proof=verify_runtime_exclusion(connection,runtime_role=os.environ['W2_PROBE_CURRENT'],retired_roles=[os.environ['W2_PROBE_OLD']],database=connection.settings_dict['NAME'])
print('SAVED='+json.dumps({'world':s['world'],'head_before':s['head'],'head_after':head,'records':records,'state':'Open','unknown_dates_preserved':True,'previous_declaration_preserved':True,'proof':proof}))
""", compatible), "SAVED=")
        result = {"images": images, "legacy_existing_session_exit": old_exit,
                  "legacy_new_connection_denied": True, "retirement": retired, "saved": saved}
    finally:
        if created_old:
            docker("rm", "--force", old_name, check=True)
        run(cleanup, {**base, **control})
    result.update(cleaned=True, elapsed_seconds=round(time.monotonic() - started, 6))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
