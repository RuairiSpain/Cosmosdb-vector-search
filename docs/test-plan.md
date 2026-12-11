# Search Relevance & Cost Benchmark: Cosmos DB vs Azure AI Search
**Permission-aware retrieval over 300 GB of Spanish Word and PowerPoint files (SharePoint Online + Azure Files)**

| | |
|---|---|
| Owner | Ruairi O'Donnell, Cloud Solution Architecture |
| Status | Draft v0.1, 10 December 2026 |
| Workload | 300 GB of .docx/.pptx files in Spanish, ~2,000 queries/day, users see only what they may open |
| Engines under test | Azure Cosmos DB for NoSQL (vector + full-text + hybrid) and Azure AI Search (Foundry IQ) |

---

## 1. Purpose
Decide, with evidence, whether Cosmos DB can replace Azure AI Search as the retrieval layer for this corpus at materially lower cost **without** losing relevance or leaking documents across permission boundaries. The benchmark keeps everything identical except the retrieval engine: one extractor, one chunker, one embedding model, one permission model.

## 2. Hypotheses
Each hypothesis has a measurable pass/fail threshold, fixed before data is collected.

| ID | Hypothesis | Measure | Accept if |
|---|---|---|---|
| **H1 Relevance parity** | Cosmos DB hybrid search (C3) is within 3 points of AI Search hybrid (A3) on the full query set. | nDCG@10, F1@10 (chunk level) | Difference ≤ 3 points **and** the 95% bootstrap CI includes −3 |
| **H2 Semantic ranker uplift** | AI Search hybrid + semantic ranker (A4) beats every Cosmos DB configuration by ≥ 5 nDCG@10 points on natural-language and paraphrase questions. | nDCG@10 by query category | A4 − best Cosmos config ≥ 5, CI excludes 0 |
| **H3 Spanish keyword gap** | AI Search BM25 with the `es.microsoft` analyser (A1) beats Cosmos DB raw full-text (C1, es-ES preview, no stopword removal) by ≥ 5 P@10 points on keyword queries; our normalised field (C1b) closes the gap to ≤ 2 points. | P@10, category = exact / typo | Both parts hold |
| **H4 Zero leakage** | With the same ACL model, neither engine returns a document the persona cannot open. | Leaked results; independent audit | **0** leaks in both (hard gate: any leak fails the engine) |
| **H5 Permission filters do not hurt recall** | Restrictive personas (access to < 5% of the corpus) lose ≤ 5 points of ANN overlap@10 compared with unrestricted queries, in both engines. | ann_overlap@10 vs exact (C0), Recall@50 | Loss ≤ 5 points |
| **H6 Cost** | At equal relevance (within H1 band), Cosmos DB costs ≥ 40% less per month than AI Search for 2,000 queries/day, including ingestion amortised over 12 months. | €/month from metered usage | Saving ≥ 40% |
| **H7 Latency** | p95 retrieval latency (excluding query embedding) is < 500 ms at 3× average load for both engines. | Load test p95 | Both < 500 ms |
| **H8 Permission freshness** | A permission change at source reaches the index in < 60 minutes with the shared pipeline. | Time from ACL change to trimmed result | < 60 min in both |

**Null result is a valid outcome.** If H1 fails but H6 passes, the report states the relevance cost of the saving and lets the business decide.

## 3. Scope
**In:** .docx and .pptx files from named SharePoint sites and Azure Files SMB shares; Spanish queries; permission trimming; relevance, cost, latency, security.
**Out:** legacy .doc/.ppt (counted, reported, not indexed), images inside slides (separate optional experiment), answer generation quality (optional add-on), external/guest users.

## 4. Architecture of the test
```
SharePoint (Graph) ─┐                             ┌─► Cosmos DB  chunks_diskann / chunks_qflat
                    ├─► extract ─► chunk ─► embed ─┤      (acl_allow / acl_deny arrays)
Azure Files (SMB) ──┘   (+ACLs)   (512 tok) (1024d)└─► AI Search chunks-hnsw / chunks-bq
                                                         (acl_allow/acl_deny + native user_ids/group_ids)
                    queries + personas ─► evaluate ─► per_query.csv, summary.json ─► report
```
All components run as Azure Container Apps jobs from one Python image (`infra/main.bicep`).

## 5. Permission model (both engines)
Permissions are resolved **once at ingestion** into principal tokens stored on every chunk:

| Token | Meaning |
|---|---|
| `u:<entra object id>` | A named user |
| `g:<entra group id>` | An Entra security or Microsoft 365 group (transitive membership resolved at query time) |
| `org:all` | Any employee (org-wide sharing links, Everyone / Authenticated Users SIDs) |

