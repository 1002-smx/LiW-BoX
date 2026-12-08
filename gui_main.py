"""
gui_main.py — LiW-BoX GUI（PySide6 桌面窗口）

启动: .venv/bin/python gui_main.py

功能与 CLI 版一致：
- 多主题对话（新建/切换/删除按钮）
- AI 按需联网（总开关 + 本次强制联网），多引擎检索 + 参考来源显示
- 模型下拉选择 + 模型行为配置下拉 + 手动加载按钮（配置记忆生效）
- 多文件导入分析（按钮 / 拖拽 / 移除 / 清空）
"""
import base64
import html
import io
import os
import re
import sys
import threading

from PySide6.QtCore import Qt, QThread, Signal, QSettings, QByteArray, QSize, QPoint, QTimer
from PySide6.QtGui import QColor, QCursor, QIcon, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QComboBox, QPushButton, QLabel, QListWidget,
    QTextBrowser, QTextEdit, QCheckBox, QSplitter, QGroupBox,
    QFileDialog, QInputDialog, QLineEdit, QMessageBox, QScrollArea, QFrame,
    QDialog, QProgressBar, QMenu, QSystemTrayIcon,
)

import config
from config import (
    list_gguf_files,
    list_model_configs,
)
from llm_utils import load_llama_model, resolve_and_apply_profile
from conversation import ConversationManager, ensure_active_topic
from file_utils import add_file_to_list
from pipeline import run_turn
import app_config
import i18n
import model_installer
import web_search

# ==================== 样式 ====================
# 「关闭窗口 → 系统托盘」全平台支持（外观区可开关，默认开启）：
# Windows 用 Win32 原生实现（win_tray.py），macOS/Linux 用 QSystemTrayIcon
ENABLE_TRAY = True

# 单实例守卫（Windows）：窗口隐藏到托盘后，再次双击 liw-box.bat 会唤起已运行实例
APP_SERVER_NAME = "LiW-BoX-single-instance"

# 应用图标：logo 目录下的多尺寸 .ico（托盘 / 窗口标题栏 / 任务栏共用）
LOGO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo")
ICON_FILES = ((16, "16x16.ico"), (32, "32x32.ico"), (48, "48x48.ico"), (256, "256x256.ico"))


def _app_icon() -> QIcon:
    """应用图标：把 logo 目录下各尺寸 .ico 合并成一个 QIcon"""
    icon = QIcon()
    for size, fn in ICON_FILES:
        path = os.path.join(LOGO_DIR, fn)
        if os.path.exists(path):
            icon.addFile(path, QSize(size, size))
    return icon


def _try_notify_existing_instance() -> bool:
    """向已运行的实例发送『显示主界面』请求；成功返回 True（本进程应直接退出）"""
    sock = QLocalSocket()
    sock.connectToServer(APP_SERVER_NAME)
    if not sock.waitForConnected(500):
        return False
    sock.write(b"show")
    sock.flush()
    sock.waitForBytesWritten(500)
    sock.disconnectFromServer()
    return True


