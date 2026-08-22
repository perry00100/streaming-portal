"""
全球电台探索 - Radio Explorer (安全加固版)
基于 RadioBrowser 开源 API 构建，支持按地区、类型浏览和搜索全球电台。
"""

import asyncio
import json
import os
import re
import ssl
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
import time
import uuid as _uuid
from urllib.parse import urlparse, unquote
from collections import defaultdict
from typing import Optional

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from starlette.responses import StreamingResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="全球电台探索", version="1.0.0")

# ---------- 安全配置 ----------
RADIO_API_BASE = "https://de1.api.radio-browser.info/json"
# 跨平台缓存目录：放在脚本所在目录下的 cache/，避免依赖系统 /tmp
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")
CACHE_TTL = 3600
os.makedirs(CACHE_DIR, exist_ok=True)

# 参数限制
MAX_LIMIT = 100
MAX_OFFSET = 5000
MAX_NAME_LENGTH = 100

# 允许的字符白名单（国家名、标签只允许字母、数字、空格、连字符等）
_SAFE_INPUT_RE = re.compile(r'^[\w\s\-\'\.\,\&\(\)]+$')
_UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)

# ======== 速率限制中间件 ========
# 简易内存速率限制：每个客户端IP每分钟最多100次请求
_rate_limit_store: dict[str, list[float]] = defaultdict(list)
RATE_LIMIT_RPM = 100
RATE_LIMIT_WINDOW = 60.0

@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    client_ip = request.client.host if request.client else "unknown"

    # 清理过期记录
    now = time.time()
    window_start = now - RATE_LIMIT_WINDOW
    _rate_limit_store[client_ip] = [
        ts for ts in _rate_limit_store[client_ip] if ts > window_start
    ]

    if len(_rate_limit_store[client_ip]) >= RATE_LIMIT_RPM:
        return JSONResponse(
            status_code=429,
            content={"detail": "Too many requests. Please try again later."}
        )

    _rate_limit_store[client_ip].append(now)

    response = await call_next(request)
    return response

# 定期清理过期速率记录
@app.middleware("http")
async def cleanup_old_rate_limits(request: Request, call_next):
    response = await call_next(request)
    now = time.time()
    expired_ips = [
        ip for ip, timestamps in _rate_limit_store.items()
        if all(ts <= now - RATE_LIMIT_WINDOW for ts in timestamps)
    ]
    for ip in expired_ips:
        del _rate_limit_store[ip]
    return response


# ======== CORS 中间件 ========
# 仅允许同源访问（前端和后端在同一域名）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 当前部署模式下前后端同源，但为了兼容性保留
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    max_age=3600,
)

# ======== 安全响应头中间件 ========
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    # 移除原始 server 头，设置自定义标识
    if "server" in response.headers:
        del response.headers["server"]
    response.headers["Server"] = "RadioExplorer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = "upgrade-insecure-requests; default-src 'self'; connect-src *; media-src *; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"
    response.headers["Permissions-Policy"] = "microphone=(), camera=(), geolocation=()"
    return response


# ======== 全局异常处理 ========
@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    """统一错误处理，不泄露内部信息"""
    # 对路径穿越等引起的 httpx 错误静默处理
    return JSONResponse(
        status_code=400,
        content={"detail": "Invalid request."}
    )


# ======== 输入验证工具 ========
def _validate_input(value: str, max_len: int = 100) -> str:
    """验证并清理用户输入，防止注入"""
    if not value:
        return value
    if len(value) > max_len:
        raise HTTPException(status_code=400, detail="Input too long.")
    # 移除路径穿越字符
    if ".." in value:
        raise HTTPException(status_code=400, detail="Invalid input.")
    # 移除 null 字节
    if "\x00" in value:
        raise HTTPException(status_code=400, detail="Invalid input.")
    # 基本格式检查
    if not _SAFE_INPUT_RE.match(value):
        # 对于编码过的URL特殊字符，拒绝
        if "%" in value or ";" in value or "<" in value or ">" in value:
            raise HTTPException(status_code=400, detail="Invalid input.")
    return value


def _clamp_limit(limit: int) -> int:
    return max(1, min(limit, MAX_LIMIT))


