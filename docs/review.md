# Code review of searchbench v0.1 against the test plan (10 December 2026)

This document lists what was wrong or missing in v0.1, what was changed, where the code still differs from the plan, and the gaps worth adding. Section and test IDs refer to `docs/test-plan.md`.

## 1. Plan items that had no code (now implemented)

| Plan item | v0.1 | Now |
|---|---|---|
| H1–H8 pass/fail table, decision memo (§2, §12.5) | Only a bootstrap on nDCG vs the baseline | `evaluation/hypotheses.py` + `searchbench report` writes `decision.md` and `decision.json` |
| H1 on F1@10 | Not compared | Paired bootstrap on nDCG@10, F1@10 and P@10 against the baseline |
| H2 (A4 vs best Cosmos config on natural/paraphrase) | Not computed | `hypotheses.h2` picks the best Cosmos config per category set |
| H3 (A1 vs C1 and C1b on exact/typo, P@10) | Not computed | `hypotheses.h3` |
| H5 (restrictive personas, restricted vs unrestricted ANN overlap) | Overlap only with ACLs, and for every config | Restricted and unrestricted overlap for vector-only configs; restrictive personas detected from the manifest (< 5%) or set in `personas.json` |
| H6 cost (§10) | Nothing | `evaluation/cost.py` + `searchbench cost`: serverless vs autoscale for Cosmos, partitions from index size for AI Search, semantic ranker calls, write RU amortised over 12 months, cost per nDCG/F1 point. Prices come from `prices.template.json` (no prices are built in). |
| H8 / T-SEC-6 permission freshness | Full re-ingestion only; Graph delta link discarded every run; deleted files never removed | `--incremental`: stored delta links, `Prefer: deltashowsharingchanges`, ACL-only changes patched in place without re-embedding, deletions propagated; optional 15-minute scheduled jobs; `searchbench probe` measures minutes from change to trimmed result |
| T-SEC-2/3 independent oracle | Nothing | `searchbench audit`: SharePoint checked with the persona's delegated Graph token; Azure Files via `infra/scripts/check-access.ps1` run as the persona over SMB |
| T-SEC-4 ACL predicate cost | Nothing | `-noacl` suffix (e.g. `C3-noacl`, `A3-noacl`) runs the same query without the permission predicate; excluded from the leakage gate |
| T-SEC-7 native vs filter parity | Nothing | `summary._native_parity`, computed on documents the native arm can express |
| C4 Cosmos DB semantic re-ranker | Listed in the plan, not in code | `C4` = C3 depth 50 → `Container.semantic_rerank` (preview SDK API) |
| Week 1 exit criteria (profile, ACL flags < 2%) | Stats counter only | `searchbench profile` (flag share, distinct ACLs, text yield, native-expressible share, per-persona visible share) and `--dry-run --acl-only` to profile permissions without downloading 300 GB |
| Week 2 exit criterion (identical chunk counts) | Nothing | `searchbench check` (also returns AI Search storage and vector index sizes for the cost model) |
| κ ≥ 0.7 on ≥ 100 pairs before LLM labels are used (§6.5) | `kappa` printed a number | `kappa` returns a gate (exit code 2 on failure); `merge-qrels` refuses to merge unless the gate passed |
| Labellers blind to source config (§11) | Pool file had a `found_by` column and rows in config order | `found_by` moved to `pool-sources.tsv`; rows shuffled within each query |
| Freeze rule (§9) | Not enforceable | `summary._run` records settings, tokenizer, depth, threshold and SHA-256 fingerprints of queries, qrels, personas and manifests |
| One RG per engine + tags (§10) | Single RG, no tags | `bench-engine` tags on every resource (see deviations) |
| Persona with > 200 groups (§6.2) | Missing from sample | Added `sobrecarga` to `personas.json` |

## 2. Defects fixed

### Security (wrong documents visible or hidden)
1. **M365 group owners mapped to the whole group.** SharePoint represents "owners of group X" as the claim `…|X_o`. v0.1 stripped `_o` and granted `g:X`, so every *member* of the group could see documents shared only with its owners. Owners are now expanded to individual users through Graph `/groups/{id}/owners`.
2. **"Domain Users" grants silently dropped.** Entra Connect does not synchronise Domain Users (RID 513), so its SID never resolves and every file shared with Domain Users became invisible (unresolved allow SIDs grant nothing). It now maps to `org:all` (switch `DOMAIN_USERS_GRANTS_ALL`). Domain/Enterprise/Schema Admins and Domain Controllers are ignored like `BUILTIN\Administrators`.
3. **Unknown identity types ignored without a trace.** A permission entry with an unrecognised identity is now flagged `unknown_identity`.
4. **Documents missing from the manifest were counted as leaks.** They are now reported as `unknown_docs` (stale index or a manifest not loaded), so a real leak is not lost among false alarms, and a missing manifest is still visible.
5. **A failed re-ingestion removed the document's ACL from the oracle.** The engines still hold the previous version, so the error record now keeps the previous ACL (`stale_in_index`).

