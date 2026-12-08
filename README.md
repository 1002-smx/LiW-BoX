# LiW-BoX v1.5.2

[English](README.en.md) | [日本語](README.ja.md)

一个跑在你电脑上的本地 AI 聊天工具。模型就放在本机（llama.cpp + GGUF），不联网也能聊；聊到需要实时信息的时候，AI 会自己判断要不要上网搜、自己写搜索词，搜完把资料和出处一起给你。另外支持把文件丢进去让它分析（txt、代码、Word、PDF、Excel 都行）。

有命令行和图形界面两个版本，共用同一套内核、同一份聊天记录，爱用哪个用哪个。

---

## 功能

- **本地聊天**：多主题对话，历史自动存成 JSON，随时切回来接着聊
- **硬件加速**：macOS 走 Metal；Windows 支持 CUDA 编译版 llama-cpp-python（自带 CUDA 运行库，目标机器无需安装 CUDA Toolkit）
- **可调上下文**：默认 40960（Qwen3-8B 原生上限），GUI 下拉 / CLI `/ctx` 随时改，设置存 `app_config.json`；GPU 下自动启用闪存注意力 + q8 KV 量化，长上下文显存无压力
- **联网搜索**（联网总开关默认开）：
  - AI 自己判断这个问题需不需要搜（历史题、数学题、写诗就不搜，新闻、天气、行情就搜）
  - 搜索词也是 AI 生成的，不是拿你原话直接去搜
  - 多引擎自动兜底：国内链（360 → 搜狗 → Bing → 百度）、国际链（Tavily → DuckDuckGo → SearXNG → Bing 国际），`/engine` 切换 auto / china / global / tavily 四种模式
  - 搜索结果默认最多 10 条、优先抓前 3 条正文；JS 渲染页用内置浏览器兜底，来源列表标注「已抓取正文 / 仅摘要」
  - 回答里标注【资料1】【资料2】，出处列表由程序打印，链接不会编
- **无头浏览器自动下载**：首次遇到 JS 渲染页面时自动下载 Chrome for Testing（国内 npmmirror 镜像优先、Google 官方兜底，约 340MB），存到 `browsers/`；也可手动解压放入
- **文件分析**：支持多文件、拖拽导入、路径带空格带引号都没问题
- **深度思考**：`/think on|off` 开关，开启后展示 AI 的思考过程（💭 流式显示），GUI 有勾选框。思考型模型（R1/QwQ）的思考输出在关闭时自动整块过滤（并注入"直接输出答案"指令），Qwen3 原生 `/no_think` 真不思考
- **数学公式**：回答中的 LaTeX 公式（`$...$`、`$$...$$`、`\(...\)`、`\[...\]`）渲染为图片；mathtext 不支持的语法自动净化或回退显示文本
- **模型行为配置**：不同模型（Qwen3 / DeepSeek-R1 / Llama 等）对"思考开关"的处理不一样，通过 `model_configs/` 里的 JSON 配置，换模型不用改代码；用 `/model` 选过一次的配置会记住，下次自动用
- **模型一键安装**：`/install` 或 GUI「安装模型…」，HuggingFace / 国内镜像 / ModelScope 三源，断点续传，装完自动记住配置档案
- **代理支持**：`/proxy` 或 GUI 勾选，自动检测本地代理端口（如 Clash 7897），国际引擎与海外网页抓取走代理，国内站自动直连
- **Tavily 增强（可选）**：`/tavily key` 或 GUI 输入框，官方搜索 API，国际搜索质量最好
- **系统托盘（全平台）**：GUI 外观区可开关「关闭窗口时最小化到系统托盘」；关闭按钮 → 藏进托盘后台运行，单击/双击图标恢复窗口，右键菜单显示/退出；再次启动软件会唤起已隐藏窗口（单实例守卫）。Windows 用 Win32 原生实现，macOS/Linux 用 Qt 原生托盘
- **GUI 版**：按钮 + 下拉框 + 拖拽，流式显示回答，生成期间锁死主题操作防止回答串主题

## 环境要求

