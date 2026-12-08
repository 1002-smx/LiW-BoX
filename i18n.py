"""
i18n.py — 多语言支持（JSON 语言包，位于 locales/ 目录）

用法：
    import i18n
    i18n.load_language("en_US")   # 切换语言（缺省时用中文兜底）
    i18n.t("cli.help_title")      # 取文案，可带占位符: t("file.not_found", path=...)
    i18n.current_lang()           # 当前语言代码
"""
import json
import os

LOCALES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
DEFAULT_LANG = "zh_CN"

# 语言选择记忆文件（CLI 与 GUI 共用）


_current_lang = DEFAULT_LANG
_strings = {}


def _discover_langs():
    """扫描 locales/ 目录动态获取可用语言（扩展语言只需放一份 JSON）"""
    codes, names = [], {}
    if os.path.isdir(LOCALES_DIR):
        for fn in sorted(os.listdir(LOCALES_DIR)):
            if not fn.endswith(".json"):
                continue
            code = fn[:-5]
            display = code
            try:
                with open(os.path.join(LOCALES_DIR, fn), "r", encoding="utf-8") as f:
                    display = json.load(f).get("lang.name", code)
            except Exception:
                pass
            codes.append(code)
            names[code] = display
    return codes, names


_AVAILABLE_CODES, _LANG_NAMES = _discover_langs()
if not _AVAILABLE_CODES:
    _AVAILABLE_CODES = [DEFAULT_LANG]
    _LANG_NAMES = {DEFAULT_LANG: DEFAULT_LANG}
AVAILABLE_LANGS = tuple(_AVAILABLE_CODES)


def load_language(lang: str) -> bool:
    """加载指定语言包（中文基准 + 目标语言覆盖）。成功返回 True"""
    global _current_lang, _strings
    if lang not in AVAILABLE_LANGS:
        return False

    merged = {}
    for name in (DEFAULT_LANG, lang):
        path = os.path.join(LOCALES_DIR, f"{name}.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                merged.update(json.load(f))
        except Exception:
            continue

    _strings = merged
    _current_lang = lang
    return True


def t(key: str, **kwargs) -> str:
    """取文案；缺键时原样返回 key，占位符缺失时忽略"""
    text = _strings.get(key, key)
    if kwargs:
        try:
            text = text.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass
    return text


# 按语言缓存的完整文案（中文基准 + 目标语言覆盖），供 t_in 使用
_LANG_STRINGS = {}


def t_in(lang: str, key: str, **kwargs) -> str:
    """按指定语言取文案（不切换当前语言；供模型提示词语言覆盖用）"""
    if lang not in _LANG_STRINGS:
        merged = {}
        for name in (DEFAULT_LANG, lang):
            path = os.path.join(LOCALES_DIR, f"{name}.json")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    merged.update(json.load(f))
            except Exception:
                continue
        _LANG_STRINGS[lang] = merged
    text = _LANG_STRINGS[lang].get(key, _strings.get(key, key))
    if kwargs:
        try:
            text = text.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            pass
    return text


def t_or(key: str, fallback: str, **kwargs) -> str:
    """取文案；缺键时返回 fallback（用于模型配置名等用户数据，缺翻译就用原名）"""
    if key not in _strings:
        return fallback
    return t(key, **kwargs)


def current_lang() -> str:
    return _current_lang


def lang_name(lang: str = None) -> str:
    return _LANG_NAMES.get(lang or _current_lang, lang or _current_lang)


def lang_names() -> dict:
    """所有可用语言的 {代码: 显示名}"""
    return dict(_LANG_NAMES)


def load_saved_language():
    """读取记住的语言代码；没有或非法返回 None"""
    import app_config
    code = app_config.get("language", "")
    return code if code in AVAILABLE_LANGS else None


def save_language(lang: str):
    """把语言选择写入 app_config.json（下次启动自动使用）"""
    import app_config
    app_config.set("language", lang)


# 默认加载中文
load_language(DEFAULT_LANG)
