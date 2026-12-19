"""Prepare only disposable W2 on 8076, retaining its database/media volumes."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="cgs-w2-grant-ui-api-1")
    parser.add_argument("--image", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--runtime-epoch", choices=("history-v5", "author-rating-v1", "author-frame-v1", "author-response-v1", "author-authority-v1", "author-enactment-v1", "author-enactment-v2", "author-knowledge-v1", "author-knowledge-v2", "author-knowledge-v3", "author-knowledge-v4", "author-knowledge-v5", "author-knowledge-v6", "author-knowledge-v7", "author-knowledge-v8", "author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24"))
    args = parser.parse_args()
    if not args.apply or not args.api.startswith("cgs-w2-"):
        raise SystemExit("Use --apply only for the disposable W2 API.")
    execution_started = time.monotonic()
    secret_values = set()

    def redact(value):
        for secret in sorted(secret_values, key=len, reverse=True):
            if secret:
                value = value.replace(secret, "[redacted]")
        return value

    def run(parts, **kwargs):
        result = subprocess.run(parts, text=True, capture_output=True, **kwargs)
        if result.returncode:
            raise RuntimeError(redact(result.stdout + result.stderr))
        return result.stdout

    def inspect(name):
        return json.loads(run(["docker", "inspect", name]))[0]

    meta = inspect(args.api)
    project = meta["Config"]["Labels"].get("com.docker.compose.project", "")
    networks = list(meta["NetworkSettings"]["Networks"])
    ports = meta["HostConfig"]["PortBindings"].get("8000/tcp", [])
    if (not project.startswith("cgs-w2-") or len(networks) != 1 or not networks[0].startswith("cgs-w2-")
            or not any(row["HostPort"] == "8076" and row["HostIp"] == "127.0.0.1" for row in ports)):
        raise SystemExit("The target is not the disposable W2 deployment on 8076.")
    network = networks[0]
    files = meta["Config"]["Labels"]["com.docker.compose.project.config_files"].split(",")
    # Retain the original deployment files and add one private credential layer.
    private_file = Path(tempfile.gettempdir()) / (project + "-history-runtime.json")
    files = [name for name in files if Path(name) != private_file]
    if not all(Path(name).is_file() for name in files):
        raise SystemExit("Preserve and resolve the current deployment's Compose files first.")
    base = dict(item.split("=", 1) for item in meta["Config"]["Env"] if item.startswith("CGS_"))
    secret_values.update(value for key, value in base.items() if "PASSWORD" in key or "SECRET_KEY" in key)
    previous_image = meta["Image"]
    media_root = base.get("CGS_MEDIA_ROOT", "/workspace/backend/media").rstrip("/")
    media_mounts = [row for row in meta["Mounts"] if row["Destination"].rstrip("/") == media_root]
    if len(media_mounts) != 1 or media_mounts[0]["Type"] not in ("volume", "bind"):
        raise SystemExit("Preserve and resolve the disposable app's explicit media mount before cutover.")
    required_epoch = run(["docker", "run", "--rm", args.image, "python", "-c",
        "import importlib,importlib.util;name='cgs.worlds.wiki_preview_profiles';print(importlib.import_module(name).PREVIEW_RUNTIME_EPOCH if importlib.util.find_spec(name) else 'history-v5')"]).strip()
    if required_epoch not in ("history-v5", "author-rating-v1", "author-frame-v1", "author-response-v1", "author-authority-v1", "author-enactment-v1", "author-enactment-v2", "author-knowledge-v1", "author-knowledge-v2", "author-knowledge-v3", "author-knowledge-v4", "author-knowledge-v5", "author-knowledge-v6", "author-knowledge-v7", "author-knowledge-v8", "author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24"):
        raise SystemExit("Use a compatible helper for this image's runtime epoch.")
    existing_layer = private_file.exists()
    prefix = project.replace("-", "_")
    if existing_layer:
        config = json.loads(private_file.read_text(encoding="utf-8"))
        if config["x-w2-history"]["project"] != project:
            raise SystemExit("The credential layer belongs to another deployment.")
        prior_epoch = config["x-w2-history"].get("epoch", "history-v5")
        epoch = args.runtime_epoch or prior_epoch
        if epoch != required_epoch:
            raise SystemExit("Select the image's explicit --runtime-epoch before changing its credentials or deployment.")
        retired = config["x-w2-history"]["retired"]
        retired = [retired] if isinstance(retired, str) else list(retired)
        operator = {key: str(value).replace("$$", "$") for key, value in config["services"]["migrate"]["environment"].items()}
        runtime = {key: str(value).replace("$$", "$") for key, value in config["services"]["api"]["environment"].items()}
        if epoch != prior_epoch:
            if (prior_epoch, epoch) not in (("history-v5", "author-rating-v1"), ("author-rating-v1", "author-frame-v1"), ("author-frame-v1", "author-response-v1"), ("author-response-v1", "author-authority-v1"), ("author-authority-v1", "author-enactment-v1"), ("author-enactment-v1", "author-enactment-v2"), ("author-enactment-v2", "author-knowledge-v1"), ("author-knowledge-v1", "author-knowledge-v2"), ("author-knowledge-v2", "author-knowledge-v3"), ("author-knowledge-v3", "author-knowledge-v4"), ("author-knowledge-v4", "author-knowledge-v5"), ("author-knowledge-v5", "author-knowledge-v6"), ("author-knowledge-v6", "author-knowledge-v7"), ("author-knowledge-v7", "author-knowledge-v8"), ("author-knowledge-v8", "author-knowledge-v9"), ("author-knowledge-v9", "author-knowledge-v10"), ("author-knowledge-v10", "author-knowledge-v11"), ("author-knowledge-v11", "author-knowledge-v12"), ("author-knowledge-v12", "author-knowledge-v13"), ("author-knowledge-v13", "author-knowledge-v14"), ("author-knowledge-v14", "author-knowledge-v15"), ("author-knowledge-v15", "author-knowledge-v16"), ("author-knowledge-v16", "author-knowledge-v17"), ("author-knowledge-v17", "author-knowledge-v18"), ("author-knowledge-v18", "author-knowledge-v19"), ("author-knowledge-v19", "author-knowledge-v20"), ("author-knowledge-v20", "author-knowledge-v21"), ("author-knowledge-v21", "author-knowledge-v22"), ("author-knowledge-v22", "author-knowledge-v23"), ("author-knowledge-v23", "author-knowledge-v24")):
                raise SystemExit("Retain the compatible runtime; this helper has no transition for these epochs.")
            retired = list(dict.fromkeys([*retired, runtime["CGS_DB_USER"]]))
            runtime = {**runtime, "CGS_DB_USER": prefix + {"author-knowledge-v24": "_runtime_knowledge_v24", "author-knowledge-v23": "_runtime_knowledge_v23", "author-knowledge-v22": "_runtime_knowledge_v22", "author-knowledge-v21": "_runtime_knowledge_v21", "author-knowledge-v20": "_runtime_knowledge_v20", "author-knowledge-v19": "_runtime_knowledge_v19", "author-knowledge-v18": "_runtime_knowledge_v18", "author-knowledge-v17": "_runtime_knowledge_v17", "author-knowledge-v16": "_runtime_knowledge_v16", "author-knowledge-v15": "_runtime_knowledge_v15", "author-knowledge-v14": "_runtime_knowledge_v14", "author-knowledge-v13": "_runtime_knowledge_v13", "author-knowledge-v12": "_runtime_knowledge_v12", "author-knowledge-v11": "_runtime_knowledge_v11", "author-knowledge-v10": "_runtime_knowledge_v10", "author-knowledge-v9": "_runtime_knowledge_v9", "author-knowledge-v8": "_runtime_knowledge_v8", "author-knowledge-v7": "_runtime_knowledge_v7", "author-knowledge-v6": "_runtime_knowledge_v6", "author-knowledge-v5": "_runtime_knowledge_v5", "author-knowledge-v4": "_runtime_knowledge_v4", "author-knowledge-v3": "_runtime_knowledge_v3", "author-knowledge-v2": "_runtime_knowledge_v2", "author-knowledge-v1": "_runtime_knowledge_v1", "author-enactment-v2": "_runtime_enactment_v2", "author-enactment-v1": "_runtime_enactment_v1", "author-authority-v1": "_runtime_authority_v1", "author-response-v1": "_runtime_response_v1", "author-frame-v1": "_runtime_frame_v1", "author-rating-v1": "_runtime_rating_v1"}[epoch], "CGS_DB_PASSWORD": secrets.token_hex(32)}
    else:
        epoch = args.runtime_epoch or "history-v5"
        if epoch != required_epoch:
            raise SystemExit("Select the image's explicit --runtime-epoch before preparing the deployment.")
        retired = [base["CGS_DB_USER"]]
        runtime_role = prefix + {"author-knowledge-v24": "_runtime_knowledge_v24", "author-knowledge-v23": "_runtime_knowledge_v23", "author-knowledge-v22": "_runtime_knowledge_v22", "author-knowledge-v21": "_runtime_knowledge_v21", "author-knowledge-v20": "_runtime_knowledge_v20", "author-knowledge-v19": "_runtime_knowledge_v19", "author-knowledge-v18": "_runtime_knowledge_v18", "author-knowledge-v17": "_runtime_knowledge_v17", "author-knowledge-v16": "_runtime_knowledge_v16", "author-knowledge-v15": "_runtime_knowledge_v15", "author-knowledge-v14": "_runtime_knowledge_v14", "author-knowledge-v13": "_runtime_knowledge_v13", "author-knowledge-v12": "_runtime_knowledge_v12", "author-knowledge-v11": "_runtime_knowledge_v11", "author-knowledge-v10": "_runtime_knowledge_v10", "author-knowledge-v9": "_runtime_knowledge_v9", "author-knowledge-v8": "_runtime_knowledge_v8", "author-knowledge-v7": "_runtime_knowledge_v7", "author-knowledge-v6": "_runtime_knowledge_v6", "author-knowledge-v5": "_runtime_knowledge_v5", "author-knowledge-v4": "_runtime_knowledge_v4", "author-knowledge-v3": "_runtime_knowledge_v3", "author-knowledge-v2": "_runtime_knowledge_v2", "author-knowledge-v1": "_runtime_knowledge_v1", "author-enactment-v2": "_runtime_enactment_v2", "author-enactment-v1": "_runtime_enactment_v1", "author-authority-v1": "_runtime_authority_v1", "author-response-v1": "_runtime_response_v1", "author-frame-v1": "_runtime_frame_v1", "author-rating-v1": "_runtime_rating_v1", "history-v5": "_runtime_v5"}[epoch]
        operator_role = prefix + "_migrator_v5"
        operator = {**base, "CGS_DB_USER": operator_role, "CGS_DB_PASSWORD": secrets.token_hex(32), "CGS_SYMBOLIC_HISTORY_WRITES": "0"}
        runtime = {**base, "CGS_DB_USER": runtime_role, "CGS_DB_PASSWORD": secrets.token_hex(32), "CGS_SYMBOLIC_HISTORY_WRITES": "1"}
        config = {"x-w2-history": {"project": project}, "services": {}}
    # Match the existing backend fence's bounded 32-role inventory. Keep every
    # earlier retired login named when advancing the knowledge credential.
    if (not retired or len(retired) > 32 or any(not isinstance(role, str) or not role for role in retired)
            or any(len(name.encode()) > 63 for name in (*retired, runtime["CGS_DB_USER"], operator["CGS_DB_USER"]))):
        raise SystemExit("Retain bounded, explicitly named runtime roles.")
    shared = {"CGS_COMPATIBLE_RUNTIME_ROLE": runtime["CGS_DB_USER"], "CGS_RETIRED_RUNTIME_ROLES": ",".join(retired)}
    operator, runtime = {**operator, **shared}, {**runtime, **shared}
    operator.update(CGS_SCOPED_AUTHORITY_WRITES="0", CGS_AUTHORITY_ENACTMENT_WRITES="0", CGS_AUTHORITY_KNOWLEDGE_WRITES="0", CGS_PROPERTY_POLICY_WRITES="0", CGS_WORLD_LAW_WRITES="0", CGS_AUTHORITY_RUNTIME_EPOCH=epoch)
    runtime.update(CGS_SIGNAL_WRITES="1" if epoch == "author-knowledge-v24" else "0",
        CGS_POSITION_WRITES="1" if epoch in ("author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_RESPONSE_MODEL_WRITES="1" if epoch in ("author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_MODIFIER_SUPPORT_WRITES="1" if epoch in ("author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_CONTINUITY_WRITES="1" if epoch in ("author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_WORLD_LAW_WRITES="1" if epoch in ("author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_PROPERTY_POLICY_WRITES="1" if epoch in ("author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_SCOPED_AUTHORITY_WRITES="1" if epoch in ("author-authority-v1", "author-enactment-v1", "author-enactment-v2", "author-knowledge-v1", "author-knowledge-v2", "author-knowledge-v3", "author-knowledge-v4", "author-knowledge-v5", "author-knowledge-v6", "author-knowledge-v7", "author-knowledge-v8", "author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_AUTHORITY_ENACTMENT_WRITES="1" if epoch in ("author-enactment-v1", "author-enactment-v2", "author-knowledge-v1", "author-knowledge-v2", "author-knowledge-v3", "author-knowledge-v4", "author-knowledge-v5", "author-knowledge-v6", "author-knowledge-v7", "author-knowledge-v8", "author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
        CGS_AUTHORITY_KNOWLEDGE_WRITES="1" if epoch in ("author-knowledge-v1", "author-knowledge-v2", "author-knowledge-v3", "author-knowledge-v4", "author-knowledge-v5", "author-knowledge-v6", "author-knowledge-v7", "author-knowledge-v8", "author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0", CGS_AUTHORITY_RUNTIME_EPOCH=epoch)
    config["x-w2-history"].update(retired=retired, epoch=epoch)
    for values in (base, operator, runtime):
        secret_values.update(value for key, value in values.items() if "PASSWORD" in key or "SECRET" in key)
    for service, values in (("api", runtime), ("migrate", operator), ("rule-worker", runtime)):
        config["services"][service] = {"image": args.image, "environment": {key: value.replace("$", "$$") for key, value in values.items()}}
    private_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    print("CUTOVER_STEP private compatible configuration prepared", flush=True)
    compose = ["docker", "compose", "-p", project, *[part for name in [*files, str(private_file)] for part in ("-f", name)]]
    run([*compose, "config", "--quiet"])

    def image_shell(program, values, *, with_media=False, image=None):
        volumes = [part for row in media_mounts for part in ("--volume",
            (row["Name"] if row["Type"] == "volume" else row["Source"]) + ":" + row["Destination"] + ":ro")] if with_media else []
        command = ["docker", "run", "--rm", "--init", "-i", "--network", network,
                   *volumes, *[part for key in values for part in ("--env", key)], image or args.image, "python", "manage.py", "shell"]
        return run(command, input=program, env={**os.environ, **values})

    provisioning = """import os,json
