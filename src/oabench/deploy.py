"""Starts and stops the reference deployment of Hyland OpenArch (deploy/compose.yaml).

A run folder holds what one deployment needs and what it was: the users file of the engine (users and groups of the
corpus, plus an administrator), the administrator password (mode 0600, never printed) and deployment.json (images,
settings, machine, start time).

Users and groups get ids derived from their names, so the loader computes the same ids without asking the engine.
Groups are written flat: each user lists every group that contains it, also through nesting.
"""

import json
import os
import secrets
import subprocess
import time
import uuid
from pathlib import Path

import bcrypt

from .acl import Directory
from .oracle import _rows

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
PROJECT = "oabench"
ADMIN_USER = "admin"
ADMIN_GROUP = "administrators"
ID_NAMESPACE = uuid.UUID("8f0e2a5c-3b7d-4c1e-9a6f-0d2b4e6c8a1f")
# bcrypt cost of the users file: 10, the default of the CLI for OpenArch (Go) and of Spring's BCryptPasswordEncoder.
# The engine checks the hash on every request with Basic auth, so this value is part of every API latency.
# A settings file can set BCRYPT_COST for an experiment.
BCRYPT_COST = 10
# The engine's YAML parser (SnakeYAML default) refuses a users file of more code points than this.
USERS_FILE_LIMIT = 3_145_728
# Address the ports listen on, and where the measures find OpenSearch. On one machine both are 127.0.0.1; on EC2 the
# benchmark machine listens on its private address and the load machine sets OABENCH_OPENSEARCH to it.
BIND = os.environ.get("OABENCH_BIND", "127.0.0.1")
OPENSEARCH = os.environ.get("OABENCH_OPENSEARCH", "http://127.0.0.1:9200")


def principal_id(kind: str, name: str) -> str:
    """Id of a user or group in the users file, derived from its name."""
    return str(uuid.uuid5(ID_NAMESPACE, f"{kind}:{name}"))


def _quote(text: str) -> str:
    return json.dumps(text)  # a JSON string is a valid YAML scalar


def users_file(data: Path, run: Path, user_password: str, cost: int = BCRYPT_COST) -> str:
    """Writes run/users.yml and run/admin.secret. Returns the administrator password."""
    users = [u["name"] for u in _rows(data / "world/users.jsonl")]
    displays = {u["name"]: u["display"] for u in _rows(data / "world/users.jsonl")}
    groups = {g["name"]: g["members"] for g in _rows(data / "world/groups.jsonl")}
    if ADMIN_USER in users or ADMIN_GROUP in groups:
        raise ValueError("the corpus uses a reserved name")
    directory = Directory(users, groups)
    member_of = {u: [] for u in users}
    for g in sorted(groups):
        for i in sorted(directory.group_users(g)):
            member_of[users[i]].append(g)

    admin_password = secrets.token_urlsafe(24)
    admin_hash = bcrypt.hashpw(admin_password.encode(), bcrypt.gensalt(cost)).decode()
    # One hash for every test user: they share one password.
    user_hash = bcrypt.hashpw(user_password.encode(), bcrypt.gensalt(cost)).decode()

    # The engine reads the users file with the default YAML limit of 3,145,728 code points, so the file must stay
    # under about 3 MB. Users list their groups by name, so each group gets a short name in this file (g1, g2, ...);
    # its id stays the id of the corpus name, which is what the access lists use.
    short = {g: f"g{i}" for i, g in enumerate(sorted(groups), 1)}
    short[ADMIN_GROUP] = ADMIN_GROUP
    lines = ["administratorsGroups:", f"  - {ADMIN_GROUP}", "groups:"]
    for g in [ADMIN_GROUP, *sorted(groups)]:
        lines += [f"  - id: {_quote(principal_id('group', g))}", f"    name: {short[g]}"]
    lines.append("users:")

    def user(name, pw_hash, gs, display=None):
        out = [f"  - id: {_quote(principal_id('user', name))}", f"    username: {_quote(name)}",
               f"    password: {_quote('{bcrypt}' + pw_hash)}"]
        if display:
            first, last = display.split(" ", 1)
            out += [f"    firstName: {_quote(first)}", f"    lastName: {_quote(last)}"]
        out.append("    groups: [" + ", ".join(short[g] for g in gs) + "]")
        return out

    lines += user(ADMIN_USER, admin_hash, [ADMIN_GROUP])
    for u in users:
        lines += user(u, user_hash, member_of[u], displays[u])

    text = "\n".join(lines) + "\n"
    if len(text) > USERS_FILE_LIMIT:
        raise ValueError(f"users file of {len(text)} characters: the engine reads at most {USERS_FILE_LIMIT}")
    run.mkdir(parents=True, exist_ok=True)
    (run / "users.yml").write_text(text, encoding="ascii")
    secret = run / "admin.secret"
    secret.write_text(admin_password + "\n")
    secret.chmod(0o600)
    return admin_password


