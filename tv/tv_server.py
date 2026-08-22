#!/usr/bin/env python3
"""
全球电视直播网站 - Global TV Live Streaming
后端: FastAPI + 数据缓存
数据源: iptv-org/iptv (GitHub)
"""

import asyncio
import json
import time
import re
import logging
import hashlib
import html as html_module
import ipaddress
import socket
from pathlib import Path
from typing import Optional
from collections import defaultdict, OrderedDict

import httpx
from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ============================================================
# 安全配置
# ============================================================
MAX_REQUESTS_PER_MINUTE = 300     # API请求每IP每分钟上限
MAX_PROXY_PER_MINUTE = 2000       # 流代理段请求每IP每分钟上限
MAX_SEARCH_LENGTH = 100
RATE_LIMIT_WINDOW = 60

# IP限流追踪
_rate_limit_store: dict[str, list[float]] = {}
_rate_limit_cleanup_time = time.time()

# 受信任的源（空列表 = 仅同源）
TRUSTED_ORIGINS = []

# ============================================================
# 安全中间件
# ============================================================

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """添加安全HTTP头"""
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        content_type = response.headers.get("content-type", "")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), interest-cohort=()"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
        # 为HTML响应添加CSP
        if "text/html" in content_type:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: https:; "
                "media-src 'self' blob: https:; "
                "connect-src 'self' https: blob:; "
                "font-src 'self' data:; "
                "frame-src 'none'; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "form-action 'self'; "
            )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """IP级别速率限制"""
    async def dispatch(self, request: Request, call_next):
        global _rate_limit_cleanup_time

        # 定期清理过期记录
        now = time.time()
        if now - _rate_limit_cleanup_time > 300:
            _rate_limit_store.clear()
            _rate_limit_cleanup_time = now

        # 获取客户端IP
        client_ip = request.client.host if request.client else "unknown"
        if request.headers.get("X-Forwarded-For"):
            client_ip = request.headers.get("X-Forwarded-For").split(",")[0].strip()

        # 限流检查
        timestamps = _rate_limit_store.get(client_ip, [])
        timestamps = [t for t in timestamps if now - t < RATE_LIMIT_WINDOW]

        # 流代理路径使用更高限额
        path = request.url.path
        max_req = MAX_PROXY_PER_MINUTE if '/api/proxy/' in path else MAX_REQUESTS_PER_MINUTE

        if len(timestamps) >= max_req:
            return JSONResponse(
                status_code=429,
                content={"error": "请求过于频繁，请稍后再试", "retry_after": RATE_LIMIT_WINDOW}
            )

        timestamps.append(now)
        _rate_limit_store[client_ip] = timestamps

        return await call_next(request)


class HideServerMiddleware(BaseHTTPMiddleware):
    """隐藏服务器信息"""
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        # MutableHeaders 使用 __delitem__ 而非 pop
        try:
            del response.headers["server"]
        except (KeyError, AttributeError):
            pass
        try:
            del response.headers["x-powered-by"]
        except (KeyError, AttributeError):
            pass
        return response


# 创建FastAPI应用
app = FastAPI(
    title="Global TV Live",
    version="2.0.0",
    docs_url=None,       # 禁用公开API文档
    redoc_url=None,       # 禁用ReDoc
    openapi_url=None,     # 禁用OpenAPI schema
)

# 添加安全中间件（顺序重要：最外层先执行）
app.add_middleware(HideServerMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware)

# CORS - 限制性配置
app.add_middleware(
    CORSMiddleware,
    allow_origins=TRUSTED_ORIGINS if TRUSTED_ORIGINS else ["*"],
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["Accept", "Accept-Language", "Content-Type"],
    max_age=3600,
)

# 静态文件
static_dir = Path(__file__).parent / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# ============================================================
# 数据缓存
# ============================================================
CACHE_DIR = Path(__file__).parent / "cache"
CACHE_DIR.mkdir(exist_ok=True)

CHANNELS_CACHE_FILE = CACHE_DIR / "channels.json"
STREAMS_CACHE_FILE = CACHE_DIR / "streams.json"
CACHE_TTL = 3600 * 6  # 6小时缓存

_channels_data = []
_streams_data = {}
_channels_by_country = defaultdict(list)
_channels_by_category = defaultdict(list)
_channels_by_language = defaultdict(list)

