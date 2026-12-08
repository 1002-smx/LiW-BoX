"""
main.py — LiW-BoX CLI 入口（llama.cpp 版本）

模块划分：
    config.py        配置常量、模型发现、设备检测、模型行为配置
    llm_utils.py     提示词、AI 搜索决策、搜索词生成、流式输出、模型加载
    conversation.py  对话管理器（主题与持久化）
    web_search.py    联网检索（多引擎）
    file_utils.py    文件导入与解析
    pipeline.py      问答管线（CLI 与 GUI 共用的唯一实现；web_stage.py/stream.py 为阶段模块）
"""
import warnings
import sys
import os
import subprocess
import time
from unittest.mock import MagicMock

import config
from config import (
    HISTORY_DIR,
    cfg_desc,
    cfg_display,
    check_actual_device,
    discover_model_path,
)
from llm_utils import time_now, load_llama_model, resolve_and_apply_profile
from conversation import ConversationManager, ensure_active_topic
from pipeline import run_turn
import i18n
import file_utils
from file_utils import resolve_file_arg

# 创建一个假的 transformers_stream_generator 模块来避免导入错误
sys.modules['transformers_stream_generator'] = MagicMock()
sys.modules['transformers_stream_generator'].init_stream_support = MagicMock()

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", category=FutureWarning)

# 程序标题
print("=" * 60, f"LiW-BoX v{config.APP_VERSION}", "=" * 60)

# ==================== 模型发现与加载 ====================
# 解析启动参数：python main.py --config 配置文件
_cli_args = {"config": None, "lang": None, "engine": None}
if "--config" in sys.argv:
    _i = sys.argv.index("--config")
    if _i + 1 < len(sys.argv):
        _cli_args["config"] = sys.argv[_i + 1]
if "--lang" in sys.argv:
    _i = sys.argv.index("--lang")
    if _i + 1 < len(sys.argv):
        _cli_args["lang"] = sys.argv[_i + 1]
if "--engine" in sys.argv:
    _i = sys.argv.index("--engine")
    if _i + 1 < len(sys.argv):
        _cli_args["engine"] = sys.argv[_i + 1]
if "--proxy" in sys.argv:
    _i = sys.argv.index("--proxy")
    if _i + 1 < len(sys.argv):
        _proxy_arg = sys.argv[_i + 1]
        if _proxy_arg == "off":
            _ws.apply_proxy("off")
        else:
            _ws.apply_proxy(_proxy_arg, save=True)

# ==================== 搜索后端（--engine > 记忆 > 自动） ====================
import web_search as _ws
import model_installer
if _cli_args["engine"] and _ws.set_search_mode(_cli_args["engine"]):
    pass
else:
    _saved_mode = _ws.load_saved_mode()
    if _saved_mode:
        _ws.set_search_mode(_saved_mode)

# ==================== 语言选择（程序开始时） ====================
if _cli_args["lang"]:
    # 显式指定 --lang：跳过菜单
    i18n.load_language(_cli_args["lang"])
    print(i18n.t("cli.lang_using_arg", name=i18n.lang_name()))
else:
    saved_lang = i18n.load_saved_language()
    if saved_lang:
        # 有记忆：直接使用，并打印提示（否则用户会懵）
        i18n.load_language(saved_lang)
        print(i18n.t("cli.lang_using_saved", name=i18n.lang_name()))
    else:
        # 首次运行：交互式选择语言（列表由 locales/ 目录动态生成）
        print("=" * 40)
        print("Select language / 选择界面语言 / 表示言語を選択:")
        langs = list(i18n.lang_names().items())
        default_idx = 1
        for i, (code, _name) in enumerate(langs, 1):
            print(f"  {i}. {i18n.lang_names()[code]}")
            if code == i18n.DEFAULT_LANG:
                default_idx = i
        choice = input(i18n.t("cli.lang_menu_prompt", n=len(langs), d=default_idx)).strip()
        code = None
        if choice.isdigit() and 1 <= int(choice) <= len(langs):
            code = langs[int(choice) - 1][0]
        elif choice in i18n.AVAILABLE_LANGS:
            code = choice
        if code is None:
            code = i18n.DEFAULT_LANG
        i18n.load_language(code)
        i18n.save_language(code)

# 创建历史记录目录
os.makedirs(HISTORY_DIR, exist_ok=True)

