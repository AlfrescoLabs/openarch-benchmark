"""The EC2 environment: two machines, created, used and destroyed with the AWS CLI.

- plan: the values of deploy/ec2.env, the machine image and a cost estimate for the time limit.
- up: a key pair, a security group (SSH from this computer only, all traffic between the two machines) and two
  instances, tagged `oabench-env=<name>`. Each machine shuts down after HOURS and AWS then terminates it, so a lost
  laptop or an interrupted run cannot keep a machine running.
- run: the code at the current commit and the corpus to the machines, the deployment on the benchmark machine
  (listening on its private address), and load, check, search and speed on the load machine, in the background.
- collect: the run folders and the container logs back to this computer, and the cost of the time used so far.
- down: collect, then terminate both machines and delete the security group and the key pair.

The AWS CLI is the only tool: no state file, everything is found again by its tag. The environment folder
(results/ec2-<name>) holds ec2.json, the SSH key and the collected results.
"""

import json
import shlex
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .deploy import DEPLOY, _read_env

TAG = "oabench-env"
REPO_DIR = "oabench"  # in the home folder of the machine user
USER = "ubuntu"
REGION_NAMES = {"eu-west-1": "EU (Ireland)", "eu-central-1": "EU (Frankfurt)", "us-east-1": "US East (N. Virginia)",
                "us-west-2": "US West (Oregon)"}


def config(path: Path = DEPLOY / "ec2.env") -> dict:
    cfg = _read_env(path)
    for k in ("BENCH_DISK_GB", "LOAD_DISK_GB", "HOURS"):
        cfg[k] = int(cfg[k])
    return cfg


@dataclass
class Aws:
    """Runs `aws ... --output json`. With dry_run, records the command and returns the canned answer of `fake`."""
    region: str
    dry_run: bool = False
    fake: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def __call__(self, *args: str):
        cmd = ["aws", *args, "--region", self.region, "--output", "json"]
        self.calls.append(cmd)
        if self.dry_run:
            print("dry run:", shlex.join(cmd), file=sys.stderr)
            return self.fake.get(" ".join(args[:2]), {})
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode != 0:
            raise RuntimeError(f"{shlex.join(cmd)}: {out.stderr.strip()[-1500:]}")
        return json.loads(out.stdout) if out.stdout.strip() else {}


def resolve_ami(aws: Aws, cfg: dict) -> str:
    if cfg.get("AMI"):
        return cfg["AMI"]
    return aws("ssm", "get-parameter", "--name", cfg["AMI_PARAMETER"]).get("Parameter", {}).get("Value", "")


def _price(aws: Aws, filters: dict) -> float | None:
    """On-demand USD price from the AWS Price List API (it answers in us-east-1 only)."""
    pricing = Aws("us-east-1", aws.dry_run, aws.fake, aws.calls)
    args = ["pricing", "get-products", "--service-code", "AmazonEC2", "--max-results", "10", "--filters"]
    args += [f"Type=TERM_MATCH,Field={k},Value={v}" for k, v in filters.items()]
    try:
        items = pricing(*args).get("PriceList", [])
    except RuntimeError:
        return None
    for item in items:
        product = json.loads(item) if isinstance(item, str) else item
        for term in product.get("terms", {}).get("OnDemand", {}).values():
            for dim in term["priceDimensions"].values():
                usd = float(dim["pricePerUnit"].get("USD", 0))
                if usd > 0:
                    return usd
    return None


def plan(aws: Aws, cfg: dict) -> dict:
    location = REGION_NAMES.get(cfg["REGION"], cfg["REGION"])
    machine = {"location": location, "operatingSystem": "Linux", "tenancy": "Shared", "preInstalledSw": "NA",
               "capacitystatus": "Used"}
    bench = _price(aws, {**machine, "instanceType": cfg["BENCH_TYPE"]})
    load = _price(aws, {**machine, "instanceType": cfg["LOAD_TYPE"]})
    gp3 = _price(aws, {"location": location, "productFamily": "Storage", "volumeApiName": "gp3"})  # per GB-month
    hours = cfg["HOURS"]
    disk_gb = cfg["BENCH_DISK_GB"] + cfg["LOAD_DISK_GB"]
    known = None not in (bench, load, gp3)
    per_hour = (bench + load + gp3 * disk_gb / 730) if known else None
    return {
        "region": cfg["REGION"], "ami": resolve_ami(aws, cfg),
        "machines": {"bench": {"type": cfg["BENCH_TYPE"], "disk_gb": cfg["BENCH_DISK_GB"], "usd_per_hour": bench},
                     "load": {"type": cfg["LOAD_TYPE"], "disk_gb": cfg["LOAD_DISK_GB"], "usd_per_hour": load}},
        "gp3_usd_per_gb_month": gp3, "hours_limit": hours,
        "usd_per_hour": round(per_hour, 3) if known else None,
        "usd_max": round(per_hour * hours, 2) if known else None,
        "note": "on-demand list prices, no tax; the time limit caps the cost" if known else "price not found",
    }