# ISO 3166-1 国家代码 -> 中文名称 + 国旗
COUNTRY_MAP = {
    "US": {"name": "美国", "flag": "🇺🇸", "zh": "美国"},
    "CN": {"name": "中国", "flag": "🇨🇳", "zh": "中国"},
    "GB": {"name": "英国", "flag": "🇬🇧", "zh": "英国"},
    "JP": {"name": "日本", "flag": "🇯🇵", "zh": "日本"},
    "KR": {"name": "韩国", "flag": "🇰🇷", "zh": "韩国"},
    "FR": {"name": "法国", "flag": "🇫🇷", "zh": "法国"},
    "DE": {"name": "德国", "flag": "🇩🇪", "zh": "德国"},
    "IN": {"name": "印度", "flag": "🇮🇳", "zh": "印度"},
    "BR": {"name": "巴西", "flag": "🇧🇷", "zh": "巴西"},
    "RU": {"name": "俄罗斯", "flag": "🇷🇺", "zh": "俄罗斯"},
    "IT": {"name": "意大利", "flag": "🇮🇹", "zh": "意大利"},
    "ES": {"name": "西班牙", "flag": "🇪🇸", "zh": "西班牙"},
    "CA": {"name": "加拿大", "flag": "🇨🇦", "zh": "加拿大"},
    "AU": {"name": "澳大利亚", "flag": "🇦🇺", "zh": "澳大利亚"},
    "MX": {"name": "墨西哥", "flag": "🇲🇽", "zh": "墨西哥"},
    "AR": {"name": "阿根廷", "flag": "🇦🇷", "zh": "阿根廷"},
    "TR": {"name": "土耳其", "flag": "🇹🇷", "zh": "土耳其"},
    "SA": {"name": "沙特阿拉伯", "flag": "🇸🇦", "zh": "沙特"},
    "AE": {"name": "阿联酋", "flag": "🇦🇪", "zh": "阿联酋"},
    "EG": {"name": "埃及", "flag": "🇪🇬", "zh": "埃及"},
    "ZA": {"name": "南非", "flag": "🇿🇦", "zh": "南非"},
    "NG": {"name": "尼日利亚", "flag": "🇳🇬", "zh": "尼日利亚"},
    "TH": {"name": "泰国", "flag": "🇹🇭", "zh": "泰国"},
    "VN": {"name": "越南", "flag": "🇻🇳", "zh": "越南"},
    "ID": {"name": "印度尼西亚", "flag": "🇮🇩", "zh": "印度尼西亚"},
    "PH": {"name": "菲律宾", "flag": "🇵🇭", "zh": "菲律宾"},
    "MY": {"name": "马来西亚", "flag": "🇲🇾", "zh": "马来西亚"},
    "SG": {"name": "新加坡", "flag": "🇸🇬", "zh": "新加坡"},
    "HK": {"name": "中国香港", "flag": "🇭🇰", "zh": "香港"},
    "TW": {"name": "中国台湾", "flag": "🇨🇳", "zh": "台湾"},
    "MO": {"name": "中国澳门", "flag": "🇨🇳", "zh": "澳门"},
    "PT": {"name": "葡萄牙", "flag": "🇵🇹", "zh": "葡萄牙"},
    "NL": {"name": "荷兰", "flag": "🇳🇱", "zh": "荷兰"},
    "BE": {"name": "比利时", "flag": "🇧🇪", "zh": "比利时"},
    "CH": {"name": "瑞士", "flag": "🇨🇭", "zh": "瑞士"},
    "SE": {"name": "瑞典", "flag": "🇸🇪", "zh": "瑞典"},
    "NO": {"name": "挪威", "flag": "🇳🇴", "zh": "挪威"},
    "DK": {"name": "丹麦", "flag": "🇩🇰", "zh": "丹麦"},
    "FI": {"name": "芬兰", "flag": "🇫🇮", "zh": "芬兰"},
    "PL": {"name": "波兰", "flag": "🇵🇱", "zh": "波兰"},
    "UA": {"name": "乌克兰", "flag": "🇺🇦", "zh": "乌克兰"},
    "GR": {"name": "希腊", "flag": "🇬🇷", "zh": "希腊"},
    "IE": {"name": "爱尔兰", "flag": "🇮🇪", "zh": "爱尔兰"},
    "AT": {"name": "奥地利", "flag": "🇦🇹", "zh": "奥地利"},
    "CL": {"name": "智利", "flag": "🇨🇱", "zh": "智利"},
    "CO": {"name": "哥伦比亚", "flag": "🇨🇴", "zh": "哥伦比亚"},
    "PE": {"name": "秘鲁", "flag": "🇵🇪", "zh": "秘鲁"},
    "IL": {"name": "以色列", "flag": "🇮🇱", "zh": "以色列"},
    "IR": {"name": "伊朗", "flag": "🇮🇷", "zh": "伊朗"},
    "IQ": {"name": "伊拉克", "flag": "🇮🇶", "zh": "伊拉克"},
    "PK": {"name": "巴基斯坦", "flag": "🇵🇰", "zh": "巴基斯坦"},
    "BD": {"name": "孟加拉国", "flag": "🇧🇩", "zh": "孟加拉国"},
    "KZ": {"name": "哈萨克斯坦", "flag": "🇰🇿", "zh": "哈萨克斯坦"},
    "NZ": {"name": "新西兰", "flag": "🇳🇿", "zh": "新西兰"},
    "DO": {"name": "多米尼加", "flag": "🇩🇴", "zh": "多米尼加"},
    "CU": {"name": "古巴", "flag": "🇨🇺", "zh": "古巴"},
    "VE": {"name": "委内瑞拉", "flag": "🇻🇪", "zh": "委内瑞拉"},
}

