"""
config.py — 配置常量与启动辅助（模型文件发现、设备检测、模型行为配置）
"""
import sys
import os
import json
import time
from pathlib import Path

import i18n

# ==================== llama.cpp 配置 ====================
LLAMA_CONFIG = {
    "n_ctx": 40960,  # 上下文长度（Qwen3-8B 原生上限 40960；配 q8 KV 量化后 16GB 显存可轻松放下）
    "n_threads": 8,  # CPU 线程数
    "n_gpu_layers": -1,  # GPU 层数（-1 表示全部放到 GPU）
    "temperature": 0.7,
    "top_p": 0.9,
    "top_k": 40,
    "repeat_penalty": 1.1,
    "max_tokens": 4096,  # 单次回答最大输出（数学详解等长回答需要；40K 上下文下有充足预算）
}

# 全局设备变量（模型加载后由 main.py 写入）
DEVICE = "Unknown"

# 软件版本号（标题/横幅显示，发版时只改这里）
APP_VERSION = "1.5.2"

# 自动联网检索总开关（默认开启，可用 /web on|off 切换）
WEB_ENABLED = True

# 深度思考开关（默认关闭，可用 /think on|off 切换）：
# 开启后 AI 会输出思考过程（<think> 块），适合复杂推理题，但生成更慢
THINK_ENABLED = False

# 深度思考时放宽的最大输出 token（思考+回答共用预算）
THINK_MAX_TOKENS = 4096

# 对话历史目录
HISTORY_DIR = "conversation_history"

# ==================== 用户可调上下文长度 ====================
# 通过 CLI 的 /ctx 命令或 GUI 的「上下文长度」下拉修改，
# 保存在 app_config.json 的 n_ctx 键（CLI 与 GUI 共用）。
# 优先级：模型档案 n_ctx（如 Gemma 的 8192 上限）> 用户设置 > 下方默认值
def get_context_size() -> int:
    """读取用户设置的上下文长度；未设置或非法时返回默认值"""
    import app_config
    v = app_config.get("n_ctx", None)
    try:
        v = int(v)
        if 256 <= v <= 131072:
            return v
    except (TypeError, ValueError):
        pass
    return int(LLAMA_CONFIG["n_ctx"])


def set_context_size(value: int):
    """把上下文长度写入 app_config.json"""
    import app_config
    app_config.set("n_ctx", int(value))


# ==================== 模型行为配置 ====================
# 每个模型的行为（是否注入思考抑制指令、过滤思考标签、决策/搜索词生成参数）
# 由 model_configs/ 目录下的 JSON 文件定义，格式见该目录 README.md。
# 解析优先级：--config 用户指定 > 记忆（/model 选择过） > 文件名关键字匹配 > default.json
MODEL_CONFIGS_DIR = "model_configs"

# 模型配置记忆文件（程序自动维护：记录某模型上次选择的配置）


# 内置兜底配置（model_configs 目录缺失或没有 default.json 时使用）
DEFAULT_MODEL_CONFIG = {
    "name": "标准模型",
    "description": "内置默认：不注入思考指令",
    "thinking": {"enabled": False, "no_think_suffix": "", "filter_think_tags": False},
    "decision": {"temperature": 0.0, "max_tokens": 32},
    "search_queries": {"temperature": 0.0, "max_tokens": 128},
}

# 当前生效的模型行为档案（resolve_model_config + apply_model_config 填充）
MODEL_PROFILE = {
    "name": "",
    "description": "",
    "config_file": "",
    "prompt_language": "",
    "thinking": {"enabled": False, "no_think_suffix": "", "filter_think_tags": False},
    "decision": {"temperature": 0.0, "max_tokens": 32},
    "search_queries": {"temperature": 0.0, "max_tokens": 128},
}


