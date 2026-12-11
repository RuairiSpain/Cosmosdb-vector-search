"""Lets the pure-logic tests run without Azure SDKs installed (CI image installs them anyway)."""
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("SEARCHBENCH_APPROX_TOKENS", "1")   # tiktoken data may not be downloadable in CI
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

for name in ["azure", "azure.identity", "azure.cosmos", "azure.storage", "azure.storage.fileshare",
             "azure.storage.blob", "openai"]:
    if name not in sys.modules:
        try:
            __import__(name)
        except ImportError:
            mod = types.ModuleType(name)
            for attr in ["DefaultAzureCredential", "get_bearer_token_provider", "CosmosClient",
                         "ShareServiceClient", "ContainerClient", "AzureOpenAI"]:
                setattr(mod, attr, object)
            sys.modules[name] = mod