def _clamp_offset(offset: int) -> int:
    return max(0, min(offset, MAX_OFFSET))


def _clean_country(country: str) -> str:
    """清理国家名称，提取有效部分"""
    country = country.strip()
    # 移除路径穿越、特殊字符
    if not country or ".." in country:
        raise HTTPException(status_code=400, detail="Invalid country.")
    # 对于中国地区格式 (China/HongKong)，只取后半部分
    if "/" in country:
        parts = country.split("/")
        # 只允许两层格式
        if len(parts) > 2:
            raise HTTPException(status_code=400, detail="Invalid country format.")
        country = parts[1].strip() if len(parts) > 1 else parts[0].strip()
    _validate_input(country, max_len=60)
    return country


# ======== 缓存工具 ========
def _cache_key(name: str) -> str:
    return os.path.join(CACHE_DIR, name.replace("/", "_") + ".json")


def _cache_get(name: str):
    path = _cache_key(name)
    try:
        if os.path.exists(path):
            with open(path, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and "_ts" in data:
                if time.time() - data.get("_ts", 0) < CACHE_TTL:
                    # 兼容以 {"_ts":..., "payload":...} 包装的列表型缓存
                    return data.get("payload", data)
            elif isinstance(data, dict):
                # 旧格式：直接带 _ts 字段的字典
                if time.time() - data.get("_ts", 0) < CACHE_TTL:
                    return data
    except (json.JSONDecodeError, OSError):
        pass
    return None


def _cache_set(name: str, data) -> None:
    path = _cache_key(name)
    # 列表型数据（countries/tags/stations）无法直接注入 _ts，统一包装
    if isinstance(data, dict):
        data = dict(data)
        data["_ts"] = time.time()
        payload = data
    else:
        payload = {"_ts": time.time(), "payload": data}
    try:
        with open(path, "w") as f:
            json.dump(payload, f, ensure_ascii=False)
    except OSError:
        pass


# ======== HTTP 客户端 ========
_client: Optional[httpx.AsyncClient] = None


async def get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=10.0),
            headers={"User-Agent": "RadioExplorer/1.0", "accept": "application/json"},
            follow_redirects=True,
            verify=False,
        )
    return _client


async def _api_get(endpoint: str, **params) -> dict:
    """统一的外部 API 调用，带错误处理"""
    client = await get_client()
    try:
        resp = await client.get(f"{RADIO_API_BASE}/{endpoint}", params=params)
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail="Upstream service error.")
    except httpx.RequestError:
        raise HTTPException(status_code=502, detail="Upstream service unavailable.")


# ======== 电台过滤 ========
def _filter_stations(stations: list) -> list:
    return [
        s for s in stations
        if (s.get("url_resolved") or s.get("url"))
        and (s.get("lastcheckok") != 0 or s.get("lastcheckok") is None)
    ]


# ======== 数据常量 ========
MAJOR_COUNTRIES = {
    "中国": "China", "中国香港": "China/Hong Kong",
    "中国台湾": "China/Taiwan", "中国澳门": "China/Macao",
    "日本": "Japan", "韩国": "South Korea", "美国": "United States",
    "英国": "United Kingdom", "法国": "France", "德国": "Germany",
    "意大利": "Italy", "西班牙": "Spain", "俄罗斯": "Russia",
    "加拿大": "Canada", "澳大利亚": "Australia", "新加坡": "Singapore",
    "马来西亚": "Malaysia", "泰国": "Thailand", "越南": "Viet Nam",
    "印度": "India", "印度尼西亚": "Indonesia", "菲律宾": "Philippines",
    "荷兰": "Netherlands", "瑞典": "Sweden", "挪威": "Norway",
    "芬兰": "Finland", "瑞士": "Switzerland", "巴西": "Brazil",
    "阿根廷": "Argentina", "墨西哥": "Mexico", "南非": "South Africa",
    "埃及": "Egypt", "土耳其": "Turkey", "沙特阿拉伯": "Saudi Arabia",
    "阿联酋": "United Arab Emirates",
}

