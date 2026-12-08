"""
llm_utils.py — LLM 辅助函数：系统提示词、AI 搜索决策、搜索词生成、流式输出
"""
import os
import re
import sys
import time
from datetime import datetime
from typing import List, Optional

from config import LLAMA_CONFIG, MODEL_PROFILE, should_filter_think, with_no_think
import config
import i18n


def time_now() -> str:
    """获取计算机时间"""
    times = datetime.now()
    return f"{times}  {times.strftime('%A')}"


def get_system_prompt() -> str:
    """实时构建人设（按当前界面语言与思考开关），每次注入最新时间"""
    key = "prompt.system_think" if config.THINK_ENABLED else "prompt.system"
    return t_prompt(key, time=time_now())


def with_thinking_mode(text: str) -> str:
    """主对话消息的思考控制：
    深度思考开 → 追加 /think（强制思考，仅思考型模型识别）；
    关 → 追加 /no_think（抑制思考）。
    """
    if config.THINK_ENABLED and MODEL_PROFILE["thinking"]["enabled"]:
        return text + "\n/think"
    return with_no_think(text)


def t_prompt(key: str, **kwargs) -> str:
    """提示词翻译：模型档案可指定 prompt_language 覆盖界面语言。

    例如 Gemma 中文弱，配置里设 "prompt_language": "en_US" 后，
    系统/决策/搜索词提示词用英文，界面仍显示中文。
    """
    lang = config.MODEL_PROFILE.get("prompt_language")
    if lang and lang in i18n.AVAILABLE_LANGS:
        return i18n.t_in(lang, key, **kwargs)
    return i18n.t(key, **kwargs)


def with_system(system_prompt: str, messages: list) -> list:
    """按模型配置注入系统提示词。

    不支持 system 角色的模型（如 Gemma 的官方模板会直接报错）：
    把系统提示并入第一条用户消息。
    """
    if config.MODEL_PROFILE.get("system_role", True):
        return [{"role": "system", "content": system_prompt}] + list(messages)
    merged = []
    for i, m in enumerate(messages):
        if m["role"] == "user":
            m2 = dict(m)
            m2["content"] = f"{system_prompt}\n\n{m['content']}"
            merged.append(m2)
            merged.extend(messages[i + 1:])
            return merged
        merged.append(m)
    return merged


def _effective_max_tokens() -> int:
    """深度思考开启时放宽输出预算（思考+回答共用）"""
    return config.THINK_MAX_TOKENS if config.THINK_ENABLED else int(LLAMA_CONFIG["max_tokens"])


def _strip_think_block(text: str) -> str:
    """按模型配置决定是否截掉思考块，只留结论"""
    if not should_filter_think() or "<think>" not in text:
        return text
    return text.split("</think>", 1)[-1]


def ai_decides_web_search(llm_instance, question: str) -> Optional[bool]:
    """让 AI 判断该问题是否需要联网搜索（像软件版一样按需搜索）。

    返回 True/False；判断失败返回 None。
    """
    decision_messages = with_system(
        t_prompt("prompt.decision_system", time=time_now()),
        [
        {"role": "user", "content": "今天北京天气怎么样？"},
        {"role": "assistant", "content": "需要"},
        {"role": "user", "content": "最近有什么大新闻？"},
        {"role": "assistant", "content": "需要"},
        {"role": "user", "content": "沈海高速事故最近有啥进展？"},
        {"role": "assistant", "content": "需要"},
        {"role": "user", "content": "国考报名时间是什么时候？"},
        {"role": "assistant", "content": "需要"},
        {"role": "user", "content": "美元兑人民币汇率现在多少？"},
        {"role": "assistant", "content": "需要"},
        {"role": "user", "content": "明朝是哪一年灭亡的？"},
        {"role": "assistant", "content": "不需要"},
        {"role": "user", "content": "量子纠缠是什么？"},
        {"role": "assistant", "content": "不需要"},
        {"role": "user", "content": "1+1等于几？"},
        {"role": "assistant", "content": "不需要"},
        {"role": "user", "content": "帮我写一首关于秋天的诗"},
        {"role": "assistant", "content": "不需要"},
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "不需要"},
        {"role": "user", "content": with_no_think(question)},
        ])

    try:
        resp = llm_instance.create_chat_completion(
            messages=decision_messages,
            temperature=MODEL_PROFILE["decision"]["temperature"],
            max_tokens=MODEL_PROFILE["decision"]["max_tokens"],
            stream=False,
        )
        text = resp["choices"][0]["message"]["content"].strip()
    except Exception:
        return None

    text = _strip_think_block(text).strip()
    if not text:
        return None
    # 判定词通常在结尾：先看尾部一小段（R1 类模型可能先说一堆才给结论，
    # 且思考块被截断时尾部最可能残留判定词）
    tail = text[-24:].strip()
    if "不需要" in tail or "无需" in tail:
        return False
    if "需要" in tail:
        return True
    # 判定词在开头时用全文兜底
    if "不需要" in text or "无需" in text:
        return False
    if "需要" in text:
        return True
    return None