- Python 3.10+（开发环境 3.14，更低版本没试过）
- 系统无所谓：macOS / Windows / Linux 都能跑。GPU 加速方面 Mac 走 Metal，Windows 走 CUDA（需 NVIDIA 显卡 + 驱动），其他情况退回 CPU
- 内存看模型：8B 的 Q5 量化版 16G 内存够用，模型越大吃得越多
- 联网搜索用的是国内能直连的引擎，海外网络环境下部分引擎可能不通，不影响聊天本身

## 安装

软件本体与运行环境分离分发：**软件本体所有平台通用（几 MB），运行环境按设备下载**，解压后拖进软件目录即可。模型不随软件附带，启动后在模型商店按需下载。

### Windows（推荐：便携版）

1. 下载 **LiW-BoX 软件本体** zip，解压到任意目录
2. 按显卡下载对应的 **Runtime 包**，解压后把其中的 `Runtime` 文件夹放进软件目录：
   - NVIDIA RTX 50 系显卡 → `Runtime-Windows-CUDA`（GPU 加速）
   - 其他 / 无 NVIDIA 显卡 → `Runtime-Windows-CPU`
3. 双击 `liwbox.exe` 启动 GUI；加 `--no-gui` 参数启动命令行版
4. 首次使用打开「模型商店」（GUI 按钮 / CLI `/install`）下载模型——对照条目上的「建议显存」与自己的显存选择（查看显存：任务管理器 → 性能 → GPU → 专用 GPU 内存）

> CUDA 运行库已内置于 Runtime 包：**只需 NVIDIA 显卡驱动**（自动更新即可），无需安装 CUDA Toolkit。

### macOS / Linux（源码运行）

```bash
# 1. 建虚拟环境
python3 -m venv .venv
source .venv/bin/activate

# 2. 装依赖（GUI 完整版 / CLI 精简版二选一）
pip install -r requirements.txt           # GUI + CLI
pip install -r requirements-cli.txt       # 仅 CLI

# 3. 把 GGUF 模型放进 models/ 目录（或用软件内模型商店下载）

# 4. 启动
python gui_main.py    # GUI
python main.py        # CLI
```

> macOS（Apple Silicon）自动启用 Metal 加速；如需手动编译：
> `CMAKE_ARGS="-DGGML_METAL=ON" pip install llama-cpp-python`
> 装不上也没关系，程序会自动退回 CPU（慢一点）。
>
> Windows 从源码运行时，CUDA 版需要自行编译 llama-cpp-python 并放置
> cudart/cublas/cublasLt 运行库 DLL（PyPI 轮子只有 CPU 版）——建议直接使用便携版 Runtime 包。

## 使用

### 命令行版

```bash
python main.py
```

启动后按提示选模型（只有一个 gguf 时会自动选），然后直接打字聊天。命令列表：

| 命令 | 作用 |
|---|---|
| `/help` | 帮助 |
| `/topics` `/create 名称` `/switch 名称` `/delete 名称` | 主题管理 |
| `/history` | 看当前主题的聊天记录 |
| `/web on` `/web off` | 联网总开关。关掉后 AI 想搜也搜不了，会老实告诉你 |
| `/search 问题` | 强制联网搜一次再回答 |
| `/ctx` `/ctx 长度` | 查看/调整上下文长度（256~131072），修改后自动重载模型 |
| `/model` `/model 配置名` `/model forget` | 查看/切换/清除记忆的模型行为配置 |
| `/install` `/install 序号 [源]` | 模型一键安装。源：`huggingface`（海外）/ `hf-mirror`（国内镜像）/ `modelscope`（魔搭）。断点续传，装完自动进模型列表 |
| `/tavily` `/tavily key` `/tavily off` | Tavily 搜索 key 管理（tavily.com 免费注册，国际搜索增强，可选） |
| `/file 路径` `/file 路径 问题` | 导入文件；带问题则导入后直接问 |
| `/file remove 序号` `/file clear` | 移除单个 / 全部卸载 |
| `/times` `/clear` `/quit` | 时间 / 清屏 / 退出（`/exit` 也行） |

GUI 每 3 秒自动检测模型/配置文件/聊天主题的**新增与删除**（无需重启）；CLI 每轮输入前同步聊天主题，外部导入/删除的记录即时可见。

### GUI 版

```bash
.venv/bin/python gui_main.py
```

左侧选模型、选行为配置、选上下文长度，点"加载模型"（要等一会儿，模型不小）。之后：

