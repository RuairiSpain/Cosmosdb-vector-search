"""Builds the judging pool (top-N from every config, deduplicated) and the optional LLM judge."""
from __future__ import annotations

import csv
import json

from azure.cosmos import CosmosClient

from ..config import Settings
from ..embed import chat_client, embed
from ..identity import credential
from ..retrievers.registry import make
from .data import load_jsonl

JUDGE_PROMPT = """Eres un evaluador de relevancia para un buscador corporativo en español.
Pregunta: {query}
Fragmento: {text}
Califica la relevancia del fragmento para responder la pregunta:
3 = responde completamente, 2 = responde en parte, 1 = relacionado pero no responde, 0 = irrelevante.
Responde solo con JSON: {{"grade": <0-3>, "reason": "<una frase>"}}"""


def build_pool(settings: Settings, queries_path: str, configs: list[str], depth: int, out_path: str) -> int:
    """Pooling ignores ACLs on purpose: topical judgments are made once and trimmed per persona later."""
    queries = load_jsonl(queries_path)
    vectors = embed([q["text"] for q in queries], settings)
    pool: dict[tuple[str, str], set[str]] = {}
    for cfg in configs:
        r = make(settings, cfg)
        for q, v in zip(queries, vectors):
            for h in r.search(q["text"], v, None, depth).hits:
                pool.setdefault((q["qid"], h.id), set()).add(cfg)
    texts = _texts(settings, {cid for _, cid in pool})
    qtext = {q["qid"]: q["text"] for q in queries}
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["qid", "query", "chunk_id", "found_by", "text", "grade"])
        for (qid, cid), cfgs in sorted(pool.items()):
            w.writerow([qid, qtext[qid], cid, ",".join(sorted(cfgs)), texts.get(cid, "")[:1500], ""])
    return len(pool)


def _texts(settings: Settings, ids: set[str]) -> dict[str, str]:
    c = CosmosClient(settings.cosmos_endpoint, credential=credential()) \
        .get_database_client(settings.cosmos_database).get_container_client(settings.cosmos_containers[0])
    out = {}
    for cid in ids:
        item = c.read_item(cid, partition_key=cid.split("-")[0])
        out[cid] = item["text"]
    return out


def llm_judge(settings: Settings, pool_path: str, out_qrels: str) -> int:
    client = chat_client(settings)
    n = 0
    with open(pool_path, encoding="utf-8") as f, open(out_qrels, "w", encoding="utf-8") as out:
        for row in csv.DictReader(f, delimiter="\t"):
            resp = client.chat.completions.create(
                model=settings.judge_deployment, temperature=0, response_format={"type": "json_object"},
                messages=[{"role": "user", "content": JUDGE_PROMPT.format(query=row["query"], text=row["text"])}])
            grade = int(json.loads(resp.choices[0].message.content)["grade"])
            out.write(f"{row['qid']}\t{row['chunk_id']}\t{grade}\n")
            n += 1
    return n