def ai_generate_search_queries(llm_instance, question: str, history=None) -> List[str]:
    """让 AI 把用户问题改写成最适合搜索引擎的关键词（软件版的做法）。

    history: 最近的对话记录 [{role, content}, ...]，用于追问时还原指代。
    返回最多 3 个搜索词；失败返回空列表。
    """
    ctx_lines = []
    if history:
        for m in history:
            role = i18n.t("cv.role_user") if m.get("role") == "user" else i18n.t("cv.role_assistant")
            content = config.strip_think_suffix(str(m.get("content", "")))
            content = content.strip()
            if content:
                ctx_lines.append(f"{role}：{content[:200]}")

    messages = []
    if ctx_lines:
        messages.append({"role": "user", "content": t_prompt("prompt.query_ctx_header") + "\n" + "\n".join(ctx_lines)})
        messages.append({"role": "assistant", "content": t_prompt("prompt.query_ctx_ack")})
    messages.append({"role": "user", "content": with_no_think(t_prompt("prompt.query_current_prefix", question=question))})
    messages = with_system(t_prompt("prompt.query_system"), messages)

    try:
        resp = llm_instance.create_chat_completion(
            messages=messages,
            temperature=MODEL_PROFILE["search_queries"]["temperature"],
            max_tokens=MODEL_PROFILE["search_queries"]["max_tokens"],
            stream=False,
        )
        text = resp["choices"][0]["message"]["content"].strip()
    except Exception:
        return []

    text = _strip_think_block(text)

    queries = []
    for line in text.splitlines():
        # 清理思考标签残留
        line = re.sub(r"</?think>", "", line).strip()
        # 去掉模型可能回显的「当前问题」前缀
        line = re.sub(r"^【?当前问题】?\s*[:：]?\s*", "", line).strip()
        # 只删「1.」「1、」「-」「*」这类编号前缀，不删查询词本身的开头数字（如年份）
        line = re.sub(r"^(?:\d+[\.、\)）]\s*|[-*·]\s*)+", "", line)
        line = line.strip("“”\"'【】[]").strip()
        # 过滤过短、重复、与原问题相同的搜索词
        if len(line) >= 4 and line not in queries and line != question:
            queries.append(line)
    return queries[:3]


def stream_generate_chunks(llm_instance, messages, keep_think: bool = False):
    """生成器版流式输出：逐块产出文本。

    keep_think=True 时保留 <think> 标签（供思考分离器使用）；
    否则按模型配置过滤思考标签。跳过开头空白，不打印、不延迟。
    """
    request_params = {
        "messages": messages,
        "temperature": LLAMA_CONFIG["temperature"],
        "top_p": LLAMA_CONFIG["top_p"],
        "top_k": LLAMA_CONFIG["top_k"],
        "repeat_penalty": LLAMA_CONFIG["repeat_penalty"],
        "max_tokens": _effective_max_tokens(),
        "stream": True,
    }

    first_content_output = False
    try:
        response = llm_instance.create_chat_completion(**request_params)
        for chunk in response:
            if 'choices' not in chunk:
                continue
            delta = chunk['choices'][0].get('delta', {})
            content = delta.get('content', '')
            if not content:
                continue
            if should_filter_think() and not keep_think:
                content = content.replace("<think>", "")
                content = content.replace("</think>", "")
            if not first_content_output:
                stripped_content = content.lstrip()
                if stripped_content:
                    first_content_output = True
                    content = stripped_content
                else:
                    continue
            if content:
                yield content
    except Exception as E:
        yield f"\n[生成过程中出错: {E}]"


