"""Independent permission audit (T-SEC-2 leakage, T-SEC-3 over-trimming).

The manifest oracle used during evaluation shares the ACL-mapping code with ingestion, so a mapping
bug would hide itself. This audit asks the *source* instead:

  SharePoint   GET the driveItem with the persona's own delegated Graph token
               (PERSONA_GRAPH_TOKENS_JSON = {"persona": "<token>"}; scope Files.Read.All delegated)
  Azure Files  Graph cannot evaluate NTFS ACLs as a user, and OAuth REST access to Azure Files uses
               backup semantics. The audit writes audit-files-request.csv; run
               infra/scripts/check-access.ps1 as each persona on a domain-joined machine and pass the
               result file back with --files-results.

T-SEC-2: random returned hits per persona (permission-trimmed configs only) -> any that the persona
         cannot open is a leak.
T-SEC-3: random documents the manifest hides from the persona -> any it can open is over-trimmed.
"""
from __future__ import annotations

import csv
import json
import random
from collections import defaultdict

from ..acl.resolver import GRAPH
from ..http import HttpError, call
from ..models import Acl


def _sharepoint_access(ref: dict, token: str) -> bool | None:
    try:
        call("GET", f"{GRAPH}/drives/{ref['drive_id']}/items/{ref['item_id']}", None,
             params={"$select": "id"}, token=token, max_retries=3)
        return True
    except HttpError as exc:
        if exc.status in (401,):
            raise RuntimeError("persona Graph token rejected (expired?)") from exc
        if exc.status in (403, 404):
            return False
        return None


def _unc(ref: dict) -> str:
    return f"\\\\{ref['account']}.file.core.windows.net\\{ref['share']}\\" + ref["path"].replace("/", "\\")


def run(*, hits_path: str, records: dict[str, dict], principals: dict[str, set[str]],
        graph_tokens: dict[str, str], per_persona: int = 200, seed: int = 13,
        files_results: str | None = None, files_request_out: str = "audit-files-request.csv") -> dict:
    rng = random.Random(seed)
    acls = {d: Acl.from_dict(r["acl"]) for d, r in records.items() if "acl" in r}
    returned: dict[str, set[str]] = defaultdict(set)
    with open(hits_path, encoding="utf-8") as f:
        for line in f:
            h = json.loads(line)
            if h["config"].endswith("-noacl"):
                continue
            returned[h["persona"]].update(h["doc_ids"])

    samples = []  # (test, persona, doc_id)
    for persona, ps in principals.items():
        ret = sorted(d for d in returned.get(persona, ()) if d in records)
        samples += [("leak", persona, d) for d in rng.sample(ret, min(per_persona, len(ret)))]
        hidden = sorted(d for d, a in acls.items() if not a.visible_to(ps)
                        and records[d].get("status") in ("indexed", "acl_updated", "unchanged"))
        samples += [("overtrim", persona, d) for d in rng.sample(hidden, min(per_persona, len(hidden)))]

    external = {}
    if files_results:
        with open(files_results, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                external[(row["persona"], row["doc_id"])] = row["accessible"].strip().lower() == "true"

    out = {"leaks": defaultdict(int), "overtrim": defaultdict(int)}
    details, pending = [], []
    for test, persona, doc_id in samples:
        rec = records[doc_id]
        if rec["source"] == "sharepoint":
            token = graph_tokens.get(persona)
            access = _sharepoint_access(rec["ref"], token) if token else None
        else:
            access = external.get((persona, doc_id))
            if access is None:
                pending.append({"persona": persona, "doc_id": doc_id, "unc_path": _unc(rec["ref"])})
        bucket = out["leaks"] if test == "leak" else out["overtrim"]
        if access is None:
            bucket["unchecked"] += 1
            continue
        bucket["checked"] += 1
        wrong = (test == "leak" and not access) or (test == "overtrim" and access)
        if wrong:
            bucket["mismatches"] += 1
            details.append({"test": test, "persona": persona, "doc_id": doc_id, "path": rec.get("path"),
                            "acl": rec.get("acl")})
    if pending:
        with open(files_request_out, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=["persona", "doc_id", "unc_path"])
            w.writeheader()
            w.writerows(pending)
    result = {k: dict(v) for k, v in out.items()}
    for v in result.values():
        v.setdefault("mismatches", 0)
        v.setdefault("checked", 0)
    ot = result["overtrim"]
    ot["rate"] = ot["mismatches"] / ot["checked"] if ot["checked"] else None
    result["overtrim"]["pass_le_0.5pct"] = ot["rate"] is not None and ot["rate"] <= 0.005
    result["mismatch_details"] = details
    result["azure_files_pending"] = len(pending)
    return result