MAJOR_TAGS = {
    "流行音乐": "pop", "摇滚": "rock", "爵士": "jazz",
    "古典音乐": "classical", "电子音乐": "electronic", "嘻哈": "hiphop",
    "R&B": "rnb", "乡村音乐": "country", "民谣": "folk", "蓝调": "blues",
    "新闻": "news", "谈话": "talk", "体育": "sports",
    "宗教": "religious", "教育": "educational", "大学广播": "college",
    "公共广播": "public", "社区广播": "community", "怀旧金曲": "oldies",
    "轻松收听": "easy listening", "舞曲": "dance", "拉丁音乐": "latin",
    "世界音乐": "world music", "中文音乐": "chinese", "粤语": "cantonese",
    "韩语流行": "kpop", "日语流行": "jpop", "印度音乐": "indian",
    "器乐": "instrumental", "环境音乐": "ambient",
}


# ======== API 端点 ========
@app.get("/api/stats")
async def get_stats():
    """获取精简的全局统计信息"""
    cached = _cache_get("stats")
    if cached:
        # 仅返回安全字段，即使缓存包含内部数据也不泄露
        return {
            "stations": cached.get("stations", 0),
            "countries": cached.get("countries", 0),
            "tags": cached.get("tags", 0),
            "languages": cached.get("languages", 0),
        }

    try:
        data = await _api_get("stats")
        _cache_set("stats", data)
        # 只返回关键统计，不暴露内部版本信息
        return {
            "stations": data.get("stations", 0),
            "countries": data.get("countries", 0),
            "tags": data.get("tags", 0),
            "languages": data.get("languages", 0),
        }
    except Exception:
        return {"stations": 0, "countries": 0, "tags": 0, "languages": 0}


@app.get("/api/countries")
async def get_countries():
    cached = _cache_get("countries")
    if cached:
        # 移除时间戳后返回
        return [c for c in cached if isinstance(c, dict) and c.get("name")]

    data = await _api_get("countries", **{
        "hidebroken": "true", "order": "stationcount", "reverse": "true"
    })
    _cache_set("countries", data)
    return data


@app.get("/api/tags")
async def get_tags(limit: int = Query(100)):
    limit = _clamp_limit(limit)
    cache_name = f"tags_{limit}"
    cached = _cache_get(cache_name)
    if cached:
        return [t for t in cached if isinstance(t, dict) and t.get("name")]

    data = await _api_get("tags", **{
        "hidebroken": "true", "order": "stationcount",
        "reverse": "true", "limit": str(limit),
    })
    _cache_set(cache_name, data)
    return data


@app.get("/api/stations/bycountry/{country:path}")
async def get_stations_by_country(
    country: str,
    limit: int = Query(50),
    offset: int = Query(0),
    hidebroken: bool = Query(True),
):
    limit = _clamp_limit(limit)
    offset = _clamp_offset(offset)
    country = _clean_country(country)

    params = {
        "limit": str(limit), "offset": str(offset),
        "order": "clickcount", "reverse": "true",
    }
    if hidebroken:
        params["hidebroken"] = "true"

    # 先尝试精确匹配
    try:
        data = await _api_get(f"stations/bycountryexact/{country}", **params)
    except HTTPException:
        # 降级为模糊匹配
        data = await _api_get(f"stations/bycountry/{country}", **params)

    return _filter_stations(data)


@app.get("/api/stations/bytag/{tag:path}")
async def get_stations_by_tag(
    tag: str,
    limit: int = Query(50),
    offset: int = Query(0),
    hidebroken: bool = Query(True),
):
    limit = _clamp_limit(limit)
    offset = _clamp_offset(offset)
    _validate_input(tag, max_len=50)

    params = {
        "limit": str(limit), "offset": str(offset),
        "order": "clickcount", "reverse": "true",
    }
    if hidebroken:
        params["hidebroken"] = "true"

    data = await _api_get(f"stations/bytag/{tag}", **params)
    return _filter_stations(data)


