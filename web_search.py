"""
web_search.py — 联网检索模块（多引擎自动切换，免 API key）

搜索后端链（按顺序尝试，前一个失败/无结果则换下一个）：
    1. 360 搜索（so.com）  —— 主引擎：结果质量好、无审查降级（实测）
    2. Bing（cn.bing.com） —— 备用：对英文/技术类查询表现好
    3. 百度（baidu.com）   —— 最后兜底

功能：
    search(query)          -> 多引擎链搜索，返回 [{title, url, snippet, engine}, ...]
    fetch_page_text(url)   -> 抓取网页并提取正文纯文本
    web_research(query)    -> 组合「多变体搜索 + 抓取正文」，生成可注入提示词的资料块
    needs_web_search(text) -> 判断一句话是否需要联网检索（过滤寒暄、过短输入）
"""
import re
import html
import os
import sys
import atexit
import time
import subprocess
import requests

import app_config
from urllib.parse import unquote
from bs4 import BeautifulSoup

# 模拟浏览器请求头，避免被搜索引擎拒绝
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# ==================== 引擎代码与搜索后端模式 ====================
# 引擎代码（结果显示用，界面按 i18n engine.* 键本地化）
ENGINE_360 = "360"
ENGINE_SOGOU = "sogou"
ENGINE_BING = "bing"
ENGINE_BAIDU = "baidu"
ENGINE_BING_GLOBAL = "bing_global"
ENGINE_DDG = "ddg"
ENGINE_SEARXNG = "searxng"
ENGINE_TAVILY = "tavily"

# 搜索后端模式：
#   auto   = 按问题语言自动选链 / china = 国内引擎 / global = 国际引擎
#   tavily = 只用 Tavily 官方 API（需配置 key，失败回退国际链）
SEARCH_MODE = "auto"

# Tavily 官方 API key（可选）：设置后国际链优先走 Tavily，质量最好
# 用法：export TAVILY_API_KEY=xxxx  （tavily.com 免费额度）
TAVILY_KEY_ENV = "TAVILY_API_KEY"

# SearXNG 公共实例（JSON 接口，免 key；逐个尝试）
SEARXNG_INSTANCES = [
    "https://searx.be",
    "https://paulgo.io",
    "https://baresearch.org",
    "https://searx.tiekoetter.com",
    "https://priv.au",
]


def set_search_mode(mode: str) -> bool:
    """切换搜索后端模式（auto/china/global/tavily），成功返回 True"""
    global SEARCH_MODE
    if mode in ("auto", "china", "global", "tavily"):
        SEARCH_MODE = mode
        return True
    return False


def search_mode_display(mode: str = None) -> str:
    """搜索后端模式的本地化显示名（CLI 与 GUI 共用）"""
    import i18n
    return i18n.t(f"cli.engine_mode_{mode or SEARCH_MODE}")


def engine_display_name(code) -> str:
    """引擎代码的本地化显示名（缺翻译用代码本身）。CLI 与 GUI 共用。"""
    import i18n
    return i18n.t_or(f"engine.{code}", code or "?")


def load_saved_mode():
    """读取 app_config.json 中记住的模式；没有或非法返回 None"""
    mode = app_config.get("engine_mode", "")
    return mode if mode in ("auto", "china", "global", "tavily") else None


def save_mode(mode: str):
    """把搜索后端模式写入 app_config.json（下次启动自动使用）"""
    app_config.set("engine_mode", mode)


def query_is_cjk(text: str) -> bool:
    """判断查询是否含中文（决定 auto 模式的引擎链）"""
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


# ==================== 代理支持 ====================
# 海外用户/需要访问国际引擎时，可通过本地代理（如 Clash 7897 端口）转发。
# 优先级：环境变量(HTTP(S)_PROXY) > app_config.json 的 proxy 项 > 常见本地代理端口自动探测
PROXY_CANDIDATE_PORTS = ("7897", "7890", "10809", "1087")
_active_proxy = None


def _proxy_works(proxy: str) -> bool:
    try:
        r = requests.get("http://ip-api.com/json/?fields=query",
                         proxies={"http": proxy, "https": proxy}, timeout=4)
        return r.ok
    except Exception:
        return False


def _detect_proxy(ignore_off: bool = False):
    """检测可用代理地址，找不到返回 None。

    ignore_off=True 时忽略 proxy.txt 中的「off」标记（用于 /proxy on 强制重开）。
    """
    # 1) 环境变量
    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        val = os.environ.get(var, "").strip()
        if val:
            return val
    # 2) app_config 的 proxy 项（"off" = 用户显式关闭，记住别再自动探测）
    val = app_config.get("proxy", "") or ""
    if val == "off":
        if not ignore_off:
            return None
    elif val and _proxy_works(val):
        return val
    # 3) 常见本地代理端口自动探测
    for port in PROXY_CANDIDATE_PORTS:
        cand = f"http://127.0.0.1:{port}"
        if _proxy_works(cand):
            return cand
    return None


def apply_proxy(proxy: str = None, save: bool = False):
    """启用/禁用代理（写入环境变量，requests 自动生效）。

    proxy=None 自动检测（尊重 off 标记）；proxy="on" 强制重新检测；
    proxy="off" 禁用并持久记忆；proxy=地址 显式启用。
    save=True 时写入 proxy.txt。返回当前代理地址（None 表示未启用）。
    """
    global _active_proxy
    if proxy == "off":
        _active_proxy = None
    elif proxy == "on":
        _active_proxy = _detect_proxy(ignore_off=True)
    elif proxy:
        _active_proxy = proxy if proxy.startswith("http") else f"http://{proxy}"
    else:
        _active_proxy = _detect_proxy()

    for var in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        if _active_proxy:
            os.environ[var] = _active_proxy
        else:
            os.environ.pop(var, None)

    # 本机地址必须直连：否则 localhost 流量（如 chromedriver 的 127.0.0.1 通信）
    # 也会被代理转发导致挂死
    if _active_proxy:
        os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
        os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
    else:
        os.environ.pop("NO_PROXY", None)
        os.environ.pop("no_proxy", None)

    if save:
        app_config.set("proxy", _active_proxy if _active_proxy else "off")
    return _active_proxy


