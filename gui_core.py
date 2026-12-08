"""
gui_core.py — 问答管线核心（GUI 与自动化测试共用，不依赖 Qt）

run_turn() 与 CLI 主循环的问答流程逻辑一致：
    记录用户消息 → AI 判断是否联网 → 生成搜索词 → 多引擎检索
    → 注入（已导入文件 + 联网资料）→ 流式生成回答
"""
import time

import config
import i18n
from llm_utils import (
    ai_decides_web_search,
    ai_generate_search_queries,
    stream_generate_chunks,
    stream_generate_with_think,
    t_prompt,
    with_thinking_mode,
)
from web_search import web_research, needs_web_search, build_query_variants


def run_turn(
    llm,
    conv_manager,
    question: str,
    web_enabled: bool,
    force_web: bool,
    current_files=None,
    progress=None,
    chunk_cb=None,
    search_cb=None,
    think_cb=None,
):
    """执行一轮完整问答（CLI 与 GUI 共用的唯一实现）。

    llm:          llama_cpp.Llama 实例
    conv_manager: ConversationManager 实例
    question:     用户问题（不含 /no_think）
    web_enabled:  联网总开关状态
    force_web:    是否强制联网（/search 语义）
    current_files: 已导入文件列表 [{name,size,text,truncated}, ...]
    progress(msg):  状态更新回调
    chunk_cb(text): 流式输出回调
    think_cb(text): 思考过程回调（深度思考开启时）
    search_cb(phase, payload): 检索阶段回调
        phase="start"  payload=AI 生成的搜索词列表（检索开始前）
        phase="done"   payload=(web_results, 用时秒)
        phase="failed" payload=None
    返回 (完整回答文本, web_results列表)
    """
    current_files = current_files or []

    def _p(msg):
        if progress:
            progress(msg)

    # 锁定提问所在主题：搜索/生成期间 GUI 可能切换主题，
    # 用户消息与回答都必须写回提问主题（问在 A、答在 A）
    ask_topic = conv_manager.current_topic

    # 1) 记录用户消息（取写入前的最近 4 条作为追问上下文）
    history_before = None
    if ask_topic in conv_manager.topics:
        history_before = conv_manager.topics[ask_topic][-4:]
    conv_manager.add_message("user", with_thinking_mode(question), topic=ask_topic)

    # 构建消息列表（加载了文件时压缩历史，给文件内容留出上下文空间）
    messages = conv_manager.build_messages(
        max_messages=6 if current_files else 20, topic=ask_topic)

    # 2) 联网决策与检索（AI 按需判断 + 用户总开关）
    web_results = []
    web_context = None
    do_search = False

    if force_web:
        do_search = True
    elif web_enabled:
        if needs_web_search(question):
            _p(i18n.t("progress.deciding"))
            ai_wants = ai_decides_web_search(llm, question)
            # 判断失败（None）时保守联网，避免用过期知识硬答
            do_search = ai_wants is not False
            _p(i18n.t("progress.need_web") if do_search else i18n.t("progress.no_web"))
    else:
        if needs_web_search(question):
            _p(i18n.t("progress.lock"))
            messages[-1]["content"] += t_prompt("prompt.lock_note")

    if do_search:
        ai_queries = ai_generate_search_queries(llm, question, history_before)
        if search_cb:
            search_cb("start", ai_queries)
        t_start = time.time()
        web_context, web_results = web_research(ai_queries if ai_queries else question)
        # AI 搜索词全部失败时，回退到启发式关键词变体再试一次
        if web_context is None and ai_queries:
            web_context, web_results = web_research(build_query_variants(question))
        elapsed = time.time() - t_start
        if web_context:
            _p(i18n.t("progress.found", n=len(web_results), s=f"{elapsed:.1f}"))
            if search_cb:
                search_cb("done", (web_results, elapsed))
        else:
            _p(i18n.t("progress.failed"))
            if search_cb:
                search_cb("failed", None)

    # 3) 注入上下文（已导入文件 + 联网资料）
    inject_parts = []
    for fobj in current_files:
        inject_parts.append(i18n.t(
            "prompt.inject_file",
            name=fobj['name'],
            size=fobj['size'],
            truncated=i18n.t("cli.files_truncated") if fobj['truncated'] else "",
            text=fobj['text'],
        ))
    if web_context:
        inject_parts.append(t_prompt("prompt.inject_web", context=web_context))
    if inject_parts:
        messages[-1]["content"] = (
            t_prompt("prompt.user_prefix", question=messages[-1]['content']) + "\n\n".join(inject_parts)
        )

    # 4) 流式生成回答（深度思考开启时把思考块与回答块分开回调）
    _p(i18n.t("progress.generating"))
    answer = ""
    if config.THINK_ENABLED:
        for kind, text in stream_generate_with_think(llm, messages):
            if kind == "think":
                if think_cb:
                    think_cb(text)
            else:
                answer += text
                if chunk_cb:
                    chunk_cb(text)
    else:
        for chunk_text in stream_generate_chunks(llm, messages):
            answer += chunk_text
            if chunk_cb:
                chunk_cb(chunk_text)

    if not answer:
        answer = t_prompt("prompt.no_answer")
    conv_manager.add_message("assistant", answer, topic=ask_topic)

    return answer, web_results
