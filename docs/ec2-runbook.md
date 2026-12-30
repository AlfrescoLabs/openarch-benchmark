# Run the benchmark on Amazon EC2

This is the plan for the reference runs on fresh EC2 machines, written so that anyone can run them. The `oabench ec2`
commands are tested with a fake AWS client only: they have not run on AWS yet. If a step fails, please open an
issue with the output.

The published results so far come from one EC2 machine with the load client on it (10 thousand and 100 thousand
documents) and from one laptop (1 million documents). This plan uses two machines, so the load client does not take
resources from Hyland OpenArch.

## What you need

- An AWS account where you may create EC2 instances, security groups and key pairs, read the public SSM parameters
  and the Price List API (`ec2:*` on these resources, `ssm:GetParameter`, `pricing:GetProducts`). The default VPC of
  the region must exist.
- The [AWS CLI](https://aws.amazon.com/cli/) version 2 with credentials, `ssh`, `rsync`, `git` and
  [uv](https://docs.astral.sh/uv/).
- For the embeddings: Docker with [Docker Model Runner](https://docs.docker.com/ai/model-runner/) and the model
  `ai/mxbai-embed-large`. The embeddings are computed once, on your computer.
- Free disk on your computer: about 10 GB for the 1 million corpus with its embeddings.

## The machines

They are set in [deploy/ec2.env](../deploy/ec2.env). Change the file before `up` if you need other values; every
value used is recorded in the environment folder.

| Role | Type | Disk | Why |
| --- | --- | --- | --- |
| Benchmark | m7i.4xlarge (16 vCPU, 64 GB) | 300 GB gp3 | The engine is CPU bound. At 1 million documents the vector index is about 40 GB and needs memory for the file cache. All data is about 90 GB. |
| Load | c7i.2xlarge (8 vCPU, 16 GB) | 60 GB gp3 | The loader, the measures and the corpus. |

Region `eu-west-1`, Ubuntu 24.04 (the current Canonical image, resolved at `up` and recorded), time limit 24 hours.

## Steps

### 1. The code

```bash
git clone https://github.com/AlfrescoLabs/openarch-benchmark.git
cd openarch-benchmark
git checkout v0.3.0
```

`ec2 run` copies the current commit to the machines and refuses a working tree with changes, so the report always
names one commit.

### 2. The corpus and its embeddings (on your computer)

```bash
uv run oabench generate --size 1m --seed 42      # about 3 min, 10 GB of memory at the peak
uv run oabench verify data/engine-1m-s42         # about 20 min
uv run oabench embed data/engine-1m-s42          # about 4 hours on Docker Model Runner (1.5 million chunks)
uv run oabench embed-check data/engine-1m-s42
```

For a first try, use `--size 10k` (seconds to generate, a few minutes to embed). The same seed gives the same
corpus, byte for byte; the embeddings can differ in the last bits between two embed runs, which is why they are
computed once and copied.

### 3. The plan and its cost

```bash
uv run oabench ec2 plan
```

It prints the machine image, the machine types and the on-demand list price per hour, and the highest possible
cost: the time limit times the price per hour of both machines and their disks. Nothing is created.

### 4. The machines

```bash
uv run oabench ec2 up --env results/ec2-a --name a --yes
```

It creates a key pair, a security group (SSH from your address only, all traffic between the two machines) and the
two machines, all tagged `oabench-env=a`. Each machine installs Docker and uv, and shuts down after the time limit;
AWS then terminates it. `up` returns when both machines are ready (a few minutes).

### 5. The runs

Run the defaults and the tuned settings one after the other on the same machines:

```bash
uv run oabench ec2 run data/engine-1m-s42 --env results/ec2-a --run-name 1m-defaults --settings defaults
uv run oabench ec2 status --env results/ec2-a --run-name 1m-defaults     # repeat until "end run"
uv run oabench ec2 run data/engine-1m-s42 --env results/ec2-a --run-name 1m-tuned --settings tuned
uv run oabench ec2 status --env results/ec2-a --run-name 1m-tuned
```

Each run copies the code and the corpus, starts a fresh deployment on the benchmark machine and then runs load,
check, search, speed and time to searchable on the load machine in the background. Your computer can sleep or go
offline meanwhile. A second run waits for the first to end and removes its deployment first.

Expected time at 1 million documents, from the laptop run: the corpus copy depends on your upload speed (7.7 GB),
the load about 7 hours, check a few minutes, search about 2 hours, speed a few minutes. Time to searchable is not
timed yet at this size; its background batch writes at most 20 thousand documents, so plan up to one hour. Plan
about 11 hours per run, so set `HOURS=30` in `deploy/ec2.env` before `up` for two runs. At 10 thousand documents a
run takes about 30 minutes.

A stopped load resumes by itself, up to three times.

### 6. The results

```bash
uv run oabench ec2 collect --env results/ec2-a
uv run oabench ec2 down --env results/ec2-a
uv run oabench ec2 leftovers
```

`collect` copies each run folder from both machines and the last 3000 lines of each container log to
`results/ec2-a/runs/<run>/`, and adds the cost of the time used so far to `ec2.json`. When a step of the run failed,
it also copies the full container logs, gzipped, to `logs/` in the run folder (`--full-logs` does it always).
Results and logs on the machines are gone after the time limit, so collect before it, for example once an hour
during a long run. `down` collects once more with the full logs while the machines run, then terminates them,
deletes the security group and the key pair, and writes the cost of the whole environment. `leftovers` lists
anything with the tag that still exists in the region; it should be empty.

In each run folder: `load.json` (rates and timings), `check.json` (reads against the oracle), `search.json` (leaks,
misses, quality, latency), `speed.json` (throughput, latency and resources per level), and `deployment.json` (every
version and setting). A run passes when there is no leak, no mismatch, no extra or missing vector and no refused
request.

## If something goes wrong

- The machines terminate themselves at the time limit, whatever happens on your computer. Run `oabench ec2
  leftovers` to see if a security group or key pair is left, and `oabench ec2 down` to remove it (with the
  machines gone, it skips the copy and only deletes).
- `--dry-run` on any `ec2` command prints the AWS commands and changes nothing.
- The engine and OpenSearch logs are in `container-logs.txt` (last lines) and `logs/` (full, after a failed
  step) after `collect`. `search.json` lists when and with which HTTP status the engine refused (`refusals`).