from django.db import connection
from psycopg import sql
runtime,operator=[os.environ[key] for key in ('W2_RUNTIME','W2_OPERATOR')]
retired=json.loads(os.environ['W2_RETIRED'])
assert runtime!=operator and all(role not in (runtime,operator) for role in retired)
with connection.cursor() as c:
 for role,key,privileged in ((operator,'W2_OPERATOR_PASSWORD',True),(runtime,'W2_RUNTIME_PASSWORD',False)):
  c.execute('SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=%s',[role])
  existing=c.fetchone()
  if existing is None:
   flags=sql.SQL('SUPERUSER CREATEDB CREATEROLE') if privileged else sql.SQL('NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS')
   c.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} {}').format(sql.Identifier(role),sql.Literal(os.environ[key]),flags))
  else:
   assert existing==(True,privileged,privileged,privileged),'Existing role privileges do not match this deployment.'
 c.execute(sql.SQL('GRANT USAGE ON SCHEMA public TO {}').format(sql.Identifier(runtime)))
 c.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}').format(sql.Identifier(runtime)))
 c.execute(sql.SQL('GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO {}').format(sql.Identifier(runtime)))
 for owner in (*retired,operator):
  c.execute(sql.SQL('ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT,INSERT,UPDATE,DELETE ON TABLES TO {}').format(sql.Identifier(owner),sql.Identifier(runtime)))
  c.execute(sql.SQL('ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT USAGE,SELECT ON SEQUENCES TO {}').format(sql.Identifier(owner),sql.Identifier(runtime)))