def get_proxy_status():
    """当前代理地址；未启用返回 None"""
    return _active_proxy


# 模块导入时自动应用代理（有则用，无则直连）
apply_proxy()


# ==================== Tavily key 管理 ====================
def _load_tavily_key():
    """从 app_config.json 读取 key（环境变量优先）"""
    key = app_config.get("tavily_key", "") or ""
    if key and not os.environ.get(TAVILY_KEY_ENV):
        os.environ[TAVILY_KEY_ENV] = key
    return key


def set_tavily_key(key: str, save: bool = True):
    """设置 Tavily key（写入环境变量；save=True 时持久化）"""
    os.environ[TAVILY_KEY_ENV] = key
    if save:
        app_config.set("tavily_key", key)


def clear_tavily_key():
    """清除 Tavily key（环境变量 + 配置）"""
    os.environ.pop(TAVILY_KEY_ENV, None)
    app_config.set("tavily_key", "")


def get_tavily_key() -> str:
    """当前生效的 Tavily key（空串 = 未配置）"""
    return os.environ.get(TAVILY_KEY_ENV, "") or _load_tavily_key()


_load_tavily_key()  # 模块导入时自动加载


# 移动端请求头：实测可绕过 360/搜狗 的桌面验证码
MOBILE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# 单页抓取的最大字节数（约 512KB，防止下载超大文件）
MAX_PAGE_BYTES = 512 * 1024

# 无头浏览器兜底：静态抓取失败时用本机 Chrome 渲染 JS 页面（Selenium）

# 疑问词/噪音词，用于生成搜索关键词变体（长词在前，避免误删子串）
_QUESTION_WORDS = [
    "请帮我查一下", "请帮我查询", "请帮我分析", "请帮我总结", "请帮我整理", "请帮我",
    "帮我查一下", "帮我查询", "帮我分析", "帮我总结", "帮我整理", "帮我搜集",
    "帮我搜索", "帮我找", "帮我",
    "查询一下", "查一下", "查询", "分析一下", "分析", "总结一下", "总结",
    "概括一下", "概括", "梳理一下", "梳理", "整理一下", "整理",
    "搜集一下", "搜集", "搜索一下", "搜索", "找一下", "找找", "看看", "一下", "给我",
    "请问", "请告诉我", "介绍一下", "告诉我", "想知道",
    "关于", "有关", "最新的", "最新", "发布了",
    "秋季", "春季", "夏季", "冬季", "今日", "今天", "昨天", "明天", "今年", "去年", "明年",
    "是什么时候", "时候", "是什么", "什么是", "有什么", "有啥", "有哪些", "为什么", "怎么样", "如何", "多少",
    "什么时候", "哪里", "哪个", "是谁", "怎么办", "什么", "吗", "呢", "啊",
]

# 英文疑问短语（大小写不敏感地整段删除）
_EN_QUESTION_WORDS = [
    "what's new in", "whats new in", "what is new in", "what are the",
    "what are", "what is", "what's", "whats", "how to", "how do i",
    "tell me about", "explain", "please", "latest news about", "news about",
]

# 字典/单字词条类垃圾结果（搜索引擎在部分查询下会降级返回这类内容）
_JUNK_TITLE_RE = re.compile(
    r"[（(]?(汉语汉字|汉语文字|英语单词|英文单词|生僻字|拼音|部首|笔画"
    r"|汉语词语|词语解释|汉语词典|新华字典|汉字大全)[）)]?"
    r"|怎么读|怎么解释|读音|组词|造句|含义|音标|用法|例句|词霸|近义词|反义词"
    r"|辞典|辭典|辞書|檢視|检视"
    r"|英语翻译|剑桥词典|搜索\s*词典|维基词典|維基詞典|多语言词典|演唱的歌曲"
    r"|中华姓氏|姓氏起源|姓氏之|百家姓|的意思与解释"
    r"|^\S{1,2}\s+[^_]{0,28}[-–—]\s*[漢汉]典"
    r"|^\S{1,2}\s+[^_]{0,28}_百度百科"
    r"|^\S{1,2}\s*_百度百科"
    r"|^\S{1,2}\s*[（(]字母[）)]"
)


def _is_junk_result(title: str) -> bool:
    """识别字典/单字词条类垃圾结果"""
    return bool(_JUNK_TITLE_RE.search(title))


def _strip_question_words(text: str) -> str:
    """去掉疑问词/噪音词，标点换成空格，词间不额外加空格"""
    q = text
    for w in _QUESTION_WORDS:
        q = q.replace(w, "")
    # 英文疑问短语：大小写不敏感删除
    for w in _EN_QUESTION_WORDS:
        q = re.sub(re.escape(w), " ", q, flags=re.IGNORECASE)
    q = re.sub(r"[？?。！!，,：:；;、~～\s]+", " ", q).strip()
    return q


def _move_year_back(text: str) -> str:
    """把开头的年份移到末尾（去掉「年」字），避免搜索引擎返回「XX年」百科词条"""
    m = re.match(r"^\s*((?:19|20)\d{2})\s*年?", text)
    if not m:
        return text
    rest = text[m.end():].strip()
    return f"{rest} {m.group(1)}".strip()


