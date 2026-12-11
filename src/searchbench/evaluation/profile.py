"""Corpus and permission profile from an ingestion manifest (week 1 exit criteria).

Reports file counts and bytes by status and extension, text yield, ACL flags (exit criterion: problem
flags on < 2% of files), permission diversity, native-ACL expressibility, and -- when personas are
given -- the share of the corpus each persona can open (restrictive personas need < 5% for H5).
"""
from __future__ import annotations

from collections import Counter

from ..models import Acl

# Flags that mean the ACL could not be mapped faithfully (informational flags such as org_link are not)
PROBLEM_FLAGS = ("unresolved_allow_sid", "unresolved_deny_sid", "no_readers_resolved", "site_group_unresolved",
                 "site_user_unresolved", "unknown_identity", "inherited_deny_with_explicit_allow",
                 "unsupported_ace")


def profile(records: dict[str, dict], principals: dict[str, set[str]] | None = None) -> dict:
    status, ext, flags, acl_sets = Counter(), Counter(), Counter(), Counter()
    bytes_total = text_chars = problem_files = expressible = org_all = 0
    for r in records.values():
        status[r.get("status", "?")] += 1
        e = (r.get("path") or "").rsplit(".", 1)[-1].lower() if "." in (r.get("path") or "") else ""
        ext[e] += 1
        bytes_total += r.get("size", 0) or 0
        text_chars += r.get("text_chars", 0) or 0
        acl = r.get("acl") or {}
        fl = acl.get("flags", [])
        flags.update(fl)
        if any(f.split(":")[0] in PROBLEM_FLAGS for f in fl):
            problem_files += 1
        acl_sets[(tuple(acl.get("allow", [])), tuple(acl.get("deny", [])))] += 1
        expressible += bool(r.get("native_expressible"))
        org_all += "org:all" in acl.get("allow", [])
    n = len(records) or 1
    out = {
        "files": len(records), "by_status": dict(status), "by_extension": dict(ext),
        "source_bytes": bytes_total, "text_chars": text_chars,
        "text_yield": round(text_chars / bytes_total, 4) if bytes_total else None,
        "acl_flags": dict(flags), "problem_flag_files": problem_files,
        "problem_flag_share": round(problem_files / n, 4),
        "exit_criterion_flags_lt_2pct": problem_files / n < 0.02,
        "distinct_acls": len(acl_sets),
        "largest_acl_groups": [{"files": c, "allow": len(a), "deny": len(d)} for (a, d), c in acl_sets.most_common(5)],
        "org_all_share": round(org_all / n, 4),
        "native_expressible_share": round(expressible / n, 4),
    }
    if principals:
        indexable = {d: Acl.from_dict(r["acl"]) for d, r in records.items()
                     if "acl" in r and r.get("status") not in ("skipped_legacy_format", "error")}
        out["personas"] = {}
        for name, ps in principals.items():
            vis = sum(1 for a in indexable.values() if a.visible_to(ps))
            share = vis / len(indexable) if indexable else 0
            out["personas"][name] = {"visible_files": vis, "share": round(share, 4), "restrictive": share < 0.05}
    return out