DARK_QSS = """
QMainWindow, QWidget { background-color: #1e1e2e; color: #cdd6f4; }
QTextBrowser { background-color: #181825; border: 1px solid #313244; border-radius: 8px; padding: 8px; font-size: 14px; }
QTextEdit { background-color: #181825; border: 1px solid #313244; border-radius: 8px; padding: 6px; font-size: 14px; }
QPushButton { background-color: #313244; border: none; border-radius: 6px; padding: 6px 12px; }
QPushButton:hover { background-color: #45475a; }
QPushButton:disabled { color: #6c7086; }
QComboBox, QListWidget { background-color: #181825; border: 1px solid #313244; border-radius: 6px; padding: 4px; }
QListWidget::item { padding: 4px; }
QListWidget::item:selected { background-color: #45475a; }
QCheckBox { spacing: 6px; }
QGroupBox { border: 1px solid #313244; border-radius: 8px; margin-top: 10px; padding-top: 6px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; color: #a6adc8; }
QStatusBar { background-color: #181825; color: #a6adc8; }
QScrollBar:vertical { background: #181825; width: 10px; }
QScrollBar::handle:vertical { background: #45475a; border-radius: 5px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""


# ==================== 后台线程 ====================

class LoadModelWorker(QThread):
    """后台加载模型（避免界面卡死）"""
    progress = Signal(str)
    finished_ok = Signal(str, object)
    error = Signal(str)

    def __init__(self, model_path, config_target=None, parent=None):
        super().__init__(parent)
        _register_thread(self)
        self.model_path = model_path
        self.config_target = config_target  # None=自动匹配；否则配置名/文件名

    def run(self):
        try:
            self.progress.emit(i18n.t("gui.loading", name=os.path.basename(self.model_path)))
            # 解析并应用模型行为配置（与 CLI 共用 resolve_and_apply_profile）
            cfg, src = resolve_and_apply_profile(self.model_path, self.config_target)
            if cfg is None:
                self.error.emit(i18n.t("cli.model_not_found", arg=self.config_target))
                return

            llm = load_llama_model(self.model_path)
            device = config.check_actual_device()
            config.DEVICE = device
            cf_file = config.MODEL_PROFILE.get("config_file", "")
            cfg_name = config.cfg_display(cf_file, config.MODEL_PROFILE['name'])
            self.finished_ok.emit(i18n.t("gui.loaded_info", cfg=cfg_name, device=device,
                                         ctx=llm.n_ctx()), llm)
        except Exception as e:
            self.error.emit(i18n.t("gui.load_fail", e=e))


class ChatWorker(QThread):
    """后台执行一轮问答（决策→检索→生成），流式回传"""
    progress = Signal(str)
    chunk = Signal(str)
    think = Signal(str)
    search_queries = Signal(str)
    done = Signal(str, list)
    error = Signal(str)

    def __init__(self, llm, conv_manager, question, web_enabled, force_web, files, parent=None):
        super().__init__(parent)
        _register_thread(self)
        self.llm = llm
        self.conv_manager = conv_manager
        self.question = question
        self.web_enabled = web_enabled
        self.force_web = force_web
        self.files = files

    def _search_cb(self, phase, payload):
        if phase == "start" and payload:
            self.search_queries.emit(" | ".join(payload))

    def run(self):
        try:
            answer, web_results = run_turn(
                self.llm, self.conv_manager, self.question,
                self.web_enabled, self.force_web, self.files,
                progress=self.progress.emit, chunk_cb=self.chunk.emit,
                search_cb=self._search_cb, think_cb=self.think.emit,
            )
            self.done.emit(answer, web_results)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.error.emit(str(e))


# ==================== 可拖拽控件 ====================

class FileDropList(QListWidget):
    """支持拖拽文件的列表"""
    files_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()


class _AppSettings:
    """QSettings 外观：同一套 value/setValue 接口，底层存 app_config.json。

    窗口几何存 [x, y, w, h] 列表（JSON 友好）。
    """

    def value(self, key, default=None):
        v = app_config.get(key, None)
        return default if v is None else v

    def setValue(self, key, value):
        app_config.set(key, value)


class ChatView(QTextBrowser):
    """聊天显示区：支持拖拽文件与自定义壁纸（默认纯白）"""
    files_dropped = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.wallpaper = None  # QPixmap；None = 默认纯白
        self.setAcceptDrops(True)
        self.setOpenExternalLinks(True)
        # 背景交给 paintEvent 绘制（白色/壁纸），文字用深色保证可读
        self.setStyleSheet(
            "QTextBrowser { background-color: transparent; color: #1f2430; "
            "border: 1px solid #d0d0d0; border-radius: 8px; padding: 8px; font-size: 14px; }"
        )
        self.viewport().setAutoFillBackground(False)

    def set_wallpaper(self, pixmap):
        self.wallpaper = pixmap
        self.viewport().update()

    def paintEvent(self, event):
        p = QPainter(self.viewport())
        if self.wallpaper and not self.wallpaper.isNull():
            # 等比缩放铺满（cover），居中裁切
            img = self.wallpaper.scaled(
                self.viewport().size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            p.drawPixmap(
                (self.viewport().width() - img.width()) // 2,
                (self.viewport().height() - img.height()) // 2,
                img,
            )
        else:
            p.fillRect(self.viewport().rect(), QColor("#ffffff"))
        p.end()
        super().paintEvent(event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()


# ==================== 主窗口 ====================

def _mpl_config_dir() -> str:
    """matplotlib 缓存目录：固定复用 %LOCALAPPDATA%\\LiW-BoX\\mplconfig。

    路径来源按可靠性依次尝试：
    1. 注册表 Shell Folders 的 Local AppData（最可靠，不受任何环境变量影响——
       bat→exe 工具常把 TEMP/TMP/USERPROFILE 指到程序目录）；
    2. LOCALAPPDATA 环境变量；
    3. 用户主目录。
    目标目录不可写时返回空串：调用方保持 MPLCONFIGDIR 未设置，让 matplotlib
    使用自身默认目录。绝不创建随机临时目录（曾导致程序目录出现 liwbox_mpl_*）。
    """
    base = ""
    if sys.platform.startswith("win"):
        try:
            import winreg
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
                base = str(winreg.QueryValueEx(k, "Local AppData")[0])
        except Exception:
            base = ""
    if not base:
        base = os.environ.get("LOCALAPPDATA", "") or os.path.expanduser("~")
    d = os.path.join(base.rstrip("\\/"), "LiW-BoX", "mplconfig")
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".write_probe")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("x")
        os.remove(probe)
        return d
    except Exception:
        return ""


try:
    # matplotlib 缓存目录（见 _mpl_config_dir；不可用时保持默认，不污染程序目录）
    _mpl_dir = _mpl_config_dir()
    if _mpl_dir:
        os.environ.setdefault("MPLCONFIGDIR", _mpl_dir)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    _HAS_MATPLOTLIB = True
except Exception:
    _HAS_MATPLOTLIB = False

_math_cache = {}


def _render_math_to_img(tex: str):
    """LaTeX 公式 → PNG data URI（QTextBrowser 无 JS，用图片渲染数学）。

    渲染失败或未装 matplotlib 返回 None（调用方回退显示原文）。
    """
    if not _HAS_MATPLOTLIB:
        return None
    tex = tex.strip()
    if tex in _math_cache:
        return _math_cache[tex]
    uri = None
    try:
        fig = plt.figure(figsize=(0.01, 0.01))
        fig.text(0, 0, f"${tex}$", fontsize=11)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=96, bbox_inches="tight",
                    pad_inches=0.02, transparent=True)
        plt.close(fig)
        uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        uri = None
    if len(_math_cache) > 300:
        _math_cache.clear()
    _math_cache[tex] = uri
    return uri


def _sanitize_tex(tex: str) -> str:
    r"""mathtext 不支持的 LaTeX 语法做兼容替换（DeepSeek 常输出 \boxed / \text）"""
    tex = re.sub(r"\\boxed\s*\{([^{}]*)\}", r"\1", tex)            # \boxed{x} → x
    tex = re.sub(r"\\text\s*\{([^{}]*)\}", r"\\mathrm{\1}", tex)    # \text → \mathrm
    return tex


def _tex_fallback_text(tex: str) -> str:
    r"""渲染失败时显示的净化文本（去定界符与 \mathrm/\text 包装，交给 html.escape）"""
    tex = _sanitize_tex(tex)
    tex = re.sub(r"\\(?:mathrm|text)\s*\{([^{}]*)\}", r"\1", tex)
    return tex


def md_to_html(text: str) -> str:
    """轻量 Markdown 转 HTML（含 LaTeX 数学公式渲染为图片）"""
    # 1) 先把数学公式换成占位符（渲染成图片，避免被 HTML 转义）
    math_items = []

    def _math_repl(m):
        tex = m.group(1)
        sanitized = _sanitize_tex(tex)
        # mathtext 字体不含 CJK 等非 ASCII 字符，含中文的公式直接走文本兜底（避免豆腐块图片）
        uri = _render_math_to_img(sanitized) if sanitized.isascii() else None
        if not uri:
            # 渲染失败（mathtext 不支持的语法）：显示净化后的原文，不再带定界符
            return _tex_fallback_text(tex)
        idx = len(math_items)
        math_items.append(
            f'<img src="{uri}" style="vertical-align:middle;">')
        return f"\x00MATH{idx}\x00"

    # 行间块 $$...$$ 与 \[...\]
    text = re.sub(r"\$\$(.+?)\$\$", _math_repl, text, flags=re.S)
    text = re.sub(r"\\\[(.+?)\\\]", _math_repl, text, flags=re.S)
    # 行内 $...$ 与 \(...\)
    text = re.sub(r"\$(.+?)\$", _math_repl, text)
    text = re.sub(r"\\\((.+?)\\\)", _math_repl, text)

    t = html.escape(text)
    # 行内代码
    t = re.sub(r"`([^`]+?)`", r"<code>\1</code>", t)
    # 加粗
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    # 标题
    t = re.sub(r"(?m)^(#{1,3})\s+(.+)$", r"<b>\2</b>", t)
    # 链接
    t = re.sub(r"(https?://[^\s<>\"）】]+)", r'<a href="\1">\1</a>', t)
    t = t.replace("\n", "<br>")
    # 2) 占位符还原成图片标签
    for i, img in enumerate(math_items):
        t = t.replace(f"\x00MATH{i}\x00", img)
    return t


def strip_no_think(content: str) -> str:
    """显示用：剥掉思考抑制指令（与 CLI/历史构建共用 config.strip_think_suffix）"""
    return config.strip_think_suffix(content).strip()


_install_workers = []   # 下载线程（退出时取消+等待）
_app_threads = []       # 全部后台线程登记（退出时统一等待收尾）


def _register_thread(w):
    """线程注册：退出时统一等待，防止 QThread 运行中被销毁"""
    _app_threads.append(w)

    def _unregister():
        if w in _app_threads:
            _app_threads.remove(w)

    w.finished.connect(_unregister)


class InstallWorker(QThread):
    """后台下载模型"""
    # 用 object：下载量超过 2GB 时 int 信号（C++ 32 位）会溢出
    progress = Signal(object, object, object)   # downloaded, total(None=未知), speed
    done = Signal(str, str)                 # (文件路径, 配置档案名)
    error = Signal(str)

    def __init__(self, preset_id: str, source_key: str, parent=None):
        super().__init__(parent)
        self.preset_id = preset_id
        self.source_key = source_key
        self.cancel_event = threading.Event()
        _install_workers.append(self)
        _register_thread(self)

    def run(self):
        _install_workers.append(self)
        try:
            path = model_installer.download_model(
                self.preset_id, self.source_key,
                progress_cb=lambda d, t, s: self.progress.emit(d, t, s),
                cancel_event=self.cancel_event,
            )
            cfg = model_installer.remember_preset_config(self.preset_id, os.path.basename(path))
            self.done.emit(path, cfg or "")
        except InterruptedError:
            self.error.emit("__cancelled__")
        except Exception as e:
            self.error.emit(str(e)[:160])
        finally:
            if self in _install_workers:
                _install_workers.remove(self)


class ModelInstallDialog(QDialog):
    """模型一键安装对话框（CLI 的 /install 与此共用 model_installer 核心）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.t("gui.install_title"))
        self.resize(480, 420)
        layout = QVBoxLayout(self)

        self.source_cb = QComboBox()
        for key, info in model_installer.SOURCES.items():
            self.source_cb.addItem(i18n.t_or(f"install.source_{key}", info["name"]), key)
        self.source_cb.currentIndexChanged.connect(self.refresh_presets)
        layout.addWidget(self.source_cb)

        self.preset_list = QListWidget()
        layout.addWidget(self.preset_list, 1)
        self.vram_hint_label = QLabel(i18n.t("gui.install_vram_hint"))
        self.vram_hint_label.setWordWrap(True)
        self.vram_hint_label.setStyleSheet("color: #a6adc8; font-size: 12px;")
        layout.addWidget(self.vram_hint_label)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        layout.addWidget(self.progress)

        btns = QHBoxLayout()
        self.start_btn = QPushButton(i18n.t("gui.install_start_btn"))
        self.start_btn.clicked.connect(self.on_start)
        self.cancel_btn = QPushButton(i18n.t("gui.install_cancel_btn"))
        self.cancel_btn.clicked.connect(self.on_cancel)
        self.cancel_btn.setEnabled(False)
        self.close_btn = QPushButton(i18n.t("gui.install_close_btn"))
        self.close_btn.clicked.connect(self.reject)
        btns.addWidget(self.start_btn)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.close_btn)
        layout.addLayout(btns)

        self.worker = None
        self.refresh_presets()

    def refresh_presets(self):
        self.preset_list.clear()
        source_key = self.source_cb.currentData()
        for p in model_installer.presets_for_source(source_key):
            from PySide6.QtWidgets import QListWidgetItem
            item = QListWidgetItem(i18n.t("gui.install_preset_line",
                                          name=p["name"], size=p["size_gb"],
                                          vram=p["vram_gb"], license=p["license"]))
            item.setData(Qt.UserRole, p["id"])
            self.preset_list.addItem(item)

    def on_start(self):
        item = self.preset_list.currentItem()
        if item is None:
            self.status_label.setText(i18n.t("gui.install_pick_first"))
            return
        preset_id = item.data(Qt.UserRole)
        source_key = self.source_cb.currentData()

        self.start_btn.setEnabled(False)
        self.source_cb.setEnabled(False)
        self.preset_list.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.status_label.setText(i18n.t("gui.install_status_downloading"))

        self.worker = InstallWorker(preset_id, source_key)
        self.worker.progress.connect(self.on_progress)
        self.worker.done.connect(self.on_done)
        self.worker.error.connect(self.on_error)
        self.worker.start()

    def on_progress(self, downloaded, total, speed):
        if total:
            self.progress.setRange(0, 100)
            self.progress.setValue(int(downloaded / total * 100))
            self.status_label.setText(i18n.t(
                "gui.install_status_progress",
                dl=model_installer.format_mb(downloaded),
                total=model_installer.format_mb(total),
                speed=model_installer.format_mb(speed)))
        else:
            self.progress.setRange(0, 0)
            self.status_label.setText(i18n.t(
                "gui.install_status_progress_nototal",
                dl=model_installer.format_mb(downloaded),
                speed=model_installer.format_mb(speed)))

    def on_done(self, path, cfg):
        self.start_btn.setEnabled(True)
        self.source_cb.setEnabled(True)
        self.preset_list.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.progress.setVisible(False)
        self.status_label.setText(i18n.t("gui.install_done_msg", file=os.path.basename(path)))
        parent = self.parent()
        if parent is not None and hasattr(parent, "refresh_model_cb"):
            parent.refresh_model_cb()
        self.worker = None

    def on_error(self, err):
        self.start_btn.setEnabled(True)
        self.source_cb.setEnabled(True)
        self.preset_list.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.progress.setVisible(False)
        if err == "__cancelled__":
            self.status_label.setText(i18n.t("gui.install_cancel_msg"))
        else:
            self.status_label.setText(i18n.t("gui.install_fail_msg", err=err))
        self.worker = None

    def _detach_worker(self):
        """请求取消并断开全部信号，让下载线程自行结束后销毁自己。

        关闭对话框时调用：防止线程还在运行时就销毁界面对象导致崩溃。
        """
        worker = self.worker
        self.worker = None
        if worker is None:
            return
        worker.cancel_event.set()
        try:
            worker.progress.disconnect()
            worker.done.disconnect()
            worker.error.disconnect()
        except Exception:
            pass
        worker.finished.connect(worker.deleteLater)

    def on_cancel(self):
        if self.worker is not None:
            self.worker.cancel_event.set()
            self.status_label.setText(i18n.t("gui.install_cancel_msg"))

    def closeEvent(self, event):
        if self.worker is not None:
            self._detach_worker()
        event.accept()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"LiW-BoX v{config.APP_VERSION}")
        self.resize(1100, 760)

        self.llm = None
        self.conv_manager = ConversationManager()
        self.current_files = []          # [{name,size,text,truncated}, ...]
        self.busy = False
        self.loading_model = False
        self.pending_answer = None       # 流式生成中的回答缓冲
        self.pending_think = ""          # 流式生成中的思考缓冲
        self.last_sources_html = ""      # 最近一轮的参考来源块
        self.last_think_html = ""        # 最近一轮的思考块
        self.extra_blocks = []           # 持久提示块（文件加载/移除通知）
        self.settings = _AppSettings()
        # Windows：系统托盘属性（必须早于 build_ui）
        self.tray = None
        self.tray_menu = None
        self.tray_act_show = None
        self.tray_act_quit = None
        self._tray_notified = False
        self._real_quit = False
        # 变更感知刷新的指纹：内容没变化时跳过重建（避免定时器导致界面抖动）
        self._topics_key = None
        self._models_key = None
        self._configs_key = None
        # 单实例守卫（Windows）：再次启动软件时由本实例接管并唤起窗口
        self._inst_server = None
        if ENABLE_TRAY:
            self._inst_server = QLocalServer(self)
            self._inst_server.newConnection.connect(self._on_inst_connected)
            self._inst_server.listen(APP_SERVER_NAME)
        # 一次性迁移：把旧版存系统 QSettings 的设置搬进 app_config.json
        if not app_config.has("gui_migrated"):
            # 白名单迁移：只搬我们自己的键（macOS 上 QSettings.allKeys()
            # 会混入系统全局设置，绝不能整表搬）
            _MIGRATE_KEYS = (
                "last_model", "last_config", "web_enabled", "lang", "engine",
                "think_enabled", "proxy_enabled", "proxy_addr",
                "remember_size", "window_geometry", "sidebar_width", "wallpaper",
            )
            old_settings = QSettings("LiW-BoX", "gui")
            for k in _MIGRATE_KEYS:
                if app_config.has(k):
                    continue
                v = old_settings.value(k, None)
                if v is None:
                    continue
                if k == "window_geometry" and isinstance(v, QByteArray):
                    tmp = QWidget()
                    if tmp.restoreGeometry(v):
                        g = tmp.geometry()
                        v = [g.x(), g.y(), g.width(), g.height()]
                    else:
                        continue
                self.settings.setValue(k, v)
            app_config.set("gui_migrated", True)

        self.build_ui()
        self.refresh_model_list()
        self.refresh_config_list()
        self.refresh_topics()
        self.refresh_files()

        # 恢复上次会话的模型/配置/开关选择
        last_model = self.settings.value("last_model", "")
        for i in range(self.model_cb.count()):
            if self.model_cb.itemData(i) == last_model:
                self.model_cb.setCurrentIndex(i)
                break
        last_config = self.settings.value("last_config", "")
        for i in range(self.config_cb.count()):
            if self.config_cb.itemData(i) == last_config:
                self.config_cb.setCurrentIndex(i)
                break

        # 恢复上下文长度设置（保存值不在预设列表时动态加入），然后才连接信号
        saved_ctx = config.get_context_size()
        _ctx_idx = self.ctx_cb.findData(saved_ctx)
        if _ctx_idx < 0:
            self.ctx_cb.addItem(str(saved_ctx), saved_ctx)
            _ctx_idx = self.ctx_cb.count() - 1
        self.ctx_cb.setCurrentIndex(_ctx_idx)
        self.ctx_cb.currentIndexChanged.connect(self.on_ctx_changed)

        # 恢复「关闭到托盘」开关（恢复期间屏蔽信号，避免初始化触发处理函数）
        tray_on = self.settings.value("tray_close", "1") == "1"
        self.tray_cb.blockSignals(True)
        self.tray_cb.setChecked(tray_on)
        self.tray_cb.blockSignals(False)

        # Windows：系统托盘（关闭到托盘功能开启时创建并显示图标）
        if ENABLE_TRAY and tray_on:
            self._setup_tray()
        self.web_switch.setChecked(self.settings.value("web_enabled", "1") == "1")
        config.WEB_ENABLED = self.web_switch.isChecked()

        # 恢复上次语言选择（填充期间屏蔽信号，避免覆盖已保存的语言设置）
        self.lang_cb.blockSignals(True)
        for code, name in i18n.lang_names().items():
            self.lang_cb.addItem(name, code)
        # GUI 没有记录时，回退到 CLI 共享的 app_config.json 语言设置
        saved_lang = self.settings.value("lang", "") or i18n.load_saved_language() or i18n.current_lang()
        if saved_lang in i18n.AVAILABLE_LANGS:
            i18n.load_language(saved_lang)
            _idx = self.lang_cb.findData(saved_lang)
            if _idx >= 0:
                self.lang_cb.setCurrentIndex(_idx)
        self.lang_cb.blockSignals(False)

        # 恢复搜索后端选择（GUI 设置 > app_config.json 引擎记忆 > 自动）
        saved_engine = self.settings.value("engine", "") or web_search.load_saved_mode() or "auto"
        web_search.set_search_mode(saved_engine)

        # 恢复 Tavily key
        self.tavily_edit.setText(web_search.get_tavily_key())

        # 恢复深度思考开关
        think_on = self.settings.value("think_enabled", "0") == "1"
        config.THINK_ENABLED = think_on
        self.think_cb.setChecked(think_on)

        # 恢复代理设置（QSettings > 模块自动检测结果）
        proxy_enabled = self.settings.value("proxy_enabled", "")
        if proxy_enabled == "0":
            web_search.apply_proxy("off")
            self.proxy_cb.setChecked(False)
            self.proxy_edit.setText("")
        else:
            addr = self.settings.value("proxy_addr", "") or web_search.get_proxy_status() or ""
            if addr and proxy_enabled == "1":
                web_search.apply_proxy(addr, save=True)
            self.proxy_cb.setChecked(bool(addr))
            self.proxy_edit.setText(addr)

        # 恢复窗口大小与位置（记忆开关开启且有记录时）
        remember = self.settings.value("remember_size", "1") == "1"
        self.remember_size_cb.setChecked(remember)
        geo = self.settings.value("window_geometry", None)
        if remember and isinstance(geo, (list, tuple)) and len(geo) == 4:
            self.resize(int(geo[2]), int(geo[3]))
            self.move(int(geo[0]), int(geo[1]))
        else:
            self.resize(1100, 800)

        # 恢复侧栏宽度
        saved_side = int(self.settings.value("sidebar_width", 284) or 284)
        self.main_splitter.setSizes([saved_side, 900])

        # 恢复壁纸
        self.apply_wallpaper()

        self.retranslate()

        # 默认选中第一个主题
        if self.topic_list.count():
            self.topic_list.setCurrentRow(0)
        self.render_conversation()

        # 定期检测外部变更（每 3 秒）：models/、model_configs/、conversation_history/
        # 模型/配置文件/聊天主题的新增与删除都无需重启即可反映
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(3000)
        self._watch_timer.timeout.connect(self.refresh_external_changes)
        self._watch_timer.start()

    # ---------- 界面构建 ----------

    def build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(10, 10, 10, 10)

        splitter = QSplitter(Qt.Horizontal)
        self.main_splitter = splitter
        root_layout.addWidget(splitter)

        # ===== 左侧面板（带滚动，窗口矮时也不会裁掉控件） =====
        side_container = QWidget()
        self.side_container = side_container
        side_container.setMinimumWidth(230)
        side_container.setMaximumWidth(520)
        container_layout = QVBoxLayout(side_container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 6, 0)
        scroll.setWidget(side)
        container_layout.addWidget(scroll)

        # 模型区
        self.model_group = model_group = QGroupBox(i18n.t("gui.group_model"))
        mg_layout = QVBoxLayout(model_group)
        self.model_cb = QComboBox()
        self.model_cb.setToolTip(i18n.t("gui.model_tooltip"))
        self.config_cb = QComboBox()
        self.config_cb.setToolTip(i18n.t("gui.config_tooltip"))
        self.load_btn = QPushButton(i18n.t("gui.btn_load_model"))
        self.load_btn.clicked.connect(self.on_load_model)
        self.unload_btn = QPushButton(i18n.t("gui.btn_unload_model"))
        self.unload_btn.clicked.connect(self.on_unload_model)
        self.install_model_btn = QPushButton(i18n.t("gui.btn_install_model"))
        self.install_model_btn.clicked.connect(self.on_open_install_dialog)
        self.model_status = QLabel(i18n.t("gui.model_not_loaded"))
        self.model_status.setWordWrap(True)
        self.model_status.setStyleSheet("color: #a6adc8; font-size: 12px;")
        self.lbl_model_file = QLabel(i18n.t("gui.lbl_model_file"))
        mg_layout.addWidget(self.lbl_model_file)
        mg_layout.addWidget(self.model_cb)
        self.lbl_config = QLabel(i18n.t("gui.lbl_config"))
        mg_layout.addWidget(self.lbl_config)
        mg_layout.addWidget(self.config_cb)
        self.lbl_ctx = QLabel(i18n.t("gui.ctx_label"))
        mg_layout.addWidget(self.lbl_ctx)
        self.ctx_cb = QComboBox()
        self.ctx_cb.setToolTip(i18n.t("gui.ctx_tooltip"))
        for _v in (2048, 4096, 8192, 16384, 32768, 40960):
            self.ctx_cb.addItem(str(_v), _v)
        mg_layout.addWidget(self.ctx_cb)
        load_row = QHBoxLayout()
        load_row.addWidget(self.load_btn)
        load_row.addWidget(self.unload_btn)
        mg_layout.addLayout(load_row)
        mg_layout.addWidget(self.install_model_btn)
        mg_layout.addWidget(self.model_status)
        side_layout.addWidget(model_group)

        # 联网区
        self.web_group = web_group = QGroupBox(i18n.t("gui.group_web"))
        wg_layout = QVBoxLayout(web_group)
        self.web_switch = QCheckBox(i18n.t("gui.web_switch"))
        self.web_switch.setChecked(True)
        self.web_switch.toggled.connect(self.on_web_switch)
        self.force_web_cb = QCheckBox(i18n.t("gui.force_web"))
        self.force_web_cb.setToolTip(i18n.t("gui.force_tooltip"))
        engine_row = QHBoxLayout()
        self.engine_label = QLabel(i18n.t("gui.engine_label"))
        self.engine_cb = QComboBox()
        self.engine_cb.currentIndexChanged.connect(self.on_engine_changed)
        engine_row.addWidget(self.engine_label)
        engine_row.addWidget(self.engine_cb, 1)
        wg_layout.addWidget(self.web_switch)
        self.think_cb = QCheckBox(i18n.t("gui.think_checkbox"))
        self.think_cb.toggled.connect(self.on_think_toggled)
        wg_layout.addWidget(self.think_cb)
        wg_layout.addWidget(self.force_web_cb)
        wg_layout.addLayout(engine_row)
        self.proxy_cb = QCheckBox(i18n.t("gui.proxy_checkbox"))
        self.proxy_cb.toggled.connect(self.on_proxy_toggled)
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText(i18n.t("gui.proxy_placeholder"))
        self.proxy_edit.setToolTip(i18n.t("gui.proxy_tooltip"))
        self.proxy_edit.editingFinished.connect(self.on_proxy_edited)
        wg_layout.addWidget(self.proxy_cb)
        wg_layout.addWidget(self.proxy_edit)
        tavily_row = QHBoxLayout()
        self.tavily_label = QLabel(i18n.t("gui.tavily_label"))
        self.tavily_edit = QLineEdit()
        self.tavily_edit.setEchoMode(QLineEdit.Password)
        self.tavily_edit.setPlaceholderText(i18n.t("gui.tavily_placeholder"))
        self.tavily_edit.setToolTip(i18n.t("gui.tavily_tooltip"))
        self.tavily_edit.editingFinished.connect(self.on_tavily_edited)
        tavily_row.addWidget(self.tavily_label)
        tavily_row.addWidget(self.tavily_edit, 1)
        wg_layout.addLayout(tavily_row)
        side_layout.addWidget(web_group)

        # 主题区
        self.topic_group = topic_group = QGroupBox(i18n.t("gui.group_topic"))
        tg_layout = QVBoxLayout(topic_group)
        self.topic_list = QListWidget()
        self.topic_list.itemClicked.connect(self.on_topic_clicked)
        topic_btns = QHBoxLayout()
        self.new_topic_btn = QPushButton(i18n.t("gui.btn_new_topic"))
        self.new_topic_btn.clicked.connect(self.on_new_topic)
        self.delete_topic_btn = QPushButton(i18n.t("gui.btn_delete_topic"))
        self.delete_topic_btn.clicked.connect(self.on_delete_topic)
        topic_btns.addWidget(self.new_topic_btn)
        topic_btns.addWidget(self.delete_topic_btn)
        tg_layout.addWidget(self.topic_list)
        tg_layout.addLayout(topic_btns)
        side_layout.addWidget(topic_group, 2)

        # 文件区
        self.file_group = file_group = QGroupBox(i18n.t("gui.group_files"))
        fg_layout = QVBoxLayout(file_group)
        self.file_list = FileDropList()
        self.file_list.files_dropped.connect(self.load_files)
        file_btns = QHBoxLayout()
        self.add_file_btn = QPushButton(i18n.t("gui.btn_add_file"))
        self.add_file_btn.clicked.connect(self.on_add_files)
        self.remove_file_btn = QPushButton(i18n.t("gui.btn_remove_file"))
        self.remove_file_btn.clicked.connect(self.on_remove_file)
        self.clear_files_btn = QPushButton(i18n.t("gui.btn_clear_files"))
        self.clear_files_btn.clicked.connect(self.on_clear_files)
        file_btns.addWidget(self.add_file_btn)
        file_btns.addWidget(self.remove_file_btn)
        file_btns.addWidget(self.clear_files_btn)
        fg_layout.addWidget(self.file_list)
        fg_layout.addLayout(file_btns)
        side_layout.addWidget(file_group, 2)

        # 界面语言
        lang_row = QHBoxLayout()
        self.lang_label = QLabel(i18n.t("gui.lang_label"))
        self.lang_cb = QComboBox()
        self.lang_cb.currentIndexChanged.connect(self.on_lang_changed)
        lang_row.addWidget(self.lang_label)
        lang_row.addWidget(self.lang_cb, 1)
        side_layout.addLayout(lang_row)

        # 外观
        self.appearance_group = appearance_group = QGroupBox(i18n.t("gui.group_appearance"))
        ap_layout = QVBoxLayout(appearance_group)
        ap_row = QHBoxLayout()
        self.wallpaper_btn = QPushButton(i18n.t("gui.btn_wallpaper"))
        self.wallpaper_btn.clicked.connect(self.on_wallpaper_choose)
        self.wallpaper_reset_btn = QPushButton(i18n.t("gui.btn_wallpaper_default"))
        self.wallpaper_reset_btn.clicked.connect(self.on_wallpaper_reset)
        ap_row.addWidget(self.wallpaper_btn)
        ap_row.addWidget(self.wallpaper_reset_btn)
        ap_layout.addLayout(ap_row)
        self.remember_size_cb = QCheckBox(i18n.t("gui.remember_size"))
        self.remember_size_cb.toggled.connect(self.on_remember_size_toggled)
        ap_layout.addWidget(self.remember_size_cb)
        self.tray_cb = QCheckBox(i18n.t("gui.tray_checkbox"))
        self.tray_cb.setToolTip(i18n.t("gui.tray_checkbox_tooltip"))
        self.tray_cb.toggled.connect(self.on_tray_toggled)
        self.tray_cb.setVisible(ENABLE_TRAY)
        ap_layout.addWidget(self.tray_cb)
        side_layout.addWidget(appearance_group)

        # 帮助
        self.help_btn = QPushButton(i18n.t("gui.btn_help"))
        self.help_btn.clicked.connect(self.on_help)
        side_layout.addWidget(self.help_btn)

        splitter.addWidget(side_container)

        # ===== 右侧聊天区 =====
        chat_panel = QWidget()
        chat_layout = QVBoxLayout(chat_panel)
        chat_layout.setContentsMargins(6, 0, 0, 0)

        self.chat_view = ChatView()
        self.chat_view.files_dropped.connect(self.load_files)
        chat_layout.addWidget(self.chat_view, 1)

        input_row = QHBoxLayout()
        self.input_box = QTextEdit()
        self.input_box.setFixedHeight(72)
        self.input_box.setPlaceholderText(i18n.t("gui.input_placeholder"))
        self.send_btn = QPushButton(i18n.t("gui.btn_send"))
        self.send_btn.setFixedHeight(72)
        self.send_btn.clicked.connect(self.on_send)
        input_row.addWidget(self.input_box, 1)
        input_row.addWidget(self.send_btn)
        chat_layout.addLayout(input_row)

        splitter.addWidget(chat_panel)
        splitter.setSizes([270, 820])

        self.statusBar().showMessage(i18n.t("gui.ready"))

        # Enter 发送
        self.input_box.installEventFilter(self)

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        if obj is self.input_box and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
                self.on_send()
                return True
        return super().eventFilter(obj, event)

    # ---------- 列表刷新 ----------

    def refresh_model_list(self):
        """扫描 models/ 目录刷新模型下拉（变更感知，保留当前选中项）。

        跳过最近 10 秒内仍被写入的文件：下载中的 .gguf 半成品不能进列表。
        """
        models_dir = "models"
        ggufs = list_gguf_files(models_dir, min_age_seconds=10)
        key = tuple(ggufs)
        if key == self._models_key:
            return  # 无变化，不重建（避免下拉/界面抖动）
        self._models_key = key
        cur = self.model_cb.currentData()
        self.model_cb.clear()
        for f in ggufs:
            self.model_cb.addItem(f, os.path.join(models_dir, f))
        _i = self.model_cb.findData(cur)
        if _i >= 0:
            self.model_cb.setCurrentIndex(_i)

    def refresh_config_list(self):
        """扫描 model_configs/ 刷新配置下拉（变更感知，保留当前选中项）"""
        configs = list_model_configs()
        key = tuple(fn for fn, _name, _desc in configs)
        if key == self._configs_key:
            return  # 无变化，不重建
        self._configs_key = key
        cur_cfg = self.config_cb.currentData()
        self.config_cb.clear()
        self.config_cb.addItem(i18n.t("gui.config_auto"), None)
        for fn, name, _desc in configs:
            disp = i18n.t_or(f"cfg.{fn[:-5]}.name", name)
            self.config_cb.addItem(f"{disp}（{fn}）", name)
        _ci = self.config_cb.findData(cur_cfg)
        if _ci >= 0:
            self.config_cb.setCurrentIndex(_ci)

    def refresh_topics(self):
        """刷新主题列表（变更感知：主题集合/当前主题没变就不重建，避免定时器抖动）"""
        current = self.conv_manager.current_topic
        topics = self.conv_manager.list_topics()
        key = (current, tuple(topics))
        if key == self._topics_key:
            return
        self._topics_key = key
        selected = None
        row = self.topic_list.currentRow()
        if 0 <= row < len(topics):
            selected = topics[row]
        self.topic_list.clear()
        for topic in topics:
            label = i18n.t("gui.topic_prefix") + topic if topic == current else topic
            self.topic_list.addItem(label)
        if selected is not None and selected in topics:
            self.topic_list.setCurrentRow(topics.index(selected))

    def refresh_external_changes(self):
        """定时检测外部变更（每 3 秒）：模型/配置文件/聊天主题的导入、删除与内容修改"""
        try:
            self.refresh_model_list()
            self.refresh_config_list()
            self.conv_manager.sync_topics_with_disk()
            changed = self.conv_manager.reload_changed_topics()
            self.refresh_topics()
            # 当前主题被外部修改过：刷新聊天视图（生成中不重渲染，流式结束后自然会刷）
            if self.conv_manager.current_topic in changed and not self.busy:
                self.render_conversation()
        except Exception:
            pass

    def refresh_files(self):
        self.file_list.clear()
        for fobj in self.current_files:
            flag = i18n.t("gui.file_truncated_flag") if fobj.get("truncated") else ""
            self.file_list.addItem(f"{flag}{fobj['name']}" + i18n.t("gui.file_size", size=fobj['size']))

    # ---------- 聊天渲染 ----------

    def _bubble(self, who: str, color: str, content: str) -> str:
        return (
            f'<div style="color:{color}; font-weight:bold; margin-top:10px;">{who}</div>'
            f'<div style="margin:2px 0 2px 8px;">{md_to_html(content)}</div>'
        )

    def render_conversation(self):
        parts = []
        topic = self.conv_manager.current_topic
        msgs = self.conv_manager.topics.get(topic, []) if topic else []
        for m in msgs[-30:]:
            if m["role"] == "user":
                parts.append(self._bubble(i18n.t("gui.bubble_user"), "#1f7a3d", strip_no_think(m["content"])))
            else:
                parts.append(self._bubble(i18n.t("gui.bubble_ai"), "#2b5fa3", m["content"]))
        if self.pending_think:
            parts.append(
                '<div style="color:#777777; font-size:12px; font-style:italic; '
                'margin:8px 0 2px 8px; white-space:pre-wrap;">'
                + i18n.t("cli.think_prefix")
                + html.escape(self.pending_think) + '</div>'
            )
        if self.last_think_html:
            parts.append(self.last_think_html)
        if self.pending_answer is not None:
            parts.append(self._bubble(i18n.t("gui.bubble_ai"), "#2b5fa3", self.pending_answer))
        for extra in self.extra_blocks:
            parts.append(extra)
        if self.last_sources_html:
            parts.append(self.last_sources_html)
        body = "".join(parts)
        if not body.strip():
            body = '<div style="color:#999999; margin-top:20px;">' + i18n.t("gui.empty_chat") + '</div>' 
        self.chat_view.setHtml(body)
        # 滚动到底部
        sb = self.chat_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def append_notice(self, text: str):
        self.extra_blocks.append(
            f'<div style="color:#777777; font-size:12px; margin-top:6px;">{html.escape(text)}</div>'
        )
        self.render_conversation()

    def sources_to_html(self, web_results) -> str:
        if not web_results:
            return ""
        rows = []
        for i, r in enumerate(web_results, 1):
            title = html.escape(r["title"])
            url = html.escape(r["url"])
            eng = html.escape(web_search.engine_display_name(r.get('engine', '')))
            kind = r.get("content_kind", "")
            tag = html.escape(i18n.t(f"cli.result_{kind}")) if kind in ("body", "snippet", "none") else ""
            rows.append(f'<li>[{eng}] <a href="{url}">{title}</a></li> <span style="color:#555555;">{tag}</span>')
        return (
            '<div style="margin-top:10px; color:#555555;">'
            '<b>' + i18n.t("gui.sources_title") + '</b><ol>' + "".join(rows) + "</ol></div>"
        )

    # ---------- 状态控制 ----------

    def set_busy(self, busy: bool):
        self.busy = busy
        self.send_btn.setEnabled(not busy)
        self.load_btn.setEnabled(not busy)
        self.unload_btn.setEnabled(not busy)
        self.input_box.setEnabled(not busy)
        # 生成/搜索期间锁死主题操作，避免回答被存进切换后的主题
        self.topic_list.setEnabled(not busy)
        self.new_topic_btn.setEnabled(not busy)
        self.delete_topic_btn.setEnabled(not busy)

    def set_loading_model(self, loading: bool):
        self.loading_model = loading
        self.model_cb.setEnabled(not loading)
        self.config_cb.setEnabled(not loading)
        self.ctx_cb.setEnabled(not loading)
        self.load_btn.setEnabled(not loading)
        self.unload_btn.setEnabled(not loading)
        self.send_btn.setEnabled(not loading and self.llm is not None)
        self.input_box.setEnabled(not loading and self.llm is not None)

    # ---------- 模型加载 ----------

    def unload_current_model(self, silent: bool = False):
        """卸载当前模型并释放内存（加载新模型前必须调用，防止双模型驻留卡死）"""
        if self.llm is not None:
            try:
                self.llm.close()
            except Exception:
                pass
            self.llm = None
        if not silent:
            self.model_status.setText(i18n.t("gui.model_not_loaded"))
            self.send_btn.setEnabled(False)
            self.input_box.setEnabled(False)
            self.statusBar().showMessage(i18n.t("gui.unloaded_status"))

    def on_unload_model(self):
        if self.llm is None:
            self.statusBar().showMessage(i18n.t("gui.unload_none"))
            return
        self.unload_current_model()
        self.append_notice(i18n.t("gui.unloaded_status"))

    def on_load_model(self):
        if not self.model_cb.count():
            QMessageBox.information(self, "提示", i18n.t("gui.no_gguf"))
            return
        # 关键：先释放旧模型内存，再开始加载（否则两个模型同时驻留会挤爆内存）
        self.unload_current_model(silent=True)
        model_path = self.model_cb.currentData()
        config_target = self.config_cb.currentData()
        self.set_loading_model(True)
        self.statusBar().showMessage(i18n.t("gui.loading_status"))

        self.load_worker = LoadModelWorker(model_path, config_target)
        self.load_worker.progress.connect(lambda m: self.statusBar().showMessage(m))
        self.load_worker.finished_ok.connect(self.on_model_loaded)
        self.load_worker.error.connect(self.on_model_error)
        self.load_worker.start()

    def on_model_loaded(self, info: str, llm):
        self.llm = llm
        self.set_loading_model(False)
        self.model_status.setText(f"✅ {os.path.basename(self.model_cb.currentData())}\n{info}")
        self.statusBar().showMessage(i18n.t("gui.loaded_status", info=info))
        self.settings.setValue("last_model", self.model_cb.currentData())
        self.settings.setValue("last_config", self.config_cb.currentData() or "")
        self.append_notice(i18n.t("gui.notice_model_loaded", info=info))

    def on_model_error(self, msg: str):
        self.set_loading_model(False)
        self.model_status.setText(f"❌ {msg}")
        self.statusBar().showMessage(msg)
        QMessageBox.critical(self, i18n.t("gui.load_fail_title"), msg)

    # ---------- 上下文长度 ----------

    def on_ctx_changed(self, _index):
        """上下文下拉变化：保存设置；已加载模型时自动重新加载立即生效"""
        v = self.ctx_cb.currentData()
        if v is None:
            return
        config.set_context_size(int(v))
        if self.llm is not None:
            self.append_notice(i18n.t("gui.ctx_reloading", n=v))
            self.on_load_model()
        else:
            self.statusBar().showMessage(i18n.t("gui.ctx_saved", n=v))

    # ---------- 联网开关 ----------

    def on_lang_changed(self, _index):
        code = self.lang_cb.currentData()
        if not code or not i18n.load_language(code):
            return
        self.settings.setValue("lang", code)
        i18n.save_language(code)  # CLI 与 GUI 共享语言记忆
        self.retranslate()
        self.render_conversation()
        self.statusBar().showMessage(i18n.t("cli.lang_switched", name=i18n.lang_name()))

    def retranslate(self):
        """按当前语言刷新全部界面文案"""
        self.setWindowTitle(f"LiW-BoX v{config.APP_VERSION}")
        self.model_group.setTitle(i18n.t("gui.group_model"))
        self.web_group.setTitle(i18n.t("gui.group_web"))
        self.topic_group.setTitle(i18n.t("gui.group_topic"))
        self.file_group.setTitle(i18n.t("gui.group_files"))
        self.lbl_model_file.setText(i18n.t("gui.lbl_model_file"))
        self.lbl_config.setText(i18n.t("gui.lbl_config"))
        self.lbl_ctx.setText(i18n.t("gui.ctx_label"))
        self.ctx_cb.setToolTip(i18n.t("gui.ctx_tooltip"))
        self.appearance_group.setTitle(i18n.t("gui.group_appearance"))
        self.wallpaper_btn.setText(i18n.t("gui.btn_wallpaper"))
        self.wallpaper_reset_btn.setText(i18n.t("gui.btn_wallpaper_default"))
        self.remember_size_cb.setText(i18n.t("gui.remember_size"))
        self.tray_cb.setText(i18n.t("gui.tray_checkbox"))
        self.tray_cb.setToolTip(i18n.t("gui.tray_checkbox_tooltip"))
        self.lang_label.setText(i18n.t("gui.lang_label"))
        self.engine_label.setText(i18n.t("gui.engine_label"))
        self.refresh_engine_cb()
        self.proxy_cb.setText(i18n.t("gui.proxy_checkbox"))
        self.think_cb.setText(i18n.t("gui.think_checkbox"))
        self.tavily_label.setText(i18n.t("gui.tavily_label"))
        self.tavily_edit.setPlaceholderText(i18n.t("gui.tavily_placeholder"))
        self.tavily_edit.setToolTip(i18n.t("gui.tavily_tooltip"))
        self.install_model_btn.setText(i18n.t("gui.btn_install_model"))
        self.proxy_edit.setPlaceholderText(i18n.t("gui.proxy_placeholder"))
        self.proxy_edit.setToolTip(i18n.t("gui.proxy_tooltip"))
        self.load_btn.setText(i18n.t("gui.btn_load_model"))
        self.unload_btn.setText(i18n.t("gui.btn_unload_model"))
        self.new_topic_btn.setText(i18n.t("gui.btn_new_topic"))
        self.delete_topic_btn.setText(i18n.t("gui.btn_delete_topic"))
        self.add_file_btn.setText(i18n.t("gui.btn_add_file"))
        self.remove_file_btn.setText(i18n.t("gui.btn_remove_file"))
        self.clear_files_btn.setText(i18n.t("gui.btn_clear_files"))
        self.help_btn.setText(i18n.t("gui.btn_help"))
        self.send_btn.setText(i18n.t("gui.btn_send"))
        self.web_switch.setText(i18n.t("gui.web_switch"))
        self.force_web_cb.setText(i18n.t("gui.force_web"))
        self.force_web_cb.setToolTip(i18n.t("gui.force_tooltip"))
        self.model_cb.setToolTip(i18n.t("gui.model_tooltip"))
        self.config_cb.setToolTip(i18n.t("gui.config_tooltip"))
        self.input_box.setPlaceholderText(i18n.t("gui.input_placeholder"))
        if self.llm is None:
            self.model_status.setText(i18n.t("gui.model_not_loaded"))
        else:
            cf_file = config.MODEL_PROFILE.get("config_file", "")
            cfg_name = config.cfg_display(cf_file, config.MODEL_PROFILE['name'])
            self.model_status.setText(
                f"✅ {os.path.basename(self.model_cb.currentData() or '')}\n"
                + i18n.t("gui.loaded_info", cfg=cfg_name, device=config.DEVICE,
                         ctx=self.llm.n_ctx())
            )
        cur_cfg = self.config_cb.currentData()
        self.refresh_config_list()
        _ci = self.config_cb.findData(cur_cfg)
        if _ci >= 0:
            self.config_cb.setCurrentIndex(_ci)
        self.refresh_topics()
        self.refresh_files()
        if self.tray is not None:
            if self.tray_act_show is not None:
                self.tray_act_show.setText(i18n.t("gui.tray_show"))
            if self.tray_act_quit is not None:
                self.tray_act_quit.setText(i18n.t("gui.tray_quit"))

    def apply_wallpaper(self):
        """按设置应用壁纸（空 = 默认纯白）"""
        path = self.settings.value("wallpaper", "") or ""
        pixmap = None
        if path and os.path.exists(path):
            p = QPixmap(path)
            if not p.isNull():
                pixmap = p
        if pixmap is None and path:
            self.settings.setValue("wallpaper", "")  # 文件失效则回默认
        self.chat_view.set_wallpaper(pixmap)

    def on_remember_size_toggled(self, checked: bool):
        self.settings.setValue("remember_size", "1" if checked else "0")
        if not checked:
            # 关闭记忆：清除已存记录，下次启动用默认大小
            self.settings.setValue("window_geometry", "")

    def on_wallpaper_choose(self):
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.t("gui.wallpaper_dialog_title"), "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if not path:
            return
        self.settings.setValue("wallpaper", path)
        self.apply_wallpaper()

    def on_wallpaper_reset(self):
        self.settings.setValue("wallpaper", "")
        self.apply_wallpaper()

    def on_tavily_edited(self):
        key = self.tavily_edit.text().strip()
        if key:
            web_search.set_tavily_key(key, save=True)
            self.statusBar().showMessage(i18n.t("gui.tavily_saved"))
        else:
            web_search.clear_tavily_key()
            self.statusBar().showMessage(i18n.t("gui.tavily_cleared"))

    def on_open_install_dialog(self):
        dlg = ModelInstallDialog(self)
        dlg.exec()

    def on_think_toggled(self, checked: bool):
        config.THINK_ENABLED = checked
        self.settings.setValue("think_enabled", "1" if checked else "0")
        self.statusBar().showMessage(
            i18n.t("cli.think_toggle_on") if checked else i18n.t("cli.think_toggle_off"))

    def on_proxy_toggled(self, checked: bool):
        if checked:
            addr = self.proxy_edit.text().strip()
            # 有地址用地址，没地址强制重新检测（可覆盖 CLI 的 /proxy off 标记）
            applied = web_search.apply_proxy(addr or "on", save=True)
            if applied:
                self.proxy_edit.setText(applied)
                self.settings.setValue("proxy_addr", applied)
                self.statusBar().showMessage(i18n.t("cli.proxy_on", addr=applied))
            else:
                self.statusBar().showMessage(i18n.t("cli.proxy_none"))
        else:
            web_search.apply_proxy("off")
            self.statusBar().showMessage(i18n.t("cli.proxy_off"))
        self.settings.setValue("proxy_enabled", "1" if checked else "0")

    def on_proxy_edited(self):
        if not self.proxy_cb.isChecked():
            return
        addr = self.proxy_edit.text().strip()
        if not addr:
            return
        target = addr if addr.startswith("http") else f"http://{addr}"
        if web_search._proxy_works(target):
            web_search.apply_proxy(target, save=True)
            self.settings.setValue("proxy_addr", target)
            self.statusBar().showMessage(i18n.t("cli.proxy_on", addr=target))
        else:
            self.statusBar().showMessage(i18n.t("cli.proxy_bad", addr=target))

    def on_engine_changed(self, _index):
        mode = self.engine_cb.currentData()
        if not mode or not web_search.set_search_mode(mode):
            return
        web_search.save_mode(mode)
        self.settings.setValue("engine", mode)
        self.statusBar().showMessage(
            i18n.t("cli.engine_switched", mode=web_search.search_mode_display(mode)))

    def refresh_engine_cb(self):
        """按当前语言重建后端下拉（保留选择）"""
        cur = self.engine_cb.currentData() or web_search.SEARCH_MODE
        self.engine_cb.blockSignals(True)
        self.engine_cb.clear()
        for code in ("auto", "china", "global", "tavily"):
            self.engine_cb.addItem(web_search.search_mode_display(code), code)
        _i = self.engine_cb.findData(cur)
        if _i >= 0:
            self.engine_cb.setCurrentIndex(_i)
        self.engine_cb.blockSignals(False)

    def on_web_switch(self, checked: bool):
        config.WEB_ENABLED = checked
        self.statusBar().showMessage(i18n.t("gui.web_status_on") if checked else i18n.t("gui.web_status_off"))

    # ---------- 主题 ----------

    def on_topic_clicked(self, item):
        row = self.topic_list.row(item)
        topics = self.conv_manager.list_topics()
        if 0 <= row < len(topics):
            self.conv_manager.switch_topic(topics[row])
            self.refresh_topics()
            self.render_conversation()

    def on_new_topic(self):
        name, ok = QInputDialog.getText(self, i18n.t("gui.topic_new_dialog"), i18n.t("gui.topic_name_label"))
        name = name.strip()
        if ok and name:
            if self.conv_manager.create_topic(name):
                self.refresh_topics()
                self.topic_list.setCurrentRow(self.topic_list.count() - 1)
                self.render_conversation()

    def on_delete_topic(self):
        row = self.topic_list.currentRow()
        topics = self.conv_manager.list_topics()
        if not (0 <= row < len(topics)):
            QMessageBox.information(self, "提示", i18n.t("gui.topic_pick"))
            return
        name = topics[row]
        if name == self.conv_manager.current_topic:
            QMessageBox.information(self, "提示", i18n.t("gui.topic_current_blocked"))
            return
        ret = QMessageBox.question(self, "删除主题", i18n.t("gui.topic_delete_confirm", name=name))
        if ret == QMessageBox.Yes:
            self.conv_manager.delete_topic(name)
            self.refresh_topics()
            self.render_conversation()

    # ---------- 文件 ----------

    def load_files(self, paths):
        """导入文件（共用 file_utils.add_file_to_list 的预算/同名替换控制）"""
        for p in paths:
            result, status = add_file_to_list(self.current_files, p)
            if status in ("error", "full", "budget"):
                self.append_notice(f"❌ {result['error']}")
                continue
            self.append_notice(i18n.t(
                "gui.notice_file_loaded", name=result['name'], size=result['size'],
                truncated=i18n.t("cli.files_truncated") if result['truncated'] else ""
            ))
        self.refresh_files()

    def on_add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, i18n.t("gui.files_dialog_title"), "",
            i18n.t("gui.files_filter")
        )
        if paths:
            self.load_files(paths)

    def on_remove_file(self):
        row = self.file_list.currentRow()
        if 0 <= row < len(self.current_files):
            removed = self.current_files.pop(row)
            self.append_notice(i18n.t("gui.notice_file_removed", name=removed['name']))
            self.refresh_files()

    def on_clear_files(self):
        if self.current_files:
            self.append_notice(i18n.t("gui.notice_files_cleared", n=len(self.current_files)))
            self.current_files = []
            self.refresh_files()

    # ---------- 发送与回答 ----------

    def on_send(self):
        if self.busy:
            return
        if self.llm is None:
            QMessageBox.information(self, "提示", i18n.t("gui.need_model"))
            return
        question = self.input_box.toPlainText().strip()
        if not question:
            return

        # 确保有一个激活的主题（CLI 与 GUI 共用）
        if self.conv_manager.current_topic is None:
            ensure_active_topic(self.conv_manager)
            self.refresh_topics()

        force_web = self.force_web_cb.isChecked()
        self.force_web_cb.setChecked(False)
        self.last_sources_html = ""
        self.last_think_html = ""
        self.pending_think = ""
        self.pending_answer = ""
        self.input_box.clear()
        self.set_busy(True)
        self.render_conversation()

        self.chat_worker = ChatWorker(
            self.llm, self.conv_manager, question,
            config.WEB_ENABLED, force_web, list(self.current_files),
        )
        self.chat_worker.progress.connect(lambda m: self.statusBar().showMessage(m))
        self.chat_worker.search_queries.connect(lambda q: self.statusBar().showMessage(i18n.t("gui.status_searching", q=q)))
        self.chat_worker.think.connect(self.on_think)
        self.chat_worker.chunk.connect(self.on_chunk)
        self.chat_worker.done.connect(self.on_answer_done)
        self.chat_worker.error.connect(self.on_answer_error)
        self.chat_worker.start()

    def on_think(self, text: str):
        self.pending_think += text
        self.render_conversation()

    def on_chunk(self, text: str):
        self.pending_answer += text
        self.render_conversation()

    def on_answer_done(self, answer: str, web_results):
        self.pending_answer = None
        if self.pending_think:
            self.last_think_html = (
                '<div style="color:#777777; font-size:12px; font-style:italic; '
                'margin:8px 0 2px 8px; white-space:pre-wrap;">'
                + i18n.t("cli.think_prefix") + html.escape(self.pending_think) + '</div>'
            )
        self.pending_think = ""
        if web_results:
            self.last_sources_html = self.sources_to_html(web_results)
        self.render_conversation()
        self.set_busy(False)
        self.statusBar().showMessage(i18n.t("gui.status_done"))

    def on_answer_error(self, msg: str):
        self.pending_answer = None
        self.append_notice(i18n.t("gui.notice_error", msg=msg))
        self.set_busy(False)
        self.statusBar().showMessage(i18n.t("gui.status_error"))

    # ---------- 帮助 ----------

    def on_help(self):
        text = i18n.t("gui.help_body")
        box = QMessageBox(self)
        box.setWindowTitle(i18n.t("gui.help_title"))
        box.setTextFormat(Qt.RichText)
        box.setText(text)
        box.exec()

    # ---------- 系统托盘（关闭窗口 → 托盘；Windows 用 Win32，macOS/Linux 用 Qt） ----------

    def _setup_tray(self):
        # 右键菜单（两套实现共用）
        self.tray_menu = QMenu()
        self.tray_act_show = self.tray_menu.addAction(i18n.t("gui.tray_show"))
        self.tray_act_show.triggered.connect(self.restore_from_tray)
        self.tray_menu.addSeparator()
        self.tray_act_quit = self.tray_menu.addAction(i18n.t("gui.tray_quit"))
        self.tray_act_quit.triggered.connect(self.quit_via_tray)

        if sys.platform.startswith("win"):
            self._setup_tray_win()
        else:
            self._setup_tray_qt()

    def _setup_tray_win(self):
        # 选图标文件：优先 32x32.ico（托盘常用尺寸），缺失则用任意可用尺寸
        icon_file = ""
        for _size, fn in ICON_FILES:
            p = os.path.join(LOGO_DIR, fn)
            if os.path.exists(p):
                icon_file = p
                if _size == 32:
                    break
        if not icon_file:
            return

        from win_tray import WinTrayIcon
        self.tray = WinTrayIcon(
            icon_file,
            i18n.t("gui.tray_tooltip"),
            on_activate=self._tray_clicked,
            on_menu=self._show_tray_menu,
        )
        if not self.tray.is_ok():
            err = self.tray.last_error()
            self.tray = None
            msg = i18n.t("gui.tray_unavailable_msg", err=err)
            if err == 5:
                msg += " " + i18n.t("gui.tray_low_il_hint")
            self.statusBar().showMessage(msg)

    def _setup_tray_qt(self):
        """macOS / Linux：QSystemTrayIcon 实现"""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = _app_icon()
        if icon.isNull():
            return
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip(i18n.t("gui.tray_tooltip"))
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.on_qt_tray_activated)
        self.tray.show()

    def on_qt_tray_activated(self, reason):
        # macOS 上单击通常按平台惯例直接弹出菜单；Linux 上单击触发窗口切换
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._tray_clicked()

    def _tray_notify(self, title: str, text: str):
        """气泡提示（Win32 与 Qt 托盘两套接口统一）"""
        if self.tray is None:
            return
        try:
            if hasattr(self.tray, "show_message"):
                self.tray.show_message(title, text)  # Win32 实现
            else:
                self.tray.showMessage(title, text, QSystemTrayIcon.Information, 3000)
        except Exception:
            pass

    def _tray_clicked(self):
        """托盘图标单击：窗口可见则隐藏到托盘，隐藏则恢复（QQ/微信式切换）"""
        if self.isVisible() and not self.isMinimized():
            self.hide()
            if not self._tray_notified:
                self._tray_notify("LiW-BoX", i18n.t("gui.tray_close_msg"))
                self._tray_notified = True
        else:
            self.restore_from_tray()

    def _show_tray_menu(self, x=-1, y=-1):
        if self.tray_menu is None:
            return
        if x is not None and x >= 0 and y is not None and y >= 0:
            pos = QPoint(x, y)
        else:
            pos = QCursor.pos()
        self.tray_menu.popup(pos)

    def on_tray_toggled(self, checked: bool):
        """「关闭到托盘」开关：保存设置并同步托盘图标显示"""
        self.settings.setValue("tray_close", "1" if checked else "0")
        if checked:
            if self.tray is None:
                self._setup_tray()
            if self.tray is not None:
                self.tray.show()
            self.statusBar().showMessage(i18n.t("gui.tray_on_msg"))
        else:
            if self.tray is not None:
                self.tray.hide()
            self.statusBar().showMessage(i18n.t("gui.tray_off_msg"))

    def restore_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_via_tray(self):
        # 托盘菜单退出：先恢复窗口并标记真正退出，
        # 让 closeEvent 的设置保存/退出守卫逻辑正常执行
        self._real_quit = True
        self.restore_from_tray()
        self.close()

    # ---------- 单实例守卫 ----------

    def _on_inst_connected(self):
        sock = self._inst_server.nextPendingConnection()
        if sock is not None:
            sock.readyRead.connect(lambda s=sock: self._on_inst_message(s))
            sock.disconnected.connect(sock.deleteLater)

    def _on_inst_message(self, sock):
        try:
            data = bytes(sock.readAll())
        except Exception:
            data = b""
        if b"show" in data:
            self.restore_from_tray()

    # ---------- 关闭 ----------

    def closeEvent(self, event):
        # 「关闭到托盘」开启时：点关闭按钮隐藏到系统托盘（后台继续运行），
        # 生成/加载模型期间也允许隐藏，线程会继续跑完。
        if (ENABLE_TRAY and self.tray is not None
                and self.tray_cb.isChecked() and not self._real_quit):
            self.hide()
            if not self._tray_notified:
                self._tray_notify("LiW-BoX", i18n.t("gui.tray_close_msg"))
                self._tray_notified = True
            event.ignore()
            return

        # 真正的退出：后台线程（生成/加载模型）未结束时禁止关闭，避免 QThread 被销毁导致崩溃
        if self.busy or self.loading_model:
            event.ignore()
            QMessageBox.information(self, "请稍候", i18n.t("gui.wait_close"))
            return
        self.settings.setValue("last_model", self.model_cb.currentData() or "")
        self.settings.setValue("last_config", self.config_cb.currentData() or "")
        self.settings.setValue("web_enabled", "1" if self.web_switch.isChecked() else "0")
        self.settings.setValue("lang", self.lang_cb.currentData() or "")
        self.settings.setValue("proxy_enabled", "1" if self.proxy_cb.isChecked() else "0")
        self.settings.setValue("sidebar_width", self.side_container.width())
        if self.remember_size_cb.isChecked():
            g = self.geometry()
            self.settings.setValue("window_geometry", [g.x(), g.y(), g.width(), g.height()])
        # 收尾下载线程（无条件：未启动的线程也会在进入 run 后立即退出）
        for w in list(_install_workers):
            w.cancel_event.set()
            w.wait(3000)
        # 等待其余后台线程（done 信号已发但 run 尚未返回的微小窗口）
        for w in list(_app_threads):
            if w.isRunning():
                w.wait(2000)
        self.settings.setValue("proxy_addr", self.proxy_edit.text().strip())
        # 退出前先重载外部修改过的主题（以磁盘为准），避免用旧内存覆盖外部改动
        self.conv_manager.reload_changed_topics()
        for topic in self.conv_manager.list_topics():
            self.conv_manager.save_topic(topic)
        # 显式释放模型，避免退出时 llama.cpp Metal 后端析构顺序问题导致崩溃
        if self.llm is not None:
            try:
                self.llm.close()
            except Exception:
                pass
            self.llm = None
        # 移除托盘图标（Win32 实现走 NIM_DELETE，Qt 实现走 hide）
        if self.tray is not None:
            try:
                if hasattr(self.tray, "close"):
                    self.tray.close()
                else:
                    self.tray.hide()
            except Exception:
                pass
        event.accept()


def _quit_cleanup():
    """应用退出前的终极收尾：取消下载、等待所有后台线程"""
    for w in list(_install_workers):
        w.cancel_event.set()
        w.wait(3000)
    for w in list(_app_threads):
        if w.isRunning():
            w.wait(2000)
    web_search._close_browsers()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("LiW-BoX")
    app.setApplicationVersion(config.APP_VERSION)
    app.setStyleSheet(DARK_QSS)
    app.setWindowIcon(_app_icon())
    app.aboutToQuit.connect(_quit_cleanup)
    # 单实例守卫：已有实例在运行时，唤起其窗口并退出本进程
    if ENABLE_TRAY and _try_notify_existing_instance():
        return
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