### Measurement errors
6. **Cosmos DB full-text policy outside the API schema.** Bicep's schema for the Cosmos API version used (`2024-12-01-preview`) has no `fullTextPolicy` or `fullTextIndexes` (two BCP037 warnings). The properties are still sent, so whether the service applied them at that version is uncertain; if it ignored them, C1, C1b and C3 would run without a Spanish full-text index. Moved to `2025-10-15`, where both are in the schema; the template now compiles without warnings. After deployment, read the container's policy back (`az cosmosdb sql container show`) to confirm.
7. **ANN overlap reported for keyword and hybrid configs.** Overlap with an exact *vector* search only measures ANN quality for vector-only configs; now restricted to A2, A2bq, C2, C2q. Quantised indexes get vector-only variants (`C2q`, `A2bq`) so their ANN quality can be measured.
8. **Exact reference ordering bug.** If `C0` was not first in `--configs`, earlier configs had no exact reference. The exact reference now always runs first.
9. **AI Search scored the title twice.** Chunk text already starts with `Documento: <title>`; AI Search searched `title,text`, Cosmos only the text field. Default `SEARCH_FIELDS=text` gives the same input to both engines (configurable).
10. **Full-text query `"*"` when a query had only stopwords.** `FullTextScore(c.text, "*")` is meaningless; full-text configs now return no results and hybrid configs use their vector leg.
11. **Load test hid saturation and throttling.** Latency was measured only inside the call (queue time excluded), and the HTTP helper retried 429s with sleeps inside the measured latency. Now: latency from the scheduled start is reported as `e2e_*`, AI Search runs without client retries and counts throttling, query choice is deterministic, `--qps` allows stress tests.
12. **Percentiles.** Replaced ad-hoc index arithmetic with a nearest-rank percentile.
13. **Tokenizer silently fell back to `len/4`.** In a container without the tiktoken download, chunk sizes would change between runs. The image now pre-downloads `cl100k_base`; the fallback is test-only (`SEARCHBENCH_APPROX_TOKENS=1`).
14. **Chunking order.** An over-long sentence was emitted before the text buffered ahead of it.
15. **Extraction.** Text inside Word content controls (`w:sdt`: templates, tables of contents) was skipped; PowerPoint group detection used `shape_type`, which raises on some shapes.
16. **`cohen_kappa` divided by zero** with no overlapping pairs; a quadratic-weighted κ is reported alongside (grades are ordinal).

### Reliability and scale
17. Cosmos writes were one request per chunk; now transactional batches per document (one partition key), so a document is never half replaced.
18. Ingestion submitted every file to the thread pool before collecting results; now a bounded window.
19. Dry runs reported `indexed`; now `dry_run_ok`.
20. HTTP helper: retries connection errors and timeouts, parses HTTP-date `Retry-After`, typed `HttpError` with status.
21. AI Search lookups of a document's existing chunks stopped at 1,000; now paged.
22. LLM judge: one malformed response aborted the run; now retried, failures counted, parallel, and the chunk text is delimited and marked as data (prompt-injection resistance).
23. Jobs can read inputs from the runs container (`runs:<blob>`), so new qrels do not require a new image.
24. `evaluate` validates the query file (duplicate ids, unknown personas or categories) and native-arm tokens before spending money.

## 3. Deviations from the plan (decide and update one or the other)
- **H1 acceptance rule.** The plan says "the 95% CI includes −3". Taken literally, a noisier experiment passes more easily. The code uses non-inferiority (lower CI bound of Cosmos − AI Search ≥ −3 points) and also reports `plan_literal_pass`. Suggested plan wording: "the lower bound of the 95% CI of (C3 − A3) is ≥ −3 points".
- **Resource groups.** The plan asks for one RG per engine plus a shared one. The template uses one RG with `bench-engine` tags; Cost Management can group by tag. Splitting RGs needs a subscription-scope template.
- **C0 at full scale.** Brute-force vector search over ~10 M chunks costs a very large number of RU per query. Use `--exact-sample N` or `--exact-ref A0` (AI Search exhaustive kNN) for the full corpus, and record which was used (it is in `summary._run`).
- **Extra configurations** not in the plan: A0, A2bq, C2q, `-noacl` variants.
- **Native arm and `org:all`.** As the plan says, org-wide documents are fail-closed in the native arm. If the AI Search version you use accepts a special "all users" value in `userIds`, those documents become expressible; verify before changing.

## 4. Gaps worth adding
Ordered by how much they could change the decision.

1. **Statistical power.** With ~57 queries per category, the CI for H2/H3 may be wider than the 5-point margin. Run a power estimate on the week-3 pilot labels and grow the categories that need it before freezing.
2. **Query-time principal expansion.** Production needs the user's transitive groups per query (Graph call or cached token claims). Its latency and caching policy are not in H7 and apply to both engines; measure it once.
3. **Group-membership changes** (a user removed from a group) take effect at query time in the filter arm but depend on token lifetime in the native arm. Add a T-SEC-6 variant for membership changes.
4. **Sensitivity labels and SharePoint access policies** (Restricted Access Control, Restricted Content Discovery) are out of scope but change who can see what in production; at least count affected files in the profile.
5. **Legacy .doc/.ppt and images in slides.** The profile counts them; if they are a large share of the corpus, add a Document Intelligence pass so both engines get the same extra text.
6. **Concurrency lock for ingestion state.** Scheduled and manual ingestion of the same source must not overlap; a blob lease on `state/<source>/` would enforce what the README asks.
7. **Repeatability.** Run `evaluate` and the load tests at least twice; ANN results and latency vary between runs, and the report should show the spread.
8. **Query rewriting for typos.** AI Search offers query rewrite/speller options; Cosmos has none. A typo-category result may change with them; consider an A4 variant if production would use it.
9. **Multiple comparisons.** Many configs are compared with the baseline; apply a correction (e.g. Holm) to any claim beyond H1–H3.
10. **Observability.** `APPLICATIONINSIGHTS_CONNECTION_STRING` is set but unused; OpenTelemetry tracing of ingestion and queries would make throttling and slow paths visible.
11. **Least privilege.** Replace `Sites.Read.All` with `Sites.Selected` per benchmark site; keep persona tokens in Key Vault rather than environment variables.
12. **Answer quality** (plan: optional add-on): a small RAG evaluation on top of the two finalists, judged with the same κ-calibrated judge.