def user_data(cfg: dict) -> str:
    """Cloud-init script: the time limit first, then Docker, the OpenSearch kernel setting and uv."""
    minutes = cfg["HOURS"] * 60
    return f"""#!/bin/bash
set -eu
shutdown -h +{minutes} "oabench time limit"
sysctl -w vm.max_map_count=262144
echo vm.max_map_count=262144 > /etc/sysctl.d/99-opensearch.conf
apt-get update -q
apt-get install -y -q docker.io docker-compose-v2 rsync
usermod -aG docker {USER}
sudo -u {USER} sh -c 'curl -LsSf https://astral.sh/uv/{cfg["UV_VERSION"]}/install.sh | sh'
touch /var/lib/oabench-ready
"""


def _env(env_dir: Path) -> dict:
    return json.loads((env_dir / "ec2.json").read_text())


def _save(env_dir: Path, state: dict) -> None:
    (env_dir / "ec2.json").write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def my_ip() -> str:
    with urllib.request.urlopen("https://checkip.amazonaws.com", timeout=20) as r:
        return r.read().decode().strip()


def up(aws: Aws, cfg: dict, env_dir: Path, name: str, ip: str | None = None) -> dict:
    env_dir = Path(env_dir)
    if (env_dir / "ec2.json").exists():
        raise RuntimeError(f"{env_dir} has an environment already; `oabench ec2 down` it first")
    env_dir.mkdir(parents=True, exist_ok=True)
    tags = f"ResourceType={{t}},Tags=[{{{{Key={TAG},Value={name}}}}},{{{{Key=Name,Value=oabench-{name}-{{role}}}}}}]"
    state = {"name": name, "config": cfg, "ami": resolve_ami(aws, cfg), "created_at": time.time(), "instances": {}}
    _save(env_dir, state)

    key = aws("ec2", "create-key-pair", "--key-name", f"oabench-{name}", "--key-type", "ed25519",
              "--tag-specifications", f"ResourceType=key-pair,Tags=[{{Key={TAG},Value={name}}}]")
    key_file = env_dir / "ssh-key"
    key_file.write_text(key.get("KeyMaterial", "dry-run\n"))
    key_file.chmod(0o600)
    state["key_name"] = f"oabench-{name}"

    vpc = aws("ec2", "describe-vpcs", "--filters", "Name=is-default,Values=true").get("Vpcs", [{}])[0].get("VpcId", "")
    sg = aws("ec2", "create-security-group", "--group-name", f"oabench-{name}", "--vpc-id", vpc,
             "--description", "oabench benchmark environment",
             "--tag-specifications", f"ResourceType=security-group,Tags=[{{Key={TAG},Value={name}}}]").get("GroupId", "")
    state["security_group"] = sg
    _save(env_dir, state)
    ip = ip or ("192.0.2.1" if aws.dry_run else my_ip())  # dry run: a documentation address, no lookup
    aws("ec2", "authorize-security-group-ingress", "--group-id", sg, "--protocol", "tcp", "--port", "22",
        "--cidr", f"{ip}/32")
    aws("ec2", "authorize-security-group-ingress", "--group-id", sg, "--protocol", "-1", "--source-group", sg)

    script = env_dir / "user-data.sh"
    script.write_text(user_data(cfg))
    for role, typ, disk in (("bench", cfg["BENCH_TYPE"], cfg["BENCH_DISK_GB"]),
                            ("load", cfg["LOAD_TYPE"], cfg["LOAD_DISK_GB"])):
        out = aws("ec2", "run-instances", "--image-id", state["ami"], "--instance-type", typ, "--count", "1",
                  "--key-name", state["key_name"], "--security-group-ids", sg,
                  "--instance-initiated-shutdown-behavior", "terminate",
                  "--metadata-options", "HttpTokens=required",
                  "--block-device-mappings",
                  f"DeviceName=/dev/sda1,Ebs={{VolumeSize={disk},VolumeType=gp3,DeleteOnTermination=true}}",
                  "--user-data", f"file://{script}",
                  "--tag-specifications", tags.format(t="instance", role=role), tags.format(t="volume", role=role))
        state["instances"][role] = {"id": out.get("Instances", [{}])[0].get("InstanceId", f"i-dry-{role}"),
                                    "type": typ, "disk_gb": disk}
        _save(env_dir, state)

    ids = [m["id"] for m in state["instances"].values()]
    aws("ec2", "wait", "instance-running", "--instance-ids", *ids)
    desc = aws("ec2", "describe-instances", "--instance-ids", *ids)
    for res in desc.get("Reservations", []):
        for inst in res["Instances"]:
            role = next(r for r, m in state["instances"].items() if m["id"] == inst["InstanceId"])
            state["instances"][role].update(public_ip=inst.get("PublicIpAddress"),
                                            private_ip=inst.get("PrivateIpAddress"),
                                            zone=inst["Placement"]["AvailabilityZone"])
    state["running_at"] = time.time()
    _save(env_dir, state)
    if not aws.dry_run:
        for role in state["instances"]:
            wait_ready(env_dir, role)
    return state


