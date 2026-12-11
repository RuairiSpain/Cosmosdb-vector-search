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


def download(runs_blob_url: str, blob_name: str, local_path: str) -> str:
    container = ContainerClient.from_container_url(runs_blob_url, credential=credential())
    os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
    with open(local_path, "wb") as f:
        f.write(container.download_blob(blob_name).readall())
    return local_path