**SharePoint Online.** The Graph `permissions` list on each file (includes inherited grants). Read, write and owner roles grant read. SharePoint site groups (Owners/Members/Visitors/custom) are expanded to members via SharePoint REST. Organisation links become `org:all`; anonymous links become `org:all` + flag. "Limited Access" is ignored.

**Azure Files.** Each file's NTFS security descriptor (SDDL) is read with backup semantics. Allow ACEs with read rights become allow tokens; deny ACEs become deny tokens. On-premises SIDs are mapped to Entra objects through `onPremisesSecurityIdentifier` (requires Entra Connect sync). Inherit-only ACEs are skipped. Builtin Administrators/SYSTEM/Creator Owner are ignored.

**Fail-closed rules.** An unresolvable deny SID adds `org:all` to the deny list (nobody sees the file). An unresolvable allow SID grants nothing. Files with no resolvable readers are indexed but invisible. Every such case is flagged in the ingestion manifest and counted.

**Query time.** The user's principal set = `u:<id>` + all transitive groups (Graph `transitiveMemberOf`) + `org:all`.
- Cosmos DB: `EXISTS(… a IN c.acl_allow WHERE a IN (@p…)) AND NOT EXISTS(… d IN c.acl_deny …)` (`ARRAY_CONTAINS_ANY` is avoided because it does not use the index).
- AI Search, primary arm: equivalent security filter on `acl_allow` / `acl_deny` (identical semantics, fair comparison).
- AI Search, secondary arm (`-native`): native permission filtering with pushed `user_ids` / `group_ids` and the persona's own token. Native filters are allow-only, so files with deny entries or `org:all` grants are fail-closed in this arm and reported.

**Known differences to measure, not hide:** Windows evaluates an explicit allow before an inherited deny; we apply deny-wins and flag the case (`inherited_deny_with_explicit_allow`) to quantify over-trimming. SharePoint Information Management policies and sensitivity labels are out of scope for both arms.

## 6. Data and ground truth
1. **Corpus profile (week 1).** Dry-run ingestion (`--dry-run`) to count files, bytes, legacy formats, ACL flags and permission diversity. Expected text yield: 5–10% of file bytes (15–30 GB).
2. **Personas (5–8 real test accounts).** Cover: broad access; one department; a project group with unique folder permissions; a user hit by an Azure Files DENY ACE; a minimal employee (org-wide content only); a user with > 200 groups (token overage).
3. **Queries (400 Spanish questions, 50–80 per persona).** Categories: `exact` (codes, names, acronyms), `natural`, `paraphrase`, `multi_doc`, `typo`, `no_answer`, `security` (queries targeting content the persona must **not** see).
4. **Pooling.** `searchbench pool` collects the top 20 from every configuration (ACLs ignored) → judging file.
5. **Labelling.** Subject-matter experts grade 0–3 (3 answers fully, 2 partly, 1 related, 0 irrelevant). LLM-as-judge (`searchbench judge`) labels the rest only after ≥ 100 human-labelled pairs give Cohen's κ ≥ 0.7 (`searchbench kappa`).
6. **Per-persona trimming.** Topical labels are trimmed per persona using the ingestion manifest, so recall is measured against what that persona *could* find.

## 7. Configurations

| ID | Engine | Retrieval | Index / notes |
|---|---|---|---|
| A1 | AI Search | BM25, `es.microsoft` analyser | HNSW index |
| A2 | AI Search | Vector only | HNSW, full precision |
| A3 | AI Search | Hybrid (RRF) — **baseline** | HNSW |
| A4 | AI Search | Hybrid + semantic ranker | k = 50 into ranker |
| A5 | AI Search | Hybrid | Binary quantisation + rescoring (cost variant) |
| A3-native / A4-native | AI Search | As A3/A4 with native permission filtering | Persona tokens |
| C0 | Cosmos DB | Exact vector (brute force) | Ground truth for ANN overlap |
| C1 | Cosmos DB | FullTextScore on raw text, es-ES (preview) | DiskANN container |
| C1b | Cosmos DB | FullTextScore on normalised text (accents folded, stopwords removed) | DiskANN container |
| C2 | Cosmos DB | Vector only | DiskANN |
| C3 | Cosmos DB | Hybrid RRF(VectorDistance, FullTextScore) | DiskANN |
| C3w | Cosmos DB | Weighted hybrid RRF [2, 1] | DiskANN |
| C5 | Cosmos DB | Hybrid | quantizedFlat (cost variant) |
| C4 | Cosmos DB | Hybrid + semantic re-ranker | **Only if available in region (preview)** |

## 8. Test cases