# 分类中英文对照
CATEGORY_MAP = {
    "general": "综合", "news": "新闻", "sports": "体育", "entertainment": "娱乐",
    "music": "音乐", "movies": "电影", "kids": "儿童", "religious": "宗教",
    "education": "教育", "science": "科学", "documentary": "纪录片",
    "business": "商业", "weather": "天气", "travel": "旅游", "cooking": "美食",
    "culture": "文化", "legislative": "立法", "lifestyle": "生活",
    "series": "电视剧", "outdoor": "户外", "shop": "购物", "auto": "汽车",
    "animals": "动物", "family": "家庭", "comedy": "喜剧", "history": "历史",
    "xxx": "成人(已过滤)",
}

# ISO 639-3 语言代码映射 (常用)
LANGUAGE_MAP = {
    "eng": "English", "zho": "中文", "jpn": "日本語", "kor": "한국어",
    "spa": "Español", "fra": "Français", "deu": "Deutsch", "ita": "Italiano",
    "por": "Português", "rus": "Русский", "ara": "العربية", "hin": "हिन्दी",
    "tur": "Türkçe", "vie": "Tiếng Việt", "tha": "ไทย", "ind": "Bahasa Indonesia",
    "msa": "Bahasa Melayu", "nld": "Nederlands", "pol": "Polski",
    "ukr": "Українська", "swe": "Svenska", "dan": "Dansk", "fin": "Suomi",
    "nor": "Norsk", "ces": "Čeština", "ron": "Română", "bul": "Български",
    "hrv": "Hrvatski", "srp": "Српски", "heb": "עברית", "fas": "فارسی",
    "urd": "اردو", "ben": "বাংলা", "tam": "தமிழ்", "tel": "తెలుగు",
    "mar": "मराठी", "guj": "ગુજરાતી", "kan": "ಕನ್ನಡ", "mal": "മലയാളം",
    "pan": "ਪੰਜਾਬੀ", "fil": "Filipino", "cat": "Català", "eus": "Euskara",
    "glg": "Galego", "slk": "Slovenčina", "slv": "Slovenščina",
    "lit": "Lietuvių", "lav": "Latviešu", "est": "Eesti",
    "ell": "Ελληνικά", "hye": "Հայերեն", "kat": "ქართული",
    "aze": "Azərbaycan", "kaz": "Қазақша", "uzb": "O'zbek",
}


# 内网/私有地址黑名单（字符串快速拦截）
_PRIVATE_HOST_FRAGMENTS = (
    '127.0.0.1', 'localhost', '0.0.0.0', '::1', '169.254.', '10.',
    '172.16.', '172.17.', '172.18.', '172.19.', '172.2', '172.3',
    '192.168.', '100.6', '100.64.', '100.65', '100.66', '100.67',
    '100.68', '100.69', '100.7', '100.8', '100.9', '100.1', '100.11',
    '100.12', '100.13', '100.14', '100.15', '100.16', '100.17',
    '100.18', '100.19', '100.2', '100.3', '100.4', '100.5',
    'fe80:', 'fc00:', 'fd00:', '::',
)