# 尝试导入 llama_cpp
try:
    from llama_cpp import Llama
except ImportError:
    print(i18n.t("cli.llama_missing"))
    print(i18n.t("cli.llama_install"))
    print(i18n.t("cli.llama_gpu"))
    sys.exit(1)

def _select_and_load_model():
    """交互式选择并加载模型（启动与 /load 共用）；成功返回 llm，失败返回 None"""
    global MODEL_PATH
    MODEL_PATH = discover_model_path()
    _cfg, _src = resolve_and_apply_profile(MODEL_PATH, _cli_args["config"])
    print(i18n.t("cli.model_cfg_line",
                 name=cfg_display(config.MODEL_PROFILE["config_file"], config.MODEL_PROFILE['name']),
                 source=_src))
    print(i18n.t("cli.model_loading", path=MODEL_PATH))
    try:
        if sys.platform == "darwin":
            print(i18n.t("cli.metal_try"))
        new_llm = load_llama_model(MODEL_PATH)
        config.DEVICE = check_actual_device()
        print(i18n.t("cli.model_loaded"))
        print(i18n.t("cli.device", device=config.DEVICE))
        print(i18n.t("cli.ctx_line", n=new_llm.n_ctx()))
        return new_llm
    except Exception as e:
        print(i18n.t("cli.model_failed", e=e))
        return None


def _reload_current_model():
    """按当前已选模型重新加载（/ctx 修改后立即生效，不重新询问模型选择）。

    成功返回新的 llm，失败返回 None（旧模型已释放）。
    """
    _cfg, _src = resolve_and_apply_profile(MODEL_PATH, _cli_args["config"])
    print(i18n.t("cli.model_cfg_line",
                 name=cfg_display(config.MODEL_PROFILE["config_file"], config.MODEL_PROFILE['name']),
                 source=_src))
    try:
        new_llm = load_llama_model(MODEL_PATH)
        config.DEVICE = check_actual_device()
        print(i18n.t("cli.model_loaded"))
        print(i18n.t("cli.device", device=config.DEVICE))
        print(i18n.t("cli.ctx_line", n=new_llm.n_ctx()))
        return new_llm
    except Exception as e:
        print(i18n.t("cli.model_failed", e=e))
        return None


llm = _select_and_load_model()
if llm is None:
    print(i18n.t("cli.model_failed_hints"))
    sys.exit(1)



def show_help():
    """显示帮助信息"""
    t = i18n.t
    print("=" * 60)
    print(t("cli.help_title"))
    print("  /help           - " + t("cli.help_help"))
    print("  /topics         - " + t("cli.help_topics"))
    print("  " + t("cli.help_cmd_create").ljust(20) + " - " + t("cli.help_create"))
    print("  " + t("cli.help_cmd_switch").ljust(20) + " - " + t("cli.help_switch"))
    print("  " + t("cli.help_cmd_delete").ljust(20) + " - " + t("cli.help_delete"))
    print("  /history        - " + t("cli.help_history"))
    print("  /clear          - " + t("cli.help_clear"))
    print("  /times          - " + t("cli.help_times"))
    print("  /web on|off     - " + t("cli.help_web"))
    print("  " + t("cli.help_cmd_search").ljust(20) + " - " + t("cli.help_search"))
    print("  " + t("cli.help_cmd_model").ljust(20) + " - " + t("cli.help_model"))
    print("  " + t("cli.help_cmd_file").ljust(20) + " - " + t("cli.help_file"))
    print("  " + t("cli.help_cmd_lang").ljust(20) + " - " + t("cli.help_lang"))
    print("  " + t("cli.help_cmd_engine").ljust(20) + " - " + t("cli.help_engine"))
    print("  " + t("cli.help_cmd_proxy").ljust(20) + " - " + t("cli.help_proxy"))
    print("  " + t("cli.help_cmd_think").ljust(20) + " - " + t("cli.help_think"))
    print("  " + t("cli.help_cmd_load").ljust(20) + " - " + t("cli.help_load"))
    print("  " + t("cli.help_cmd_unload").ljust(20) + " - " + t("cli.help_unload"))
    print("  " + t("cli.help_cmd_ctx").ljust(20) + " - " + t("cli.help_ctx"))
    print("  " + t("cli.help_cmd_tavily").ljust(20) + " - " + t("cli.help_tavily"))
    print("  " + t("cli.help_cmd_install").ljust(20) + " - " + t("cli.help_install"))
    print("  " + t("cli.install_vram_hint"))
    print("  /quit           - " + t("cli.help_quit"))
    print(" " + t("cli.help_chat"))
    print("=" * 60)