# SSH and file copies

def _ssh_opts(env_dir: Path) -> list[str]:
    return ["-i", str(env_dir / "ssh-key"), "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={env_dir / 'known_hosts'}", "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=30"]


def ssh(env_dir: Path, role: str, command: str, check: bool = True) -> subprocess.CompletedProcess:
    host = _env(env_dir)["instances"][role]["public_ip"]
    return subprocess.run(["ssh", *_ssh_opts(env_dir), f"{USER}@{host}", command], capture_output=True, text=True,
                          check=check)


def rsync(env_dir: Path, src: str, dst: str, *extra: str) -> None:
    ssh_cmd = shlex.join(["ssh", *_ssh_opts(env_dir)])
    subprocess.run(["rsync", "-a", "--partial", "-e", ssh_cmd, *extra, src, dst], check=True)


def _remote(env_dir: Path, role: str, path: str) -> str:
    return f"{USER}@{_env(env_dir)['instances'][role]['public_ip']}:{path}"


def wait_ready(env_dir: Path, role: str, timeout_s: int = 900) -> None:
    started = time.monotonic()
    while time.monotonic() - started < timeout_s:
        if ssh(env_dir, role, "test -e /var/lib/oabench-ready", check=False).returncode == 0:
            return
        time.sleep(10)
    raise TimeoutError(f"{role} machine not ready after {timeout_s} s")


def _commit() -> str:
    repo = DEPLOY.parent
    if subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
                      capture_output=True, text=True, check=True).stdout.strip():
        raise RuntimeError("the working tree has changes: commit them, so the run names one commit")
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()


def run_script(data_name: str, run_name: str, bench_ip: str, workers: int) -> str:
    """The script the load machine runs in the background. Every step writes to results/<run>.log."""
    r = f"results/{run_name}"
    return f"""#!/bin/sh
cd ~/{REPO_DIR} || exit 1
export PATH="$HOME/.local/bin:$PATH" OABENCH_USER_PASSWORD=oabench-user
export OABENCH_OPENSEARCH=http://{bench_ip}:9200 DOCKER_HOST=ssh://{USER}@{bench_ip}
LOG={r}.log
say() {{ echo "$(date -u '+%Y-%m-%dT%H:%M:%SZ') $*" >> $LOG; }}
step() {{ name=$1; shift; say "start $name"; if "$@" > {r}/$name.out 2> {r}/$name.err; then say "end $name ok";
  else say "end $name FAIL"; fi; }}
say "start run"
ok=no
for attempt in 1 2 3 4; do
  flag=""; [ -e {r}/load-journal.jsonl ] && flag="--resume"
  say "load attempt $attempt $flag"
  if uv run oabench load data/{data_name} --run {r} --workers {workers} $flag > {r}/load.out 2>> {r}/load.err; then
    ok=yes; break; fi
  sleep 60
done
[ $ok = yes ] && say "end load ok" || say "end load FAIL"
step check uv run oabench check data/{data_name} --run {r}
step search uv run oabench search data/{data_name} --run {r}
step speed uv run oabench speed data/{data_name} --run {r}
step fresh uv run oabench fresh data/{data_name} --run {r} --workers {workers}
touch {r}/.done
say "end run"
"""