def _is_blocked_host(host: str) -> bool:
    """是否为内网/私有/保留地址（防止 SSRF）"""
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return True
    if host in ("localhost", "0.0.0.0", "::1", "[::1]"):
        return True
    if any(frag in host for frag in _PRIVATE_HOST_FRAGMENTS):
        return True
    # 解析域名并校验每个 IP
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, ValueError):
        return True  # 解析失败一律拒绝（fail closed）
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except (ValueError, IndexError, TypeError):
            continue
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_unspecified or ip.is_reserved):
            return True
    return False


def sanitize_input(value: Optional[str], max_length: int = 100) -> Optional[str]:
    """清理用户输入，防止注入攻击"""
    if value is None:
        return None
    # 截断长度
    value = value.strip()[:max_length]
    # 移除危险字符
    value = re.sub(r'[<>{}[\];&|`$()\\]', '', value)
    # HTML实体编码
    value = html_module.escape(value)
    return value if value else None


async def fetch_json(url: str, timeout: int = 30) -> dict | list:
    """获取 JSON 数据"""
    async with httpx.AsyncClient(timeout=timeout, verify=False) as client:
        resp = await client.get(url, follow_redirects=True)
        resp.raise_for_status()
        return resp.json()


async def fetch_text(url: str, timeout: int = 30) -> str:
    """获取文本数据"""
    async with httpx.AsyncClient(timeout=timeout, verify=False) as client:
        resp = await client.get(url, follow_redirects=True)
        resp.raise_for_status()
        return resp.text


def parse_m3u(content: str) -> list[dict]:
    """解析 M3U 播放列表"""
    channels = []
    lines = content.strip().split("\n")
    current = {}
    for line in lines:
        line = line.strip()
        if line.startswith("#EXTINF:"):
            # 解析 EXTINF 标签
            info = line[len("#EXTINF:"):]
            # 提取属性
            attrs = {}
            name = ""
            # 尝试解析属性格式
            attr_match = re.findall(r'(\w+(?:-\w+)*)="([^"]*)"', info)
            for key, val in attr_match:
                attrs[key] = val
            # 提取频道名称 (在逗号后面)
            comma_idx = info.rfind(",")
            if comma_idx >= 0:
                name = info[comma_idx + 1:].strip()
            current = {
                "name": name,
                "tvg_id": attrs.get("tvg-id", ""),
                "tvg_name": attrs.get("tvg-name", name),
                "tvg_logo": attrs.get("tvg-logo", ""),
                "group_title": attrs.get("group-title", ""),
                "url": "",
            }
        elif line and not line.startswith("#") and current:
            current["url"] = line
            channels.append(current)
            current = {}
    return channels


def load_cache():
    """从缓存加载数据"""
    global _channels_data, _streams_data
    global _channels_by_country, _channels_by_category, _channels_by_language

    if CHANNELS_CACHE_FILE.exists():
        try:
            with open(CHANNELS_CACHE_FILE, "r") as f:
                _channels_data = json.load(f)
            logger.info(f"从缓存加载了 {len(_channels_data)} 个频道")
        except Exception as e:
            logger.error(f"加载频道缓存失败: {e}")

    if STREAMS_CACHE_FILE.exists():
        try:
            with open(STREAMS_CACHE_FILE, "r") as f:
                _streams_data = json.load(f)
            logger.info(f"从缓存加载了 {len(_streams_data)} 个流")
        except Exception as e:
            logger.error(f"加载流缓存失败: {e}")

    _rebuild_indexes()


def save_cache():
    """保存数据到缓存"""
    try:
        with open(CHANNELS_CACHE_FILE, "w") as f:
            json.dump(_channels_data, f, ensure_ascii=False)
        with open(STREAMS_CACHE_FILE, "w") as f:
            json.dump(_streams_data, f, ensure_ascii=False)
        logger.info("缓存已保存")
    except Exception as e:
        logger.error(f"保存缓存失败: {e}")