def stream_generate_with_think(llm_instance, messages):
    """深度思考模式：把输出流拆成 (kind, text)，kind ∈ {"think", "answer"}。

    用状态机解析 <think>...</think> 标签（处理标签跨块截断）。
    """
    in_think = False
    buf = ""
    for raw in stream_generate_chunks(llm_instance, messages, keep_think=True):
        buf += raw
        while True:
            if not in_think:
                i = buf.find("<think>")
                if i == -1:
                    keep = min(len(buf), 6)
                    if buf[:-keep]:
                        yield ("answer", buf[:-keep])
                    buf = buf[-keep:]
                    break
                if buf[:i]:
                    yield ("answer", buf[:i])
                buf = buf[i + len("<think>"):]
                in_think = True
            else:
                i = buf.find("</think>")
                if i == -1:
                    keep = min(len(buf), 7)
                    if buf[:-keep]:
                        yield ("think", buf[:-keep])
                    buf = buf[-keep:]
                    break
                if buf[:i]:
                    yield ("think", buf[:i])
                buf = buf[i + len("</think>"):]
                in_think = False
    if buf:
        yield ("think" if in_think else "answer", buf)


def _pick_context_size(model_path: str) -> int:
    """按模型体积与本机内存自动选择上下文长度。

    大模型在 16GB 统一内存的机器上，16K 上下文的 KV 缓存会把内存挤爆，
    导致解码时 Metal 缓冲分配失败（llama_decode -3）。
    规则：模型越大，上下文窗口越小。
    """
    base = int(MODEL_PROFILE.get("n_ctx") or config.get_context_size())
    try:
        size_gb = os.path.getsize(model_path) / (1024 ** 3)
        total_ram_gb = (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) / (1024 ** 3)
    except Exception:
        return base
    if size_gb > 12:
        return min(base, 4096)
    if size_gb > 8:
        return min(base, 8192)
    if size_gb > 6 and total_ram_gb < 20:
        return min(base, 8192)
    return base


def resolve_and_apply_profile(model_path: str, config_target: str = None):
    """解析并应用模型行为配置（CLI 与 GUI 共用的加载前流程）。

    config_target：配置名/文件名/路径（GUI 下拉选择、CLI --config 参数）；
    None 表示自动匹配（按文件名关键字）。
    成功返回 (cfg, source)；失败返回 (None, None)。
    """
    cfg = None
    src = ""
    if config_target:
        switched = config.switch_model_config(config_target)
        if switched:
            cfg, src = switched
            config.remember_model_config(model_path, cfg.get("_file", ""))
        else:
            # 可能是不在 model_configs/ 内的任意路径（CLI --config 支持）
            cfg, src = config.resolve_model_config(model_path, config_target, save_choice=True)
    else:
        cfg, src = config.resolve_model_config(model_path, save_choice=False)
    if cfg:
        config.apply_model_config(cfg)
    return cfg, src


def load_llama_model(model_path: str):
    """加载 llama.cpp 模型（CLI 与 GUI 共用）。"""
    if sys.platform == "darwin":
        os.environ["GGML_METAL"] = "1"
    from llama_cpp import Llama
    from llama_cpp import llama_cpp as _lc
    n_ctx = _pick_context_size(model_path)
    if n_ctx != int(LLAMA_CONFIG["n_ctx"]):
        print(f"[LiW-BoX] 大模型自动调整上下文: {int(LLAMA_CONFIG['n_ctx'])} → {n_ctx}")
    kwargs = {}
    if _lc.llama_supports_gpu_offload():
        # GPU 后端：开启闪存注意力 + q8 KV 缓存量化。
        # 40K 上下文下 KV 缓存从 5.6GB 降到 2.8GB，16GB 显卡总占用约 10.6GB，
        # 解码速度几乎无损（实测约 70 tok/s），且长上下文的预填更快。
        kwargs.update(
            flash_attn=True,
            type_k=_lc.GGML_TYPE_Q8_0,
            type_v=_lc.GGML_TYPE_Q8_0,
        )
    return Llama(
        model_path=model_path,
        n_ctx=n_ctx,
        n_threads=int(LLAMA_CONFIG["n_threads"]),
        n_gpu_layers=int(LLAMA_CONFIG["n_gpu_layers"]),
        verbose=False,
        **kwargs,
    )
