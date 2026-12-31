# openarch-benchmark

> [!IMPORTANT]
> **Not an official Hyland product.** This benchmark is not Hyland OpenArch. It is in the [AlfrescoLabs](https://github.com/AlfrescoLabs) organization on GitHub because Hyland does not officially support it. Hyland OpenArch itself is at [github.com/hyland/OpenArch](https://github.com/hyland/OpenArch).

A benchmark for [Hyland OpenArch](https://github.com/hyland/OpenArch) that anyone can run again and get the same numbers. The data, the embeddings, the code, the versions, the settings and the machines are all fixed. One command builds the environment on Amazon EC2, loads the data, runs every measure, writes the report and removes the environment.

## Status

Version 0.3. The generator, the embeddings step, the reference deployment, the loader (it can resume a stopped load) and the measures work, and one command runs them all on one machine. The results below go up to 1 million documents. The EC2 environment as code (separate benchmark and load machines, time limit, cost estimate) has run 1 million documents on fresh machines. The design is in [docs/design.md](docs/design.md). The work is tracked in issue [#1](https://github.com/AlfrescoLabs/openarch-benchmark/issues/1).

## What it measures

Hyland OpenArch on one node: the engine with its MongoDB and OpenSearch, through the engine REST API.

| Measure | Question it answers |
| --- | --- |
| Ingest | How fast are documents, access lists, content and embeddings stored, and when does search find the last one? |
| Search speed | Latency and throughput of HXQL full-text and vector search, as each user, at several numbers of concurrent users. |
| Time to searchable | How long after a write does search show a new document, a new version and a deleted document, idle and under load? |
| Permission correctness | Does each user get every document they may read, and nothing else? Results are compared with an oracle built from the generated data. |
| Search quality | Do the right documents come back for each user (hit rate, MRR, nDCG) on a golden set? |
| Resources and cost | CPU, memory, disk and index size, and the EC2 cost of a run. |

Each measure runs at 10 thousand, 100 thousand and 1 million documents, with the defaults of the Hyland OpenArch compose files and with a tuned setup that holds only the changes a test showed are needed.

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

## Large documents

```bash
uv run oabench generate --size 10k --seed 42 --long   # writes data/engine-10k-s42-long
```

Content management systems hold contracts, manuals and books, not only short notes. With `--long`, a seeded set of documents grows to three size tiers: about 10 pages (25 thousand characters, 1% of the documents), about 100 pages (250 thousand, 0.1%) and a whole book (1 to 2 million, 0.03%). Each fact in a long document moves to a known depth (start, middle or end of the text), and every such fact gets a golden question. `search.json` then shows quality per size tier and per depth, and how often the 50 chunks of a vector search give fewer than 10 documents (one long document can fill the window). `load.json` shows the write time per tier. Without `--long`, the output is the same as before.

```bash
uv run oabench limits data/engine-10k-s42-long --run results/run1
```

Probes the engine on a running deployment, step by step until the first refusal: full text of 0.25 to 32 million characters in one document, 1 to 20 thousand vectors in one document (with the time until every vector is indexed and searchable), and names of 100 to 300 characters with and without `enforceSysName`. It writes `limits.json`. `summary.json` of a full run also has the index size per million characters of text.

## Second corpus: EnterpriseRAG-Bench

[EnterpriseRAG-Bench](https://github.com/onyx-dot-app/EnterpriseRAG-Bench) (MIT) is an outside dataset: about 500 thousand synthetic documents of a fictional company (chat, email, tickets, wiki, drive, CRM, code reviews, meeting notes) and 500 questions with gold documents. It has no permissions, so the benchmark adds a seeded permission layer of its own.

```bash
uv run oabench erb --docs 10000 --seed 42    # every gold document plus a seeded sample; leave out --docs for all
uv run oabench verify data/erb-10k-s42
```

One command downloads the pinned files (the Hugging Face dataset at revision `69916e3`, and the document paths and employee directory from the GitHub repository at commit `d36685e`), checks their SHA-256 and builds the corpus in the same layout as `generate`, so every step below works on it. The checksums are in `manifest.json` and in `search.json`. The dataset asks that its files never end up in training data: they stay in `data/`, which git ignores.

The permission layer comes from the source path of each document, the email headers and the employee directory. Users are the people of the directory; groups are the departments, inside an all-staff group. A mailbox is readable by its owner, and each thread also by the people in its From, To and Cc lines. A chat channel is readable by the departments that work there plus a seeded tenth of the others. Wiki spaces, shared drives, ticket projects, repositories, meeting folders and CRM records are readable by the departments of a fixed table. A personal drive file has a seeded owner, and a seeded 3% of the other documents name 3 to 8 readers of their own. The same seed gives byte-identical output.

Limits: the scores are retrieval only (the dataset's answer metrics need a model judge), so they do not compare with its leaderboard. The text is folded to ASCII. Title questions for HXQL full-text search use the title of a gold document, because the dataset questions are written for semantic search. The permission layer is ours, not part of the dataset.

## Compute the embeddings

Needs a local OpenAI-compatible model server, for example Docker Model Runner with `docker model pull ai/mxbai-embed-large`.

```bash
uv run oabench embed data/engine-10k-s42         # once per corpus
uv run oabench embed-check data/engine-10k-s42   # embed a sample again, compare, and check the model digest
```

The vectors go to `embeddings/<model>/` in the corpus folder, with the chunks, the model digest, the chunking rule and the checksums in `meta.json`. Every run loads these files, so every run searches the same vectors. Two embed runs give vectors that differ in the last bits (the model server does not give byte-identical floats), which is why the benchmark computes them once. `embed-check` embeds a sample again and passes when every vector has a cosine of at least 0.9999 with the stored one and the model digest is the same. The loader refuses vectors whose checksums, model or corpus do not match.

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

`load` writes the folders and documents with their access lists, every version (file and full text) and the stored vectors, and reports the total time and the documents, versions and vectors per second in `load.json`. It refuses vectors that do not match the corpus or the model. It records each finished folder, document and version in `load-journal.jsonl`, and prints its progress every minute. If a load stops, `load --resume` continues it: it skips the finished items and keeps what the engine already holds of the items that were in progress.

By default, `load` writes the text of each version into `sys_fulltextBinary`, which the engine does not expose to HXQL, so full-text search sees names, titles and descriptions only. `load --body-text` (and `run --body-text`, `fresh --body-text`) also writes it the way App for OpenArch does: into the ingest property `contentLake_extractedText` of the CinRemote mixin, which the engine folds into its `sys_fulltext` index, so HXQL full-text search covers the body. Body text is opt-in for now: with large documents it changes the index size and the search results a lot, and those runs are still being checked. `load.json` and `summary.json` name the mode in `text_mode`.

## Search measures

```bash
uv run oabench search data/engine-10k-s42 --run results/run1
```

Runs every golden question as the administrator, as users who may read a right document and as users who may read none, through HXQL full-text search (title questions, and the body questions as keywords, which find body text only with `--body-text`) and vector search (body questions). It writes `search.json` with leaks and misses against the oracle (also per kind of access list), hit rate, MRR and nDCG, latency, and the time the engine spends on authentication per request. Any leak fails the run.

```bash
uv run oabench speed data/engine-10k-s42 --run results/run1
```

Each search path runs on its own at 1, 8 and 32 concurrent users, 20 seconds per level, with the questions in a seeded random order. The client runs in several processes (4 users each), so one Python process does not limit the rate. `speed.json` has the throughput, the latency and the CPU and memory of each container per level. Every result is checked against the oracle here too.

```bash
uv run oabench fresh data/engine-10k-s42 --run results/run1
```

Measures the time from a write until a search shows it. Each probe document goes through three changes: new, new version (until the new state is found and the old state is gone) and delete. Each change is searched with HXQL full-text (a unique word in the title) and with vector search (a probe vector is a corpus vector with a little noise, and a hit counts only when its vector is the probe vector). The clock starts when the write call returns and stops when a search shows the change, so the delay is the indexing lag at the resolution of one search. 50 probes run idle and 50 while a background batch writes corpus documents with 16 workers (at most 20,000). The probes live in their own folder, which is deleted at the end. `fresh.json` has p50, p95, p99 and the maximum per change and path, the gap (how long a new version has no vector at all), and one row per probe with its start time. When the corpus has large documents (`generate --long`), a `large` condition runs first: for 3 documents of each size tier it writes a copy, then a new version, and reports per tier the time until every vector is indexed and searchable, the time until the old vectors are gone, and how much the vector and document indices grow per million characters (approximate, because OpenSearch merges segments). A change that is not visible after 600 seconds fails the run, unless the vector is in the index and the approximate search does not return it: that case is counted apart as a recall miss.

## Full run

```bash
uv run oabench run data/engine-10k-s42 --run results/run1 --settings defaults
```

Starts a fresh deployment, loads the corpus, checks reads, runs the search, speed and time to searchable measures, then stops the deployment and removes its data. `summary.json` in the run folder has the result (PASS or FAIL), every number and every version. A 100 thousand document run takes about 3 hours on an 8 vCPU machine.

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

`up` creates a key pair, a security group (SSH from your address only, all traffic between the two machines) and two machines: one for Hyland OpenArch and one for the loader and the measures. Each machine shuts down after the time limit, and AWS then deletes it, so an interrupted run does not keep costing money. `run` copies the code at the current commit and the corpus, starts the deployment on the benchmark machine and the measures on the load machine in the background. `collect` copies the results and the container logs back (the full logs when a step failed); run it now and then during a long run, because the results on the machines are gone after the time limit. `down` collects once more and writes the cost of the time used to the environment folder before it deletes the machines. Add `--dry-run` to any command to print the AWS commands without running them. The step-by-step plan for the reference runs, with times and costs, is in [docs/ec2-runbook.md](docs/ec2-runbook.md).

## Results

Three sets of results, all with seed 42: 1 million documents on two EC2 machines (30 December 2026, [below](#1-million-documents-on-ec2)), 10 thousand and 100 thousand documents on one EC2 machine (16 December 2026), and 1 million documents on a laptop (18 December 2026, [below](#1-million-documents-on-a-laptop)).

All of them load names and titles only for full-text search (the default, see "Load and check"). The 1 million EC2 run used version 0.3, the others versions 0.1 and 0.2.

### 1 million documents on EC2

One run with the tuned settings, 30 December 2026. A first run on 29 December on fresh machines of the same types gave the same results.

- **Machines:** in eu-west-1, Ubuntu 24.04. Hyland OpenArch on an m7i.4xlarge (16 vCPU, 64 GB memory) with a 300 GB gp3 disk at its default speed (125 MB/s, 3,000 IOPS). The loader and the measures on a separate c7i.2xlarge (8 vCPU, 16 GB). The plan is in [docs/ec2-runbook.md](docs/ec2-runbook.md).
- **Versions:** the same engine, MongoDB, OpenSearch and embedding model as below, and [deploy/settings/tuned.env](deploy/settings/tuned.env).
- **Corpus:** the same 1 million corpus as on the laptop: 1,000,000 documents with 1,162,638 versions, 144,507 access lists, 1,488,018 text chunks with their vectors.
- **Time and cost:** the run took 15.2 hours (load 14.0 hours, search 45 minutes, time to searchable 17 minutes) and cost 20.74 USD at on-demand list prices.

#### Permission correctness

No leak: 44,499 searches (36,726 in the search measure, 7,773 in the speed measure), every result checked against the oracle. Reads of single documents matched the oracle on every sampled pair (782 pairs), and every document had exactly the vectors of its latest version. Vector search left out no readable document (2,553 checks), and HXQL full-text search none either (16,163 checks).

#### Load, speed and quality

| | 1M on EC2 |
| --- | --- |
| Load, documents per second (16 writers) | 24.5, from the first document to the last (11.3 hours) |
| Later versions per second | 24.1 |
| HXQL latency p50 / p95, 1 user (ms) | 77 / 84 |
| Vector latency p50 / p95, 1 user (ms) | 210 / 258 |
| HXQL searches per second, 8 / 32 users | 100 / 180 |
| Vector searches per second, 8 / 32 users | 34 / 54 |
| HXQL hit@10 / MRR (title questions) | 1.00 / 0.92 |
| Vector hit@10 / MRR (body questions) | 0.84 / 0.56 |
| Vector index size (GB) | 38.6 (1,279,096 vectors) |
| Time to searchable p95, idle: new document, HXQL / vector (ms) | 623 / 988 |

- **The run did not pass, because of refused requests at the start of the vector questions.** The search measure runs the title questions first. When the vector questions began, the vector index was not yet in memory, and single vector searches took up to 60 seconds while it was read from the disk. After that, the engine refused every search that needed OpenSearch for 5.7 minutes, with HTTP 503 "OpenSearch is unavailable (circuit breaker open)": 5,268 of 36,726 searches. They are left out of the quality and latency numbers. With the index in memory, the same deployment then ran the speed measure up to 32 users without a single refused request. Reading a 38.6 GB index at 125 MB/s takes about 5 minutes, so a faster disk or a warm-up before the first vector searches is the first thing to try.
- **Under a steady write load, search falls behind on these machines.** While a background batch wrote about 21 documents per second, a new document needed p50 16 seconds and p95 97 seconds until a search showed it (the write call returned in about 0.7 seconds), and the delay grew while the batch ran. A 10 thousand run on the same machine types shows the same, and the laptop does not (p95 1.4 seconds), so it does not come from the size of the index. Deletes were visible at once (p95 under 130 ms).
- **The load is slower than on the laptop:** 24.5 documents per second against 41.4. The EC2 runs do not sample the containers yet, so the limit is not measured.
- Compared with the laptop, vector latency at 1 user is about the same, and HXQL a little higher. The machine has 64 GB of memory, enough for the whole vector index once it is warm.

The reports are in [reports/2026-12-30-ec2-1m/](reports/2026-12-30-ec2-1m/): `deployment.json`, `load.json`, `check.json`, `search.json` (with `refusals`: status, path and time of the refused requests), `speed.json` and `fresh.json`.

### 10 thousand and 100 thousand documents on EC2

One run per corpus size, with the default settings.

- **Machine:** one Amazon EC2 g5.2xlarge in eu-west-1 (8 vCPU, 32 GB memory, Ubuntu 24.04, Docker 29.4). The GPU is not used: the question vectors are stored with the corpus. The load client runs on the same machine, so it takes CPU from the engine. Numbers with a separate load machine will come with the EC2 environment.
- **Versions:** engine `ghcr.io/hyland/openarch-app-jvm:1.0.959` (`sha256:ba6d078b...`), MongoDB 7.0.39, OpenSearch 2.19.6, all pinned by digest in [deploy/versions.env](deploy/versions.env). Embeddings: `ai/mxbai-embed-large` (1024 dimensions) on Docker Model Runner.
- **Corpus at 100 thousand:** 1,000 users, 1,094 groups, 5,026 folders, 100,000 documents with 116,414 versions, 14,617 access lists. 10 thousand has the same shape.

#### Permission correctness

No leak: 88,714 searches (69,664 in the search measure, 19,050 in the speed measure), every result checked against the oracle. No user got a document they may not read. Reads of single documents matched the oracle on every sampled pair.

Vector search sometimes leaves out a document that the user may read and that the administrator gets for the same question: 0 to 1 of about 1,280 checks at 10 thousand, 3 to 6 of about 4,730 checks at 100 thousand (up to 0.13%). HXQL full-text search had no miss.

#### Speed and quality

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

### 1 million documents on a laptop

One run, 17 and 18 December 2026. These numbers are not EC2 reference numbers: they show what the benchmark and Hyland OpenArch do at 1 million documents on one laptop.

- **Machine:** an Apple silicon laptop, Docker Desktop with 18 CPUs and 36 GB of memory for the containers. The load client runs on the same machine.
- **Versions:** the same engine, MongoDB, OpenSearch and embedding model as above.
- **Corpus:** 5,000 users, 10,410 groups, 50,026 folders, 1,000,000 documents with 1,162,638 versions, 144,507 access lists, 1,488,018 text chunks with their vectors.

#### Permission correctness

No leak: 64,116 searches (27,994 in the search measure, 36,122 in four speed runs), every result checked against the oracle. Reads of single documents matched the oracle on every sampled pair (782 pairs), and every document had exactly the vectors of its latest version. Vector search left out a readable document in 3 of 3,168 checks (0.09%). HXQL full-text search had no miss.

#### Load, speed and quality

| | 1M |
| --- | --- |
| Load, documents per second (16 writers) | 41.4, from the first document to the last (6.7 hours) |
| Later versions per second | 40.0 |
| HXQL latency p50 / p95, 1 user (ms) | 68-71 / 79-83 |
| Vector latency p50 / p95, 1 user, warm (ms) | 154-236 / 273-1080 |
| HXQL searches per second, 8 users | 114-117 |
| Vector searches per second, 8 users | 39-46 |
| HXQL hit@10 / MRR (title questions) | 1.00 / 0.92 |
| Vector hit@10 / MRR (body questions) | 0.84 / 0.55 |
| Vector index size (GB) | 38.5 (1,279,096 vectors) |
| Data on disk, all volumes (GB) | about 88 |

Ranges are over the four speed runs. Compared with earlier 100 thousand runs on the same laptop (37 to 46 documents per second, HXQL p50 about 59 ms at 1 user), the load keeps its rate and HXQL latency grows a little. What changes at 1 million:

- **Vector search needs the index in memory.** The 38.5 GB vector index does not fit in 36 GB, so the first searches after the load read from disk: vector p50 642 ms and p95 4.0 s in the search measure. Once the index is warm, p50 is about 160 ms at 1 user. The EC2 benchmark machine has 64 GB for this reason.
- **Vector quality drops** from hit@10 0.88 at 100 thousand to 0.84 for the readers, and to 0.53 for the administrator, who sees the whole corpus. Most of the drop comes from the corpus: 10 times more documents with similar template texts. An exact search over every vector, on a sample of 20 questions, found the right document for 45% of them, and the engine for 30%.
- **The defaults refuse requests at 32 concurrent users.** With the engine's repository pool of 20 connections, slow vector searches use up the pool, and the engine answers HTTP 503 "Too many connections": 61 and 56 refused vector searches in two runs. The `tuned` settings file raises the pool to 64 (`nuxeo.dbs.max-pool-size`): no refusal in two runs, with the same throughput. The tuned runs used the values of [deploy/settings/tuned.env](deploy/settings/tuned.env), named `dbpool64` at the time.
- **The users file has a size limit.** The engine reads at most 3 MB of users file. The 1 million directory needs short group names in that file (the benchmark writes them; the group ids, and so the access lists, do not change).
- Throughput at 32 users is not in the table: on a laptop, Docker Desktop's port forwarding limits it, not the engine.

The reports are in [reports/2026-12-18-laptop-1m/](reports/2026-12-18-laptop-1m/): `deployment.json` (defaults), `load.json`, `check.json`, `search.json`, and `speed-defaults-1.json`, `speed-defaults-2.json`, `speed-tuned-1.json`, `speed-tuned-2.json`.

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
