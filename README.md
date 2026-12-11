# searchbench

Side-by-side **relevance (P/R/F1, nDCG, MRR), security and cost** benchmark of **Azure Cosmos DB for NoSQL** and **Azure AI Search** over Spanish Word/PowerPoint files from **SharePoint Online** and **Azure Files**, with document permissions enforced in both engines.

See [`docs/test-plan.md`](docs/test-plan.md) for the hypotheses, test cases and phases.

## Why Python (not Go)
| Need | Go | Python |
|---|---|---|
| Azure AI Search data plane | No official Azure SDK package (REST only) | `azure-search-documents` (we use REST for exact API versions anyway) |
| Cosmos DB vector / full-text / hybrid | `azcosmos` supports vector queries; we could not confirm cross-partition `ORDER BY RANK RRF` support in the Go query engine | `azure-cosmos` documents hybrid queries |
| Azure Files SDDL with OAuth backup intent | `azfile` | `azure-storage-file-share` (`token_intent="backup"`) |
| Word / PowerPoint extraction | Limited third-party libraries | `python-docx`, `python-pptx` |
| Evaluation & statistics | Manual | Standard tooling |

## Layout
```
infra/                 Bicep: identity, ACR, Cosmos DB (vector + full-text, 2 containers), AI Search,
                       Azure OpenAI, storage, Container Apps jobs (manual + optional 15-min incremental),
                       Azure Files RBAC module. Resources tagged bench-engine=cosmos|search|shared.
infra/scripts/         grant-graph-permissions.sh (Graph + SharePoint app roles for the identity)
                       check-access.ps1 (Azure Files independent access check for the audit)
src/searchbench/
  sources/             sharepoint.py (Graph delta with stored delta links, sharing changes, deletions,
                       permissions, site groups, M365 owners), azurefiles.py (SDDL, permission keys)
  acl/                 sddl.py (NTFS ACL parser), resolver.py (SID/UPN/owners -> Entra, user principal set)
  extract.py chunking.py embed.py textnorm.py   shared ingestion (identical for both engines)
  pipeline.py          full / incremental ingestion; ACL-only changes patched without re-embedding
  sinks/               cosmos_sink.py (transactional batches), search_sink.py (incl. native permission fields)
  retrievers/          cosmos.py (C0-C5, C2q, C4), aisearch.py (A0-A5, A2bq; filter + native ACL modes),
                       registry.py (-native and -noacl suffixes)
  evaluation/          run (evaluate), metrics, hypotheses (H1-H8), cost (H6), audit (T-SEC-2/3),
                       freshness (T-SEC-6/H8), profile (week 1), check (week 2), pooling + judge + kappa, loadtest
eval-data/             sample personas, queries, qrels template, prices template
tests/                 unit and end-to-end tests with in-memory fakes (pytest)
```

## Deploy
```bash
az group create -n rg-searchbench -l swedencentral
az deployment group create -g rg-searchbench -f infra/main.bicep -p infra/main.bicepparam
# outputs: identityPrincipalId, registryLoginServer, ...
./infra/scripts/grant-graph-permissions.sh <identityPrincipalId>     # needs Entra admin
az acr build -r <registry> -t searchbench:0.2 .
az deployment group create ... -p containerImage=<registry>/searchbench:0.2
```

## Run, phase by phase
```bash
# Week 1: profile the corpus and permissions (no writes). ACL-only is cheap; content on a 10% sample.
searchbench ingest --source sharepoint --dry-run --acl-only
searchbench ingest --source azurefiles  --dry-run --sample-rate 0.1
searchbench profile --manifests "/tmp/manifest-*.jsonl" --personas eval-data/personas.json
#   exit: problem_flag_share < 0.02; at least one persona with share < 0.05 (restrictive, for H5)

# Week 2: 10% sample into both engines, then check parity
searchbench ingest --source sharepoint --sample-rate 0.1
searchbench ingest --source azurefiles  --sample-rate 0.1
searchbench check --manifests runs:state/sharepoint/manifest.jsonl,runs:state/azurefiles/manifest.jsonl

# Week 3: ground truth (labellers see pool.tsv only; pool-sources.tsv stays with the benchmark owner)
searchbench pool  --queries eval-data/queries.jsonl --out pool.tsv
searchbench judge --pool pool.tsv --out qrels_llm.tsv
searchbench kappa --human pool_labelled.tsv --llm qrels_llm.tsv          # exit code 2 if gate fails
searchbench merge-qrels --human pool_labelled.tsv --llm qrels_llm.tsv --out qrels.tsv
#   upload qrels.tsv to the runs container (e.g. frozen/qrels.tsv) and use --qrels runs:frozen/qrels.tsv

# Weeks 4-5: full load, evaluate (C0 brute force is costly at full scale: --exact-sample 100 or --exact-ref A0)
searchbench evaluate --queries eval-data/queries.jsonl --qrels runs:frozen/qrels.tsv \
  --configs A1,A2,A3,A4,A5,C0,C1,C1b,C2,C3,C3w,C5,C2q,A2bq,C3-noacl,A3-noacl --out results

# Week 6: security and load
searchbench audit --hits results/hits.jsonl --manifests runs:state/sharepoint/manifest.jsonl,runs:state/azurefiles/manifest.jsonl
#   then run infra/scripts/check-access.ps1 per persona and re-run audit with --files-results
searchbench probe --persona minimo --doc-id <id> --expect hidden --changed-at 2026-12-10T10:00:00Z
searchbench loadtest --config C3 --out lt-C3.json && searchbench loadtest --config A3 --out lt-A3.json

# Weeks 7-8: cost and decision table
searchbench cost --summary results/summary.json --prices prices.json --cosmos-write-ru <sum> \
  --cosmos-storage-gb <gb> --search-storage-gb <gb> --search-vector-gb <gb>
searchbench report --results results --loadtests lt-C3.json,lt-A3.json --freshness freshness.json \
  --cost cost.json --audit audit.json --out decision.md
```
Native-ACL arm: set `PERSONA_TOKENS_JSON` to `{"persona": "<token for https://search.azure.com>"}` and add
`A3-native,A4-native` to `--configs`. The audit needs `PERSONA_GRAPH_TOKENS_JSON` (delegated Graph tokens).

Incremental ingestion (`--incremental`, or the scheduled jobs when `enableIncrementalSchedule=true`) keeps
its state in the runs container under `state/<source>/` (complete manifest + SharePoint delta links).
Do not run a manual full ingest of a source while its scheduled job is enabled.

## Tests
`pip install -e .[dev] && pytest`

## Verify before running
These could not be checked against live services when this version was written:
- AI Search data-plane version that exposes `permissionFilter` fields and `x-ms-query-source-authorization`
  (`SEARCH_API_VERSION`, default `2026-10-01`).
- Cosmos DB `FullTextScore` with one parameter per term, and `semantic_rerank` availability in your region
  (C4) and its response shape (the retriever fails loudly on an unexpected shape).
- Graph delta `Prefer: deltashowsharingchanges` behaviour with app-only tokens on your tenant
  (T-SEC-6 measures it end to end).
- SharePoint REST accepting the managed identity's app-only token for site-group expansion.
- Model names and versions (`embeddingModel`, `judgeModel`) for your region.
- `infra/main.bicep` compiles without warnings with Bicep 0.49 (Cosmos API `2025-10-15`).
