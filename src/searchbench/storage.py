"""Uploads run artefacts (manifests, results) to the runs blob container."""
from __future__ import annotations

import os

from azure.storage.blob import ContainerClient

from .identity import credential


def upload(runs_blob_url: str, local_path: str, blob_name: str) -> None:
    if not runs_blob_url:
        return
    container = ContainerClient.from_container_url(runs_blob_url, credential=credential())
    with open(local_path, "rb") as f:
        container.upload_blob(blob_name, f, overwrite=True)


def download_if_exists(runs_blob_url: str, blob_name: str, local_path: str) -> bool:
    if not runs_blob_url:
        return False
    from azure.core.exceptions import ResourceNotFoundError
    try:
        download(runs_blob_url, blob_name, local_path)
        return True
    except ResourceNotFoundError:
        return False


def resolve(path: str, runs_blob_url: str, cache_dir: str = "/tmp/searchbench-inputs") -> str:
    """``runs:<blob name>`` downloads an input (qrels, manifest, personas) from the runs container,
    so jobs do not need a new image every time the labels change. Other paths are returned as is."""
    if not path.startswith("runs:"):
        return path
    blob = path[5:].lstrip("/")
    return download(runs_blob_url, blob, os.path.join(cache_dir, blob))


def download(runs_blob_url: str, blob_name: str, local_path: str) -> str:
    container = ContainerClient.from_container_url(runs_blob_url, credential=credential())
    os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
    with open(local_path, "wb") as f:
        f.write(container.download_blob(blob_name).readall())
    return local_path