print('ROLES_READY')
"""
    admin = operator if existing_layer else base
    image_shell(provisioning, {**admin, "CGS_SYMBOLIC_HISTORY_WRITES": "0", "W2_RUNTIME": runtime["CGS_DB_USER"],
        "W2_OPERATOR": operator["CGS_DB_USER"], "W2_RETIRED": json.dumps(retired),
        "W2_RUNTIME_PASSWORD": runtime["CGS_DB_PASSWORD"], "W2_OPERATOR_PASSWORD": operator["CGS_DB_PASSWORD"]})
    print("CUTOVER_STEP separate runtime and administrator ready", flush=True)
    fingerprint = """import hashlib,json,os
from pathlib import Path
from django.apps import apps
from django.conf import settings
from django.db import connection
from cgs.worlds.models import WikiAssertion,WikiWorld,WikiRuleRevision,MutationReceipt
def normal(value):
 if isinstance(value,(bytes,bytearray,memoryview)):
  return {'bytes_sha256':hashlib.sha256(bytes(value)).hexdigest()}
 return str(value)
digest=hashlib.sha256()
for row in WikiAssertion.objects.order_by('id').values().iterator(chunk_size=256):
 digest.update(json.dumps(row,sort_keys=True,default=str,separators=(',',':')).encode())
