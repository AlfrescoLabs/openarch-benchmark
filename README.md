# openarch-benchmark

> [!IMPORTANT]
> **Not an official Hyland product.** This benchmark, App for OpenArch and the CLI for OpenArch are not Hyland OpenArch. They are in the [AlfrescoLabs](https://github.com/AlfrescoLabs) organization on GitHub because Hyland does not officially support them. Hyland OpenArch itself is at [github.com/hyland/OpenArch](https://github.com/hyland/OpenArch).

A benchmark for [Hyland OpenArch](https://github.com/hyland/OpenArch) and [App for OpenArch](https://github.com/AlfrescoLabs/content-lake-app) that anyone can run again and get the same numbers. The data, the sources, the code, the versions and the machines are all fixed. One command builds the environment on Amazon EC2, loads the data, runs every measure, writes the report and removes the environment.

## Status

In development. The generator runs locally. The loaders, the measures and the EC2 environment are not built yet. The work is tracked in issue [#1](https://github.com/AlfrescoLabs/openarch-benchmark/issues/1).

## Generate a corpus

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv run oabench generate --size 10k --seed 42   # sizes: 1k, 10k, 100k, 1m
uv run oabench verify data/10k-s42             # checksums, and the oracle against the permission rule
uv run oabench may-read data/10k-s42 <user> <document id>
uv run pytest
```

The output folder holds the users and groups, the folders and documents with their access entries, the text of each document version, the oracle (the readers of each document) and the golden set. `manifest.json` lists the counts and the SHA-256 of every file. The same seed gives byte-identical output.

The permission rule: walk from the document up to the root. The closest level with an entry that matches the user (directly, through a group or through nested groups) decides. At one level, deny wins over allow. A level that does not inherit stops the walk. No matching entry means no access.

## What it measures

| Measure | Question it answers |
| --- | --- |
| Permission correctness | Does each user get every document they may read, and nothing else? Results are compared with an oracle built from the generated data. |
| Freshness | How long does a change in a source take to show in search results: a new, changed or deleted document, or a permission change? |
| Retrieval quality | Do the right documents come back for each user (recall, MRR, nDCG), and do answers cite them faithfully? |
| Performance and cost | Ingest throughput, query latency at several numbers of users, CPU, memory, disk, index size, and the EC2 cost of a run. |
| Volume | The same measures at 10 thousand, 100 thousand and 1 million documents. |

## Rules

- **Synthetic data only.** A seeded generator makes every document, user and group. No real documents, names or customer data.
- **Everything pinned.** The report lists the image digests, the App for OpenArch commits, the model digests, the EC2 instance types, the region and the machine image.
- **Local models only.** Embeddings, answers and the judge model run on the benchmark machines with open models. No cloud model calls.
- **Cost guard.** Each run prints a cost estimate first, and every environment stops itself after a time limit.
- **Any leak fails the run.** A result that a user may not read is never reported as a small number.

## Sources

Alfresco, Nuxeo, a CMIS repository and a file share, set up as in [openarch-app](https://github.com/AlfrescoLabs/openarch-app). More sources join when they ship in an openarch-app release. The [sources matrix](https://github.com/AlfrescoLabs/openarch-app/blob/main/docs/sources.md) shows how each source keeps its permissions.

## How it works

```mermaid
flowchart LR
    G[Seeded generator] --> D[Corpus, users, groups]
    G --> O[Oracle and golden set]
    D --> L[Loaders]
    L --> S[Sources]
    S --> A[App for OpenArch]
    A --> E[Hyland OpenArch]
    M[Measures] --> A
    O --> M
    M --> R[Report]
```

1. The generator makes the corpus, the users and groups, the oracle (who may read what) and a golden set of questions with known answers. The same seed always gives the same output.
2. The loaders put the corpus into each source with its permissions, and check a sample against the oracle.
3. App for OpenArch ingests every source into Hyland OpenArch.
4. The measures run as each test user and compare the results with the oracle and the golden set.
5. The report (JSON and a readable page) lists every number, every pinned version and the cost of the run.

## License

[Apache License 2.0](LICENSE).
