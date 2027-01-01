"""Configure VSCodium Machine settings and Twinny Ollama providers from EduOSS environment variables."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path

from eduoss.core.env import DEFAULT_EMBED_MODEL, DEFAULT_GEMMA_GPU_MODEL, is_ai_enabled
from eduoss.core.urls import resolve_installed_ollama_model, resolve_ollama_endpoint_parts

DEFAULT_MACHINE_SETTINGS = Path("/home/eduoss/.vscodium-server/data/Machine/settings.json")
DEFAULT_USER_DATA_DIR = Path("/home/eduoss/.vscodium-server/data/User")
DEFAULT_EXTENSIONS_DIR = Path("/opt/eduoss-vscodium/extensions")
TWINNY_EXTENSION_ID = "rjmacarthy.twinny"
TWINNY_PROVIDERS_FILENAME = "twinny-providers.json"
DEFAULT_CHAT_MODEL = DEFAULT_GEMMA_GPU_MODEL

_MANAGED_PROVIDER_PREFIX = "eduoss-ollama-"


def _managed_provider_id(ptype: str, base_url: str, model_name: str) -> str:
    digest = hashlib.sha256(f"{ptype}|{base_url}|{model_name}".encode("utf-8")).hexdigest()[:8]
    return f"{_MANAGED_PROVIDER_PREFIX}{ptype}-{digest}"


def build_twinny_providers(
    *,
    env: Mapping[str, str] | None = None,
    resolve_installed: bool = True,
) -> dict[str, dict[str, object]]:
    """Build Twinny Ollama provider records matching EduOSS's active Ollama host and models."""
    src = os.environ if env is None else env
    protocol, hostname, port, _ = resolve_ollama_endpoint_parts(env=src, prefer_ide_override=True)
    base_url = f"{protocol}://{hostname}:{port}"
    req_chat = str(src.get("EDUOSS_IDE_OLLAMA_MODEL") or src.get("OLLAMA_MODEL") or "").strip() or DEFAULT_CHAT_MODEL
    req_embed = str(src.get("EDUOSS_RAG_EMBED_MODEL") or "").strip() or DEFAULT_EMBED_MODEL
    req_fim = str(src.get("EDUOSS_IDE_FIM_MODEL") or "").strip()
    chat_model = resolve_installed_ollama_model(req_chat, base_url) if resolve_installed else req_chat
    embed_model = (
        resolve_installed_ollama_model(req_embed, base_url, include_embedding=True) if resolve_installed else req_embed
    )
    fim_model = resolve_installed_ollama_model(req_fim, base_url) if (resolve_installed and req_fim) else req_fim

    chat_id = _managed_provider_id("chat", base_url, chat_model)
    embed_id = _managed_provider_id("embedding", base_url, embed_model)
    providers: dict[str, dict[str, object]] = {
        chat_id: {
            "id": chat_id,
            "label": "EduOSS Ollama",
            "modelName": chat_model,
            "provider": "ollama",
            "type": "chat",
            "apiHostname": hostname,
            "apiPort": port,
            "apiProtocol": protocol,
            "apiPath": "/v1",
            "apiKey": "",
        },
        embed_id: {
            "id": embed_id,
            "label": "EduOSS Ollama Embeddings",
            "modelName": embed_model,
            "provider": "ollama",
            "type": "embedding",
            "apiHostname": hostname,
            "apiPort": port,
            "apiProtocol": protocol,
            "apiPath": "/api/embed",
            "apiKey": "",
        },
    }
    if fim_model:
        fim_id = _managed_provider_id("fim", base_url, fim_model)
        providers[fim_id] = {
            "id": fim_id,
            "label": "EduOSS Ollama FIM",
            "modelName": fim_model,
            "provider": "ollama",
            "type": "fim",
            "apiHostname": hostname,
            "apiPort": port,
            "apiProtocol": protocol,
            "apiPath": "/api/generate",
            "apiKey": "",
            "fimTemplate": "automatic",
        }
    return providers


