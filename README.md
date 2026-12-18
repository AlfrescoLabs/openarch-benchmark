# openarch-benchmark

> [!IMPORTANT]
> **Not an official Hyland product.** This benchmark is not Hyland OpenArch. It is in the [AlfrescoLabs](https://github.com/AlfrescoLabs) organization on GitHub because Hyland does not officially support it. Hyland OpenArch itself is at [github.com/hyland/OpenArch](https://github.com/hyland/OpenArch).

A benchmark for [Hyland OpenArch](https://github.com/hyland/OpenArch) that anyone can run again and get the same numbers. The data, the embeddings, the code, the versions, the settings and the machines are all fixed. One command builds the environment on Amazon EC2, loads the data, runs every measure, writes the report and removes the environment.

## Status

Version 0.1. The generator, the embeddings step, the reference deployment, the loader and the measures work, and one command runs them all on one machine. The first results are below. The EC2 environment as code (separate benchmark and load machines, cost guard) is not built yet. The design is in [docs/design.md](docs/design.md). The work is tracked in issue [#1](https://github.com/AlfrescoLabs/openarch-benchmark/issues/1).

## What it measures

Hyland OpenArch on one node: the engine with its MongoDB and OpenSearch, through the engine REST API.

| Measure | Question it answers |
| --- | --- |
| Ingest | How fast are documents, access lists, content and embeddings stored, and when does search find the last one? |
| Search speed | Latency and throughput of HXQL full-text and vector search, as each user, at several numbers of concurrent users. |
| Permission correctness | Does each user get every document they may read, and nothing else? Results are compared with an oracle built from the generated data. |
| Search quality | Do the right documents come back for each user (hit rate, MRR, nDCG) on a golden set? |
| Resources and cost | CPU, memory, disk and index size, and the EC2 cost of a run. |

Each measure runs at 10 thousand and 100 thousand documents, with the defaults of the Hyland OpenArch compose files.

## Rules

- **Synthetic data only.** A seeded generator makes every document, user and group. No real documents, names or customer data.
- **Everything pinned.** The report lists the image digests, the settings, the embedding model and its digest, the EC2 instance types, the region and the machine image.
- **Same input every run.** Embeddings are computed once per corpus with a local model and stored next to it, so every run loads the same vectors.
- **Cost guard (with the EC2 environment).** Each run prints a cost estimate first, and every environment stops itself after a time limit.
- **Any leak fails the run.** A result that a user may not read is never reported as a small number.

## Generate a corpus

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv run oabench generate --size 10k --seed 42   # sizes: 1k, 10k, 100k, 1m
uv run oabench verify data/engine-10k-s42      # checksums, and the oracle against the permission rule
uv run oabench may-read data/engine-10k-s42 <user> <document id>
uv run pytest
```

The output folder holds the users and groups, the folders and documents with their access entries, the text of each document version, the oracle (the readers of each document) and the golden set. `manifest.json` lists the counts and the SHA-256 of every file. The same seed gives byte-identical output.

The permission rule: walk from the document up to the root. The closest level with an entry that matches the user (directly or through a group) decides. A level that does not inherit stops the walk. No matching entry means no access. The default profile, `engine`, uses allow entries and folders that do not inherit. The `full` profile adds deny entries; at one level, deny wins over allow.

## Compute the embeddings

Needs a local OpenAI-compatible model server, for example Docker Model Runner with `docker model pull ai/mxbai-embed-large`.

```bash
uv run oabench embed data/engine-10k-s42         # once per corpus
uv run oabench embed-check data/engine-10k-s42   # embed a sample again, compare, and check the model digest
```

The vectors go to `embeddings/<model>/` in the corpus folder, with the chunks, the model digest, the chunking rule and the checksums in `meta.json`. Every run loads these files, so every run searches the same vectors. Two embed runs give vectors that differ in the last bits (the model server does not give byte-identical floats), which is why the benchmark computes them once.

## Start the reference deployment

Needs Docker with Compose. The deployment is in [deploy/](deploy/): the images pinned by digest in `versions.env`, and the settings files in `settings/`: `defaults` (the values of the Hyland OpenArch compose files) and `tuned` (the defaults plus the changes a test showed are needed, each with its reason and effect).

```bash
uv run oabench deploy up --data data/engine-10k-s42 --run results/run1 --settings defaults
uv run oabench deploy down --run results/run1 --wipe                                       # --wipe removes the data
```

`up` writes the users file of the engine from the corpus (with one administrator, whose password goes to `results/run1/admin.secret`), starts the engine, MongoDB and OpenSearch, and waits until they are healthy. `deployment.json` in the run folder records the images, the settings and the machine.

## Load and check

```bash
uv run oabench load data/engine-10k-s42 --run results/run1    # needs 'deploy up' and 'embed' first
uv run oabench check data/engine-10k-s42 --run results/run1   # sample of reads as users and admin vs the oracle
```

`load` writes the folders and documents with their access lists, every version (file and full text) and the stored vectors, and reports the time and rate in `load.json`. It refuses vectors that do not match the corpus or the model. It records each finished folder, document and version in `load-journal.jsonl`, and prints its progress every minute. If a load stops, `load --resume` continues it: it skips the finished items and keeps what the engine already holds of the items that were in progress.

## Search measures

```bash
uv run oabench search data/engine-10k-s42 --run results/run1
```

Runs every golden question as the administrator, as users who may read a right document and as users who may read none, through HXQL full-text search (title questions) and vector search (body questions). It writes `search.json` with leaks and misses against the oracle, hit rate, MRR and nDCG, latency, and the time the engine spends on authentication per request. Any leak fails the run.

```bash
uv run oabench speed data/engine-10k-s42 --run results/run1
```

Each search path runs on its own at 1, 8 and 32 concurrent users, 20 seconds per level, with the questions in a seeded random order. The client runs in several processes (4 users each), so one Python process does not limit the rate. `speed.json` has the throughput, the latency and the CPU and memory of each container per level. Every result is checked against the oracle here too.

## Full run

```bash
uv run oabench run data/engine-10k-s42 --run results/run1 --settings defaults
```

Starts a fresh deployment, loads the corpus, checks reads, runs the search and speed measures, then stops the deployment and removes its data. `summary.json` in the run folder has the result (PASS or FAIL), every number and every version. A 100 thousand document run takes about 3 hours on an 8 vCPU machine.

## EC2 environment

Needs the [AWS CLI](https://aws.amazon.com/cli/) with credentials, `ssh` and `rsync`. The machines, disk sizes, region and time limit are in [deploy/ec2.env](deploy/ec2.env).

```bash
uv run oabench ec2 plan                                   # machine image and cost estimate
uv run oabench ec2 up --env results/ec2-a --name a --yes  # two machines, tagged oabench-env=a
uv run oabench ec2 run data/engine-1m-s42 --env results/ec2-a --run-name 1m-tuned --settings tuned
uv run oabench ec2 status --env results/ec2-a --run-name 1m-tuned
uv run oabench ec2 down --env results/ec2-a               # copies the results back, then deletes everything
uv run oabench ec2 leftovers                              # anything with the tag that still exists
```

`up` creates a key pair, a security group (SSH from your address only, all traffic between the two machines) and two machines: one for Hyland OpenArch and one for the loader and the measures. Each machine shuts down after the time limit, and AWS then deletes it, so an interrupted run does not keep costing money. `run` copies the code at the current commit and the corpus, starts the deployment on the benchmark machine and the measures on the load machine in the background. `down` copies the results, the container logs and the cost of the time used to the environment folder before it deletes the machines. Add `--dry-run` to any command to print the AWS commands without running them.

## Results

First results, 16 December 2026. One run per corpus size, seed 42, with the default settings.

- **Machine:** one Amazon EC2 g5.2xlarge in eu-west-1 (8 vCPU, 32 GB memory, Ubuntu 24.04, Docker 29.4). The GPU is not used: the question vectors are stored with the corpus. The load client runs on the same machine, so it takes CPU from the engine. Numbers with a separate load machine will come with the EC2 environment.
- **Versions:** engine `ghcr.io/hyland/openarch-app-jvm:1.0.959` (`sha256:ba6d078b...`), MongoDB 7.0.39, OpenSearch 2.19.6, all pinned by digest in [deploy/versions.env](deploy/versions.env). Embeddings: `ai/mxbai-embed-large` (1024 dimensions) on Docker Model Runner.
- **Corpus at 100 thousand:** 1,000 users, 1,094 groups, 5,026 folders, 100,000 documents with 116,414 versions, 14,617 access lists. 10 thousand has the same shape.

### Permission correctness

No leak: 88,714 searches (69,664 in the search measure, 19,050 in the speed measure), every result checked against the oracle. No user got a document they may not read. Reads of single documents matched the oracle on every sampled pair.

Vector search sometimes leaves out a document that the user may read and that the administrator gets for the same question: 0 to 1 of about 1,280 checks at 10 thousand, 3 to 6 of about 4,730 checks at 100 thousand (up to 0.13%). HXQL full-text search had no miss.

### Speed and quality

| | 10K | 100K |
| --- | --- | --- |
| Load, documents per second (16 writers) | 16.0 | 17.2 |
| HXQL latency p50 / p95, 1 user (ms) | 86 / 97 | 83 / 93 |
| Vector latency p50 / p95, 1 user (ms) | 231 / 349 | 233 / 270 |
| HXQL searches per second, 8 users | 81 | 79 |
| Vector searches per second, 8 users | 28 | 25 |
| HXQL hit@10 / MRR (title questions) | 1.00 / 0.92 | 1.00 / 0.94 |
| Vector hit@10 / MRR (body questions) | 0.88 / 0.64 | 0.88 / 0.63 |
| Vector index size (GB) | 0.47 | 3.85 |
| OpenSearch memory, max (GB) | 1.7 | 1.8 |

- Latency barely grows from 10 thousand to 100 thousand documents.
- The load and the searches are limited by the engine CPU. At 32 users the rate does not grow past the 8 user numbers, because the machine is full (the containers use about 6 of the 8 vCPUs and the load client the rest), so 32 users is not in the table.
- Every request with HTTP Basic authentication checks the password hash again: about 70 ms of each request on this machine. It is part of every latency above.

The reports are in [reports/2026-12-16-g5.2xlarge/](reports/2026-12-16-g5.2xlarge/), one folder per run: `summary.json` with every number, `deployment.json` with every version and setting, and the raw report of each measure.

## How it works

```mermaid
flowchart LR
    G[Seeded generator] --> C[Corpus, users, groups, oracle, golden set]
    C --> V[Embeddings, computed once]
    C --> L[Loader]
    V --> L
    L --> E[Hyland OpenArch: engine, MongoDB, OpenSearch]
    M[Measures, as each user] --> E
    C --> M
    M --> R[Report]
```

## License

[Apache License 2.0](LICENSE).
