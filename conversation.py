"""
conversation.py — 对话管理器（多主题支持与 JSON 持久化）
"""
import json
import os
from datetime import datetime
from typing import Dict, List, Optional

import config
from config import HISTORY_DIR, MODEL_PROFILE
import i18n
from llm_utils import get_system_prompt, with_system


def ensure_active_topic(conv_manager):
    """确保有一个激活的主题；没有则创建默认主题（CLI 与 GUI 共用）"""
    if conv_manager.current_topic is not None:
        return
    print(i18n.t("cv.default_creating"))
    default_topic = f"conversation_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    conv_manager.create_topic(default_topic)


class ConversationManager:
    """对话管理器，支持多主题和对话记录保存"""

    def __init__(self, history_dir: str = HISTORY_DIR):
        self.history_dir = history_dir
        self.current_topic: Optional[str] = None
        self.topics: Dict[str, List[Dict]] = {}
        # 各主题文件"我们最后一次写入/读取"的 mtime：用于检测外部修改
        self._mtimes: Dict[str, float] = {}
        self.load_all_topics()

    def load_all_topics(self):
        """加载所有已保存的主题"""
        if not os.path.exists(self.history_dir):
            return

        for filename in os.listdir(self.history_dir):
            if filename.endswith('.json'):
                topic_name = filename[:-5]
                filepath = os.path.join(self.history_dir, filename)
                try:
                    with open(filepath, 'r', encoding='utf-8') as f:
                        self.topics[topic_name] = json.load(f)
                    self._mtimes[topic_name] = os.path.getmtime(filepath)
                except Exception as E:
                    print(i18n.t("cv.load_fail", name=topic_name, e=E))

    def sync_topics_with_disk(self):
        """与历史目录双向同步（定时检测聊天记录的导入/删除）。

        - 磁盘上新增的主题文件 → 并入内存（外部导入的聊天记录立即出现）；
        - 内存中的主题文件已被磁盘删除 → 从内存移除（外部删除立即反映），
          但当前正在使用的主题除外（持续写入，下次保存时会重建文件）。
        历史目录不存在时不作任何处理。
        """
        if not os.path.isdir(self.history_dir):
            return
        disk_topics = set()
        for filename in os.listdir(self.history_dir):
            if filename.endswith('.json'):
                disk_topics.add(filename[:-5])
        # 1) 删除方向：内存有、磁盘无（保留当前主题）
        for topic in list(self.topics.keys()):
            if topic == self.current_topic:
                continue
            if topic not in disk_topics:
                del self.topics[topic]
                self._mtimes.pop(topic, None)
        # 2) 新增方向：磁盘有、内存无
        for topic in disk_topics:
            if topic in self.topics:
                continue
            filepath = os.path.join(self.history_dir, f"{topic}.json")
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self.topics[topic] = data
                    self._mtimes[topic] = os.path.getmtime(filepath)
            except Exception as E:
                print(i18n.t("cv.load_fail", name=topic, e=E))

    def save_topic(self, topic_name: str):
        """保存指定主题的对话记录"""
        if topic_name not in self.topics:
            return

        filepath = os.path.join(self.history_dir, f"{topic_name}.json")
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(self.topics[topic_name], f, ensure_ascii=False, indent=2)
        # 记录本次写入后的 mtime：之后据此判断文件是否被外部修改过
        self._mtimes[topic_name] = os.path.getmtime(filepath)

    def reload_changed_topics(self) -> List[str]:
        """把磁盘上被外部修改过的主题重新加载进内存，返回被重载的主题名列表。

        外部修改（同名替换、其他实例写入、手动编辑）以磁盘为准：
        本实例的内存视为陈旧，直接替换——避免之后保存时用旧内容覆盖外部改动。
        文件读取失败（如另一实例正在写入的半截 JSON）时保留旧内存，下次重试。
        """
        if not os.path.isdir(self.history_dir):
            return []
        changed = []
        for name in list(self.topics.keys()):
            filepath = os.path.join(self.history_dir, f"{name}.json")
            try:
                mtime = os.path.getmtime(filepath)
            except OSError:
                continue  # 文件不存在：删除交给 sync_topics_with_disk 处理
            if mtime == self._mtimes.get(name):
                continue  # 与我们记录的一致：没有外部修改
            try:
                with open(filepath, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self.topics[name] = data
                    self._mtimes[name] = mtime
                    changed.append(name)
            except Exception as E:
                print(i18n.t("cv.load_fail", name=name, e=E))
        return changed

    def create_topic(self, topic_name: str) -> bool:
        """创建新主题"""
        if topic_name in self.topics:
            print(i18n.t("cv.exists", name=topic_name))
            return False

        self.topics[topic_name] = []
        self.current_topic = topic_name
        print(i18n.t("cv.created", name=topic_name))
        return True

    def switch_topic(self, topic_name: str) -> bool:
        """切换到指定主题"""
        if topic_name not in self.topics:
            print(i18n.t("cv.not_found", name=topic_name))
            return False

        self.current_topic = topic_name
        print(i18n.t("cv.switched", name=topic_name))
        return True

    def delete_topic(self, topic_name: str) -> bool:
        """删除主题"""
        if topic_name not in self.topics:
            print(i18n.t("cv.delete_not_found", name=topic_name))
            return False

        filepath = os.path.join(self.history_dir, f"{topic_name}.json")
        if os.path.exists(filepath):
            os.remove(filepath)

        del self.topics[topic_name]
        self._mtimes.pop(topic_name, None)

        if self.current_topic == topic_name:
            self.current_topic = None

        print(i18n.t("cv.deleted", name=topic_name))
        return True

    def list_topics(self) -> List[str]:
        """列出所有主题"""
        return list(self.topics.keys())

    def add_message(self, role: str, content: str, topic: Optional[str] = None) -> bool:
        """添加消息到指定主题（默认当前主题）。

        topic 参数用于把消息写回指定主题：生成期间用户在 GUI 切换了主题时，
        回答必须回到提问所在主题，避免「问在 A、答在 B」。
        """
        target = topic if topic is not None else self.current_topic
        if target is None or target not in self.topics:
            print(i18n.t("cv.need_topic"))
            return False

        message = {
            "role": role,
            "content": content,
            "timestamp": datetime.now().isoformat()
        }

        self.topics[target].append(message)
        self.save_topic(target)

        return True

    def build_messages(self, max_messages: Optional[int] = None,
                       topic: Optional[str] = None) -> List[Dict]:
        """构建消息列表（llama.cpp 格式）。

        topic 指定时从该主题取历史（生成期间当前主题可能被 GUI 切换，
        必须用提问时的主题）。
        """
        target = topic if topic is not None else self.current_topic
        if target is None or target not in self.topics:
            return []

        messages = self.topics[target]
        if max_messages:
            messages = messages[-max_messages:]

        chat_messages = []

        for msg in messages:
            if msg["role"] == "user":
                content = msg["content"]
                # 当前配置不注入思考指令时，剥掉历史消息中遗留的指令
                if not MODEL_PROFILE["thinking"]["enabled"]:
                    content = config.strip_think_suffix(content)
                chat_messages.append({"role": "user", "content": content})
            elif msg["role"] == "assistant":
                chat_messages.append({"role": "assistant", "content": msg["content"]})

        return with_system(get_system_prompt(), chat_messages)

    def display_conversation(self):
        """显示当前对话记录"""
        if self.current_topic is None or self.current_topic not in self.topics:
            print(i18n.t("cv.no_active"))
            return

        print(i18n.t("cv.history_title", name=self.current_topic))
        for i, msg in enumerate(self.topics[self.current_topic], 1):
            role_name = i18n.t("cv.role_user") if msg["role"] == "user" else i18n.t("cv.role_assistant")
            print(f"[{i}] {role_name} ({msg['timestamp'][:19]}):")
            print(i18n.t("cv.answer_label", content=msg['content']))
        print("=" * 50)