def build_query_variants(query: str) -> list:
    """生成多个搜索关键词变体，提高命中率。

    实测发现搜索引擎的怪癖：
    1. 带疑问词/祈使词的完整问句容易偏题（如「帮我查询…」→ 返回「帮」字词条）
    2. 以年份开头的查询容易返回「XX年」百科词条（年份放末尾则正常）
    因此：年份开头的查询优先用「年份后移」变体；多个变体轮询合并。
    """
    raw = query.strip()
    if not raw:
        return []

    variants = []
    stripped = _strip_question_words(raw)

    year_match = re.match(r"^\s*(19|20)\d{2}\s*年?", raw)
    if year_match:
        rest = raw[year_match.end():].strip()
        # 年份是主语（问这一年本身，如「2025年有哪些大事」）：年份页正是想要的，原文优先
        year_is_subject = (
            not rest
            or len(rest) < 4
            or rest.startswith(("有", "发生", "值得", "是", "怎么", "今年", "哪"))
        )
        moved_stripped = _move_year_back(stripped) if stripped else ""

        if year_is_subject:
            variants.append(raw)
            if stripped and stripped != raw:
                variants.append(stripped)
            if moved_stripped and moved_stripped not in variants:
                variants.append(moved_stripped)
        else:
            # 年份是修饰（如「2025年苹果发布会」）：「去噪+年份后移」变体优先，避免年份页
            if moved_stripped and moved_stripped != raw:
                variants.append(moved_stripped)
            variants.append(raw)
    else:
        variants.append(raw)
        if stripped and stripped != raw:
            variants.append(stripped)

    return variants[:3]


def _looks_like_real_content(text: str) -> bool:
    """正文真实性判定：
    1) 含连续 30 字以上中文长句（文章正文）
    2) 含较多英文长词（英文正文）
    3) 中文总量足且有数值（表格型内容，如天气预报的数据行）
    过滤「首页 天气 视频」这类纯导航碎片（应改走浏览器渲染）。
    """
    if re.search(r"[\u4e00-\u9fff]{30,}", text):
        return True
    if len(re.findall(r"[A-Za-z]{6,}", text)) >= 8:
        return True
    if len(re.findall(r"[\u4e00-\u9fff]", text)) >= 40 and re.search(r"\d+", text):
        return True
    return False


def _looks_like_block_page(text: str) -> bool:
    """识别 WAF/反爬拦截页（这类文案不是正文）"""
    head = text[:120]
    return bool(re.search(
        r"疑似攻击|访问被拦截|网站管理员|验证|denied|blocked|forbidden|captcha",
        head, re.IGNORECASE,
    ))


def _resolve_redirect_url(url: str, timeout: int = 6) -> str:
    """解析 JS/meta 跳转链接，返回最终 URL；失败返回原 URL"""
    try:
        r = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout, allow_redirects=True)
        if r.url != url and not re.search(r"(so\.com|baidu\.com)/link", r.url):
            return r.url
        soup = BeautifulSoup(r.text, "html.parser")
        meta = soup.find("meta", attrs={"http-equiv": lambda v: v and v.lower() == "refresh"})
        if meta:
            m = re.search(r"URL\s*=\s*['\"]?([^'\">\s]+)", meta.get("content", ""), re.IGNORECASE)
            if m:
                return m.group(1)
        js = re.findall(r"(?:location\.(?:href|replace)|window\.location)\s*[=(]\s*['\"]([^'\"]+)", r.text)
        if js:
            return js[0]
    except Exception:
        pass
    return url


# ==================== 各引擎实现 ====================