def _rebuild_indexes():
    """重建索引"""
    global _channels_by_country, _channels_by_category, _channels_by_language
    _channels_by_country = defaultdict(list)
    _channels_by_category = defaultdict(list)
    _channels_by_language = defaultdict(list)

    for ch in _channels_data:
        country = ch.get("country", "")
        if country:
            _channels_by_country[country].append(ch)
        for cat in ch.get("categories", []):
            _channels_by_category[cat].append(ch)


async def refresh_data():
    """从 iptv-org API 刷新数据"""
    global _channels_data, _streams_data

    try:
        # 获取频道列表
        logger.info("正在从 iptv-org API 获取频道数据...")
        channels = await fetch_json("https://iptv-org.github.io/api/channels.json")
        # 过滤 NSFW
        channels = [ch for ch in channels if not ch.get("is_nsfw", False)]
        _channels_data = channels
        logger.info(f"获取到 {len(_channels_data)} 个频道 (已过滤NSFW)")

        # 获取流数据
        logger.info("正在从 iptv-org API 获取流数据...")
        streams_raw = await fetch_json("https://iptv-org.github.io/api/streams.json")
        _streams_data = {}
        for s in streams_raw:
            channel_id = s.get("channel", "")
            url = s.get("url", "")
            if channel_id and url:
                if channel_id not in _streams_data:
                    _streams_data[channel_id] = []
                _streams_data[channel_id].append(url)
        logger.info(f"获取到 {len(_streams_data)} 个频道的流链接")

        _rebuild_indexes()
        save_cache()
        return True
    except Exception as e:
        logger.error(f"刷新数据失败: {e}")
        return False


@app.on_event("startup")
async def startup():
    """启动时加载/刷新数据"""
    # 禁用 SSL 警告
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    load_cache()
    if not _channels_data:
        logger.info("缓存为空，开始获取数据...")
        await refresh_data()
    else:
        # 后台刷新
        asyncio.create_task(refresh_data())


# ============================================================
# API 路由
# ============================================================

@app.get("/api/status")
async def api_status():
    """API 状态"""
    return {
        "status": "ok",
        "total_channels": len(_channels_data),
        "total_streams": len(_streams_data),
        "countries": len(_channels_by_country),
        "categories": len(_channels_by_category),
        "timestamp": int(time.time()),
    }


@app.get("/api/channels")
async def api_channels(
    search: Optional[str] = Query(None, description="搜索关键词"),
    country: Optional[str] = Query(None, description="国家代码 (ISO 3166-1 alpha-2)"),
    category: Optional[str] = Query(None, description="分类"),
    language: Optional[str] = Query(None, description="语言代码 (ISO 639-3)"),
    has_stream: bool = Query(True, description="仅显示有播放流的频道"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(50, ge=1, le=200, description="每页数量"),
):
    """获取频道列表，支持搜索和过滤"""
    # 安全清理输入参数
    search = sanitize_input(search, MAX_SEARCH_LENGTH)
    country = sanitize_input(country, 5)
    category = sanitize_input(category, 30)
    language = sanitize_input(language, 10)

    results = _channels_data

    # 仅显示有流的频道
    if has_stream:
        results = [ch for ch in results if ch.get("id", "") in _streams_data]

    # 搜索
    if search:
        s = search.lower()
        results = [
            ch for ch in results
            if s in ch.get("name", "").lower()
            or any(s in alt.lower() for alt in ch.get("alt_names", []))
        ]

    # 国家过滤
    if country:
        results = [ch for ch in results if ch.get("country", "").upper() == country.upper()]

    # 分类过滤
    if category:
        results = [
            ch for ch in results
            if category.lower() in [c.lower() for c in ch.get("categories", [])]
        ]

    # 语言过滤
    if language:
        results = [
            ch for ch in results
            if language.lower() in [l.lower() for l in ch.get("languages", [])]
        ]

    total = len(results)
    start = (page - 1) * page_size
    end = start + page_size
    page_results = results[start:end]

    # 附加流链接和地区信息
    enriched = []
    for ch in page_results:
        ch_id = ch.get("id", "")
        country_code = ch.get("country", "")
        country_info = COUNTRY_MAP.get(country_code, {"name": country_code, "flag": "🌍", "zh": country_code})
        enriched.append({
            "id": ch_id,
            "name": ch.get("name", ""),
            "country": country_code,
            "country_name": country_info.get("zh", country_code),
            "country_flag": country_info.get("flag", "🌍"),
            "categories": ch.get("categories", []),
            "category_names": [CATEGORY_MAP.get(c, c) for c in ch.get("categories", [])],
            "logo": ch.get("logo", ""),
            "website": ch.get("website", ""),
            "streams": _streams_data.get(ch_id, []),
            "has_stream": ch_id in _streams_data,
        })

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
        "channels": enriched,
    }


