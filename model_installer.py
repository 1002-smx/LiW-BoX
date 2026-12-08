"""
model_installer.py — 模型一键安装核心（CLI 与 GUI 共用，纯逻辑无界面）

支持的下载源：
  - huggingface  : HuggingFace 官方（海外）
  - hf-mirror    : HuggingFace 国内镜像
  - modelscope   : ModelScope 魔搭（国内）

特性：预设模型清单、进度回调、断点续传、可取消。
"""
import os
import shutil
import tempfile
import time

import requests

MODELS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")

# 正在下载中的目标文件集合（防止关窗后线程仍在跑时重复开下载导致文件损坏）
_active_downloads = set()

SOURCES = {
    "huggingface": {
        "name": "HuggingFace（海外）",
        "url": "https://huggingface.co/{repo}/resolve/main/{file}",
    },
    "hf-mirror": {
        "name": "HuggingFace 镜像（国内）",
        "url": "https://hf-mirror.com/{repo}/resolve/main/{file}",
    },
    "modelscope": {
        "name": "ModelScope 魔搭（国内）",
        "url": "https://modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={file}",
    },
}

# 预设模型清单（repo 内的 GGUF 文件，官方或知名社区仓库）
MODEL_PRESETS = [
    {
        "id": "qwen3-8b-q5", "name": "Qwen3 8B（Q5_K_M）",
        "size_gb": 6.4, "vram_gb": 16, "license": "Apache-2.0", "config": "qwen3",
        "sources": {
            "huggingface": {"repo": "Qwen/Qwen3-8B-Instruct-GGUF", "file": "Qwen3-8B-Instruct-Q5_K_M.gguf"},
            "hf-mirror": {"repo": "Qwen/Qwen3-8B-Instruct-GGUF", "file": "Qwen3-8B-Instruct-Q5_K_M.gguf"},
            "modelscope": {"repo": "Qwen/Qwen3-8B-GGUF", "file": "Qwen3-8B-Q5_K_M.gguf"},
        },
    },
    {
        "id": "qwen3-8b-q4", "name": "Qwen3 8B（Q4_K_M）",
        "size_gb": 5.6, "vram_gb": 12, "license": "Apache-2.0", "config": "qwen3",
        "sources": {
            "huggingface": {"repo": "Qwen/Qwen3-8B-Instruct-GGUF", "file": "Qwen3-8B-Instruct-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "Qwen/Qwen3-8B-Instruct-GGUF", "file": "Qwen3-8B-Instruct-Q4_K_M.gguf"},
            "modelscope": {"repo": "Qwen/Qwen3-8B-GGUF", "file": "Qwen3-8B-Q4_K_M.gguf"},
        },
    },
    {
        "id": "qwen3-4b-q4", "name": "Qwen3 4B（Q4_K_M）",
        "size_gb": 2.8, "vram_gb": 8, "license": "Apache-2.0", "config": "qwen3",
        "sources": {
            "huggingface": {"repo": "Qwen/Qwen3-4B-Instruct-GGUF", "file": "Qwen3-4B-Instruct-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "Qwen/Qwen3-4B-Instruct-GGUF", "file": "Qwen3-4B-Instruct-Q4_K_M.gguf"},
            "modelscope": {"repo": "Qwen/Qwen3-4B-GGUF", "file": "Qwen3-4B-Q4_K_M.gguf"},
        },
    },
    {
        "id": "qwen3-1.7b-q4", "name": "Qwen3 1.7B（Q4_K_M）",
        "size_gb": 1.2, "vram_gb": 4, "license": "Apache-2.0", "config": "qwen3",
        "sources": {
            "huggingface": {"repo": "Qwen/Qwen3-1.7B-Instruct-GGUF", "file": "Qwen3-1.7B-Instruct-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "Qwen/Qwen3-1.7B-Instruct-GGUF", "file": "Qwen3-1.7B-Instruct-Q4_K_M.gguf"},
            "modelscope": {"repo": "Qwen/Qwen3-1.7B-GGUF", "file": "Qwen3-1.7B-Q8_0.gguf"},
        },
    },
    {
        "id": "qwen2.5-7b-q4", "name": "Qwen2.5 7B（Q4_K_M）",
        "size_gb": 4.7, "vram_gb": 16, "license": "Apache-2.0", "config": "default",
        "sources": {
            "huggingface": {"repo": "Qwen/Qwen2.5-7B-Instruct-GGUF", "file": "Qwen2.5-7B-Instruct-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "Qwen/Qwen2.5-7B-Instruct-GGUF", "file": "Qwen2.5-7B-Instruct-Q4_K_M.gguf"},
            "modelscope": {"repo": "Qwen/Qwen2.5-7B-Instruct-GGUF", "file": "Qwen2.5-7B-Instruct-Q4_K_M.gguf"},
        },
    },
    {
        "id": "r1-qwen-7b-q4", "name": "DeepSeek-R1-Distill-Qwen 7B（Q4_K_M）",
        "size_gb": 4.7, "vram_gb": 16, "license": "MIT", "config": "deepseek-r1",
        "sources": {
            "huggingface": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-7B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-7B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf"},
            "modelscope": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-7B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf"},
        },
    },
    {
        "id": "r1-qwen-14b-q4", "name": "DeepSeek-R1-Distill-Qwen 14B（Q4_K_M）",
        "size_gb": 9.0, "vram_gb": 16, "license": "MIT", "config": "deepseek-r1",
        "sources": {
            "huggingface": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-14B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-14B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf"},
            "modelscope": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-14B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf"},
        },
    },
    {
        "id": "r1-qwen-32b-q4", "name": "DeepSeek-R1-Distill-Qwen 32B（Q4_K_M）",
        "size_gb": 20.0, "vram_gb": 32, "license": "MIT", "config": "deepseek-r1",
        "sources": {
            "huggingface": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-32B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-32B-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-32B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-32B-Q4_K_M.gguf"},
            "modelscope": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-32B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-32B-Q4_K_M.gguf"},
        },
    },
    {
        "id": "qwq-32b-q4", "name": "QwQ 32B（Q4_K_M）",
        "size_gb": 20.0, "vram_gb": 24, "license": "Apache-2.0", "config": "qwq",
        "sources": {
            "huggingface": {"repo": "Qwen/QwQ-32B-GGUF", "file": "qwq-32b-q4_k_m.gguf"},
            "hf-mirror": {"repo": "Qwen/QwQ-32B-GGUF", "file": "qwq-32b-q4_k_m.gguf"},
        },
    },
    {
        "id": "mistral-7b-q4", "name": "Mistral 7B Instruct v0.3（Q4_K_M）",
        "size_gb": 4.4, "vram_gb": 8, "license": "Apache-2.0", "config": "default",
        "sources": {
            "huggingface": {"repo": "bartowski/Mistral-7B-Instruct-v0.3-GGUF", "file": "Mistral-7B-Instruct-v0.3-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "bartowski/Mistral-7B-Instruct-v0.3-GGUF", "file": "Mistral-7B-Instruct-v0.3-Q4_K_M.gguf"},
            "modelscope": {"repo": "LLM-Research/Mistral-7B-Instruct-v0.3-GGUF", "file": "Mistral-7B-Instruct-v0.3.Q4_K_M.gguf"},
        },
    },
    {
        "id": "gemma-2-9b-q4", "name": "Gemma 2 9B it（Q4_K_M）",
        "size_gb": 5.7, "vram_gb": 12, "license": "Gemma", "config": "gemma",
        "sources": {
            "huggingface": {"repo": "bartowski/gemma-2-9b-it-GGUF", "file": "gemma-2-9b-it-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "bartowski/gemma-2-9b-it-GGUF", "file": "gemma-2-9b-it-Q4_K_M.gguf"},
            "modelscope": {"repo": "LLM-Research/gemma-2-9b-it-GGUF", "file": "gemma-2-9b-it-Q4_K_M.gguf"},
        },
    },
    {
        "id": "llama-3.2-3b-q4", "name": "Llama 3.2 3B Instruct（Q4_K_M）",
        "size_gb": 2.0, "vram_gb": 4, "license": "Llama 3.2", "config": "default",
        "sources": {
            "huggingface": {"repo": "bartowski/Llama-3.2-3B-Instruct-GGUF", "file": "Llama-3.2-3B-Instruct-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "bartowski/Llama-3.2-3B-Instruct-GGUF", "file": "Llama-3.2-3B-Instruct-Q4_K_M.gguf"},
        },
    },
    {
        "id": "r1-qwen-1.5b-q4", "name": "DeepSeek-R1-Distill-Qwen 1.5B（Q4_K_M）",
        "size_gb": 1.1, "vram_gb": 4, "license": "MIT", "config": "deepseek-r1",
        "sources": {
            "huggingface": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-1.5B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf"},
            "hf-mirror": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-1.5B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf"},
            "modelscope": {"repo": "unsloth/DeepSeek-R1-Distill-Qwen-1.5B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf"},
        },
    }
]


def _resolve_modelscope_url(repo: str, file: str) -> str:
    """用官方 modelscope 模块获取文件签名直链。

    拿到直链后仍走通用流式下载（进度/续传/取消）。
    模块未安装时抛出带安装提示的错误。
    """
    try:
        from modelscope.hub.file_download import get_file_download_url
    except ImportError:
        raise RuntimeError(
            "魔搭源需要安装官方模块：pip install modelscope"
        ) from None
    try:
        url = get_file_download_url(model_id=repo, file_path=file, revision="master")
        if url:
            return url
    except Exception:
        pass
    # 接口异常回退：直接交给 SDK 下载（自带重试），完成后搬进目标目录
    return f"__sdk_fallback__::{repo}::{file}"


def preset_by_id(preset_id: str):
    for p in MODEL_PRESETS:
        if p["id"] == preset_id:
            return p
    return None


def presets_for_source(source_key: str) -> list:
    return [p for p in MODEL_PRESETS if source_key in p["sources"]]


def download_model(preset_id: str, source_key: str, dest_dir: str = None,
                   progress_cb=None, cancel_event=None) -> str:
    """下载预设模型到 models/ 目录，返回最终文件路径。

    progress_cb(downloaded_bytes, total_bytes_or_None, speed_bps)
    cancel_event: threading.Event，置位后中止（已下载部分保留，可续传）
    """
    preset = preset_by_id(preset_id)
    if preset is None or source_key not in preset["sources"]:
        raise ValueError("未知的模型或下载源")

    src = preset["sources"][source_key]
    dest_dir = dest_dir or MODELS_DIR
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, src["file"])

    # 同一文件已在下载中：直接报错（可能是上次关窗后线程仍在收尾）
    if dest in _active_downloads:
        raise RuntimeError("该文件正在下载中，请稍后再试")

    # 魔搭源：官方模块取签名直链（更稳）；老接口则走 SDK 下载后搬移
    sdk_fallback = None
    if source_key == "modelscope":
        resolved = _resolve_modelscope_url(src["repo"], src["file"])
        if resolved.startswith("__sdk_fallback__::"):
            sdk_fallback = (src["repo"], src["file"])
        else:
            url = resolved
    if sdk_fallback is not None:
        # 旧版 modelscope：让 SDK 下载（自带重试），完成后搬进 models/
        try:
            from modelscope.hub.file_download import model_file_download
        except ImportError:
            raise RuntimeError(
                "魔搭源需要安装官方模块：pip install modelscope") from None
        cache = tempfile.mkdtemp(prefix="ms_dl_")
        try:
            path = model_file_download(
                model_id=sdk_fallback[0], file_path=sdk_fallback[1],
                revision="master", cache_dir=cache)
            shutil.move(path, dest)
        finally:
            shutil.rmtree(cache, ignore_errors=True)
        if progress_cb is not None:
            size = os.path.getsize(dest)
            progress_cb(size, size, 0)
        return dest

    headers = {}
    mode = "wb"
    existing = os.path.getsize(dest) if os.path.exists(dest) else 0
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"
        mode = "ab"

    resp = requests.get(url, headers=headers, stream=True,
                        timeout=(10, 60), allow_redirects=True)
    if existing > 0 and resp.status_code == 200:
        # 服务器不支持断点续传：重新下载
        mode = "wb"
        existing = 0
    elif resp.status_code == 206:
        pass
    elif resp.status_code in (401, 403, 404):
        raise RuntimeError(f"HTTP {resp.status_code}：文件不存在或无权限访问")
    else:
        resp.raise_for_status()

    total = None
    cl = resp.headers.get("Content-Length", "")
    if cl.isdigit():
        total = existing + int(cl) if resp.status_code == 206 else int(cl)

    _active_downloads.add(dest)
    downloaded = existing
    last_cb_time = time.time()
    last_cb_bytes = 0
    try:
        with open(dest, mode) as f:
            for chunk in resp.iter_content(1024 * 1024):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("cancelled")
                if not chunk:
                    continue
                f.write(chunk)
                downloaded += len(chunk)
                if progress_cb is not None:
                    now = time.time()
                    if now - last_cb_time >= 0.3:
                        speed = (downloaded - last_cb_bytes) / max(now - last_cb_time, 0.001)
                        last_cb_bytes = downloaded
                        last_cb_time = now
                        progress_cb(downloaded, total, speed)
    except InterruptedError:
        raise
    except Exception:
        raise
    finally:
        _active_downloads.discard(dest)
        resp.close()

    if progress_cb is not None:
        progress_cb(downloaded, total, 0)
    return dest


def remember_preset_config(preset_id: str, filename: str):
    """下载完成后，把预设建议的模型配置档案写入记忆；返回档案名或 None"""
    preset = preset_by_id(preset_id)
    if preset is None or not preset.get("config"):
        return None
    try:
        import config
        config.remember_model_config(filename, preset["config"])
        return preset["config"]
    except Exception:
        return None


def format_mb(num) -> str:
    if num is None:
        return "?"
    return f"{num / 1024 / 1024:.1f}MB"