def configure_vscodium_runtime(
    *,
    machine_settings_path: Path = DEFAULT_MACHINE_SETTINGS,
    user_data_dir: Path = DEFAULT_USER_DATA_DIR,
    env: Mapping[str, str] | None = None,
) -> dict[str, object]:
    r"""Update VSCodium Machine settings and Twinny file-backed Ollama providers atomically."""
    src = os.environ if env is None else env
    protocol, hostname, port, use_tls = resolve_ollama_endpoint_parts(env=src, prefer_ide_override=True)
    ai_enabled = is_ai_enabled(src)
    fim_model = str(src.get("EDUOSS_IDE_FIM_MODEL") or "").strip()

    existing_settings: dict[str, object] = {}
    if machine_settings_path.is_file():
        try:
            loaded = json.loads(machine_settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing_settings = dict(loaded)
        except (OSError, json.JSONDecodeError):
            existing_settings = {}

    existing_settings.update(
        {
            "twinny.enabled": ai_enabled,
            "twinny.providerStorageLocation": "file",
            "twinny.secretShield": "always",
            "twinny.chatToolsFetch": False,
            "twinny.chatToolsEdits": "review",
            "twinny.chatToolsCommands": "ask",
            "twinny.warmUpModel": False,
            "twinny.autoSuggestEnabled": bool(ai_enabled and fim_model),
            "twinny.ollamaHostname": hostname,
            "twinny.ollamaApiPort": port,
            "twinny.ollamaUseTls": use_tls,
        }
    )
    machine_settings_path.parent.mkdir(parents=True, exist_ok=True)
    machine_settings_path.write_text(json.dumps(existing_settings, indent=2) + "\n", encoding="utf-8")

    storage_dir = user_data_dir / "globalStorage" / TWINNY_EXTENSION_ID
    providers_path = storage_dir / TWINNY_PROVIDERS_FILENAME
    existing_providers: dict[str, object] = {}
    if providers_path.is_file():
        try:
            raw_p = json.loads(providers_path.read_text(encoding="utf-8"))
            if isinstance(raw_p, dict):
                existing_providers = dict(raw_p)
        except (OSError, json.JSONDecodeError):
            existing_providers = {}

    preserved = {k: v for k, v in existing_providers.items() if not str(k).startswith(_MANAGED_PROVIDER_PREFIX)}
    if ai_enabled:
        merged_providers: dict[str, object] = {**preserved, **build_twinny_providers(env=src)}
    else:
        merged_providers = preserved
    storage_dir.mkdir(parents=True, exist_ok=True)
    providers_path.write_text(json.dumps(merged_providers, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        os.chmod(providers_path, 0o600)

    return {
        "ai_enabled": ai_enabled,
        "ollama_endpoint": f"{protocol}://{hostname}:{port}",
        "machine_settings_path": str(machine_settings_path),
        "providers_path": str(providers_path),
        "provider_ids": sorted(str(k) for k in merged_providers),
    }


def patch_extension_layouts(extensions_dir: Path = DEFAULT_EXTENSIONS_DIR) -> list[str]:
    r"""Dock Twinny in VSCodium's right-hand Secondary Side Bar (`secondarySidebar`) during image build."""
    patched: list[str] = []
    for manifest_path in sorted(extensions_dir.glob(f"{TWINNY_EXTENSION_ID}-*/package.json")):
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        contributes = raw.get("contributes")
        if not isinstance(contributes, dict):
            continue
        containers = contributes.get("viewsContainers")
        if not isinstance(containers, dict) or "activitybar" not in containers:
            continue
        updated_containers = {k: v for k, v in containers.items() if k != "activitybar"}
        updated_containers["secondarySidebar"] = containers["activitybar"]
        contributes["viewsContainers"] = updated_containers
        manifest_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        patched.append(str(manifest_path))
    return patched


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Configure VSCodium runtime settings and extension layouts.")
    parser.add_argument("--patch-extensions", action="store_true", help="Move Twinny view container to secondarySidebar")
    args = parser.parse_args(argv)
    if args.patch_extensions:
        patch_extension_layouts()
        return 0
    configure_vscodium_runtime()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
