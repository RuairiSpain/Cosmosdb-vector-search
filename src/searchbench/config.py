"""Runtime configuration, read from environment variables set by the Container Apps jobs."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _list(name: str) -> list[str]:
    return [v.strip() for v in os.getenv(name, "").split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    cosmos_endpoint: str = field(default_factory=lambda: os.getenv("COSMOS_ENDPOINT", ""))
    cosmos_database: str = field(default_factory=lambda: os.getenv("COSMOS_DATABASE", "searchbench"))
    cosmos_containers: list[str] = field(
        default_factory=lambda: _list("COSMOS_CONTAINERS") or ["chunks_diskann", "chunks_qflat"])
    search_endpoint: str = field(default_factory=lambda: os.getenv("SEARCH_ENDPOINT", ""))
    # GA data-plane version that carries permission filters / push ACLs. Override if needed.
    search_api_version: str = field(default_factory=lambda: os.getenv("SEARCH_API_VERSION", "2026-10-01"))
    search_index_prefix: str = field(default_factory=lambda: os.getenv("SEARCH_INDEX_PREFIX", "chunks"))
    search_variants: list[str] = field(default_factory=lambda: _list("SEARCH_VARIANTS") or ["hnsw", "bq"])
    search_native_acl: bool = field(default_factory=lambda: os.getenv("SEARCH_NATIVE_ACL", "true") == "true")
    aoai_endpoint: str = field(default_factory=lambda: os.getenv("AOAI_ENDPOINT", ""))
    aoai_api_version: str = field(default_factory=lambda: os.getenv("AOAI_API_VERSION", "2024-10-21"))
    embedding_deployment: str = field(
        default_factory=lambda: os.getenv("AOAI_EMBEDDING_DEPLOYMENT", "text-embedding-3-large"))
    judge_deployment: str = field(default_factory=lambda: os.getenv("AOAI_JUDGE_DEPLOYMENT", "gpt-4.1-mini"))
    vector_dimensions: int = field(default_factory=lambda: int(os.getenv("VECTOR_DIMENSIONS", "1024")))
    chunk_tokens: int = field(default_factory=lambda: int(os.getenv("CHUNK_TOKENS", "512")))
    chunk_overlap: int = field(default_factory=lambda: int(os.getenv("CHUNK_OVERLAP", "64")))
    runs_blob_url: str = field(default_factory=lambda: os.getenv("RUNS_BLOB_URL", ""))
    sharepoint_site_ids: list[str] = field(default_factory=lambda: _list("SHAREPOINT_SITE_IDS"))
    files_account: str = field(default_factory=lambda: os.getenv("FILES_ACCOUNT", ""))
    files_shares: list[str] = field(default_factory=lambda: _list("FILES_SHARES"))
    # ACL policy switches (documented in docs/test-plan.md, section "Permission model")
    org_wide_links_grant_all: bool = field(
        default_factory=lambda: os.getenv("ORG_LINKS_GRANT_ALL", "true") == "true")
    everyone_sid_grants_all: bool = field(
        default_factory=lambda: os.getenv("EVERYONE_SID_GRANTS_ALL", "true") == "true")
    # "Domain Users" (RID 513) is not synced to Entra by Entra Connect, so it can never be resolved
    # through onPremisesSecurityIdentifier. Treat it as every employee instead of dropping the grant.
    domain_users_grants_all: bool = field(
        default_factory=lambda: os.getenv("DOMAIN_USERS_GRANTS_ALL", "true") == "true")
    # AI Search keyword fields. Default "text" matches Cosmos DB, which scores the same text field
    # (the chunk text already starts with the document title). "title,text" counts the title twice.
    search_fields: str = field(default_factory=lambda: os.getenv("SEARCH_FIELDS", "text"))
    # Where incremental ingestion keeps delta links and the previous manifest (local dir; mirrored to
    # the runs container under state/ so scheduled jobs can resume).
    state_dir: str = field(default_factory=lambda: os.getenv("STATE_DIR", "/tmp/searchbench-state"))
    workers: int = field(default_factory=lambda: int(os.getenv("WORKERS", "8")))

    def snapshot(self) -> dict:
        """Settings that define a run (recorded in every summary to enforce the freeze rule)."""
        keys = ["cosmos_database", "cosmos_containers", "search_api_version", "search_index_prefix",
                "search_variants", "search_native_acl", "search_fields", "embedding_deployment",
                "vector_dimensions", "chunk_tokens", "chunk_overlap", "org_wide_links_grant_all",
                "everyone_sid_grants_all", "domain_users_grants_all"]
        return {k: getattr(self, k) for k in keys}


ORG_ALL = "org:all"          # principal every signed-in employee carries
FAIL_CLOSED = ORG_ALL         # deny-list value that hides a document from everyone
