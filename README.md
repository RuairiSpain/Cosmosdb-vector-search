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
                       Azure OpenAI, storage, Container Apps jobs, Azure Files RBAC module
infra/scripts/         grant-graph-permissions.sh (Graph + SharePoint app roles for the identity)
src/searchbench/
  sources/             sharepoint.py (Graph delta + permissions + site groups), azurefiles.py (SDDL)
  acl/                 sddl.py (NTFS ACL parser), resolver.py (SID/UPN -> Entra, user principal set)
  extract.py chunking.py embed.py textnorm.py   shared ingestion (identical for both engines)
  sinks/               cosmos_sink.py, search_sink.py (index definition incl. native permission fields)
  retrievers/          cosmos.py (C0-C5), aisearch.py (A1-A5, filter + native ACL modes)
  evaluation/          metrics, run (evaluate), pooling + LLM judge, loadtest
eval-data/             sample personas, queries, qrels template
tests/                 unit tests (SDDL, metrics, chunking/extraction, query builders)
```

## Deploy
```bash
az group create -n rg-searchbench -l swedencentral
az deployment group create -g rg-searchbench -f infra/main.bicep -p infra/main.bicepparam
# outputs: identityPrincipalId, registryLoginServer, ...
./infra/scripts/grant-graph-permissions.sh <identityPrincipalId>     # needs Entra admin
az acr build -r <registry> -t searchbench:0.1 .
az deployment group create ... -p containerImage=<registry>/searchbench:0.1
```

## Run
```bash
# 1. Profile the corpus and permissions without writing anything
az containerapp job start -n sbench-ingest-sharepoint -g rg-searchbench \
  --args "ingest,--source,sharepoint,--dry-run"
# 2. 10% sample, then full load
searchbench ingest --source sharepoint --sample-rate 0.1
searchbench ingest --source azurefiles  --sample-rate 0.1
# 3. Ground truth
searchbench pool  --queries eval-data/queries.jsonl --out pool.tsv
searchbench judge --pool pool.tsv --out qrels_llm.tsv
searchbench kappa --human qrels_human.tsv --llm qrels_llm.tsv
# 4. Evaluate and load test
searchbench evaluate --queries eval-data/queries.jsonl --qrels qrels.tsv \
  --personas eval-data/personas.json --manifests manifest-sharepoint.jsonl,manifest-azurefiles.jsonl
searchbench loadtest --config C3 --per-day 2000
```
Native-ACL arm: set `PERSONA_TOKENS_JSON` to `{"persona": "<token for https://search.azure.com>"}` and add `A3-native,A4-native` to `--configs`.

## Tests
`pytest` (or `python tests/run_tests.py` without pytest).

## Verify before running
- `infra/main.bicep` hasn't been compiled here: run `az bicep build` first. API versions used: Cosmos DB `2024-12-01-preview` (vector/full-text policies), Search `2024-06-01-preview`.
- Confirm the AI Search data-plane version that exposes `permissionFilter` fields in your region (`SEARCH_API_VERSION`, default `2026-10-01`).
- Model names and versions (`embeddingModel`, `judgeModel`) for your region.