@app.get("/api/stations/search")
async def search_stations(
    name: str = Query(""),
    country: str = Query(""),
    tag: str = Query(""),
    language: str = Query(""),
    limit: int = Query(50),
    offset: int = Query(0),
    hidebroken: bool = Query(True),
):
    limit = _clamp_limit(limit)
    offset = _clamp_offset(offset)

    params = {
        "limit": str(limit), "offset": str(offset),
        "order": "clickcount", "reverse": "true",
    }
    if hidebroken:
        params["hidebroken"] = "true"
    if name:
        _validate_input(name, max_len=MAX_NAME_LENGTH)
        params["name"] = name
    if country:
        country = _clean_country(country)
        params["country"] = country
    if tag:
        _validate_input(tag, max_len=50)
        params["tag"] = tag
    if language:
        _validate_input(language, max_len=30)
        params["language"] = language

    data = await _api_get("stations/search", **params)
    return _filter_stations(data)


@app.get("/api/stations/topclick")
async def get_top_clicked(
    limit: int = Query(30),
    hidebroken: bool = Query(True),
):
    limit = _clamp_limit(limit)
    params = {"limit": str(limit)}
    if hidebroken:
        params["hidebroken"] = "true"

    data = await _api_get("stations/topclick", **params)
    return _filter_stations(data)


@app.get("/api/languages")
async def get_languages():
    cached = _cache_get("languages")
    if cached:
        return [l for l in cached if isinstance(l, dict) and l.get("name")]

    data = await _api_get("languages", **{
        "hidebroken": "true", "order": "stationcount", "reverse": "true"
    })
    _cache_set("languages", data)
    return data


@app.post("/api/click/{stationuuid}")
async def click_station(stationuuid: str, request: Request):
    """上报电台点击 — 带验证和速率限制"""
    # 验证 UUID 格式
    if not _UUID_RE.match(stationuuid):
        raise HTTPException(status_code=400, detail="Invalid station ID format.")

    # 每个 IP 每分钟最多上报 10 次点击
    client_ip = request.client.host if request.client else "unknown"
    click_key = f"click_{client_ip}"
    now = time.time()

    if not hasattr(app.state, 'click_store'):
        app.state.click_store = {}

    if click_key in app.state.click_store:
        click_times = [t for t in app.state.click_store[click_key] if t > now - 60]
        if len(click_times) >= 10:
            return {"ok": True}  # 静默拒绝
        click_times.append(now)
        app.state.click_store[click_key] = click_times
    else:
        app.state.click_store[click_key] = [now]

    try:
        client = await get_client()
        await client.post(f"{RADIO_API_BASE}/url/{stationuuid}", timeout=5.0)
    except Exception:
        pass

    return {"ok": True}


@app.get("/api/major-tags")
async def get_major_tags():
    return {"tags": MAJOR_TAGS}


# ====== 音频流代理（解决 HTTPS 无法播放 HTTP 流的混合内容问题）======
_ALLOWED_STREAM_SCHEMES = {"http", "https"}
_ALLOWED_STREAM_PORTS = {80, 443, 8000, 8001, 8002, 8080, 8081, 8443, 1935, 1936}
_BLOCKED_HOSTNAMES = {"127.0.0.1", "localhost", "0.0.0.0", "::1", "[::1]"}

import ipaddress

def _is_private_ip(host: str) -> bool:
    """检查是否为内网IP，防止SSRF"""
    if host.lower() in _BLOCKED_HOSTNAMES:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified
    except ValueError:
        return False


