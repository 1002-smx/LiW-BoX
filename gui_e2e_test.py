"""
gui_e2e_test.py — GUI 端到端测试（离屏渲染 + 真实模型 + 真实联网）

流程：加载 Qwen3 模型 → 知识题（不应联网）→ 天气题（联网+来源渲染）→ 退出
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from gui_main import MainWindow, DARK_QSS

app = QApplication(sys.argv)
app.setStyleSheet(DARK_QSS)
win = MainWindow()
win.show()

# 选择 Qwen3 模型
for i in range(win.model_cb.count()):
    if "Qwen3" in win.model_cb.itemText(i):
        win.model_cb.setCurrentIndex(i)
        break
print(f"选择模型: {win.model_cb.currentText()}")

win.on_load_model()


def wait_loaded():
    if win.llm is not None:
        print(f"✅ 模型加载完成: {win.model_status.text()[:80]}")
        win.input_box.setPlainText("明朝是哪一年灭亡的")
        win.on_send()
        QTimer.singleShot(30000, check_knowledge)
    else:
        print("⏳ 等待模型加载…")
        QTimer.singleShot(5000, wait_loaded)


def check_knowledge():
    html = win.chat_view.toHtml()
    ok = "1644" in html
    print(f"知识题回答: {'✅ 包含 1644' if ok else '❌ 未找到 1644'}")
    win.input_box.setPlainText("今天北京天气怎么样")
    win.on_send()
    QTimer.singleShot(2000, poll_web)


def poll_web():
    # 轮询等待回答完成（busy=False），再检查参考来源
    if win.busy:
        QTimer.singleShot(3000, poll_web)
        return
    html = win.chat_view.toHtml()
    has_sources = "参考来源" in html
    has_answer = "AI" in html
    print(f"联网题: 参考来源={'✅' if has_sources else '❌'} 回答={'✅' if has_answer else '❌'}")
    print("状态栏:", win.statusBar().currentMessage())
    print("✅ GUI 端到端测试完成")
    win.close()
    app.quit()


QTimer.singleShot(3000, wait_loaded)
QTimer.singleShot(300000, lambda: (print("⏰ 超时"), app.quit()))
sys.exit(app.exec())