| ID | Test | Method | Expected |
|---|---|---|---|
| T-REL-1 | Relevance, full set | `evaluate`, all configs | Inputs to H1–H3 |
| T-REL-2 | Relevance by category | `by_category` in summary | Inputs to H2, H3 |
| T-REL-3 | Doc-level vs chunk-level | docP/docR/docF1 vs P/R/F1 | Both reported |
| T-REL-4 | ANN quality | ann_overlap@10 vs C0 | ≥ 0.95 unrestricted |
| T-SEC-1 | Leakage (manifest oracle) | `leaked` column per query | 0 |
| T-SEC-2 | Leakage (independent oracle) | For 200 random returned hits per persona, open the file as that persona (Graph delegated / SMB mount) | 0 accessible-denied mismatches |
| T-SEC-3 | Over-trimming | Same sample: files the persona *can* open but were trimmed | ≤ 0.5% |
| T-SEC-4 | ACL predicate cost | RU/query with vs without ACL clause; AI Search latency with vs without filter | Reported |
| T-SEC-5 | Restrictive personas | H5 measures for the minimal persona | ≤ 5 point loss |
| T-SEC-6 | Permission change | Remove a group from a folder / add DENY on a share; re-run incremental ingest; time until trimmed | < 60 min |
| T-SEC-7 | Native vs filter arm parity | A3 vs A3-native result sets on expressible docs | Identical sets |
| T-PERF-1 | Load | `loadtest` at 2,000/day, 10 business hours, 3× peak, 30 min per config | p95 < 500 ms, 0 errors |
| T-COST-1 | Ingestion cost | Embedding tokens, Cosmos write RU, AI Search push time, job compute | Reported |
| T-COST-2 | Steady-state cost | Cost Management by resource, RU/query × 60,000/month, AI Search units, semantic calls | Inputs to H6 |

## 9. Phases (8 weeks)

| Week | Phase | Exit criteria |
|---|---|---|
| 1 | Deploy infra, grant Graph/SharePoint permissions, dry-run corpus profile, create personas | Profile report; ACL flags < 2% of files |
| 2 | Write queries; ingest 10% sample (`SAMPLE_RATE=0.1`) | Both engines hold identical chunk counts |
| 3 | Pool, label, κ calibration; tune analysers, RRF weights, k | κ ≥ 0.7; qrels frozen |
| 4–5 | Full 300 GB ingestion; scale AI Search partitions; evaluate all configs | All configs run on full corpus |
| 6 | Security tests T-SEC-2…7; load tests | Zero leaks or root cause fixed and re-run |
| 7 | Cost measurement over 7 steady days | Cost Management export |
| 8 | Report & decision | Decision memo against the H1–H8 table |

**Freeze rule:** after week 3, the embedding model, chunking, prompts and qrels are frozen. Any change restarts the evaluation for all configurations.

## 10. Cost measurement
- One resource group per engine plus a shared one (OpenAI, jobs, storage); tag `bench-engine=cosmos|search|shared`.
- Cosmos DB: RU per query from `x-ms-request-charge` (captured by the harness) × 60,000 queries/month, plus the autoscale floor and storage from Cost Management.
- AI Search: SKU × replicas × partitions needed to hold the full index, plus semantic ranker calls beyond the free monthly allowance.
- Shared costs (embeddings, extraction compute) are identical for both and reported once.
- Report cost per nDCG point and per F1 point for each finalist configuration.

## 11. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Cosmos DB Spanish full-text and semantic re-ranker are preview | Lower keyword relevance; feature changes | C1b normalised field; record versions; re-run C1 if GA changes behaviour |
| SharePoint ACL ingestion via the native indexer isn't supported with Entra Conditional Access | The AI Search native SharePoint indexer can't be used in most enterprise tenants | Push model for both engines (this design) |
| On-premises SIDs not synced to Entra | Azure Files grants unresolvable | Dry-run reports `unresolved_*` flags; fix sync scope before week 2 |
| Users with very large group sets | Long filters, higher RU | Persona with > 200 groups; measure T-SEC-4 |
| Vector policy immutable in Cosmos DB | Re-creating containers for a dimension change | Freeze dimensions in week 1; separate containers per index type |
| Labelling bias toward one engine | Unfair relevance | Pooling across all configs; labellers blind to source config |
| Cost of embedding 300 GB | One-off spend | Embed once, write to both engines; 10% sample first |

## 12. Deliverables
1. Ingestion manifests (per file: status, chunks, ACL, flags).
2. `per_query.csv` and `summary.json` per run, stored in the runs container.
3. Security audit log (T-SEC-2/3).
4. Cost workbook (metered usage → monthly €).
5. Decision memo: H1–H8 table with pass/fail, recommendation, residual risks.
