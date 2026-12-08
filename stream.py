"""
stream.py — 流式生成与思考块分发（run_turn 的第 4 步）

思考型模型（输出 <think> 标签）无论开关都走标签状态机：
- 开关开启 → 思考块经 think_cb 流式展示，回答经 chunk_cb
- 开关关闭 → 思考块整体丢弃，只经 chunk_cb 输出回答
（R1/QwQ 类模型的思考无法用指令禁止——/no_think 是 Qwen3 专属——只能输出后过滤）

过滤掉思考块后，回答部分的前导空白一并丢弃，避免界面出现大段空行。
"""
import config
from llm_utils import stream_generate_chunks, stream_generate_with_think


def stream_answer(llm, messages: list, chunk_cb=None, think_cb=None) -> str:
    """流式生成回答；返回完整回答文本（不含前导空白）。"""
    answer = ""
    answer_started = False

    def _feed(text):
        nonlocal answer, answer_started
        if not answer_started:
            text = text.lstrip()
            if not text:
                return  # 跳过回答前的纯空白块（思考块被过滤后残留的换行等）
            answer_started = True
        answer += text
        if chunk_cb:
            chunk_cb(text)

    if config.THINK_ENABLED or config.should_filter_think():
        for kind, text in stream_generate_with_think(llm, messages):
            if kind == "think":
                if config.THINK_ENABLED and think_cb:
                    think_cb(text)
            else:
                _feed(text)
    else:
        for chunk_text in stream_generate_chunks(llm, messages):
            _feed(chunk_text)
    return answer
