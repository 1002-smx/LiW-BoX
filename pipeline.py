"""
pipeline.py — 问答管线编排（run_turn，CLI 与 GUI 共用的唯一实现）

完整流程：
    记录用户消息 → 联网决策与检索（web_stage）
    → 注入（已导入文件 + 联网资料）→ 流式生成回答（stream）
"""
import i18n
from llm_utils import t_prompt, with_thinking_mode

from stream import stream_answer
from web_stage import run_web_stage


def _inject_context(messages: list, current_files: list, web_context):
    """把已导入文件与联网资料注入最后一条用户消息；返回是否注入了内容"""
    inject_parts = []
    for fobj in current_files:
        inject_parts.append(t_prompt(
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
            t_prompt("prompt.user_prefix", question=messages[-1]['content'])
            + "\n\n".join(inject_parts)
        )
    return bool(inject_parts)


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
    web_context, web_results = run_web_stage(
        llm, question, history_before, messages,
        web_enabled=web_enabled, force_web=force_web,
        progress=progress, search_cb=search_cb,
    )

    # 3) 注入上下文（已导入文件 + 联网资料）
    _inject_context(messages, current_files, web_context)

    # 4) 流式生成回答（思考块处理见 stream.py）
    _p(i18n.t("progress.generating"))
    answer = stream_answer(llm, messages, chunk_cb=chunk_cb, think_cb=think_cb)

    if not answer:
        answer = t_prompt("prompt.no_answer")
    conv_manager.add_message("assistant", answer, topic=ask_topic)

    return answer, web_results