@app.get("/api/countries")
async def api_countries():
    """获取国家列表及频道数量"""
    result = []
    for code, ch_list in sorted(_channels_by_country.items()):
        info = COUNTRY_MAP.get(code, {"name": code, "flag": "🌍", "zh": code})
        result.append({
            "code": code,
            "name": info.get("zh", code),
            "flag": info.get("flag", "🌍"),
            "count": len(ch_list),
        })
    result.sort(key=lambda x: x["count"], reverse=True)
    return {"countries": result}


@app.get("/api/categories")
async def api_categories():
    """获取分类列表及频道数量"""
    result = []
    for cat, ch_list in sorted(_channels_by_category.items()):
        if cat == "xxx":
            continue
        result.append({
            "code": cat,
            "name": CATEGORY_MAP.get(cat, cat),
            "count": len(ch_list),
        })
    result.sort(key=lambda x: x["count"], reverse=True)
    return {"categories": result}


@app.get("/api/stream/{channel_id}")
async def api_stream(channel_id: str):
    """获取频道流链接（URL验证防止SSRF）"""
    if not re.match(r'^[a-zA-Z0-9_.-]{1,100}$', channel_id):
        raise HTTPException(status_code=400, detail="无效的频道ID")

    streams = _streams_data.get(channel_id, [])
    if not streams:
        raise HTTPException(status_code=404, detail="该频道暂无可用流")

    # 过滤：只保留浏览器可播放的流（排除YouTube/RTMP/RTSP等）
    safe_streams = []
    for url in streams:
        if not re.match(r'^https?://[a-zA-Z0-9._\-/:?=&%#+~@\[\]]+$', url, re.IGNORECASE):
            continue
        parsed = url.lower()
        # 屏蔽内网地址
        if any(bad in parsed for bad in ['127.0.0.1', 'localhost', '0.0.0.0', '::1', '169.254.', '10.', '172.16.', '192.168.']):
            continue
        # 屏蔽浏览器无法播放的流
        if any(bad in parsed for bad in ['youtube.com', 'youtu.be', 'rtmp://', 'rtsp://', 'twitch.tv', 'dailymotion.com', 'vimeo.com']):
            continue
        safe_streams.append(url)

    if not safe_streams:
        raise HTTPException(status_code=404, detail="该频道暂无浏览器可播放的流")

    return {"channel_id": channel_id, "streams": safe_streams, "proxy_base": "/api/proxy/playlist?url="}


# ============================================================
# 流代理（穿透CORS）
# ============================================================
import urllib.parse as urlparse_mod
from urllib.parse import urlparse as _urlparse, urljoin

