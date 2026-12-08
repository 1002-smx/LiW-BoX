"""
file_utils.py — 文件导入与文本提取

支持：纯文本/代码（.txt .md .py .json 等）、Word(.docx)、PDF(.pdf)、Excel(.xlsx)
"""
import os
import shlex

import i18n

# 单个文件注入提示词的最大字符数
FILE_MAX_CHARS = 6000

# 所有已加载文件的合计字符预算（受上下文长度限制）
FILE_TOTAL_CHARS = 8000

# 原始文件读取上限（防止误导入超大文件）
FILE_MAX_BYTES = 5 * 1024 * 1024

# 代码类扩展名：提取时附加行号，方便定位
CODE_EXTS = {
    ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".hpp", ".json",
    ".yaml", ".yml", ".sh", ".sql", ".go", ".rs", ".rb", ".php",
    ".css", ".xml", ".toml", ".ini", ".cfg", ".conf", ".bat", ".r",
}


def _decode_bytes(data: bytes) -> str:
    """按 utf-8 / gbk / utf-16 依次尝试解码"""
    for enc in ("utf-8", "gbk", "utf-16"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, ValueError):
            continue
    return data.decode("utf-8", errors="replace")


def _read_text_file(path: str):
    """读取纯文本文件；二进制文件返回 None"""
    with open(path, "rb") as f:
        data = f.read(FILE_MAX_BYTES)
    if b"\x00" in data[:8192]:
        return None
    return _decode_bytes(data)


def _read_docx(path: str) -> str:
    try:
        from docx import Document
    except ImportError:
        raise RuntimeError(i18n.t("file.no_docx"))
    doc = Document(path)
    parts = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            parts.append(" | ".join(cells))
    return "\n".join(parts)


def _read_pdf(path: str) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise RuntimeError(i18n.t("file.no_pdf"))
    reader = PdfReader(path)
    parts = []
    for page in reader.pages[:50]:
        text = page.extract_text()
        if text:
            parts.append(text)
    return "\n".join(parts)


def _read_xlsx(path: str) -> str:
    try:
        import openpyxl
    except ImportError:
        raise RuntimeError(i18n.t("file.no_xlsx"))
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    parts = []
    for ws in wb.worksheets:
        parts.append(f"【工作表: {ws.title}】")
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= 500:
                parts.append(i18n.t("file.xlsx_truncated"))
                break
            cells = ["" if c is None else str(c) for c in row]
            parts.append(" | ".join(cells))
    wb.close()
    return "\n".join(parts)


def resolve_file_arg(arg: str):
    """解析 /file 命令参数，返回 (文件路径, 问题文本)。

    支持：
    - 引号包裹的带空格路径："/path/我的 文件.txt"
    - 未加引号的带空格路径：/path/我的 文件.txt 问题
    - 普通路径 + 问题：/path/file.txt 总结一下
    无法解析返回 (None, None)
    """
    arg = (arg or "").strip()
    if not arg:
        return None, None
    try:
        parts = shlex.split(arg)
    except ValueError:
        parts = arg.split()
    if not parts:
        return None, None
    # 从最长候选开始逐个尝试，找第一个真实存在的文件路径
    # （能正确处理未加引号的带空格路径，又不会把问题文本误当路径）
    for i in range(len(parts), 0, -1):
        candidate = " ".join(parts[:i])
        if os.path.exists(os.path.expanduser(candidate)):
            return candidate, " ".join(parts[i:])
    # 都不存在：默认第一个词为路径，其余为问题（read_file_text 会报“文件不存在”）
    return parts[0], " ".join(parts[1:])


def add_file_to_list(current_files: list, path: str, max_files: int = 5, total_chars: int = FILE_TOTAL_CHARS):
    """把文件加入已加载列表（CLI 与 GUI 共用的预算/同名替换控制）。

    返回 (结果, 状态)：
      结果: 文件 dict（成功）或 {"error": 说明}（失败）
      状态: "added" / "replaced" / "full" / "budget" / "error"
    """
    result = read_file_text(path)
    if result.get("error"):
        return result, "error"

    replaced = any(f["name"] == result["name"] for f in current_files)
    # 同名文件已加载 → 先移除旧内容（纠正导错文件）
    current_files[:] = [f for f in current_files if f["name"] != result["name"]]

    if len(current_files) >= max_files:
        return {"error": i18n.t("file.max_files")}, "full"

    total_used = sum(len(f["text"]) for f in current_files)
    budget = total_chars - total_used
    if budget < 500:
        return {"error": i18n.t("file.budget")}, "budget"

    if len(result["text"]) > budget:
        result["text"] = result["text"][:budget]
        result["truncated"] = True

    current_files.append(result)
    return result, ("replaced" if replaced else "added")


def read_file_text(path: str, max_chars: int = FILE_MAX_CHARS):
    """读取文件并提取文本。

    成功返回 {"name", "ext", "size", "text", "truncated"}；
    失败返回 {"error": 说明}
    """
    path = os.path.expanduser(path.strip().strip("\"'"))
    if not os.path.exists(path):
        return {"error": i18n.t("file.not_found", path=path)}
    if os.path.isdir(path):
        return {"error": i18n.t("file.is_dir", path=path)}

    name = os.path.basename(path)
    ext = os.path.splitext(path)[1].lower()
    size = os.path.getsize(path)

    try:
        if ext == ".docx":
            text = _read_docx(path)
        elif ext == ".pdf":
            text = _read_pdf(path)
        elif ext in (".xlsx", ".xlsm"):
            text = _read_xlsx(path)
        else:
            text = _read_text_file(path)
            if text is None:
                return {"error": i18n.t("file.binary", name=name)}
    except RuntimeError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": i18n.t("file.read_fail", e=e)}

    if not text or not text.strip():
        return {"error": i18n.t("file.empty", name=name)}

    # 代码文件附加行号
    if ext in CODE_EXTS:
        lines = text.splitlines()
        text = "\n".join(f"{i + 1:4d}| {line}" for i, line in enumerate(lines))

    truncated = len(text) > max_chars
    return {
        "name": name,
        "ext": ext,
        "size": size,
        "text": text[:max_chars],
        "truncated": truncated,
    }
