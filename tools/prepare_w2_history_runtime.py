"""Prepare only disposable W2 on 8076, retaining its database/media volumes."""
import argparse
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
    parser.add_argument("--runtime-epoch", choices=("history-v5", "author-rating-v1", "author-frame-v1", "author-response-v1"))
    args = parser.parse_args()
    if not args.apply or not args.api.startswith("cgs-w2-"):
        raise SystemExit("Use --apply only for the disposable W2 API.")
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
    required_epoch = run(["docker", "run", "--rm", args.image, "python", "-c",
        "import importlib,importlib.util;name='cgs.worlds.wiki_preview_profiles';print(importlib.import_module(name).PREVIEW_RUNTIME_EPOCH if importlib.util.find_spec(name) else 'history-v5')"]).strip()
    if required_epoch not in ("history-v5", "author-rating-v1", "author-frame-v1", "author-response-v1"):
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
            if (prior_epoch, epoch) not in (("history-v5", "author-rating-v1"), ("author-rating-v1", "author-frame-v1"), ("author-frame-v1", "author-response-v1")):
                raise SystemExit("Retain the compatible runtime; this helper has no transition for these epochs.")
            retired = list(dict.fromkeys([*retired, runtime["CGS_DB_USER"]]))
            runtime = {**runtime, "CGS_DB_USER": prefix + {"author-response-v1": "_runtime_response_v1", "author-frame-v1": "_runtime_frame_v1", "author-rating-v1": "_runtime_rating_v1"}[epoch], "CGS_DB_PASSWORD": secrets.token_hex(32)}
    else:
        epoch = args.runtime_epoch or "history-v5"
        if epoch != required_epoch:
            raise SystemExit("Select the image's explicit --runtime-epoch before preparing the deployment.")
        retired = [base["CGS_DB_USER"]]
        runtime_role = prefix + {"author-response-v1": "_runtime_response_v1", "author-frame-v1": "_runtime_frame_v1", "author-rating-v1": "_runtime_rating_v1", "history-v5": "_runtime_v5"}[epoch]
        operator_role = prefix + "_migrator_v5"
        operator = {**base, "CGS_DB_USER": operator_role, "CGS_DB_PASSWORD": secrets.token_hex(32), "CGS_SYMBOLIC_HISTORY_WRITES": "0"}
        runtime = {**base, "CGS_DB_USER": runtime_role, "CGS_DB_PASSWORD": secrets.token_hex(32), "CGS_SYMBOLIC_HISTORY_WRITES": "1"}
        config = {"x-w2-history": {"project": project}, "services": {}}
    if (not retired or len(retired) > 8 or any(not isinstance(role, str) or not role for role in retired)
            or any(len(name.encode()) > 63 for name in (*retired, runtime["CGS_DB_USER"], operator["CGS_DB_USER"]))):
        raise SystemExit("Retain bounded, explicitly named runtime roles.")
    shared = {"CGS_COMPATIBLE_RUNTIME_ROLE": runtime["CGS_DB_USER"], "CGS_RETIRED_RUNTIME_ROLES": ",".join(retired)}
    operator, runtime = {**operator, **shared}, {**runtime, **shared}
    config["x-w2-history"].update(retired=retired, epoch=epoch)
    for values in (base, operator, runtime):
        secret_values.update(value for key, value in values.items() if "PASSWORD" in key or "SECRET" in key)
    for service, values in (("api", runtime), ("migrate", operator), ("rule-worker", runtime)):
        config["services"][service] = {"image": args.image, "environment": {key: value.replace("$", "$$") for key, value in values.items()}}
    private_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    print("CUTOVER_STEP private compatible configuration prepared", flush=True)
    compose = ["docker", "compose", "-p", project, *[part for name in [*files, str(private_file)] for part in ("-f", name)]]
    run([*compose, "config", "--quiet"])

    def image_shell(program, values):
        command = ["docker", "run", "--rm", "--init", "-i", "--network", network,
                   *[part for key in values for part in ("--env", key)], args.image, "python", "manage.py", "shell"]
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
    fingerprint = """import hashlib,json
from cgs.worlds.models import WikiAssertion,WikiWorld,WikiRuleRevision,MutationReceipt
digest=hashlib.sha256()
for row in WikiAssertion.objects.order_by('id').values().iterator(chunk_size=256):
 digest.update(json.dumps(row,sort_keys=True,default=str,separators=(',',':')).encode())
print('STATE='+json.dumps({'assertion_digest':digest.hexdigest(),'assertions':WikiAssertion.objects.count(),
 'heads':[(str(pk),head) for pk,head in WikiWorld.objects.order_by('pk').values_list('pk','edit_counter')],
 'definitions':WikiRuleRevision.objects.count(),'receipts':MutationReceipt.objects.count()}))
"""
    def state():
        return json.loads(next(line[6:] for line in image_shell(fingerprint, operator).splitlines() if line.startswith("STATE=")))
    before = state()
    installed = inspect("cgs-v1-api-1")["Image"]
    db_id = run([*compose, "ps", "-q", "db"]).strip()
    original_mounts = [(row["Type"], row.get("Name"), row["Destination"]) for row in meta["Mounts"]]
    run([*compose, "stop", "api", "rule-worker"])
    run([*compose, "up", "--no-deps", "--abort-on-container-exit", "--exit-code-from", "migrate", "migrate"])
    print("CUTOVER_STEP compatible schema migrated with runtime stopped", flush=True)
    retired_output = run([*compose, "run", "--rm", "--no-deps", "migrate", "python", "manage.py",
                          "retire_history_runtime", "--database", operator["CGS_DB_NAME"],
                          *[part for role in retired for part in ("--retired", role)]])
    retirement = json.loads(next(line for line in retired_output.splitlines() if line.startswith("{")))
    print("CUTOVER_STEP old login retired and sessions drained", flush=True)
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
              "assertions": after["assertions"], "definitions": after["definitions"], "receipts": after["receipts"],
              "worlds": len(after["heads"]), "assertion_digest": after["assertion_digest"],
              "database_container_preserved": True, "media_volume_preserved": True, "installed_image_unchanged": installed}
    output = Path(__file__).resolve().parents[1] / "frontend/test-results/history-runtime-cutover.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print("CUTOVER_STEP verified compatible entry and preserved canonical data", flush=True)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
