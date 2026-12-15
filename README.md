# openarch-benchmark

> [!IMPORTANT]
> **Not an official Hyland product.** This benchmark is not Hyland OpenArch. It is in the [AlfrescoLabs](https://github.com/AlfrescoLabs) organization on GitHub because Hyland does not officially support it. Hyland OpenArch itself is at [github.com/hyland/OpenArch](https://github.com/hyland/OpenArch).

A benchmark for [Hyland OpenArch](https://github.com/hyland/OpenArch) that anyone can run again and get the same numbers. The data, the embeddings, the code, the versions, the settings and the machines are all fixed. One command builds the environment on Amazon EC2, loads the data, runs every measure, writes the report and removes the environment.

## Status

In development. The generator runs locally. The reference deployment, the loader, the measures and the EC2 environment are not built yet. The design is in [docs/design.md](docs/design.md). The work is tracked in issue [#1](https://github.com/AlfrescoLabs/openarch-benchmark/issues/1).

## What it measures

Hyland OpenArch on one node: the engine with its MongoDB and OpenSearch, through the engine REST API.

| Measure | Question it answers |
| --- | --- |
| Ingest | How fast are documents, access lists, content and embeddings stored, and when does search find the last one? |
| Search speed | Latency and throughput of HXQL full-text and vector search, as each user, at several numbers of concurrent users. |
| Permission correctness | Does each user get every document they may read, and nothing else? Results are compared with an oracle built from the generated data. |
| Search quality | Do the right documents come back for each user (hit rate, MRR, nDCG) on a golden set? |
| Resources and cost | CPU, memory, disk and index size, and the EC2 cost of a run. |

Each measure runs at 10 thousand and 100 thousand documents, with two settings files: the defaults of the Hyland OpenArch compose files, and a documented tuned setup.

## Rules

- **Synthetic data only.** A seeded generator makes every document, user and group. No real documents, names or customer data.
- **Everything pinned.** The report lists the image digests, the settings, the embedding model and its digest, the EC2 instance types, the region and the machine image.
- **Same input every run.** Embeddings are computed once per corpus with a local model and stored next to it, so every run loads the same vectors.
- **Cost guard.** Each run prints a cost estimate first, and every environment stops itself after a time limit.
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

The permission rule: walk from the document up to the root. The closest level with an entry that matches the user (directly or through a group) decides. A level that does not inherit stops the walk. No matching entry means no access. The default profile, `engine`, uses only allow entries and folders that do not inherit, which is what Hyland OpenArch stores. The `full` profile adds deny entries; at one level, deny wins over allow.

## Compute the embeddings

Needs a local OpenAI-compatible model server, for example Docker Model Runner with `docker model pull ai/mxbai-embed-large`.

```bash
uv run oabench embed data/engine-10k-s42         # once per corpus
uv run oabench embed-check data/engine-10k-s42   # embed a sample again, compare, and check the model digest
```

The vectors go to `embeddings/<model>/` in the corpus folder, with the chunks, the model digest, the chunking rule and the checksums in `meta.json`. Every run loads these files, so every run searches the same vectors. Two embed runs give vectors that differ in the last bits (the model server does not give byte-identical floats), which is why the benchmark computes them once.

## Start the reference deployment

Needs Docker with Compose. The deployment is in [deploy/](deploy/): the images pinned by digest in `versions.env`, and one settings file per setup in `settings/`.

```bash
uv run oabench deploy up --data data/engine-10k-s42 --run results/run1 --settings defaults   # or tuned
uv run oabench deploy down --run results/run1 --wipe                                       # --wipe removes the data
```

`up` writes the users file of the engine from the corpus (with one administrator, whose password goes to `results/run1/admin.secret`), starts the engine, MongoDB and OpenSearch, and waits until they are healthy. `deployment.json` in the run folder records the images, the settings and the machine.

## Load and check

```bash
uv run oabench load data/engine-10k-s42 --run results/run1    # needs 'deploy up' and 'embed' first
uv run oabench check data/engine-10k-s42 --run results/run1   # sample of reads as users and admin vs the oracle
```

`load` writes the folders and documents with their access lists, every version (file and full text) and the stored vectors, and reports the time and rate in `load.json`. It refuses vectors that do not match the corpus or the model.

## Search measures

```bash
uv run oabench search data/engine-10k-s42 --run results/run1
```

Runs every golden question as the administrator, as users who may read a right document and as users who may read none, through HXQL full-text search (title questions) and vector search (body questions). It writes `search.json` with leaks and misses against the oracle, hit rate, MRR and nDCG, latency, and the time the engine spends on authentication per request. Any leak fails the run.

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
