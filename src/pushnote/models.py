"""STT model suggestions, cache status, and download wrapper."""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("pushnote.models")

SUGGESTED_MODELS = ["large-v3-turbo", "distil-large-v3", "medium", "small"]


def suggested_models(configured: str | None = None) -> list[str]:
    models = list(SUGGESTED_MODELS)
    extra = (configured or "").strip()
    if extra and extra not in models:
        models.append(extra)
    return models


def _models_map() -> dict[str, str]:
    try:
        from faster_whisper.utils import _MODELS  # type: ignore[attr-defined]

        return dict(_MODELS)
    except Exception:  # noqa: BLE001
        return {}


def model_repo_id(model: str) -> str:
    """Map a short name to its HF repo id; local paths stay local."""
    raw = (model or "").strip()
    if not raw:
        return ""
    expanded = Path(raw).expanduser()
    if raw.startswith(("~", "/", "./", "../")) or expanded.is_dir():
        return str(expanded)
    repo = _models_map().get(raw)
    if repo:
        return str(repo)
    return raw


def hf_hub_cache_dir(cache_dir: Path | str | None = None) -> Path:
    if cache_dir is not None and str(cache_dir).strip():
        return Path(cache_dir).expanduser()
    env_hub = os.environ.get("HF_HUB_CACHE")
    if env_hub:
        return Path(env_hub).expanduser()
    env_home = os.environ.get("HF_HOME")
    if env_home:
        return Path(env_home).expanduser() / "hub"
    try:
        from huggingface_hub import constants

        return Path(constants.HF_HUB_CACHE).expanduser()
    except Exception:  # noqa: BLE001
        return Path.home() / ".cache" / "huggingface" / "hub"


def _dir_has_files(path: Path) -> bool:
    try:
        if not path.is_dir():
            return False
        for _root, _dirs, files in os.walk(path):
            if files:
                return True
    except OSError:
        return False
    return False


def is_model_cached(model: str, cache_dir: Path | str | None = None) -> bool:
    """True if the model dir already holds files, locally or in HF cache."""
    raw = (model or "").strip()
    if not raw:
        return False
    expanded = Path(raw).expanduser()
    if raw.startswith(("~", "/", "./", "../")) or expanded.is_dir():
        return _dir_has_files(expanded)
    repo = model_repo_id(raw)
    if not repo:
        return False
    if repo.startswith(("~", "/")):
        return _dir_has_files(Path(repo))
    hub = hf_hub_cache_dir(cache_dir)
    repo_dir = hub / ("models--" + repo.replace("/", "--"))
    snapshots = repo_dir / "snapshots"
    if snapshots.is_dir():
        try:
            for entry in snapshots.iterdir():
                if entry.is_dir() and _dir_has_files(entry):
                    return True
        except OSError:
            return False
        return False
    # Fallback for older/simple cache layouts: a direct model file.
    for name in ("model.bin", "model.safetensors", "config.json"):
        try:
            if (repo_dir / name).is_file():
                return True
        except OSError:
            continue
    return False


def download_model(
    model: str,
    *,
    progress_callback=None,
    cache_dir: Path | str | None = None,
    downloader=None,
) -> str | None:
    """Download a model via faster-whisper; returns the path or None."""
    raw = (model or "").strip()
    if not raw:
        return None
    try:
        if downloader is None:
            from faster_whisper.utils import download_model as fw_download

            downloader = fw_download
        result = None
        if cache_dir is not None and str(cache_dir).strip():
            try:
                result = downloader(raw, cache_dir=str(Path(cache_dir).expanduser()))
            except TypeError:
                result = downloader(raw)
        else:
            result = downloader(raw)
        if progress_callback is not None:
            try:
                progress_callback(1.0)
            except Exception:  # noqa: BLE001
                pass
        return str(result) if result else None
    except Exception as exc:  # noqa: BLE001
        log.warning("model download failed for %s: %s", raw, exc)
        return None