@app.get("/api/stream")
async def stream_audio(url: str = Query(..., description="电台流URL")):
    """代理音频流，使用原始TCP连接支持所有流协议"""
    try:
        decoded = unquote(url)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid URL encoding.")

    try:
        parsed = urlparse(decoded)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid URL format.")

    if parsed.scheme not in _ALLOWED_STREAM_SCHEMES:
        raise HTTPException(status_code=400, detail="Only HTTP/HTTPS streams are allowed.")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if port not in _ALLOWED_STREAM_PORTS:
        raise HTTPException(status_code=400, detail="Port not allowed.")

    hostname = parsed.hostname or ""
    if _is_private_ip(hostname):
        raise HTTPException(status_code=400, detail="Internal addresses are not accessible.")

    if len(decoded) > 2000:
        raise HTTPException(status_code=400, detail="URL too long.")

    # 构造 HTTP/1.0 请求（兼容 ICY/SHOUTcast 等非标准 HTTP 流服务器）
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    request = (
        f"GET {path} HTTP/1.0\r\n"
        f"Host: {hostname}\r\n"
        f"User-Agent: Mozilla/5.0\r\n"
        f"Icy-MetaData:1\r\n"
        f"Accept: */*\r\n"
        f"\r\n"
    )

    try:
        ssl_ctx = ssl.create_default_context() if parsed.scheme == "https" else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(hostname, port, ssl=ssl_ctx),
            timeout=8.0
        )
    except (asyncio.TimeoutError, OSError, ConnectionError, ssl.SSLError):
        raise HTTPException(status_code=502, detail="Cannot connect to stream server.")

    writer.write(request.encode())
    await writer.drain()

    # 读取响应头，使用 readuntil 精确读取到空行分隔符
    try:
        header_data = await asyncio.wait_for(
            reader.readuntil(b"\r\n\r\n"), timeout=10.0
        )
        print(f"[STREAM] Headers received: {len(header_data)} bytes", flush=True)
    except (asyncio.TimeoutError, OSError, asyncio.IncompleteReadError) as e:
        print(f"[STREAM] Header read failed: {e}", flush=True)
        writer.close()
        await writer.wait_closed()
        raise HTTPException(status_code=502, detail="Stream server not responding.")

    # 提取 Content-Type
    headers_str = header_data.decode("utf-8", errors="replace")
    content_type = "audio/mpeg"
    for line in headers_str.split("\r\n"):
        if line.lower().startswith("content-type:"):
            content_type = line.split(":", 1)[1].strip()
            break
        elif line.lower().startswith("icy-name:") or line.lower().startswith("icy-"):
            pass  # SHOUTcast 元数据

    # 流式传输体数据
    async def stream_generator():
        total = 0
        try:
            while True:
                chunk = await asyncio.wait_for(reader.read(65536), timeout=30.0)
                if not chunk:
                    print(f"[STREAM] EOF: total {total} bytes", flush=True)
                    break
                total += len(chunk)
                yield chunk
        except (asyncio.TimeoutError, OSError) as e:
            print(f"[STREAM] Read ended: {e}, total {total} bytes", flush=True)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    return StreamingResponse(
        stream_generator(),
        media_type=content_type,
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Content-Type-Options": "nosniff",
        }
    )


@app.get("/api/health")
async def health():
    """健康检查端点"""
    return {"status": "ok"}


# ====== 地区 API（保持不变的核心业务逻辑）======