def run(env_dir: Path, data: Path, settings: str, run_name: str, workers: int = 16) -> dict:
    env_dir, data = Path(env_dir), Path(data)
    state = _env(env_dir)
    commit = _commit()
    bench_ip = state["instances"]["bench"]["private_ip"]
    archive = env_dir / "code.tar"
    subprocess.run(["git", "-C", str(DEPLOY.parent), "archive", "-o", str(archive.resolve()), commit], check=True)
    for role in ("bench", "load"):
        rsync(env_dir, str(archive), _remote(env_dir, role, "code.tar"))
        ssh(env_dir, role, f"mkdir -p {REPO_DIR} && tar -xf code.tar -C {REPO_DIR} && rm code.tar && "
                           f"mkdir -p {REPO_DIR}/data {REPO_DIR}/results/{run_name}")
    # The benchmark machine needs only the users, groups and manifest; the load machine needs the whole corpus.
    rsync(env_dir, f"{data}/", _remote(env_dir, "bench", f"{REPO_DIR}/data/{data.name}/"),
          "--include=manifest.json", "--include=world/***", "--exclude=*")
    rsync(env_dir, f"{data}/", _remote(env_dir, "load", f"{REPO_DIR}/data/{data.name}/"))
    # The load machine reaches the benchmark machine's Docker over SSH (resource samples, index sizes).
    rsync(env_dir, str(env_dir / "ssh-key"), _remote(env_dir, "load", ".ssh/id_ed25519"))
    ssh(env_dir, "load", f"chmod 600 .ssh/id_ed25519 && ssh-keyscan -H {bench_ip} >> .ssh/known_hosts 2>/dev/null")

    # One deployment at a time: a finished earlier run gives its machine to this one (its data volumes are removed;
    # its results stay on the load machine until `collect`).
    for prev in state.get("runs", {}):
        if prev == run_name:
            raise RuntimeError(f"run {run_name} exists in this environment; use another --run-name")
        if ssh(env_dir, "load", f"test -e {REPO_DIR}/results/{prev}/.done", check=False).returncode != 0:
            raise RuntimeError(f"run {prev} is not finished; wait for it (`oabench ec2 status`) first")
        ssh(env_dir, "bench", f"cd {REPO_DIR} && ~/.local/bin/uv run oabench deploy down --run results/{prev} --wipe",
            check=False)
    up_cmd = (f"cd {REPO_DIR} && OABENCH_BIND={bench_ip} OABENCH_USER_PASSWORD=oabench-user "
              f"~/.local/bin/uv run oabench deploy up --data data/{data.name} --run results/{run_name} "
              f"--settings {shlex.quote(settings)}")
    ssh(env_dir, "bench", up_cmd)
    for f in ("deployment.json", "admin.secret"):
        rsync(env_dir, _remote(env_dir, "bench", f"{REPO_DIR}/results/{run_name}/{f}"), str(env_dir / f))
        rsync(env_dir, str(env_dir / f), _remote(env_dir, "load", f"{REPO_DIR}/results/{run_name}/{f}"))
        (env_dir / f).unlink()
    script = env_dir / "run.sh"
    script.write_text(run_script(data.name, run_name, bench_ip, workers))
    rsync(env_dir, str(script), _remote(env_dir, "load", f"{REPO_DIR}/run.sh"))
    # Only nohup goes to the background: with `cd && nohup ... &` the whole list runs in a background subshell that
    # keeps the SSH output open, so ssh would wait until the run ends.
    ssh(env_dir, "load", f"cd {REPO_DIR} && {{ nohup sh run.sh > /dev/null 2>&1 < /dev/null & }}")
    state.setdefault("runs", {})[run_name] = {"commit": commit, "settings": settings, "data": data.name,
                                              "workers": workers, "started_at": time.time()}
    _save(env_dir, state)
    return state["runs"][run_name]


def status(env_dir: Path, run_name: str) -> str:
    out = ssh(Path(env_dir), "load", f"tail -5 {REPO_DIR}/results/{run_name}.log; "
                                     f"tail -1 {REPO_DIR}/results/{run_name}/load.err 2>/dev/null", check=False)
    return out.stdout


def cost(state: dict, prices: dict, until: float | None = None) -> dict:
    """Cost of the time the machines ran so far, from their start to now (or to `until`), at list prices."""
    hours = ((until or time.time()) - state.get("running_at", state["created_at"])) / 3600
    per_hour = prices.get("usd_per_hour")
    return {"hours": round(hours, 2), "usd": round(per_hour * hours, 2) if per_hour else None,
            "usd_per_hour": per_hour}


FULL_LOGS = "oabench-logs"  # folder on the benchmark machine for the full, gzipped container logs