@app.get("/api/proxy/playlist")
async def proxy_playlist(url: str = Query(..., description="原始m3u8地址")):
    """代理m3u8播放列表，重写片段URL经由本代理"""
    if not re.match(r'^https?://[a-zA-Z0-9._\-/:?=&%#+~@\[\]]+$', url, re.IGNORECASE):
        raise HTTPException(status_code=400, detail="无效的URL")

    parsed = _urlparse(url)
    if _is_blocked_host(parsed.hostname):
        raise HTTPException(status_code=400, detail="禁止访问内网地址")
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    path_base = parsed.path.rsplit("/", 1)[0] + "/" if "/" in parsed.path else "/"

    try:
        async with httpx.AsyncClient(timeout=15, verify=False, follow_redirects=True) as client:
            resp = await client.get(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "*/*",
                "Origin": base_url,
                "Referer": base_url + "/",
            })
            resp.raise_for_status()
            content = resp.text
    except Exception as e:
        logger.warning(f"代理获取失败: {url} - {e}")
        raise HTTPException(status_code=502, detail=f"流获取失败: {str(e)[:100]}")

    # 重写所有片段URL
    rewritten_lines = []
    for line in content.split("\n"):
        line_stripped = line.rstrip("\r")
        if line_stripped and not line_stripped.startswith("#"):
            segment_url = line_stripped.strip()
            # 处理相对URL -> 补全为绝对URL
            if not segment_url.startswith("http"):
                if segment_url.startswith("/"):
                    segment_url = base_url + segment_url
                else:
                    # 先拼接path_base，再拼接base_url
                    segment_url = base_url + path_base + segment_url
            # 输出调试信息
            logger.debug(f"代理重写: {line_stripped[:60]} -> {segment_url[:100]}")
            encoded = urlparse_mod.quote(segment_url, safe="")
            # Master playlist 的变体URL（.m3u8）用 playlist代理；TS段用 segment代理
            if segment_url.endswith('.m3u8'):
                rewritten_lines.append(f"/api/proxy/playlist?url={encoded}")
            else:
                rewritten_lines.append(f"/api/proxy/segment?url={encoded}")
        else:
            # 保留注释行，但重写其中的 URI= 属性（KEY/MAP等）
            rewritten_line = line_stripped
            uri_match = re.search(r'URI="([^"]*)"', line_stripped)
            if uri_match:
                key_url = uri_match.group(1)
                if key_url and not key_url.startswith("http") and not key_url.startswith("/api/proxy/"):
                    if key_url.startswith("/"):
                        key_url = base_url + key_url
                    else:
                        key_url = path_base + key_url
                    encoded_key = urlparse_mod.quote(key_url, safe="")
                    rewritten_line = line_stripped.replace(uri_match.group(1), f"/api/proxy/segment?url={encoded_key}")
            rewritten_lines.append(rewritten_line)

    return Response(
        content="\n".join(rewritten_lines),
        media_type="application/vnd.apple.mpegurl",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        }
    )


@app.get("/api/proxy/segment")
async def proxy_segment(url: str = Query(..., description="原始TS片段地址")):
    """代理TS视频片段"""
    if not re.match(r'^https?://[a-zA-Z0-9._\-/:?=&%#+~@\[\]]+$', url, re.IGNORECASE):
        raise HTTPException(status_code=400, detail="无效的URL")

    parsed_seg = _urlparse(url)
    if _is_blocked_host(parsed_seg.hostname):
        raise HTTPException(status_code=400, detail="禁止访问内网地址")

    try:
        async with httpx.AsyncClient(timeout=20, verify=False, follow_redirects=True) as client:
            resp = await client.get(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            })
            resp.raise_for_status()
            return Response(
                content=resp.content,
                media_type=resp.headers.get("content-type", "video/mp2t"),
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Cache-Control": "public, max-age=3600",
                    "Accept-Ranges": "bytes",
                }
            )
    except Exception as e:
        logger.warning(f"代理段失败: {url} - {e}")
        raise HTTPException(status_code=502, detail=f"段获取失败")


@app.get("/api/debug/proxy")
async def debug_proxy(url: str = Query(...)):
    """调试代理URL重写"""
    parsed = _urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    path_base = parsed.path.rsplit("/", 1)[0] + "/" if "/" in parsed.path else "/"

    try:
        async with httpx.AsyncClient(timeout=15, verify=False, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            raw = resp.text
    except Exception as e:
        return {"error": str(e)}

    first_url_line = None
    first_result = None
    for line in raw.split("\n"):
        line_s = line.rstrip("\r")
        if line_s and not line_s.startswith("#"):
            seg = line_s.strip()
            if not seg.startswith("http"):
                if seg.startswith("/"):
                    seg = base_url + seg
                else:
                    seg = path_base + seg
            first_url_line = line_s
            first_result = seg
            break

    return {
        "url": url,
        "base_url": base_url,
        "path_base": path_base,
        "raw_line_count": len(raw.split("\n")),
        "first_url_line": first_url_line,
        "first_result": first_result,
        "is_absolute": first_result.startswith("http") if first_result else False,
    }


# ============================================================
# 前端页面
# ============================================================

@app.get("/api/health")
async def health_check():
    """健康检查"""
    return {"status": "healthy", "timestamp": int(time.time())}

@app.get("/", response_class=HTMLResponse)
async def index():
    """主页面"""
    html_path = static_dir / "index.html"
    if html_path.exists():
        return HTMLResponse(html_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>Global TV - 前端文件未找到</h1>", status_code=404)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8888,
        log_level="warning",
        server_header=False,
        date_header=False,
        access_log=False,
        timeout_keep_alive=30,
        limit_concurrency=200,
        limit_max_requests=10000,
    )
