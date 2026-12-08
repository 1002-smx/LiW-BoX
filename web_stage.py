"""
web_stage.py — 联网决策与检索阶段（run_turn 的第 2 步）

AI 按需判断是否需要联网 → 生成搜索词 → 多引擎检索。
联网总开关关闭时，向最后一条用户消息追加"锁定提示"（告诉模型别瞎编联网内容）。
"""
import time

import i18n
from llm_utils import ai_decides_web_search, ai_generate_search_queries, t_prompt
from web_search import web_research, needs_web_search, build_query_variants


def run_web_stage(
    llm,
    question: str,
    history_before,
    messages: list,
    web_enabled: bool,
    force_web: bool,
    progress=None,
    search_cb=None,
):
    """联网决策与检索；必要时向 messages[-1] 追加锁定提示。

    返回 (web_context, web_results)；不搜索时为 (None, [])。
    """
    def _p(msg):
        if progress:
            progress(msg)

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

    return web_context, web_results