def admin_password(run: Path) -> str:
    return (run / "admin.secret").read_text().strip()


def settings_path(settings: str) -> Path:
    """deploy/settings/<name>.env, or deploy/settings/experiments/<name>.env for one-change experiments."""
    for path in (DEPLOY / "settings" / f"{settings}.env", DEPLOY / "settings" / "experiments" / f"{settings}.env"):
        if path.exists():
            return path
    raise ValueError(f"no settings file {settings}.env in deploy/settings or deploy/settings/experiments")


def _env_files(settings: str) -> list[str]:
    return ["--env-file", str(DEPLOY / "versions.env"), "--env-file", str(settings_path(settings))]


def _compose(settings: str, run: Path, port: int, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "RUN_DIR": str(run.resolve()), "ENGINE_PORT": str(port), "BIND_ADDR": BIND}
    cmd = ["docker", "compose", "-p", PROJECT, "-f", str(DEPLOY / "compose.yaml"), *_env_files(settings), *args]
    return subprocess.run(cmd, env=env, check=check, capture_output=True, text=True)


def _read_env(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


VOLUMES = ("openarch-data", "mongodb-data", "opensearch-data")


def volume_owners() -> dict[str, str | None]:
    """The run folder recorded on each existing volume of the project (None: no label), by volume name."""
    out = {}
    for v in VOLUMES:
        r = subprocess.run(["docker", "volume", "inspect", f"{PROJECT}_{v}", "--format",
                            '{{index .Labels "oabench.run"}}'], capture_output=True, text=True)
        if r.returncode == 0:
            out[v] = r.stdout.strip() or None
    return out


def up(data: Path, run: Path, settings: str, port: int, user_password: str) -> dict:
    run = Path(run)
    if _compose(settings, run, port, "ps", "-q", check=False).stdout.strip():
        raise RuntimeError(f"project {PROJECT} is running; stop it with 'oabench deploy down' first")
    owners = volume_owners()
    others = {v: o for v, o in owners.items() if o != str(run.resolve())}
    if others:
        raise RuntimeError(f"the data volumes belong to another run ({sorted(set(others.values()), key=str)}); "
                           "remove them with 'oabench deploy down --run <that run> --wipe' first")
    values = _read_env(settings_path(settings))
    cost = int(values.get("BCRYPT_COST") or BCRYPT_COST)
    users_file(Path(data), run, user_password, cost)
    started = time.monotonic()
    result = _compose(settings, run, port, "up", "-d", "--wait", check=False)
    if result.returncode != 0:
        raise RuntimeError(f"docker compose up failed:\n{result.stderr[-2000:]}")
    applied = {}
    if values.get("OPENSEARCH_REFRESH_INTERVAL"):
        applied["refresh_interval"] = _refresh_interval(values["OPENSEARCH_REFRESH_INTERVAL"])
    info = json.loads(subprocess.run(["docker", "info", "--format", "{{json .}}"], capture_output=True,
                                     text=True, check=True).stdout)
    report = {
        "settings": settings,
        "bcrypt_cost": cost,
        "settings_values": values,
        "applied_after_start": applied,
        "images": _read_env(DEPLOY / "versions.env"),
        "corpus": json.loads((Path(data) / "manifest.json").read_text())["sha256"],
        "engine_url": f"http://{BIND}:{port}",
        "machine": {"cpus": info.get("NCPU"), "memory_bytes": info.get("MemTotal"),
                    "os": info.get("OperatingSystem"), "arch": info.get("Architecture")},
        "start_s": round(time.monotonic() - started, 1),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (run / "deployment.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def _refresh_interval(value: str, opensearch: str = OPENSEARCH) -> dict:
    """Sets index.refresh_interval on the engine indices (they exist once the engine is healthy) and reads it back."""
    import urllib.request
    body = json.dumps({"index": {"refresh_interval": value}}).encode()
    req = urllib.request.Request(f"{opensearch}/nuxeo,nuxeo_embeddings/_settings", data=body, method="PUT",
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=60).read()
    url = f"{opensearch}/nuxeo,nuxeo_embeddings/_settings?filter_path=*.settings.index.refresh_interval"
    with urllib.request.urlopen(url, timeout=60) as resp:
        return {k: v["settings"]["index"]["refresh_interval"] for k, v in json.load(resp).items()}


def down(run: Path, wipe: bool) -> None:
    run = Path(run)
    record = run / "deployment.json"
    # A start that failed writes no deployment.json. Stopping needs no setting value, only the variables the compose
    # file requires, so the defaults do then, and also when the run's settings file is gone (a removed experiment).
    settings = json.loads(record.read_text())["settings"] if record.exists() else "defaults"
    try:
        settings_path(settings)
    except ValueError:
        settings = "defaults"
    _compose(settings, run, 8090, "down", *(["-v"] if wipe else []))