def load_model_configs() -> list:
    """加载 model_configs/ 目录下所有 JSON 配置"""
    configs = []
    if not os.path.isdir(MODEL_CONFIGS_DIR):
        return configs
    for fn in sorted(os.listdir(MODEL_CONFIGS_DIR)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(MODEL_CONFIGS_DIR, fn), "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg["_file"] = fn
            configs.append(cfg)
        except Exception as e:
            print(i18n.t("cf.cfg_load_fail", name=fn, e=e))
    return configs


def _load_single_config(path: str):
    """读取单个配置文件，失败返回 None"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["_file"] = os.path.basename(path)
        return cfg
    except Exception as e:
        print(i18n.t("cf.cfg_read_fail", path=path, e=e))
        return None


def _find_config(configs: list, target: str):
    """在配置列表中按文件名（可省略 .json）或显示名查找配置"""
    for cfg in configs:
        fn = cfg.get("_file", "")
        if target == fn or (fn.endswith(".json") and target == fn[:-5]):
            return cfg
    for cfg in configs:
        if cfg.get("name") == target:
            return cfg
    return None


def load_model_memory() -> dict:
    """读取模型配置记忆 {模型文件名: 配置文件名}"""
    import app_config
    memory = app_config.get("model_memory", {})
    return dict(memory) if isinstance(memory, dict) else {}


def save_model_memory(memory: dict):
    """写入模型配置记忆"""
    import app_config
    app_config.set("model_memory", dict(memory))


def remember_model_config(model_path: str, config_file: str):
    """记住某模型选择的配置（/model 或 --config 后自动调用）"""
    memory = load_model_memory()
    memory[os.path.basename(model_path)] = config_file
    save_model_memory(memory)


def forget_model_config(model_path: str) -> bool:
    """清除某模型的配置记忆，返回是否真的有记忆被清除"""
    memory = load_model_memory()
    key = os.path.basename(model_path)
    if key in memory:
        del memory[key]
        save_model_memory(memory)
        return True
    return False


def resolve_model_config(model_path: str, config_override: str = None, save_choice: bool = True):
    """解析当前模型应使用的行为配置。

    model_path:     模型文件路径（用于文件名关键字匹配与记忆查找）
    config_override: 用户指定的配置文件（路径或文件名，可省略 .json）
    save_choice:    显式指定（--config）成功时是否写入记忆
    返回 (配置dict, 来源说明)
    """
    model_name = os.path.basename(model_path).lower()
    configs = load_model_configs()

    # 1) 用户显式指定（--config）
    if config_override:
        target = config_override
        if not target.endswith(".json"):
            target += ".json"
        if not os.path.isabs(target) and not os.path.exists(target):
            target = os.path.join(MODEL_CONFIGS_DIR, target)
        if os.path.exists(target):
            cfg = _load_single_config(target)
            if cfg:
                if save_choice:
                    remember_model_config(model_path, cfg["_file"])
                return cfg, f"{cfg['_file']}" + i18n.t("cf.src_config")
        print(i18n.t("cf.cfg_override_missing", name=config_override))

    # 2) 记忆（用户之前在 /model 或 --config 中为该模型选过）
    remembered = load_model_memory().get(os.path.basename(model_path))
    if remembered:
        cfg = _find_config(configs, remembered)
        if cfg:
            return cfg, f"{cfg['_file']}" + i18n.t("cf.src_remembered")
        print(i18n.t("cf.memory_gone", name=remembered))

    # 3) 文件名关键字匹配（最长关键字优先）
    best, best_len = None, -1
    for cfg in configs:
        for kw in cfg.get("match_keywords", []):
            kw = str(kw).lower()
            if kw and kw in model_name and len(kw) > best_len:
                best, best_len = cfg, len(kw)
    if best:
        return best, f"{best['_file']}" + i18n.t("cf.src_matched", name=model_name)

    # 4) 默认配置（default.json，缺失则用内置）
    for cfg in configs:
        if cfg.get("_file") == "default.json":
            return cfg, i18n.t("cf.src_default")
    return dict(DEFAULT_MODEL_CONFIG), i18n.t("cf.src_builtin")


def apply_model_config(cfg: dict) -> dict:
    """把配置写入全局 MODEL_PROFILE（缺失字段用默认值兜底）"""
    thinking = cfg.get("thinking", {})
    decision = cfg.get("decision", {})
    queries = cfg.get("search_queries", {})

    MODEL_PROFILE.update({
        "name": cfg.get("name", "未命名配置"),
        "description": cfg.get("description", ""),
        "config_file": cfg.get("_file", ""),
        # 扩展字段透传（无则取默认，保证旧配置兼容）
        "system_role": bool(cfg.get("system_role", True)),
        "n_ctx": cfg.get("n_ctx"),
        # 提示词语言覆盖：如 Gemma 用 en_US（模型收到的提示词用英语，界面仍按用户语言）
        "prompt_language": str(cfg.get("prompt_language", "") or ""),
        "thinking": {
            "enabled": bool(thinking.get("enabled", False)),
            "no_think_suffix": str(thinking.get("no_think_suffix", "")),
            "filter_think_tags": bool(thinking.get("filter_think_tags", False)),
        },
        "decision": {
            "temperature": float(decision.get("temperature", 0.0)),
            "max_tokens": int(decision.get("max_tokens", 32)),
        },
        "search_queries": {
            "temperature": float(queries.get("temperature", 0.0)),
            "max_tokens": int(queries.get("max_tokens", 128)),
        },
    })
    return MODEL_PROFILE


def with_no_think(text: str) -> str:
    """思考型模型才追加思考抑制指令；标准模型原样返回"""
    t = MODEL_PROFILE["thinking"]
    if t["enabled"] and t["no_think_suffix"]:
        return text + t["no_think_suffix"]
    return text


def should_filter_think() -> bool:
    """是否过滤 <think> 思考标签（按模型配置）"""
    return MODEL_PROFILE["thinking"]["filter_think_tags"]


def strip_think_suffix(text: str) -> str:
    """剥掉消息中的思考控制指令（当前配置的抑制指令 + 历史遗留的 /no_think）。

    CLI 显示、GUI 显示、历史消息构建、搜索词上下文统一使用，避免三处各自实现。
    """
    suffix = MODEL_PROFILE["thinking"]["no_think_suffix"]
    for s in (suffix, "\n/no_think"):
        if s:
            text = text.replace(s, "")
    return text


def cfg_display(cfg_file, fallback):
    """按配置文件名取本地化显示名（缺翻译用原名）。CLI 与 GUI 共用。"""
    if not cfg_file or not cfg_file.endswith(".json"):
        return fallback
    return i18n.t_or(f"cfg.{cfg_file[:-5]}.name", fallback)


def cfg_desc(cfg_file, fallback):
    """按配置文件名取本地化描述（缺翻译用原名）。CLI 与 GUI 共用。"""
    if not cfg_file or not cfg_file.endswith(".json"):
        return fallback
    return i18n.t_or(f"cfg.{cfg_file[:-5]}.desc", fallback)


def list_model_configs() -> list:
    """返回可用模型配置列表 [(文件名, 显示名, 描述), ...]"""
    out = []
    for cfg in load_model_configs():
        out.append((
            cfg.get("_file", ""),
            cfg.get("name", "未命名配置"),
            cfg.get("description", ""),
        ))
    return out


def switch_model_config(target: str):
    """在软件内切换模型行为配置（/model 命令）。

    target: 配置文件名（可省略 .json）或显示名
    成功返回 (配置dict, 来源说明)，失败返回 None
    """
    target = (target or "").strip()
    if not target:
        return None

    configs = load_model_configs()
    # 1) 匹配文件名（可省略 .json）
    for cfg in configs:
        fn = cfg.get("_file", "")
        if target == fn or (fn.endswith(".json") and target == fn[:-5]):
            apply_model_config(cfg)
            return cfg, f"{fn}" + i18n.t("cf.src_inapp")
    # 2) 匹配显示名
    for cfg in configs:
        if cfg.get("name") == target:
            apply_model_config(cfg)
            return cfg, f"{cfg.get('_file', '')}" + i18n.t("cf.src_inapp")
    return None


def check_actual_device() -> str:
    """检测实际推理设备（macOS 检测 Metal）"""
    if sys.platform == "darwin":
        try:
            import ctypes
            metal_lib = ctypes.CDLL("/System/Library/Frameworks/Metal.framework/Metal")
            if metal_lib:
                return "Metal (GPU)"
        except (ImportError, OSError):
            pass
        return "CPU (Metal 不可用)"
    elif sys.platform.startswith("win") or sys.platform == "linux":
        # Windows/Linux：按 llama.cpp 实际编译的 GPU 后端检测（CUDA 编译版返回 True）
        try:
            from llama_cpp import llama_cpp as _lc_lowlevel
            if _lc_lowlevel.llama_supports_gpu_offload():
                return "CUDA (GPU)"
        except Exception:
            pass
        return "CPU"
    return "CPU"


def list_gguf_files(models_dir: str = "models", min_age_seconds: int = 0) -> list:
    """列出目录下的 GGUF 模型文件名（跨平台大小写无关、按名称排序，CLI 与 GUI 共用）。

    用 listdir + 小写后缀匹配：Windows/macOS 文件系统不区分大小写，而 Python 的
    glob 在 POSIX 上区分大小写——双模式 glob 在 Windows 会重复列出、在 macOS/Linux
    会漏掉混合大小写后缀（如 Model.Gguf）。listdir 天然每文件只出现一次。
    min_age_seconds > 0 时排除最近仍在被写入的文件（下载中的半成品保护）。
    """
    try:
        names = os.listdir(models_dir)
    except OSError:
        return []
    cutoff = time.time() - min_age_seconds
    try:
        return sorted(
            f for f in names
            if f.lower().endswith(".gguf")
            and os.path.getmtime(os.path.join(models_dir, f)) < cutoff
        )
    except OSError:
        return []


def discover_model_path(models_dir: str = "./models/") -> str:
    """扫描目录下的 GGUF 模型文件，返回选定的模型完整路径"""
    while True:
        gguf_lists = list_gguf_files(models_dir)

        if not gguf_lists:
            print(i18n.t("cf.no_gguf"))
            if input(i18n.t("cf.quit_hint")) == "/quit":
                sys.exit(1)
            continue

        if len(gguf_lists) == 1:
            model_path = os.path.join(models_dir, gguf_lists[0])
        else:
            print(i18n.t("cf.found_files"))
            for i, j in enumerate(gguf_lists, 1):
                print(f"  {i}. {j}")
            while True:
                # 文件名不做空白处理（文件名本身可能带空格），精确匹配；
                # 另支持输入序号选择
                choices = input(i18n.t("cf.choose_file"))
                if choices in gguf_lists:
                    model_path = os.path.join(models_dir, choices)
                    break
                if choices.isdigit() and 1 <= int(choices) <= len(gguf_lists):
                    model_path = os.path.join(models_dir, gguf_lists[int(choices) - 1])
                    break
                print(i18n.t("cf.file_not_exist"))

        if not Path(model_path).exists():
            print(i18n.t("cf.model_missing", path=model_path))
            sys.exit(1)
        return model_path