def collect(env_dir: Path, aws: Aws | None = None, full_logs: bool = False) -> dict:
    """Copy each run folder of both machines and the container logs back. The containers on the benchmark machine
    belong to the last run, so only that run gets their logs: the last 3000 lines of each container always, and the
    full logs (gzipped, in `logs/`) when `full_logs` is set or a step of the run failed."""
    env_dir = Path(env_dir)
    state = _env(env_dir)
    runs = list(state.get("runs", {}))
    for run_name in runs:
        dst = env_dir / "runs" / run_name
        dst.mkdir(parents=True, exist_ok=True)
        rsync(env_dir, _remote(env_dir, "load", f"{REPO_DIR}/results/{run_name}/"), f"{dst}/load-machine/")
        rsync(env_dir, _remote(env_dir, "load", f"{REPO_DIR}/results/{run_name}.log"), str(dst / "run.log"))
        rsync(env_dir, _remote(env_dir, "bench", f"{REPO_DIR}/results/{run_name}/"), f"{dst}/bench-machine/")
        if run_name != runs[-1]:
            continue
        logs = ssh(env_dir, "bench", "for c in $(docker ps -a --format '{{.Names}}' | grep oabench); do "
                                     "echo \"== $c\"; docker logs --tail 3000 $c 2>&1; done", check=False)
        (dst / "container-logs.txt").write_text(logs.stdout)
        run_log = dst / "run.log"
        if full_logs or (run_log.exists() and " FAIL" in run_log.read_text()):
            ssh(env_dir, "bench", f"mkdir -p {FULL_LOGS} && for c in $(docker ps -a --format '{{{{.Names}}}}' | "
                                  f"grep oabench); do docker logs --timestamps $c 2>&1 | gzip > {FULL_LOGS}/$c.log.gz; "
                                  "done")
            rsync(env_dir, _remote(env_dir, "bench", f"{FULL_LOGS}/"), f"{dst}/logs/")
    if aws:
        state["cost_so_far"] = cost(state, plan(aws, state["config"]))
        _save(env_dir, state)
    return state


def down(aws: Aws, env_dir: Path, collect_first: bool = True) -> dict:
    """Collect (with the full logs) while the machines run, then terminate them and delete what `up` created. When
    the machines are already gone (for example after the time limit), there is nothing to collect: only the
    deletes run. A failed collect from running machines stops here, before anything is terminated."""
    env_dir = Path(env_dir)
    state = _env(env_dir)
    name = state["name"]
    found = aws("ec2", "describe-instances", "--filters", f"Name=tag:{TAG},Values={name}",
                "Name=instance-state-name,Values=pending,running,stopping,stopped")
    ids = [i["InstanceId"] for r in found.get("Reservations", []) for i in r["Instances"]]
    running = [i for r in found.get("Reservations", []) for i in r["Instances"]
               if i.get("State", {}).get("Name") == "running"]
    if running and collect_first and state.get("runs") and not aws.dry_run:
        collect(env_dir, full_logs=True)
    if ids:
        aws("ec2", "terminate-instances", "--instance-ids", *ids)
        aws("ec2", "wait", "instance-terminated", "--instance-ids", *ids)
    if state.get("security_group"):
        for attempt in range(12):  # the network interfaces of terminated machines can take a minute to go
            try:
                aws("ec2", "delete-security-group", "--group-id", state["security_group"])
                break
            except RuntimeError:
                if attempt == 11:
                    raise
                time.sleep(10)
    if state.get("key_name"):
        aws("ec2", "delete-key-pair", "--key-name", state["key_name"])
    state["destroyed_at"] = time.time()
    state["cost"] = cost(state, plan(aws, state["config"]), until=state["destroyed_at"])
    _save(env_dir, state)
    (env_dir / "ssh-key").unlink(missing_ok=True)
    return state


def leftovers(aws: Aws) -> dict:
    """Every resource with the oabench tag that still exists, in this region."""
    inst = aws("ec2", "describe-instances", "--filters", f"Name=tag-key,Values={TAG}",
               "Name=instance-state-name,Values=pending,running,stopping,stopped")
    groups = aws("ec2", "describe-security-groups", "--filters", f"Name=tag-key,Values={TAG}")
    keys = aws("ec2", "describe-key-pairs", "--filters", f"Name=tag-key,Values={TAG}")
    return {"instances": [i["InstanceId"] for r in inst.get("Reservations", []) for i in r["Instances"]],
            "security_groups": [g["GroupId"] for g in groups.get("SecurityGroups", [])],
            "key_pairs": [k["KeyName"] for k in keys.get("KeyPairs", [])]}