domain_digest=hashlib.sha256()
domain_records=0
models=apps.get_app_config('worlds').get_models(include_auto_created=True) if os.environ.get('W2_FULL_DOMAIN_STATE')=='1' else []
tables=set(connection.introspection.table_names())
retention_repair_table_present=None
for model in sorted(models,key=lambda item:item._meta.db_table):
 domain_digest.update(model._meta.db_table.encode())
 if model._meta.label_lower=='worlds.wikiretentionrepairapplication':
  retention_repair_table_present=model._meta.db_table in tables
 if model._meta.db_table not in tables:
  additive = {'worlds.wikiretentionrepairapplication': 'W2_RETENTION_REPAIR_TABLE_MIGRATION',
              'worlds.wikisignalcapture': 'W2_SIGNAL_TABLE_MIGRATION',
              'worlds.wikisignaldelivery': 'W2_SIGNAL_TABLE_MIGRATION',
              'worlds.wikisubjectposition': 'W2_POSITION_TABLE_MIGRATION',
              'worlds.wikimodifiersupport': 'W2_MODIFIER_SUPPORT_TABLE_MIGRATION',
              'worlds.wikipropertymodifier': 'W2_PROPERTY_MODIFIER_TABLE_MIGRATION'}
  assert os.environ.get(additive.get(model._meta.label_lower, '')) == '1', model._meta.db_table
  # This one additive table has zero rows before its first migration. Keep its
  # table marker in both digests; equality then also proves it stays empty.
  continue
 for row in model._base_manager.order_by(model._meta.pk.name).values().iterator(chunk_size=128):
  domain_digest.update(json.dumps(row,sort_keys=True,default=normal,separators=(',',':')).encode())
  domain_records+=1
