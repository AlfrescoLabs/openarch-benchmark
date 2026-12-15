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
- Two settings files, and every run says which one it used:
  - `defaults`: the values of the compose files in the Hyland OpenArch repository (for example, an OpenSearch heap
    of 512 MB).
  - `tuned`: values sized for the machine (heaps, MongoDB cache, OpenSearch shards and refresh). Each value has a
    one-line reason in the file.
- The benchmark machine and the load machine are separate on EC2, so load generation does not take resources from
  the engine. On a laptop, both run on one machine and the report says so.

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
- Access lists use only what Hyland OpenArch stores: allow entries for users and groups, and folders that do not
  inherit. Groups are written flat into the users file of the engine; the oracle resolves nested groups the same
  way, so the result is equal.
- Text is plain text. Office and PDF files are out of scope for the first version.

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
| Permission correctness | Every result of every search is checked against the oracle. A result the user may not read fails the run. |
| Search quality | Hit rate at 1, 5 and 10, MRR and nDCG on the golden set, for each user who may read the right document. |
| Resources and cost | CPU, memory and disk per container, index size in OpenSearch and MongoDB, EC2 cost per run. |

Each measure runs at least twice on a fresh deployment, and the report shows the spread.

## Results

Findings go to the Hyland OpenArch team first. The method and the numbers become public after that.

## Open points

- EC2 instance types and region.
- The engine version to pin for the first report.
- How many users the users file can hold before startup or login slows down.
- The settings of the `tuned` file, from a first round of measurements.