def search_so360(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """360 搜索（主引擎）。结果自带 data-mdurl 真实链接，质量好、无审查降级。

    360 有验证码限流（qcaptcha）：第一次用桌面 UA，被拦则换移动 UA 重试。
    """
    for headers in (DEFAULT_HEADERS, MOBILE_HEADERS):
        try:
            resp = requests.get(
                "https://www.so.com/s",
                params={"q": query},
                headers=headers,
                timeout=timeout,
            )
            resp.raise_for_status()
        except Exception:
            continue

        # 命中验证码：换 UA 重试
        if "qcaptcha" in resp.url:
            time.sleep(0.8)
            continue

        soup = BeautifulSoup(resp.text, "html.parser")
        results = []

        for li in soup.select("li.res-list"):
            h3 = li.find("h3")
            if not h3:
                continue
            a = h3.find("a")
            if not a:
                continue
            title = a.get_text(" ", strip=True)

            # data-mdurl 是真实链接；没有则用 href
            real = a.get("data-mdurl") or a.get("href", "")
            if not real.startswith("http"):
                continue
            url = real
            if "so.com/link" in real:
                url = _resolve_redirect_url(real, timeout=min(timeout, 6))

            if _is_junk_result(title):
                continue

            snippet_el = li.select_one("p.res-desc") or li.select_one("p[class*=res-desc]")
            snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""

            results.append({"title": title, "url": url, "snippet": snippet, "engine": ENGINE_360})
            if len(results) >= max_results:
                break

        if results:
            return results

    return []


def search_bing(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """Bing 中国（备用引擎）。对英文/技术类查询表现好"""
    results = []
    try:
        resp = requests.get(
            "https://cn.bing.com/search",
            params={"q": query, "count": max(max_results * 2, 10), "setlang": "zh-hans"},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
    except Exception:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")

    for li in soup.select("li.b_algo"):
        a = li.select_one("h2 a")
        if not a:
            continue
        title = a.get_text(" ", strip=True)
        href = a.get("href", "")
        if not href.startswith("http"):
            continue
        if _is_junk_result(title):
            continue

        snippet_el = (
            li.select_one(".b_caption p")
            or li.select_one(".b_snippet p")
            or li.select_one("p")
        )
        snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""

        results.append({"title": title, "url": href, "snippet": snippet, "engine": ENGINE_BING})
        if len(results) >= max_results:
            break

    return results


def search_baidu(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """百度（最后兜底）"""
    results = []
    try:
        resp = requests.get(
            "https://www.baidu.com/s",
            params={"wd": query, "rn": "10"},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
    except Exception:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")

    for div in soup.select("div.result, div.c-container"):
        h3 = div.find("h3")
        if not h3 or not h3.find("a"):
            continue
        a = h3.find("a")
        title = a.get_text(" ", strip=True)
        href = a.get("href", "")
        if not href.startswith("http"):
            continue

        url = href
        if "baidu.com/link" in href:
            resolved = _resolve_redirect_url(href, timeout=min(timeout, 3))
            if resolved != href:
                url = resolved

        if _is_junk_result(title):
            continue

        snippet_el = (
            div.select_one(".c-abstract")
            or div.select_one("span[class*=content-right]")
            or div.select_one("p")
        )
        snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""

        results.append({"title": title, "url": url, "snippet": snippet, "engine": ENGINE_BAIDU})
        if len(results) >= max_results:
            break

    return results


def search_sogou(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """搜狗搜索（备用引擎）。中文结果质量好。

    桌面版被抓包会跳验证码（/captcha/），此时换移动 UA 用移动版结构解析。
    """
    # 第一次：桌面 UA + 桌面版结构
    try:
        resp = requests.get(
            "https://www.sogou.com/web",
            params={"query": query},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        if "captcha" not in resp.url:
            soup = BeautifulSoup(resp.text, "html.parser")
            results = []
            for div in soup.select("div.vrwrap"):
                h3 = div.find("h3")
                if not h3 or not h3.find("a"):
                    continue
                a = h3.find("a")
                title = a.get_text(" ", strip=True)
                # 跳过「大家还在搜」「相关搜索」等导航块
                if not title or any(k in title for k in ("大家还在搜", "相关搜索", "相关推荐")):
                    continue
                href = a.get("href", "")
                if not href:
                    continue
                url = href if href.startswith("http") else "https://www.sogou.com" + href
                if "/link?" in url:
                    resolved = _resolve_redirect_url(url, timeout=min(timeout, 6))
                    if resolved != url:
                        url = resolved
                if _is_junk_result(title):
                    continue
                snippet_el = div.select_one("div.space-txt") or div.select_one("p.str-text-info")
                snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
                results.append({"title": title, "url": url, "snippet": snippet, "engine": ENGINE_SOGOU})
                if len(results) >= max_results:
                    break
            if results:
                return results
    except Exception:
        pass

    # 第二次：移动 UA + 移动版结构（h3 a，相对链接）
    try:
        resp = requests.get(
            "https://www.sogou.com/web",
            params={"query": query},
            headers=MOBILE_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        if "captcha" in resp.url:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        results = []
        for h3 in soup.find_all("h3"):
            a = h3.find("a")
            if not a:
                continue
            title = a.get_text(" ", strip=True)
            if not title or any(k in title for k in ("大家还在搜", "相关搜索", "相关推荐")):
                continue
            href = a.get("href", "")
            if not href:
                continue
            if href.startswith("./"):
                url = "https://www.sogou.com/web" + href[1:]
                resolved = _resolve_redirect_url(url, timeout=min(timeout, 6))
                if resolved != url:
                    url = resolved
            elif href.startswith("http"):
                url = href
            else:
                continue
            if _is_junk_result(title):
                continue
            results.append({"title": title, "url": url, "snippet": "", "engine": "搜狗"})
            if len(results) >= max_results:
                break
        return results
    except Exception:
        return []


def search_bing_global(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """Bing 国际版（www.bing.com，mkt=en-US）。被重定向回国内版说明网络不可达，返回空"""
    results = []
    try:
        resp = requests.get(
            "https://www.bing.com/search",
            params={"q": query, "mkt": "en-US", "setlang": "en",
                    "count": max(max_results * 2, 10)},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
    except Exception:
        return []

    # 国内网络会把国际版重定向回 cn.bing.com，视为不可达
    if "cn.bing.com" in resp.url:
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    for li in soup.select("li.b_algo"):
        a = li.select_one("h2 a")
        if not a:
            continue
        title = a.get_text(" ", strip=True)
        href = a.get("href", "")
        if not href.startswith("http"):
            continue
        if _is_junk_result(title):
            continue
        snippet_el = li.select_one(".b_caption p") or li.select_one("p")
        snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
        results.append({"title": title, "url": href, "snippet": snippet, "engine": ENGINE_BING_GLOBAL})
        if len(results) >= max_results:
            break
    return results


def _ddg_extract_url(href: str) -> str:
    """解析 DDG 的重定向链接：优先取 uddg 参数，协议相对地址补全 https"""
    m = re.search(r"uddg=([^&]+)", href)
    url = unquote(m.group(1)) if m else href
    if url.startswith("//"):
        url = "https:" + url
    return url


def search_duckduckgo(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """DuckDuckGo（免 key）：lite 端点优先，html 端点备用"""
    ddg_headers = {**DEFAULT_HEADERS, "Accept-Language": "en-US,en;q=0.9"}

    # 1) lite 端点（最抗爬）
    try:
        resp = requests.get(
            "https://lite.duckduckgo.com/lite/",
            params={"q": query},
            headers=ddg_headers,
            timeout=timeout,
        )
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        results, seen = [], set()
        for a in soup.select("a.result-link"):
            title = a.get_text(" ", strip=True)
            href = a.get("href", "")
            url = _ddg_extract_url(href)
            if not url.startswith("http") or not title or url in seen:
                continue
            if _is_junk_result(title):
                continue
            seen.add(url)
            tr = a.find_parent("tr")
            snip_el = tr.select_one("td.result-snippet") if tr else None
            snippet = snip_el.get_text(" ", strip=True) if snip_el else ""
            results.append({"title": title, "url": url, "snippet": snippet, "engine": ENGINE_DDG})
            if len(results) >= max_results:
                break
        if results:
            return results
    except Exception:
        pass

    # 2) html 端点（被限流时等 2 秒再试一轮）
    for attempt in range(2):
        try:
            resp = requests.get(
                "https://html.duckduckgo.com/html/",
                params={"q": query},
                headers=ddg_headers,
                timeout=timeout,
            )
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            results, seen = [], set()
            for div in soup.select("div.result"):
                a = div.select_one("a.result__a")
                if not a:
                    continue
                title = a.get_text(" ", strip=True)
                href = a.get("href", "")
                url = _ddg_extract_url(href)
                if not url.startswith("http") or url in seen:
                    continue
                if _is_junk_result(title):
                    continue
                seen.add(url)
                snippet_el = div.select_one("a.result__snippet") or div.select_one(".result__snippet")
                snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
                results.append({"title": title, "url": url, "snippet": snippet, "engine": ENGINE_DDG})
                if len(results) >= max_results:
                    break
            if results:
                return results
            if attempt == 0:
                time.sleep(2.0)  # 触发限流（202）时退避后重试
        except Exception:
            if attempt == 0:
                time.sleep(1.0)
    return []


def search_searxng(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """SearXNG 公共实例聚合搜索（JSON 接口，免 key；逐个实例尝试）"""
    for instance in SEARXNG_INSTANCES:
        try:
            resp = requests.get(
                f"{instance}/search",
                params={"q": query, "format": "json", "language": "auto"},
                headers=DEFAULT_HEADERS,
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            continue

        results = []
        for r in data.get("results", []):
            url = r.get("url", "")
            if not url.startswith("http"):
                continue
            title = r.get("title", "") or url
            snippet = r.get("content", "") or ""
            results.append({"title": title, "url": url, "snippet": snippet, "engine": ENGINE_SEARXNG})
            if len(results) >= max_results:
                break
        if results:
            return results
        time.sleep(0.8)  # 实例间退避，降低触发限流的概率
    return []


def search_tavily(query: str, max_results: int = 5, timeout: int = 8) -> list:
    """Tavily 官方搜索 API（需要 TAVILY_API_KEY 环境变量；未配置返回空）"""
    key = os.environ.get(TAVILY_KEY_ENV, "").strip()
    if not key:
        return []
    try:
        resp = requests.post(
            "https://api.tavily.com/search",
            json={"api_key": key, "query": query, "max_results": max_results,
                  "search_depth": "basic"},
            headers=DEFAULT_HEADERS,
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return []

    results = []
    for r in data.get("results", []):
        url = r.get("url", "")
        if not url.startswith("http"):
            continue
        results.append({
            "title": r.get("title", "") or url,
            "url": url,
            "snippet": r.get("content", "") or "",
            "engine": ENGINE_TAVILY,
        })
        if len(results) >= max_results:
            break
    return results


# 国内引擎链（中文查询质量好）
CHINA_ENGINES = [
    (ENGINE_360, search_so360),
    (ENGINE_SOGOU, search_sogou),
    (ENGINE_BING, search_bing),
    (ENGINE_BAIDU, search_baidu),
]

# 国际引擎链（英文查询质量好；Tavily 需要配置 key）
GLOBAL_ENGINES = [
    (ENGINE_TAVILY, search_tavily),
    (ENGINE_DDG, search_duckduckgo),
    (ENGINE_SEARXNG, search_searxng),
    (ENGINE_BING_GLOBAL, search_bing_global),
]


TAVILY_ENGINES = [(ENGINE_TAVILY, search_tavily)]


def _chains_for_query(query: str):
    """按当前模式与查询语言决定 (主链, 兜底链)"""
    if SEARCH_MODE == "china":
        return CHINA_ENGINES, GLOBAL_ENGINES
    if SEARCH_MODE == "global":
        return GLOBAL_ENGINES, CHINA_ENGINES
    if SEARCH_MODE == "tavily":
        # Tavily 模式：有 key 走 Tavily（失败回国际链）；没 key 直接走国际链
        if get_tavily_key():
            return TAVILY_ENGINES, GLOBAL_ENGINES
        return GLOBAL_ENGINES, CHINA_ENGINES
    # auto：中文走国内引擎，其他语言走国际引擎
    if query_is_cjk(query):
        return CHINA_ENGINES, GLOBAL_ENGINES
    return GLOBAL_ENGINES, CHINA_ENGINES


GLOBAL_ENGINE_CODES = {code for code, _ in GLOBAL_ENGINES}


def _run_chain(chain, query, max_results, timeout):
    for _code, fn in chain:
        try:
            res = fn(query, max_results=max_results, timeout=timeout)
        except Exception:
            res = []
        if res:
            return res
    return []


def search(query: str, max_results: int = 5, timeout: int = 6) -> list:
    """多引擎链搜索：主链失败/无结果时自动切兜底链"""
    primary, fallback = _chains_for_query(query)
    res = _run_chain(primary, query, max_results, timeout)
    if res:
        return res
    return _run_chain(fallback, query, max_results, timeout)


# ---- 无头浏览器（Selenium + 内置 Chrome for Testing 内核）----
# 不依赖系统安装的 Chrome：Selenium Manager 会下载官方「Chrome for Testing」
# 到项目 browsers/ 目录（随程序自带，无需编译）
BROWSER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "browsers")

_browser_drivers = {}   # {use_proxy: driver}
_browser_failed = set()


def _platform_chrome_rel_paths():
    """各平台 Chrome for Testing 的候选相对路径（相对其版本目录）"""
    if sys.platform.startswith("win"):
        return ["chrome-win64/chrome.exe", "chrome-win32/chrome.exe", "chrome/chrome.exe"]
    if sys.platform.startswith("darwin"):
        return [
            "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        ]
    # Linux 及其他
    return ["chrome-linux64/chrome", "chrome-linux/chrome", "chrome/chrome"]


def _find_bundled_chromedriver():
    """在项目 browsers/ 目录找 chromedriver 可执行文件（跨平台）"""
    names = ["chromedriver.exe", "chromedriver"] if sys.platform.startswith("win") else ["chromedriver"]
    for root, _dirs, _files in os.walk(BROWSER_DIR):
        for name in names:
            exe = os.path.join(root, name)
            if os.path.isfile(exe):
                return exe
    return None


def _find_bundled_chrome():
    """在项目 browsers/ 目录找已下载的 Chrome for Testing 可执行文件（跨平台）"""
    for root, _dirs, _files in os.walk(BROWSER_DIR):
        for rel in _platform_chrome_rel_paths():
            exe = os.path.join(root, rel)
            if os.path.isfile(exe):
                return exe
    return None


# ==================== Chrome for Testing 自动下载（国内镜像优先） ====================
# 官方 Selenium Manager 从 storage.googleapis.com 下载，大陆网络不可达，
# 因此这里自己实现下载：npmmirror 镜像优先、官方源兜底，解压到 browsers/ 目录，
# 之后由 _find_bundled_chrome / _find_bundled_chromedriver 直接使用。

def _cft_platform_key() -> str:
    if sys.platform.startswith("win"):
        return "win"
    if sys.platform.startswith("darwin"):
        return "mac"
    return "linux"


_CFT_DOWNLOADS = {
    "win": ("win64/chrome-win64.zip", "win64/chromedriver-win64.zip"),
    # Apple Silicon；Intel Mac 未单独适配（可用 Rosetta 或手动放置）
    "mac": ("mac-arm64/chrome-mac-arm64.zip", "mac-arm64/chromedriver-mac-arm64.zip"),
    "linux": ("linux64/chrome-linux64.zip", "linux64/chromedriver-linux64.zip"),
}

# 国内镜像优先（CDN 直连最稳），Google 官方源兜底（海外网络）
_CFT_BASES = (
    "https://cdn.npmmirror.com/binaries/chrome-for-testing/{ver}/{path}",
    "https://npmmirror.com/mirrors/chrome-for-testing/{ver}/{path}",
    "https://storage.googleapis.com/chrome-for-testing-public/{ver}/{path}",
)


def _cft_versions() -> list:
    """可用版本列表（新→旧）：查 npmmirror 索引，失败用内置备选"""
    fallback = [
        "141.0.7390.142", "140.0.7339.80", "139.0.7258.67",
        "138.0.7204.130", "137.0.7196.52", "136.0.7103.93",
    ]
    try:
        r = requests.get(
            "https://registry.npmmirror.com/-/binary/chrome-for-testing/", timeout=10)
        if r.ok:
            data = r.json()
            versions = []
            for item in data:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).rstrip("/")
                parts = name.split(".")
                if len(parts) >= 3 and all(p.isdigit() for p in parts):
                    versions.append(name)
            if versions:
                versions.sort(key=lambda s: tuple(int(p) for p in s.split(".")),
                              reverse=True)
                return versions[:12]
    except Exception:
        pass
    return fallback


def _download_cft_file(url: str, dest: str) -> bool:
    """流式下载（带进度）到 dest；成功返回 True"""
    try:
        r = requests.get(url, stream=True, timeout=(10, 30), headers=DEFAULT_HEADERS)
        if r.status_code != 200:
            return False
        total = None
        cl = r.headers.get("Content-Length", "")
        if cl.isdigit():
            total = int(cl)
        done = 0
        shown = -1
        with open(dest, "wb") as f:
            for chunk in r.iter_content(256 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                done += len(chunk)
                if total:
                    pct = int(done * 100 / total)
                    if pct >= shown + 10:
                        shown = pct
                        print(f"[LiW-BoX] 下载 {os.path.basename(dest)}: {pct}%",
                              flush=True)
        if total and abs(done - total) > 1024:
            try:
                os.remove(dest)
            except OSError:
                pass
            return False
        return True
    except Exception:
        try:
            os.remove(dest)
        except OSError:
            pass
        return False


def ensure_bundled_browser() -> bool:
    """确保 browsers/ 里有 Chrome for Testing 与 chromedriver。

    缺失时自动下载（npmmirror 镜像优先、官方源兜底）并解压。
    成功（或本来就齐）返回 True；失败返回 False（调用方退回摘要模式）。
    """
    if _find_bundled_chrome() and _find_bundled_chromedriver():
        return True
    browser_rel, driver_rel = _CFT_DOWNLOADS.get(_cft_platform_key(), ("", ""))
    if not browser_rel:
        return False
    try:
        os.makedirs(BROWSER_DIR, exist_ok=True)
    except OSError:
        return False

    for version in _cft_versions():
        both_ok = True
        for rel in (browser_rel, driver_rel):
            dest = os.path.join(BROWSER_DIR, os.path.basename(rel))
            got = False
            for _attempt in range(2):  # 每文件最多试两轮（应对偶发连接卡死）
                for base in _CFT_BASES:
                    url = base.format(ver=version, path=rel)
                    print(f"[LiW-BoX] 尝试下载浏览器组件: {url}", flush=True)
                    if _download_cft_file(url, dest):
                        got = True
                        break
                if got:
                    break
            if not got:
                both_ok = False
                break
            try:
                import zipfile
                with zipfile.ZipFile(dest) as z:
                    z.extractall(BROWSER_DIR)
            except Exception as e:
                print(f"[LiW-BoX] 浏览器组件解压失败: {e}", flush=True)
                both_ok = False
                break
            finally:
                try:
                    os.remove(dest)
                except OSError:
                    pass
        if both_ok and _find_bundled_chrome() and _find_bundled_chromedriver():
            print("[LiW-BoX] 浏览器组件就绪（Chrome for Testing + chromedriver）",
                  flush=True)
            return True
    return False


def _get_browser_driver(use_proxy: bool = False):
    """懒加载无头 Chrome 单例（按是否走代理分开复用，退出时自动关闭）"""
    if use_proxy in _browser_drivers:
        return _browser_drivers[use_proxy]
    if use_proxy in _browser_failed:
        return None
    try:
        import tempfile
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options

        opts = Options()
        opts.add_argument("--headless=new")
        # 显式临时用户目录：避免依赖系统缓存路径（在受限环境/沙箱中也能运行）
        opts.add_argument(f"--user-data-dir={tempfile.mkdtemp(prefix='liwbox_chrome_')}")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--window-size=1280,900")
        opts.add_argument("--lang=zh-CN")
        opts.add_argument("--log-level=3")
        if use_proxy and _active_proxy:
            opts.add_argument(f"--proxy-server={_active_proxy}")
        # 首次使用：自动下载浏览器组件（国内镜像优先；缺失时才真正下载）
        try:
            ensure_bundled_browser()
        except Exception as _e:
            print(f"[LiW-BoX] 浏览器组件下载失败: {_e}", file=sys.stderr)
        # 若项目内已有下载好的内核，显式指定（绝不使用系统 Chrome）
        bundled = _find_bundled_chrome()
        if bundled:
            opts.binary_location = bundled

        driver = None

        # 首选：显式驱动路径 + 无 fork 启动。
        # Selenium 默认用 start_new_session=True 启 chromedriver，macOS 上会走 fork()，
        # 在 llama.cpp 多线程运行期间 fork 会触发 libmalloc 断言崩溃（实测）。
        # 这里改走 posix_spawn（start_new_session=False），彻底避开 fork。
        chromedriver = _find_bundled_chromedriver()
        if chromedriver:
            try:
                import platform as _platform
                from selenium.webdriver.chrome.service import Service as ChromeService

                class _NoForkService(ChromeService):
                    def start(self):
                        if self.process is not None:
                            return
                        cmd = [self.path]
                        cmd.extend(self.command_line_args())
                        self.process = subprocess.Popen(
                            cmd,
                            env=self.env,
                            close_fds=_platform.system() != "Windows",
                            stdout=self.log_file or subprocess.DEVNULL,
                            stderr=self.log_file or subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL,
                            # 关键：不用 start_new_session，避免 macOS fork 崩溃
                        )

                driver = webdriver.Chrome(
                    options=opts,
                    service=_NoForkService(executable_path=chromedriver),
                )
            except Exception:
                driver = None

        # 兜底：驱动缺失（首次使用未下载）时走 Selenium Manager 自动下载
        if driver is None:
            # Selenium Manager 配置：
            # - 驱动与内核缓存到项目 browsers/ 目录（自包含）
            # - 强制使用官方 Chrome for Testing（不依赖系统安装的 Chrome）
            os.environ["SE_CACHE_PATH"] = BROWSER_DIR
            os.environ["SE_FORCE_BROWSER_DOWNLOAD"] = "true"

            # 启动阶段临时清空代理环境变量：
            # 实测 Selenium Manager 在存在代理环境变量时启动流程会卡死（网络校验挂起），
            # Chrome 自身的代理由上面的 --proxy-server 参数单独控制，不受影响。
            saved_proxies = {}
            for _v in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
                saved_proxies[_v] = os.environ.pop(_v, None)

            try:
                os.environ["SE_OFFLINE"] = "true"
                try:
                    driver = webdriver.Chrome(options=opts)
                except Exception:
                    pass
                if driver is None:
                    os.environ.pop("SE_OFFLINE", None)
                    driver = webdriver.Chrome(options=opts)
            finally:
                for _k, _val in saved_proxies.items():
                    if _val:
                        os.environ[_k] = _val

        if driver is None:
            raise RuntimeError("unable to start headless Chrome for Testing")

        driver.set_page_load_timeout(15)
        _browser_drivers[use_proxy] = driver
        return driver
    except Exception as e:
        print(f"[LiW-BoX] Headless browser unavailable, JS pages fall back to snippets: {e}",
              file=sys.stderr)
        _browser_failed.add(use_proxy)
        return None


def _close_browsers():
    for driver in _browser_drivers.values():
        try:
            driver.quit()
        except Exception:
            pass
    _browser_drivers.clear()


atexit.register(_close_browsers)


def _fetch_via_browser(url: str, max_chars: int = 2500, timeout: int = 8, use_proxy: bool = False) -> str:
    """用无头 Chrome 渲染 JS 页面并提取正文；失败返回空字符串"""
    driver = _get_browser_driver(use_proxy)
    if driver is None:
        return ""
    try:
        from selenium.webdriver.common.by import By

        driver.set_page_load_timeout(min(timeout + 4, 15))
        driver.get(url)
        # 自适应等待：正文懒渲染，轮询到出现正文或最多约 3 秒
        text = ""
        for _ in range(6):
            time.sleep(0.5)
            text = driver.find_element(By.TAG_NAME, "body").text
            if len(text) > 80:
                break
        text = re.sub(r"\s+", " ", text).strip()
        return text[:max_chars]
    except Exception:
        return ""


def fetch_page_text(url: str, max_chars: int = 2500, timeout: int = 6, use_proxy: bool = False) -> str:
    """抓取网页并提取正文纯文本；静态抓不到（JS 渲染页）时走无头浏览器兜底。

    use_proxy=False 直连（国内站点）；True 走代理（国际引擎搜到的海外站点）。
    """
    # 直连时显式禁用环境代理（代理只用于海外站点）
    req_proxies = None if use_proxy else {}
    try:
        # 跳过常见二进制/附件类型
        if re.search(r"\.(pdf|zip|rar|7z|docx?|xlsx?|pptx?|mp3|mp4)(\?|#|$)", url, re.IGNORECASE):
            return ""

        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=timeout, stream=True,
                            proxies=req_proxies)

        content_type = resp.headers.get("Content-Type", "").lower()
        if "pdf" in content_type or "octet-stream" in content_type:
            resp.close()
            return ""

        # 只读取前 MAX_PAGE_BYTES，避免大文件拖慢速度
        raw_bytes = b""
        for chunk in resp.iter_content(chunk_size=16384):
            raw_bytes += chunk
            if len(raw_bytes) >= MAX_PAGE_BYTES:
                break
        resp.close()

        # 编码兜底：requests 猜不到时按 utf-8 容错解码
        encoding = resp.encoding
        if not encoding or encoding.lower() == "iso-8859-1":
            encoding = "utf-8"
        text = raw_bytes.decode(encoding, errors="ignore")

        soup = BeautifulSoup(text, "html.parser")

        # 去掉脚本、样式、导航等噪音
        for tag in soup(["script", "style", "noscript", "header", "footer", "nav", "aside", "form"]):
            tag.decompose()

        # 优先取正文区域，找不到就用整个 body
        main = soup.find("article") or soup.find("main") or soup.body or soup
        raw_text = main.get_text(" ", strip=True)
        raw_text = html.unescape(raw_text)
        raw_text = re.sub(r"\s+", " ", raw_text)

        # 拦截页视为失败
        if _looks_like_block_page(raw_text):
            return _fetch_via_browser(url, max_chars=max_chars, timeout=timeout, use_proxy=use_proxy)

        # 静态抓取拿不到有效内容（JS 渲染页/导航骨架）：走无头浏览器渲染
        if len(raw_text.strip()) < 60 or not _looks_like_real_content(raw_text):
            return _fetch_via_browser(url, max_chars=max_chars, timeout=timeout, use_proxy=use_proxy)

        return raw_text[:max_chars]

    except Exception:
        return ""


def web_research(
    queries,
    max_results: int = 10,
    fetch_top: int = 3,
    fetch_chars: int = 2500,
    timeout: int = 6,
    deadline: float = 20.0,
):
    """执行联网检索：对给定搜索词（字符串或列表）逐个搜索，再轮询合并。

    返回 (资料文本, 结果列表)；全部失败返回 (None, [])
    deadline 为整体时限（秒），超时后停止继续尝试，用已获取的结果。
    """
    q_list = [queries] if isinstance(queries, str) else list(queries)
    q_list = [q.strip() for q in q_list if q and str(q).strip()]
    if not q_list:
        return None, []

    # 各搜索词分别搜索，再轮询合并去重：让不同搜索词的好结果都有机会进入前 max_results
    start_time = time.time()
    per_query = []
    for q in q_list:
        per_query.append(search(q, max_results=max_results, timeout=timeout))
        # 搜索词之间稍作间隔，降低搜索引擎限流概率；超时则停止
        if len(per_query) < len(q_list) and time.time() - start_time < deadline:
            time.sleep(0.8)
        elif time.time() - start_time >= deadline:
            break

    merged, seen = [], set()
    idx = 0
    while len(merged) < max_results and any(idx < len(rlist) for rlist in per_query):
        for rlist in per_query:
            if idx < len(rlist):
                r = rlist[idx]
                if r["url"] not in seen:
                    seen.add(r["url"])
                    merged.append(r)
                    if len(merged) >= max_results:
                        break
        idx += 1

    results = merged
    if not results:
        return None, []

    blocks = []
    fetched = 0
    fetch_phase_start = time.time()
    fetch_budget = max(deadline, 18.0)  # 抓取阶段独立预算（不继承搜索阶段的耗时）
    for i, r in enumerate(results, 1):
        content = r.get("snippet") or ""
        kind = "snippet" if content else "none"

        # 抓取正文：优先抓前 fetch_top 个；抓不到有效正文（如 JS 渲染页）时
        # 顺延尝试后面的结果，直到抓满 fetch_top 条有效正文
        if fetched < fetch_top and time.time() - fetch_phase_start < fetch_budget:
            use_proxy = r.get("engine") in GLOBAL_ENGINE_CODES
            body = fetch_page_text(r["url"], max_chars=fetch_chars, timeout=timeout, use_proxy=use_proxy)
            if body and len(body) >= 60 and _looks_like_real_content(body):
                content = body
                fetched += 1
                kind = "body"
        if not content:
            content = "（无法获取内容）"
            kind = "none"

        # 打标记：界面可显示该条资料是「正文/摘要/无内容」
        r["content_kind"] = kind

        blocks.append(f"【资料{i}】标题：{r['title']}\n链接：{r['url']}\n内容：{content}")

    context = "\n\n".join(blocks)
    return context, results


# 不需要联网的输入：过短的词、寒暄语
_GREETING_RE = re.compile(
    r"^(你好|您好|你好呀|hi|hello|hey|在吗|在不在|谢谢|多谢|好的|好|ok|嗯|哦|哈哈|哈喽|早|晚安)+[！!。.？?~～\s]*$",
    re.IGNORECASE,
)


def needs_web_search(text: str) -> bool:
    """判断输入是否需要联网检索"""
    t = text.strip()
    if len(t) < 3:
        return False
    if _GREETING_RE.match(t):
        return False
    # 注：不再跳过纯英文问题——AI 会把英文问题改写成中文搜索词（见
    # llm_utils.ai_generate_search_queries），中文引擎可以正常检索。
    return True


if __name__ == "__main__":
    # 独立测试入口
    import sys

    q = sys.argv[1] if len(sys.argv) > 1 else "帮我查询分析一下最近的新闻"
    print(f"原始问题: {q}")
    print(f"搜索变体: {build_query_variants(q)}\n")

    ctx, res = web_research(q)
    if ctx is None:
        print("❌ 未获取到任何搜索结果")
    else:
        print(f"✅ 共 {len(res)} 条结果，资料块长度 {len(ctx)} 字符")
        engines = {r.get('engine') for r in res}
        print(f"   命中引擎: {engines}\n")
        for r in res:
            print(f"- [{r.get('engine')}] {r['title']}")
            print(f"  {r['url']}")
        print("\n--- 注入提示词的资料块预览（前 600 字）---")
        print(ctx[:600])