media_digest=hashlib.sha256()
media_root=Path(settings.MEDIA_ROOT)
media_files=0
if media_root.exists():
 for path in sorted(item for item in media_root.rglob('*') if item.is_file()):
  media_digest.update(path.relative_to(media_root).as_posix().encode())
  with path.open('rb') as stream:
   for block in iter(lambda:stream.read(65536),b''):
    media_digest.update(block)
  media_files+=1
print('STATE='+json.dumps({'assertion_digest':digest.hexdigest(),'assertions':WikiAssertion.objects.count(),
 'heads':[(str(pk),head) for pk,head in WikiWorld.objects.order_by('pk').values_list('pk','edit_counter')],
 'definitions':WikiRuleRevision.objects.count(),'receipts':MutationReceipt.objects.count(),
 'domain_records':domain_records,'domain_digest':domain_digest.hexdigest(),
 'retention_repair_table_present':retention_repair_table_present,
 'media_files':media_files,'media_digest':media_digest.hexdigest()}))
"""
    def state():
        return json.loads(next(line[6:] for line in image_shell(fingerprint, {**operator,
            "W2_SIGNAL_TABLE_MIGRATION": "1" if epoch == "author-knowledge-v24" else "0",
            "W2_POSITION_TABLE_MIGRATION": "1" if epoch in ("author-knowledge-v23", "author-knowledge-v24") else "0",
            "W2_MODIFIER_SUPPORT_TABLE_MIGRATION": "1" if epoch in ("author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0",
            "W2_PROPERTY_MODIFIER_TABLE_MIGRATION": "1" if epoch == "author-knowledge-v17" else "0",
            "W2_RETENTION_REPAIR_TABLE_MIGRATION": "1" if epoch == "author-knowledge-v14" else "0",
            "W2_FULL_DOMAIN_STATE": "1" if epoch in ("author-authority-v1", "author-enactment-v1", "author-enactment-v2", "author-knowledge-v1", "author-knowledge-v2", "author-knowledge-v3", "author-knowledge-v4", "author-knowledge-v5", "author-knowledge-v6", "author-knowledge-v7", "author-knowledge-v8", "author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") else "0"}, with_media=True).splitlines() if line.startswith("STATE=")))
    installed = inspect("cgs-v1-api-1")["Image"]
    db_id = run([*compose, "ps", "-q", "db"]).strip()
    original_mounts = [(row["Type"], row.get("Name"), row["Destination"]) for row in meta["Mounts"]]
    old_binary_probe = epoch in ("author-authority-v1", "author-enactment-v1", "author-enactment-v2", "author-knowledge-v1", "author-knowledge-v2", "author-knowledge-v3", "author-knowledge-v4", "author-knowledge-v5", "author-knowledge-v6", "author-knowledge-v7", "author-knowledge-v8", "author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24") and base["CGS_DB_USER"] in retired
    old_connected_before_retirement = False
    if old_binary_probe:
        old_role = image_shell("""import os
