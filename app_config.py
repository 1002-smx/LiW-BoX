"""
app_config.py — 软件设置统一存储（app_config.json）

语言 / 搜索引擎 / 代理 / Tavily key / 模型配置记忆 / GUI 设置
全部集中在这一处。零依赖；原子写入；首次导入时自动迁移旧的散落文件
（language.txt / engine.txt / proxy.txt / tavily_key.txt / model_memory.json）。
"""
import json
import os
import threading

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_config.json")

_lock = threading.Lock()
_data = {}


def _load():
    global _data
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        _data = loaded if isinstance(loaded, dict) else {}
    except Exception:
        _data = {}


def _save():
    tmp = CONFIG_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_FILE)
    except Exception:
        pass


def get(key, default=None):
    with _lock:
        return _data.get(key, default)


def set(key, value):
    with _lock:
        _data[key] = value
        _save()


def has(key) -> bool:
    with _lock:
        return key in _data


def all_data() -> dict:
    with _lock:
        return dict(_data)


# ---------------- 旧散落文件的一次性迁移 ----------------

def _migrate():
    root = os.path.dirname(os.path.abspath(__file__))
    changed = False

    def _read_txt(name):
        p = os.path.join(root, name)
        try:
            with open(p, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""

    def _remove(name):
        try:
            os.remove(os.path.join(root, name))
        except OSError:
            pass

    if "language" not in _data:
        v = _read_txt("language.txt")
        if v:
            _data["language"] = v
            changed = True
        _remove("language.txt")

    if "engine_mode" not in _data:
        v = _read_txt("engine.txt")
        if v:
            _data["engine_mode"] = v
            changed = True
        _remove("engine.txt")

    if "proxy" not in _data:
        v = _read_txt("proxy.txt")
        if v:
            _data["proxy"] = v
            changed = True
        _remove("proxy.txt")

    if "tavily_key" not in _data:
        v = _read_txt("tavily_key.txt")
        if v:
            _data["tavily_key"] = v
            changed = True
        _remove("tavily_key.txt")

    if "model_memory" not in _data:
        p = os.path.join(root, "model_memory.json")
        try:
            with open(p, "r", encoding="utf-8") as f:
                mem = json.load(f)
            if isinstance(mem, dict) and mem:
                _data["model_memory"] = mem
                changed = True
        except Exception:
            pass
        _remove(p)

    if changed:
        _save()


_load()
_migrate()