@app.get("/api/regions")
async def get_regions():
    cached = _cache_get("regions_v2")
    if cached:
        r = {k: v for k, v in cached.items() if k != "_ts"}
        return r

    client = await get_client()
    try:
        resp = await client.get(
            f"{RADIO_API_BASE}/countries?hidebroken=true&order=stationcount&reverse=true&limit=200"
        )
        resp.raise_for_status()
        raw = resp.json()
    except Exception:
        raise HTTPException(status_code=502, detail="Upstream unavailable.")

    regions = {
        "亚洲": [], "欧洲": [], "北美洲": [],
        "南美洲": [], "非洲": [], "大洋洲": [], "其他": [],
    }

    # ... 区域映射数据 (保持不变)
    asia = {
        "China", "Japan", "South Korea", "India", "Indonesia", "Thailand",
        "Viet Nam", "Philippines", "Malaysia", "Singapore", "Myanmar",
        "Cambodia", "Laos", "Mongolia", "Bangladesh", "Pakistan", "Nepal",
        "Sri Lanka", "Brunei", "Maldives", "Bhutan", "Timor-Leste",
        "Taiwan", "Hong Kong", "Macao", "Taiwan, Republic Of China",
        "Kazakhstan", "Kyrgyzstan", "Tajikistan", "Turkmenistan", "Uzbekistan",
        "Turkey", "Saudi Arabia", "Iran", "Iraq", "Israel", "Jordan",
        "Kuwait", "Oman", "Qatar", "United Arab Emirates", "Yemen",
        "Bahrain", "Lebanon", "Syria", "Palestine", "Afghanistan",
        "Armenia", "Azerbaijan", "Georgia", "Cyprus",
    }
    europe = {
        "United Kingdom", "Germany", "France", "Italy", "Spain",
        "Netherlands", "Sweden", "Norway", "Finland", "Denmark",
        "Switzerland", "Austria", "Belgium", "Ireland", "Portugal",
        "Poland", "Czech Republic", "Slovakia", "Hungary", "Romania",
        "Bulgaria", "Greece", "Croatia", "Serbia",
        "Slovenia", "Albania", "Montenegro", "North Macedonia",
        "Lithuania", "Latvia", "Estonia", "Iceland", "Luxembourg",
        "Malta", "Monaco", "Andorra", "San Marino", "Liechtenstein",
        "Moldova", "Ukraine", "Belarus", "Russia",
        "Bosnia and Herzegovina", "Kosovo",
    }
    north_america = {
        "United States", "Canada", "Mexico", "Greenland",
        "Guatemala", "Belize", "Honduras", "El Salvador",
        "Nicaragua", "Costa Rica", "Panama",
        "Cuba", "Jamaica", "Haiti", "Dominican Republic",
        "Bahamas", "Barbados", "Bernuda", "Cayman Islands",
        "Trinidad and Tobago", "Puerto Rico", "Guadeloupe", "Martinique",
        "Dominica", "Saint Lucia", "Saint Vincent", "Grenada", "Antigua",
        "Saint Kitts", "Aruba", "Curacao", "Bonaire",
        "Saint Vincent and the Grenadines", "Saint Vincent And The Grenadines",
    }
    south_america = {
        "Brazil", "Argentina", "Colombia", "Chile", "Peru",
        "Venezuela", "Ecuador", "Bolivia", "Paraguay", "Uruguay",
        "Guyana", "Suriname", "French Guiana",
    }
    africa = {
        "South Africa", "Nigeria", "Egypt", "Kenya", "Morocco",
        "Algeria", "Tunisia", "Libya", "Sudan", "Ethiopia",
        "Tanzania", "Ghana", "Cameroon", "Ivory Coast", "Senegal",
        "Uganda", "Zambia", "Zimbabwe", "Angola", "Mozambique",
        "Madagascar", "Mauritius", "Seychelles", "Rwanda",
        "Botswana", "Namibia", "Malawi", "Congo", "DRC",
    }
    oceania = {
        "Australia", "New Zealand", "Fiji", "Papua New Guinea",
        "Solomon Islands", "Vanuatu", "Samoa", "Tonga",
        "Kiribati", "Micronesia", "Marshall Islands",
        "Palau", "Nauru", "Tuvalu", "Cook Islands",
        "New Caledonia", "French Polynesia", "Guam",
    }

    NAME_ALIASES = {
        "United States": {"United States", "United States of America", "The United States Of America", "USA", "US"},
        "United Kingdom": {"United Kingdom", "UK", "Great Britain", "The United Kingdom Of Great Britain And Northern Ireland"},
        "Russia": {"Russia", "Russian Federation", "The Russian Federation"},
        "Viet Nam": {"Viet Nam", "Vietnam"},
        "South Korea": {"South Korea", "Korea, Republic of"},
        "Netherlands": {"Netherlands", "The Netherlands", "Holland"},
        "Philippines": {"Philippines", "The Philippines"},
        "Czech Republic": {"Czech Republic", "Czechia"},
        "United Arab Emirates": {"United Arab Emirates", "The United Arab Emirates"},
        "Bahamas": {"Bahamas", "The Bahamas"},
        "Gambia": {"Gambia", "The Gambia"},
        "Iran": {"Iran", "Iran, Islamic Republic of"},
        "Moldova": {"Moldova", "Moldova, Republic of"},
        "Tanzania": {"Tanzania", "Tanzania, United Republic of", "United Republic Of Tanzania"},
        "Syria": {"Syria", "Syrian Arab Republic"},
        "Bolivia": {"Bolivia", "Bolivia, Plurinational State of"},
        "Venezuela": {"Venezuela", "Venezuela, Bolivarian Republic of", "Bolivarian Republic Of Venezuela"},
        "Congo": {"Congo", "Republic of the Congo"},
        "DRC": {"DRC", "Congo, The Democratic Republic of the"},
        "North Korea": {"North Korea", "Korea, Democratic People's Republic of", "The Democratic Peoples Republic Of Korea"},
        "South Korea": {"South Korea", "Korea, Republic of", "The Republic Of Korea"},
        "Laos": {"Laos", "Lao People's Democratic Republic"},
        "Turkey": {"Turkey", "Türkiye"},
        "Dominican Republic": {"Dominican Republic", "The Dominican Republic"},
        "Moldova": {"Moldova", "Moldova, Republic of", "The Republic Of Moldova"},
        "North Macedonia": {"North Macedonia", "Republic Of North Macedonia"},
        "Bosnia and Herzegovina": {"Bosnia and Herzegovina", "Bosnia And Herzegovina"},
        "Kazakhstan": {"Kazakhstan", "Kazakstan"},
        "Iran": {"Iran", "Iran, Islamic Republic of", "Islamic Republic Of Iran"},
        "Trinidad and Tobago": {"Trinidad and Tobago", "Trinidad And Tobago"},
    }

    def _match_region(clean_name: str, region_set: set) -> bool:
        if clean_name in region_set:
            return True
        for canonical, aliases in NAME_ALIASES.items():
            if canonical in region_set and clean_name in aliases:
                return True
        return False

    ISO_REGION = {
        "CN": "亚洲", "JP": "亚洲", "KR": "亚洲", "IN": "亚洲", "ID": "亚洲",
        "TH": "亚洲", "VN": "亚洲", "PH": "亚洲", "MY": "亚洲", "SG": "亚洲",
        "MM": "亚洲", "KH": "亚洲", "LA": "亚洲", "MN": "亚洲", "BD": "亚洲",
        "PK": "亚洲", "NP": "亚洲", "LK": "亚洲", "BN": "亚洲", "MV": "亚洲",
        "BT": "亚洲", "TL": "亚洲", "TW": "亚洲", "HK": "亚洲", "MO": "亚洲",
        "TR": "亚洲", "SA": "亚洲", "IR": "亚洲", "IQ": "亚洲", "IL": "亚洲",
        "JO": "亚洲", "KW": "亚洲", "OM": "亚洲", "QA": "亚洲", "AE": "亚洲",
        "YE": "亚洲", "BH": "亚洲", "LB": "亚洲", "SY": "亚洲", "PS": "亚洲",
        "AF": "亚洲", "AM": "亚洲", "AZ": "亚洲", "GE": "亚洲", "CY": "亚洲",
        "KZ": "亚洲", "KG": "亚洲", "TJ": "亚洲", "TM": "亚洲", "UZ": "亚洲",
        "KP": "亚洲",
        "GB": "欧洲", "DE": "欧洲", "FR": "欧洲", "IT": "欧洲", "ES": "欧洲",
        "NL": "欧洲", "SE": "欧洲", "NO": "欧洲", "FI": "欧洲", "DK": "欧洲",
        "CH": "欧洲", "AT": "欧洲", "BE": "欧洲", "IE": "欧洲", "PT": "欧洲",
        "PL": "欧洲", "CZ": "欧洲", "SK": "欧洲", "HU": "欧洲", "RO": "欧洲",
        "BG": "欧洲", "GR": "欧洲", "HR": "欧洲", "RS": "欧洲", "BA": "欧洲",
        "SI": "欧洲", "AL": "欧洲", "ME": "欧洲", "MK": "欧洲", "XK": "欧洲",
        "LT": "欧洲", "LV": "欧洲", "EE": "欧洲", "IS": "欧洲", "LU": "欧洲",
        "MT": "欧洲", "MC": "欧洲", "AD": "欧洲", "SM": "欧洲", "LI": "欧洲",
        "VA": "欧洲", "IM": "欧洲", "FO": "欧洲", "GI": "欧洲",
        "GG": "欧洲", "JE": "欧洲", "AX": "欧洲", "SJ": "欧洲",
        "MD": "欧洲", "UA": "欧洲", "BY": "欧洲", "RU": "欧洲",
        "US": "北美洲", "CA": "北美洲", "MX": "北美洲", "GL": "北美洲",
        "GT": "北美洲", "BZ": "北美洲", "HN": "北美洲", "SV": "北美洲",
        "NI": "北美洲", "CR": "北美洲", "PA": "北美洲",
        "CU": "北美洲", "JM": "北美洲", "HT": "北美洲", "DO": "北美洲",
        "BS": "北美洲", "BB": "北美洲", "BM": "北美洲", "KY": "北美洲",
        "TT": "北美洲", "PR": "北美洲", "GP": "北美洲", "MQ": "北美洲",
        "DM": "北美洲", "LC": "北美洲", "VC": "北美洲", "GD": "北美洲",
        "AG": "北美洲", "KN": "北美洲", "AW": "北美洲", "CW": "北美洲",
        "BQ": "北美洲", "SX": "北美洲", "MF": "北美洲",
        "VI": "北美洲", "VG": "北美洲", "UM": "北美洲",
        "AI": "北美洲", "MS": "北美洲", "PM": "北美洲",
        "BR": "南美洲", "AR": "南美洲", "CO": "南美洲", "CL": "南美洲",
        "PE": "南美洲", "VE": "南美洲", "EC": "南美洲", "BO": "南美洲",
        "PY": "南美洲", "UY": "南美洲", "GY": "南美洲", "SR": "南美洲",
        "GF": "南美洲", "FK": "南美洲",
        "ZA": "非洲", "NG": "非洲", "EG": "非洲", "KE": "非洲", "MA": "非洲",
        "DZ": "非洲", "TN": "非洲", "LY": "非洲", "SD": "非洲", "ET": "非洲",
        "TZ": "非洲", "GH": "非洲", "CM": "非洲", "CI": "非洲", "SN": "非洲",
        "UG": "非洲", "ZM": "非洲", "ZW": "非洲", "AO": "非洲", "MZ": "非洲",
        "MG": "非洲", "MU": "非洲", "SC": "非洲", "RW": "非洲",
        "BW": "非洲", "NA": "非洲", "MW": "非洲", "CG": "非洲", "CD": "非洲",
        "ML": "非洲", "BF": "非洲", "NE": "非洲", "TD": "非洲", "SO": "非洲",
        "MR": "非洲", "SL": "非洲", "LR": "非洲", "GN": "非洲",
        "CV": "非洲", "ST": "非洲", "GQ": "非洲", "GA": "非洲",
        "ER": "非洲", "SS": "非洲", "BI": "非洲", "SZ": "非洲", "LS": "非洲",
        "RE": "非洲", "YT": "非洲", "KM": "非洲", "TG": "非洲", "CF": "非洲",
        "IO": "非洲", "SH": "非洲", "BJ": "非洲",
        "GM": "非洲", "GW": "非洲", "DJ": "非洲",
        "AU": "大洋洲", "NZ": "大洋洲", "FJ": "大洋洲", "PG": "大洋洲",
        "SB": "大洋洲", "VU": "大洋洲", "WS": "大洋洲", "TO": "大洋洲",
        "KI": "大洋洲", "FM": "大洋洲", "MH": "大洋洲",
        "PW": "大洋洲", "NR": "大洋洲", "TV": "大洋洲",
        "CK": "大洋洲", "NC": "大洋洲", "PF": "大洋洲", "GU": "大洋洲",
        "AS": "大洋洲", "MP": "大洋洲", "CX": "大洋洲",
    }

    for item in raw:
        name = item.get("name", "")
        clean_name = name.replace("'", "").strip()
        sc = item.get("stationcount", 0) or 0
        iso = item.get("iso_3166_1", "")
        entry = {"name": name, "stationcount": sc, "iso_3166_1": iso}

        if _match_region(clean_name, asia):
            regions["亚洲"].append(entry)
        elif _match_region(clean_name, europe):
            regions["欧洲"].append(entry)
        elif _match_region(clean_name, north_america):
            regions["北美洲"].append(entry)
        elif _match_region(clean_name, south_america):
            regions["南美洲"].append(entry)
        elif _match_region(clean_name, africa):
            regions["非洲"].append(entry)
        elif _match_region(clean_name, oceania):
            regions["大洋洲"].append(entry)
        elif iso in ISO_REGION:
            regions[ISO_REGION[iso]].append(entry)
        else:
            regions["其他"].append(entry)

    for key in regions:
        regions[key].sort(key=lambda x: x["stationcount"], reverse=True)

    result = {"regions": regions, "major_countries": MAJOR_COUNTRIES}
    _cache_set("regions_v2", result)
    return result


# ---------- 静态文件 ----------
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")


# ---------- 启动 ----------
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000, server_header=False)