from django.db import connection
with connection.cursor() as cursor:
 cursor.execute('SELECT rolcanlogin FROM pg_roles WHERE rolname=%s',[os.environ['W2_OLD_ROLE']])
 row=cursor.fetchone()
 assert row is not None
 print('OLD_ROLE_CAN_LOGIN='+('1' if row[0] else '0'))
""", {**operator, "W2_OLD_ROLE": base["CGS_DB_USER"]})
        if "OLD_ROLE_CAN_LOGIN=1" in old_role:
            image_shell("""import os
from django.db import connection
with connection.cursor() as cursor:
 cursor.execute('SELECT current_user')
 assert cursor.fetchone()[0]==os.environ['CGS_DB_USER']
print('OLD_WRITER_BEFORE=connected')
""", base, image=previous_image)
            old_connected_before_retirement = True
            print("CUTOVER_STEP previous binary and credential verified before exclusion", flush=True)
        else:
            if "OLD_ROLE_CAN_LOGIN=0" not in old_role:
                raise RuntimeError("The previous runtime role could not be established.")
            print("CUTOVER_STEP resuming with previous login already retired", flush=True)
    run([*compose, "stop", "api", "rule-worker"])
    retired_output = run([*compose, "run", "--rm", "--no-deps", "migrate", "python", "manage.py",
                          "retire_history_runtime", "--database", operator["CGS_DB_NAME"],
                          *[part for role in retired for part in ("--retired", role)]])
    retirement = json.loads(next(line for line in retired_output.splitlines() if line.startswith("{")))
    print("CUTOVER_STEP old login retired and sessions drained", flush=True)
    if old_binary_probe:
        excluded = image_shell("""import os