- 聊天区直接输入，Enter 发送，Shift+Enter 换行
- 联网总开关和"本次强制联网"是勾选框
- 文件可以点"导入"选，也可以直接把文件拖进窗口
- 主题在左下角列表管理
- 外观区可开关"关闭窗口时最小化到系统托盘"

## 模型配置（model_configs/）

`model_configs/` 里每个 JSON 定义一个模型系列的行为：

- `match_keywords`：按模型文件名匹配（比如含 "qwen3" 就用 qwen3.json）
- `thinking.enabled / no_think_suffix`：要不要给消息追加思考抑制指令（Qwen3 认 `/no_think`；R1 不认，配置的是自然语言"直接输出答案"指令）
- `thinking.filter_think_tags`：要不要过滤输出里的 `<think>` 标签（R1/QwQ 必须开）
- `decision / search_queries`：AI 做"要不要搜"和"写搜索词"两个内部调用时的参数（R1 判定要留够 token，否则结论会被思考块挤掉）

优先级：`--config 指定` > 上次 `/model` 选过并记住的 > 文件名匹配 > `default.json`。新模型想加配置，复制一份 JSON 改改就行，格式说明在 `model_configs/README.md`。

## 已知问题（不藏着掖着）

- **搜索靠抓取，不是官方 API**：引擎改版或者反爬加强就可能抽风，遇到搜不到的情况会退回模型自己的知识回答，不会卡死
- **审查类话题搜不好**：比如"特斯拉降价"在 Bing 中国会被降级成字典词条，360 会好很多，所以做成了多引擎兜底，但也做不到百发百中
- **免费国际引擎在数据中心 IP 下可能限流**（DuckDuckGo/SearXNG 对机房 IP 防爬严），住宅网络一般正常；配个免费 Tavily key 能显著改善
- **文件分析是暴力注入**：最多吃 6000 字/文件（合计 8000 字），大文件会截断，没有向量检索那套高级玩法
- **思考型模型（R1/QwQ）思考关不掉**：思考深度由训练固化，关闭开关只是"过滤输出 + 请求别思考"，模型内部仍可能思考、消耗时间；要真正零思考请用 Qwen3
- **模型本身的水平就是 8B 量化的水平**：常识聊天、总结、翻译够用，复杂推理别指望它跟大厂云端模型比
- 联网搜索一次大概几秒到十几秒，取决于当时引擎抽不抽风
- 无头浏览器首次下载约 340MB（国内镜像），之后自动复用

## 软件设置（app_config.json）

语言、搜索后端、代理、Tavily key、模型配置记忆、上下文长度、GUI 设置（窗口/托盘开关等）全部集中在一个
`app_config.json` 里（首次启动会自动把旧的散落文件迁移进来并删除）。
想彻底重置软件：删掉这个文件即可。

## 项目结构

```
main.py            CLI 入口
gui_main.py        GUI 入口（PySide6）
pipeline.py        问答管线编排（CLI 与 GUI 共用的唯一实现 run_turn）
web_stage.py       联网决策与检索阶段
stream.py          流式生成与思考块分发
llm_utils.py       提示词、AI 决策、搜索词生成、流式输出、模型加载
conversation.py    对话主题管理
web_search.py      多引擎联网检索 + 无头浏览器自动下载
file_utils.py      文件导入解析
config.py          配置、模型发现、行为配置与记忆
model_installer.py 模型一键安装核心
win_tray.py        Windows 系统托盘（Win32 原生实现）
model_configs/     模型行为配置文件（含格式说明）
conversation_history/  聊天记录（自动生成）
models/            GGUF 模型
browsers/          Chrome for Testing（首次使用时自动下载）
logo/              应用图标（多尺寸 .ico）
```

## 致谢

- [llama.cpp](https://github.com/ggml-org/llama.cpp) 和 [llama-cpp-python](https://github.com/abetlen/llama-cpp-python)
- 模型：Qwen3（[QwenLM](https://github.com/QwenLM/Qwen3)），其他 GGUF 模型同理可用
- 搜索引擎：360 / 搜狗 / Bing / 百度（均无 API key，抓取实现）
- Chrome for Testing 镜像：[npmmirror](https://npmmirror.com)