def print_topic_list(conv_manager):
    """打印已保存的主题列表"""
    topics = conv_manager.list_topics()
    if topics:
        print(i18n.t("cli.topics_saved"))
        for i, topic in enumerate(topics, 1):
            marker = i18n.t("common.current_marker") if topic == conv_manager.current_topic else ""
            print(f"  {i}. {topic}{marker}")
    else:
        print(i18n.t("cli.topics_none"))


def main():
    global llm
    """主函数"""
    conv_manager = ConversationManager()
    current_files = []  # 已导入的文件列表（/file 加载，可多个）
    show_help()

    print("-" * 50)
    print_topic_list(conv_manager)
    print("-" * 50)

    print(i18n.t("cli.topic_current", topic=conv_manager.current_topic or i18n.t("common.none")))
    print(i18n.t("cli.backend", device=config.DEVICE))
    print(i18n.t("cli.web_on") if config.WEB_ENABLED else i18n.t("cli.web_off"))
    print(i18n.t("cli.engine_status", mode=_ws.search_mode_display()))
    if _ws.get_proxy_status():
        print(i18n.t("cli.proxy_status_line", addr=_ws.get_proxy_status()))
    print(i18n.t("cli.think_on") if config.THINK_ENABLED else i18n.t("cli.think_off"))
    if _ws.get_tavily_key():
        print(i18n.t("cli.tavily_status_line"))

    while True:
        try:
            # 每轮输入前与历史目录双向同步：
            # 外部导入/删除的主题即时可见；被外部修改的主题以磁盘为准重载
            conv_manager.sync_topics_with_disk()
            conv_manager.reload_changed_topics()

            user_input = input(i18n.t("cli.input_prompt")).strip()

            if not user_input:
                continue

            # 处理命令
            force_web = False  # 本次提问是否强制联网（/search）
            if user_input.startswith('/'):
                parts = user_input.split(maxsplit=1)
                cmd = parts[0].lower()
                arg = parts[1] if len(parts) > 1 else ""
                handled = True  # 默认命令已处理完，直接进入下一轮

                if cmd == '/quit' or cmd == '/exit':
                    print(i18n.t("cli.quit_saving"))
                    for topic in conv_manager.list_topics():
                        conv_manager.save_topic(topic)
                    print(i18n.t("cli.quit_ok"))
                    return

                elif cmd == '/help':
                    show_help()

                elif cmd == '/topics':
                    print_topic_list(conv_manager)

                elif cmd == '/create':
                    if not arg:
                        print(i18n.t("cli.create_usage"))
                    else:
                        conv_manager.create_topic(arg)

                elif cmd == '/switch':
                    if not arg:
                        print(i18n.t("cli.switch_usage"))
                    else:
                        conv_manager.switch_topic(arg)

                elif cmd == '/delete':
                    if not arg:
                        print(i18n.t("cli.delete_usage"))
                    else:
                        if arg == conv_manager.current_topic:
                            print(i18n.t("cli.delete_current"))
                        else:
                            conv_manager.delete_topic(arg)

                elif cmd == '/history':
                    conv_manager.display_conversation()

                elif cmd == '/clear':
                    subprocess.run('cls' if os.name == 'nt' else 'clear', shell=True)
                    print(i18n.t("cli.clear_ok"))

                elif cmd == '/times':
                    print(i18n.t("cli.times_now", time=time_now()))

                elif cmd == '/web':
                    if arg.lower() in ("on", "off"):
                        config.WEB_ENABLED = arg.lower() == "on"
                        print(i18n.t("cli.web_toggle_on") if config.WEB_ENABLED else i18n.t("cli.web_toggle_off"))
                    else:
                        print(i18n.t("cli.web_status", status=i18n.t("cli.web_toggle_on") if config.WEB_ENABLED else i18n.t("cli.web_toggle_off")))
                        print(i18n.t("cli.web_usage"))

                elif cmd == '/search':
                    if not arg:
                        print(i18n.t("cli.search_usage"))
                    else:
                        # 把问题交给下面的对话流程处理，并强制联网
                        user_input = arg
                        force_web = True
                        handled = False

                elif cmd == '/unload':
                    if llm is not None:
                        try:
                            llm.close()
                        except Exception:
                            pass
                        llm = None
                        print(i18n.t("cli.unload_ok"))
                    else:
                        print(i18n.t("cli.unload_none"))

                elif cmd == '/ctx':
                    if not arg:
                        print(i18n.t("cli.ctx_current", n=config.get_context_size()))
                        if llm is not None:
                            print(i18n.t("cli.ctx_line", n=llm.n_ctx()))
                        print(i18n.t("cli.ctx_usage"))
                    else:
                        try:
                            new_ctx = int(arg.strip())
                        except ValueError:
                            new_ctx = 0
                        if not (256 <= new_ctx <= 131072):
                            print(i18n.t("cli.ctx_invalid", arg=arg))
                            print(i18n.t("cli.ctx_usage"))
                        else:
                            config.set_context_size(new_ctx)
                            if llm is None:
                                print(i18n.t("cli.ctx_need_load", n=new_ctx))
                            else:
                                print(i18n.t("cli.ctx_saving", n=new_ctx))
                                if llm is not None:
                                    try:
                                        llm.close()
                                    except Exception:
                                        pass
                                    llm = None
                                reloaded = _reload_current_model()
                                if reloaded is None:
                                    print(i18n.t("cli.model_failed_hints"))
                                else:
                                    llm = reloaded

                elif cmd == '/load':
                    if llm is not None:
                        try:
                            llm.close()
                        except Exception:
                            pass
                        llm = None
                    new_llm = _select_and_load_model()
                    if new_llm is None:
                        print(i18n.t("cli.model_failed_hints"))
                    else:
                        llm = new_llm

                elif cmd == '/model':
                    if not arg:
                        # 显示当前配置与可用配置列表
                        print(i18n.t("cli.model_current",
                                     name=cfg_display(config.MODEL_PROFILE["config_file"], config.MODEL_PROFILE['name']),
                                     file=config.MODEL_PROFILE['config_file'] or i18n.t("cf.src_builtin")))
                        remembered = config.load_model_memory().get(os.path.basename(MODEL_PATH))
                        if remembered:
                            print(i18n.t("cli.model_remembered", file=remembered))
                        model_configs = config.list_model_configs()
                        if model_configs:
                            print(i18n.t("cli.model_available"))
                            for i, (fn, name, desc) in enumerate(model_configs, 1):
                                marker = i18n.t("common.current_marker") if fn == config.MODEL_PROFILE["config_file"] else ""
                                disp = cfg_display(fn, name) + "（" + fn + "）"
                                print(i18n.t("cli.model_entry", i=i, name=disp, marker=marker))
                                if desc:
                                    print(f"     {cfg_desc(fn, desc)}")
                            print(i18n.t("cli.model_switch_hint"))
                        else:
                            print(i18n.t("cli.model_dir_empty"))
                    elif arg.strip() == "forget":
                        if config.forget_model_config(MODEL_PATH):
                            print(i18n.t("cli.model_forgot", name=os.path.basename(MODEL_PATH)))
                            # 立即回退到自动匹配
                            fb_cfg, fb_src = resolve_and_apply_profile(MODEL_PATH)
                            print(i18n.t("cli.model_current_cfg", name=cfg_display(fb_cfg.get("_file", ""), fb_cfg['name']), source=fb_src))
                        else:
                            print(i18n.t("cli.model_no_memory"))
                    else:
                        result = config.switch_model_config(arg)
                        if result:
                            switched_cfg, src = result
                            # 记住选择，下次启动该模型时自动使用
                            config.remember_model_config(MODEL_PATH, switched_cfg.get("_file", ""))
                            print(i18n.t("cli.model_switched", name=cfg_display(switched_cfg.get("_file", ""), switched_cfg['name']), source=src))
                            print(i18n.t("cli.model_switched_remembered"))
                            if switched_cfg['thinking'].get('enabled'):
                                print(i18n.t("cli.model_think_inject", suffix=switched_cfg['thinking'].get('no_think_suffix', '')))
                            else:
                                print(i18n.t("cli.model_think_none"))
                        else:
                            print(i18n.t("cli.model_not_found", arg=arg))
                            print(i18n.t("cli.model_not_found_hint"))

                elif cmd == '/file':
                    if not arg:
                        # 显示当前已加载文件列表
                        if current_files:
                            print(i18n.t("cli.files_loaded", n=len(current_files)))
                            for i, fobj in enumerate(current_files, 1):
                                print(i18n.t("cli.files_entry", i=i, name=fobj['name'],
                                             size=fobj['size'],
                                             truncated=i18n.t("cli.files_truncated") if fobj['truncated'] else ""))
                            print(i18n.t("cli.files_hint"))
                        else:
                            print(i18n.t("cli.files_none"))
                            print(i18n.t("cli.files_support"))
                    elif arg.strip().lower() in ("clear", "unload", "卸载"):
                        # 取消导入：全部卸载
                        if current_files:
                            print(i18n.t("cli.files_cleared", n=len(current_files)))
                            current_files = []
                        else:
                            print(i18n.t("cli.files_none_loaded"))
                    elif arg.strip().lower().split(maxsplit=1)[0] in ("remove", "移除"):
                        # 移除单个文件：/file remove 序号 或 /file remove 文件名
                        rm_parts = arg.strip().split(maxsplit=1)
                        rm_target = rm_parts[1].strip() if len(rm_parts) > 1 else ""
                        if not rm_target:
                            print(i18n.t("cli.files_remove_usage"))
                        elif rm_target.isdigit():
                            idx = int(rm_target) - 1
                            if 0 <= idx < len(current_files):
                                removed = current_files.pop(idx)
                                print(i18n.t("cli.files_removed", name=removed['name']))
                            else:
                                print(i18n.t("cli.files_bad_index", n=len(current_files)))
                        else:
                            for i, fobj in enumerate(current_files):
                                if fobj["name"] == rm_target:
                                    removed = current_files.pop(i)
                                    print(i18n.t("cli.files_removed", name=removed['name']))
                                    break
                            else:
                                print(i18n.t("cli.files_not_found", target=rm_target))
                    else:
                        # /file 路径 [问题]：路径可带引号/含空格
                        file_path, question_part = resolve_file_arg(arg)
                        if not file_path:
                            print(i18n.t("cli.file_usage"))
                            continue
                        result, status = file_utils.add_file_to_list(current_files, file_path)
                        if status in ("error", "full", "budget"):
                            print(f"❌ {result['error']}")
                        else:
                            truncated = i18n.t("cli.files_truncated") if result['truncated'] else ""
                            if status == "replaced":
                                print(i18n.t("cli.file_reloaded", name=result['name'], size=result['size']))
                            else:
                                print(i18n.t("cli.file_loaded", name=result['name'], size=result['size'],
                                             truncated=truncated, n=len(current_files)))
                            first_line = result["text"].splitlines()[0][:60] if result["text"] else ""
                            print(i18n.t("cli.file_preview", line=first_line))
                            if question_part:
                                # 一步到位：加载文件并立即提问
                                user_input = question_part
                                force_web = False
                                handled = False
                            else:
                                print(i18n.t("cli.file_ready"))

                elif cmd == '/proxy':
                    if not arg:
                        cur = _ws.get_proxy_status()
                        if cur:
                            print(i18n.t("cli.proxy_status_active", addr=cur))
                        else:
                            print(i18n.t("cli.proxy_status_off"))
                        print(i18n.t("cli.proxy_usage"))
                    elif arg.strip().lower() == "off":
                        _ws.apply_proxy("off")
                        print(i18n.t("cli.proxy_off"))
                    elif arg.strip().lower() == "on":
                        addr = _ws.apply_proxy("on", save=True)
                        if addr:
                            print(i18n.t("cli.proxy_on", addr=addr))
                        else:
                            print(i18n.t("cli.proxy_none"))
                    else:
                        target = arg if arg.startswith("http") else f"http://{arg}"
                        if _ws._proxy_works(target):
                            _ws.apply_proxy(target, save=True)
                            print(i18n.t("cli.proxy_on", addr=_ws.get_proxy_status() or target))
                        else:
                            print(i18n.t("cli.proxy_bad", addr=target))

                elif cmd == '/tavily':
                    if not arg:
                        key = _ws.get_tavily_key()
                        if key:
                            shown = key if len(key) <= 12 else key[:8] + "…" + key[-4:]
                            print(i18n.t("cli.tavily_status", key=shown))
                        else:
                            print(i18n.t("cli.tavily_none"))
                        print(i18n.t("cli.tavily_usage"))
                    elif arg.strip().lower() == "off":
                        _ws.clear_tavily_key()
                        print(i18n.t("cli.tavily_cleared"))
                    else:
                        key = arg.strip()
                        print(i18n.t("cli.tavily_validating"))
                        _ws.set_tavily_key(key, save=False)
                        ok = False
                        try:
                            res = _ws.search_tavily("test", max_results=1)
                            ok = bool(res)
                        except Exception:
                            ok = False
                        if ok:
                            _ws.set_tavily_key(key, save=True)
                            print(i18n.t("cli.tavily_set_ok"))
                        else:
                            _ws.clear_tavily_key()
                            print(i18n.t("cli.tavily_invalid"))

                elif cmd == '/install':
                    if not arg:
                        print(i18n.t("cli.install_title"))
                        for i, p in enumerate(model_installer.MODEL_PRESETS, 1):
                            print(i18n.t("cli.install_line", n=i, name=p["name"],
                                         size=p["size_gb"], vram=p["vram_gb"], license=p["license"]))
                        print(i18n.t("cli.install_usage"))
                        print(i18n.t("cli.install_vram_hint"))
                    else:
                        parts = arg.split()
                        num = parts[0]
                        source = parts[1] if len(parts) > 1 else None
                        if not num.isdigit() or not (1 <= int(num) <= len(model_installer.MODEL_PRESETS)):
                            print(i18n.t("cli.install_no_such"))
                        else:
                            preset = model_installer.MODEL_PRESETS[int(num) - 1]
                            if source is None:
                                # 中文界面默认国内源，其他语言默认海外源
                                source = "modelscope" if i18n.current_lang() == "zh_CN" else "huggingface"
                            if source not in preset["sources"]:
                                print(i18n.t("cli.install_no_source", src=source))
                                source = next(iter(preset["sources"]))
                            print(i18n.t("cli.install_start", name=preset["name"],
                                         src=model_installer.SOURCES[source]["name"]))

                            def _install_progress(dl, total, speed):
                                if total:
                                    pct = dl / total * 100
                                    print("\r" + i18n.t("cli.install_progress",
                                          dl=model_installer.format_mb(dl),
                                          total=model_installer.format_mb(total),
                                          pct=round(pct, 1),
                                          speed=model_installer.format_mb(speed)), end='', flush=True)
                                else:
                                    print("\r" + i18n.t("cli.install_progress_nototal",
                                          dl=model_installer.format_mb(dl),
                                          speed=model_installer.format_mb(speed)), end='', flush=True)

                            try:
                                path = model_installer.download_model(
                                    preset["id"], source, progress_cb=_install_progress)
                            except KeyboardInterrupt:
                                print()
                                print(i18n.t("cli.install_cancel"))
                            except Exception as e:
                                print()
                                print(i18n.t("cli.install_fail", err=str(e)[:120]))
                            else:
                                print()
                                cfg = model_installer.remember_preset_config(
                                    preset["id"], os.path.basename(path))
                                print(i18n.t("cli.install_done", path=path))
                                if cfg:
                                    print(i18n.t("cli.install_memory_hint", cfg=cfg))

                elif cmd == '/think':
                    if not arg:
                        st = i18n.t("cli.think_toggle_on") if config.THINK_ENABLED else i18n.t("cli.think_toggle_off")
                        print(i18n.t("cli.think_status", status=st))
                        print(i18n.t("cli.think_usage"))
                    elif arg.lower() in ("on", "off"):
                        config.THINK_ENABLED = arg.lower() == "on"
                        print(i18n.t("cli.think_toggle_on") if config.THINK_ENABLED else i18n.t("cli.think_toggle_off"))
                    else:
                        print(i18n.t("cli.think_usage"))

                elif cmd == '/engine':
                    if not arg:
                        print(i18n.t("cli.engine_usage"))
                        print(i18n.t("cli.engine_status", mode=_ws.search_mode_display()))
                    elif _ws.set_search_mode(arg):
                        _ws.save_mode(arg)
                        print(i18n.t("cli.engine_switched", mode=_ws.search_mode_display()))
                    else:
                        print(i18n.t("cli.engine_usage"))

                elif cmd == '/lang':
                    if not arg:
                        print(i18n.t("cli.lang_usage", langs=" | ".join(i18n.AVAILABLE_LANGS)))
                    elif i18n.load_language(arg):
                        i18n.save_language(arg)
                        print(i18n.t("cli.lang_switched", name=i18n.lang_name()))
                    else:
                        print(i18n.t("cli.lang_not_found", lang=arg,
                                     langs=" | ".join(i18n.AVAILABLE_LANGS)))

                else:
                    print(i18n.t("cli.cmd_unknown", cmd=cmd))

                if handled:
                    continue

            # 正常对话
            if user_input.lower() == 'quit':
                print(i18n.t("cli.quit_hint"))
                continue

            # 确保有一个激活的主题（CLI 与 GUI 共用）
            ensure_active_topic(conv_manager)

            # ==================== 问答管线（与 GUI 共用 pipeline.run_turn） ====================
            def _cli_progress(msg):
                print(msg)

            def _cli_search(phase, payload):
                if phase == "start":
                    queries = payload
                    print(i18n.t("cli.search_start",
                                 queries=" | ".join(queries) if queries else user_input))
                elif phase == "done":
                    results, _elapsed = payload
                    for r in results[:3]:
                        kind = r.get("content_kind", "")
                        tag = i18n.t(f"cli.result_{kind}") if kind in ("body", "snippet", "none") else ""
                        print(f"     - {r['title'][:36]}  {r['url'][:52]}{tag}")

            _cli_state = {"think_shown": False, "ai_shown": False, "nl_done": False,
                          "ws_buf": "", "think_ws_buf": ""}

            def _cli_think(text):
                if not _cli_state["think_shown"]:
                    print(i18n.t("cli.think_prefix"), end='', flush=True)
                    _cli_state["think_shown"] = True
                # 纯空白缓冲：模型尾随换行不刷屏，等有内容再一起打
                if text.strip():
                    if _cli_state["think_ws_buf"]:
                        print(_cli_state["think_ws_buf"], end='', flush=True)
                        _cli_state["think_ws_buf"] = ""
                    print(text, end='', flush=True)
                else:
                    _cli_state["think_ws_buf"] += text

            def _cli_chunk(text):
                if _cli_state["think_shown"] and not _cli_state["nl_done"]:
                    _cli_state["think_ws_buf"] = ""  # 思考结束，丢弃其尾随空白
                    print()
                    _cli_state["nl_done"] = True
                if not _cli_state["ai_shown"]:
                    print("AI: ", end='', flush=True)
                    _cli_state["ai_shown"] = True
                if text.strip():
                    if _cli_state["ws_buf"]:
                        print(_cli_state["ws_buf"], end='', flush=True)
                        _cli_state["ws_buf"] = ""
                    print(text, end='', flush=True)
                else:
                    # 纯空白先缓冲：避免模型尾随换行在答案下方堆出大片空行
                    _cli_state["ws_buf"] += text
                time.sleep(0.01)

            if llm is None:
                print(i18n.t("cli.need_model"))
                continue
            generated_text, web_results = run_turn(
                llm, conv_manager, user_input,
                web_enabled=config.WEB_ENABLED,
                force_web=force_web,
                current_files=current_files,
                progress=_cli_progress,
                chunk_cb=_cli_chunk,
                search_cb=_cli_search,
                think_cb=_cli_think,
            )
            if generated_text:
                print()

            # 打印参考来源（由程序直接输出，避免模型逐字生成长链接导致过慢）
            if generated_text and web_results:
                print()
                print(i18n.t("cli.sources_title"))
                for i, r in enumerate(web_results, 1):
                    print(f"  {i}. [{_ws.engine_display_name(r.get('engine', ''))}] {r['title']}")
                    print(f"     {r['url']}")

            print("-" * 50)

        except KeyboardInterrupt:
            print("\n" + i18n.t("cli.quit_interrupt"))
            for topic in conv_manager.list_topics():
                conv_manager.save_topic(topic)
            print(i18n.t("cli.quit_interrupt_ok"))
            return
        except Exception as E:
            print(i18n.t("cli.error_occurred", e=E))
            import traceback
            traceback.print_exc()
            print(i18n.t("cli.error_retry"))


if __name__ == "__main__":
    main()