from django.db import connection,OperationalError
try:
 with connection.cursor() as cursor:
  cursor.execute('SELECT 1')
except OperationalError as error:
 expected='role "'+os.environ['CGS_DB_USER']+'" is not permitted to log in'
 assert expected in str(error), 'Require the explicit retired-login rejection, not a network or password failure.'
 print('OLD_WRITER_AFTER=retired-login-rejected')
else:
 raise RuntimeError('The actual earlier writer can still reach the database.')
""", base, image=previous_image)
        if "OLD_WRITER_AFTER=retired-login-rejected" not in excluded:
            raise RuntimeError("The actual earlier writer exclusion probe did not complete.")
        print("CUTOVER_STEP actual earlier binary rejected before migration and enablement", flush=True)
    reader_audit = None
    if epoch == "author-knowledge-v11" and prior_epoch == "author-knowledge-v10":
        output = image_shell("""import json
from cgs.worlds.models import WikiRuleWork
count=sum(1 for payload in WikiRuleWork.objects.values_list('payload',flat=True).iterator()
    if isinstance(payload,dict) and isinstance(payload.get('request'),dict)
    and payload['request'].get('_actor_profile')=='actor-authority-v2.9')
assert count==0,'Retain a compatible reader and audit saved actor .9 work before changing this unreleased routing.'
print('UNRELEASED_READER_AUDIT='+json.dumps({'profile':'actor-authority-v2.9','saved_work_all_states':count}))
""", operator)
        reader_audit = json.loads(next(line[len("UNRELEASED_READER_AUDIT="):] for line in output.splitlines() if line.startswith("UNRELEASED_READER_AUDIT=")))
        print("CUTOVER_STEP unreleased actor reader has no saved work after old-writer exclusion", flush=True)
    format_audit = None
    if epoch in ("author-knowledge-v9", "author-knowledge-v10", "author-knowledge-v11", "author-knowledge-v12", "author-knowledge-v13", "author-knowledge-v14", "author-knowledge-v15", "author-knowledge-v16", "author-knowledge-v17", "author-knowledge-v18", "author-knowledge-v19", "author-knowledge-v20", "author-knowledge-v21", "author-knowledge-v22", "author-knowledge-v23", "author-knowledge-v24"):
        # The corrected typed reader must preserve every already saved packet.
        # Run this after prior writers are excluded and before enabling writes.
        output = image_shell("""import json
from cgs.worlds.models import WikiRuleWork
counts={'profile8_results':0,'linked_packets':0,'typed_format2_packets':0}
for row in WikiRuleWork.objects.filter(kind='preview_actor',state='complete').iterator():
 if row.payload.get('request',{}).get('_actor_profile')!='actor-authority-v2.8':
  continue
 counts['profile8_results']+=1
 packet=row.chunks.get().outputs['capture'].get('authority')
 if packet and packet.get('kind')=='actor_linked_journal_snapshot':
  counts['linked_packets']+=1
  invalid=any(record['format_version']==2 for journal in packet['journal']['journals'] for case in journal['cases'] for record in case['hypothesis']['records'].values())
  counts['typed_format2_packets']+=int(invalid)
