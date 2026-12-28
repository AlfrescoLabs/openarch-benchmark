# Benchmark design

## Goal

Measure Hyland OpenArch on one node, in a way that anyone can run again and get the same numbers. The benchmark
answers five questions:

1. How fast does Hyland OpenArch store documents, their access lists and their embeddings?
2. How fast does it answer full-text (HXQL) and vector searches, as each user, at several numbers of concurrent users?
3. Does every search return only what the user may read, and everything the user may read?
4. How good are the search results on a fixed corpus with fixed embeddings?
5. What does a run use (CPU, memory, disk, index size) and cost on Amazon EC2?

Each answer is given at 10 thousand and 100 thousand documents. 1 million documents comes later.

## What is measured

Hyland OpenArch itself: the engine (`ghcr.io/hyland/openarch-app-jvm`), with its MongoDB and OpenSearch. Nothing
else is in the measured path. The benchmark talks to the engine REST API directly.

Not measured: App for OpenArch, connectors, source repositories, and clusters of more than one node.

## Reference deployment

The benchmark owns its deployment: one Docker Compose file in this repository, built from the official images.

- Images are pinned by digest: the engine, MongoDB and OpenSearch. The report lists every digest.
- Settings: `defaults`, the values of the compose files in the Hyland OpenArch repository (for example, an
  OpenSearch heap of 512 MB). Every run records the settings it used. One-change experiments go in
  `deploy/settings/experiments/` while they are tested. A change without a gain is removed, and its result is listed
  under Open points. A `tuned` file that beats the defaults is
  the goal: a change joins it only after a short test shows a gain on its target measure, with no loss elsewhere.
- The EC2 environment uses the AWS CLI from `oabench ec2`, not Terraform: two machines and one security group need
  no state file, every resource carries the tag `oabench-env=<name>`, so `down` and `leftovers` find them again,
  and the whole benchmark stays in one language. The time limit is on the machines themselves (`shutdown` at boot,
  with terminate on shutdown), so it works even when the computer that started the run is gone.
- The benchmark machine and the load machine are separate on EC2, so load generation does not take resources from
  the engine. On one machine (a laptop, or the first results), both share it and the report says so. The load
  client runs in several processes, so the client itself does not limit the rate.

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

## Corpus

- A seeded generator makes the users, groups, folders, documents, versions, access lists, the oracle (who may read
  what) and the golden set (questions with one right document). The same seed gives byte-identical files.
- Access lists use allow entries for users and groups, and folders that do not inherit. Groups are written flat into the users file of the engine; the oracle resolves nested groups the same
  way, so the result is equal.
- Text is plain text. Office and PDF files are out of scope for the first version.
- Large documents, optional (`generate --long`): size tiers up to a whole book, facts at known depths; quality per
  tier and depth, the vector window, write time per tier, and an engine limits probe (`oabench limits`).
- Second corpus, optional: EnterpriseRAG-Bench (MIT), pinned by revision and SHA-256, with a seeded permission
  layer of our own built from the source paths, the email headers and the employee directory. Same layout as the
  generated corpus; its questions can have several right documents. Retrieval metrics only.

## Embeddings

The engine stores and searches vectors, but does not compute them. The benchmark computes them once per corpus:

- A fixed chunking rule and a pinned local model (name and digest in the report).
- The vectors are stored next to the corpus, with a checksum, and every run loads the same vectors.
- The time to compute them is reported apart from the engine numbers.

## Measures

| Measure | How |
| --- | --- |
| Ingest | Documents, access lists, content and vectors per second, and the time until a search finds the last document. |
| Search speed | Latency p50, p95 and p99 and throughput for HXQL full-text and vector search, at 1, 8 and 32 concurrent users. |
| Time to searchable | Delay p50, p95, p99 and maximum from a write until HXQL full-text and vector search show it, for a new document, a new version (new state found, old state gone) and a delete; idle and while a background batch loads. |
| Permission correctness | Every result of every search is checked against the oracle. A result the user may not read fails the run. |
| Search quality | Hit rate at 1, 5 and 10, MRR and nDCG on the golden set, for each user who may read the right document. |
| Resources and cost | CPU, memory and disk per container, index size in OpenSearch and MongoDB, EC2 cost per run. |

Each measure runs at least twice on a fresh deployment, and the report shows the spread. The first results have
one run per corpus size and settings file.

## Results

The numbers and the reports are public, in the README and in `reports/`. Engine findings go to the Hyland
OpenArch team first.

## Open points

- EC2 instance types for the benchmark and load machines (the first results used one g5.2xlarge in eu-west-1).
- How many users the users file can hold before startup or login slows down.
- The `tuned` file: the limits up to 100 thousand documents are the engine CPU (it checks the password on every
  request) and, from a laptop, the path to the engine. Larger heaps and a larger MongoDB cache gave no gain.
  On a laptop at 10 thousand documents, these gave no gain over the defaults either: an async OpenSearch
  translog, a 5 s refresh interval, the Parallel and ZGC garbage collectors (the image default is G1), and 24 or 32
  load writers (more writes per second, but not more searchable documents per second). At 1 million documents the
  engine's repository pool of 20 connections refuses concurrent vector searches (HTTP 503); a pool of 64 stops
  that, with the same throughput, so it is the first value in `tuned`. Candidates left: more engine
  vCPU with a separate load machine, the CPU type, and memory for the file cache at 1 million documents, which the
  Lucene HNSW vector index reads through.