assert counts['typed_format2_packets']==0,'Retain a compatible saved actor reader before changing this typed format.'
print('AUTHORITY_FORMAT_AUDIT='+json.dumps(counts))
""", operator)
        format_audit = json.loads(next(line[len("AUTHORITY_FORMAT_AUDIT="):] for line in output.splitlines() if line.startswith("AUTHORITY_FORMAT_AUDIT=")))
        print("CUTOVER_STEP saved linked captures satisfy corrected format contract", flush=True)
    before = state()
    repair_table_before = before.pop("retention_repair_table_present")
    run([*compose, "up", "--no-deps", "--abort-on-container-exit", "--exit-code-from", "migrate", "migrate"])
    print("CUTOVER_STEP compatible schema migrated with runtime stopped", flush=True)
    run([*compose, "up", "--no-deps", "--detach", "api"])
    proof_output = run([*compose, "run", "--rm", "--no-deps", "api", "python", "manage.py", "verify_history_runtime"])
    proof = json.loads(next(line for line in proof_output.splitlines() if line.startswith("{")))
    expected = run(["docker", "run", "--rm", args.image, "python", "-c",
        "from pathlib import Path;import re;print(re.search(r'/static/cgs/assets/index-[\\w-]+\\.js',Path('/workspace/frontend/dist/index.html').read_text()).group(0))"]).strip()
    deadline, actual = time.monotonic() + 45, None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8076/", timeout=5) as response:
                html = response.read().decode()
            actual = re.search(r"/static/cgs/assets/index-[\w-]+\.js", html).group(0)
            with urllib.request.urlopen("http://127.0.0.1:8076" + actual, timeout=5) as response:
                assert response.status == 200
            if actual == expected:
                break
        except Exception:
            pass
        time.sleep(0.5)
    if actual != expected:
        raise RuntimeError("The normal disposable entry is not serving the expected compatible asset.")
    after = state()
    repair_table_after = after.pop("retention_repair_table_present")
    if epoch == "author-knowledge-v14":
        assert repair_table_after is True, "The compatible retention repair table is unavailable."
    schema_output = run(["docker", "exec", "-i", args.api, "python", "manage.py", "shell"], input="""
import json
from django.db import connection
from django.db.migrations.loader import MigrationLoader
loader=MigrationLoader(connection)
leaves=loader.graph.leaf_nodes('worlds')
assert leaves and all(leaf in loader.applied_migrations for leaf in leaves)
print('W2_SCHEMA='+json.dumps([name for app,name in leaves]))
""")
    schema = json.loads(next(line[len("W2_SCHEMA="):] for line in schema_output.splitlines() if line.startswith("W2_SCHEMA=")))
    current_meta = inspect(args.api)
    mounts = [(row["Type"], row.get("Name"), row["Destination"]) for row in current_meta["Mounts"]]
    assert before == after, "The cutover changed existing canonical data."
    assert original_mounts == mounts, "The API media volume changed."
    assert run([*compose, "ps", "-q", "db"]).strip() == db_id, "The database container changed."
    assert inspect("cgs-v1-api-1")["Image"] == installed, "The installed image changed."
    result = {"project": project, "image": current_meta["Image"], "asset": actual, "schema": schema[0] if len(schema) == 1 else schema,
              "retirement": retirement, "proof": proof, "canonical_data_unchanged": True,
              "retention_repair_table_created_empty": repair_table_before is False and repair_table_after is True,
              "assertions": after["assertions"], "definitions": after["definitions"], "receipts": after["receipts"],
              "worlds": len(after["heads"]), "assertion_digest": after["assertion_digest"],
              "domain_records": after["domain_records"], "domain_digest": after["domain_digest"],
              "media_files": after["media_files"], "media_digest": after["media_digest"],
              "authority_format_audit": format_audit, "unreleased_reader_audit": reader_audit,
              "previous_binary_exclusion": ("compatible-runtime-retained" if base["CGS_DB_USER"] == runtime["CGS_DB_USER"]
                  else "retired-login-rejected" if old_binary_probe else "previously-retired"),
              "previous_connection_probe": ("not-required-compatible-runtime" if base["CGS_DB_USER"] == runtime["CGS_DB_USER"]
                  else "verified-before-retirement" if old_connected_before_retirement else "already-retired"),
              "elapsed_seconds": round(time.monotonic() - execution_started, 3),
              "database_container_preserved": True, "media_volume_preserved": True, "installed_image_unchanged": installed}
    output = Path(__file__).resolve().parents[1] / "frontend/test-results/history-runtime-cutover.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    archive = output.with_name("history-runtime-cutover-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".json")
    archive.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("CUTOVER_STEP verified compatible entry and preserved canonical data", flush=True)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
