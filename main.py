#!/usr/bin/env python3
"""
Streaming Portal - 统一流媒体门户
合并全球电视台 / 电影放映室 / 全球电台探索
单端口 (8000) 部署，统一导航
"""

import os, sys, time, importlib.util
from pathlib import Path

BASE = Path(__file__).parent

# ========== 导入三个子应用 ==========
def import_app(subdir, module_name):
    path = str(BASE / subdir / f"{module_name}.py")
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    # 设置工作目录
    old_cwd = os.getcwd()
    os.chdir(str(BASE / subdir))
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    os.chdir(old_cwd)
    return mod.app

tv_app = import_app("tv", "tv_server")
movie_app = import_app("movie", "movie_server")
radio_app = import_app("radio", "radio_server")

# 预加载 TV 和 Radio 缓存数据
import tv_server, radio_server as _rs
tv_server.load_cache()
# 广播: 更新_radio_browser_cache via direct call

# 修改子应用静态文件挂载路径（适配前缀）
import starlette.routing
# TV: 原本 mount("/static", ...) → 挂载后自动变成 /tv/static/
# Movie: 原本 mount("/static", ...) → 自动变成 /movie/static/
# Radio: 原本 mount("/", StaticFiles(...)) → 挂载后自动变成 /radio/

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

# ========== 安全中间件 ==========
class SecurityMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        ct = response.headers.get("content-type", "")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if "text/html" in ct:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: https:; "
                "media-src 'self' https:; "
                "frame-src https://www.youtube.com https://www.youtube-nocookie.com; "
                "connect-src 'self' https:; "
                "font-src 'self' data:; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "form-action 'self'; "
            )
        return response

class RateLimitMiddleware(BaseHTTPMiddleware):
    _store: dict = {}
    _cleanup = 0.0
    async def dispatch(self, request: Request, call_next):
        from fastapi.responses import JSONResponse
        now = time.time()
        if now - self._cleanup > 300:
            self._store.clear()
            self._cleanup = now
        ip = request.client.host if request.client else "unknown"
        if request.headers.get("X-Forwarded-For"):
            ip = request.headers.get("X-Forwarded-For").split(",")[0].strip()
        ts = self._store.get(ip, [])
        ts = [t for t in ts if now - t < 60]
        if len(ts) >= 400:
            return JSONResponse(status_code=429, content={"error": "请求过于频繁"})
        ts.append(now)
        self._store[ip] = ts
        return await call_next(request)

# ========== 主应用 ==========
app = FastAPI(title="Streaming Portal", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SecurityMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])

# ========== 挂载子应用 ==========
app.mount("/tv", tv_app)
app.mount("/movie", movie_app)
app.mount("/radio", radio_app)

# ========== 门户首页 ==========
LANDING_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#0a0a14"><title>Streaming Portal</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;background:#0a0a14;color:#e8e8f0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px}
.c{max-width:900px;width:100%;text-align:center}
h1{font-size:2.5rem;font-weight:800;margin-bottom:6px;background:linear-gradient(135deg,#e11d48,#a855f7,#3b82f6);-webkit-background-clip:text;-webkit-text-fill-color:transparent}
.sub{color:#6a6a80;margin-bottom:36px;font-size:.95rem}
.g{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-bottom:20px}
.cd{background:#141428;border:1px solid #2a2a40;border-radius:16px;padding:30px 20px;cursor:pointer;transition:all .3s;text-decoration:none;color:inherit}
.cd:hover{transform:translateY(-6px)}
.cd .i{font-size:3.2rem;margin-bottom:10px}
.cd h2{font-size:1.15rem;font-weight:700;margin-bottom:6px}
.cd p{font-size:.8rem;color:#6a6a80;line-height:1.5}
.cd .t{display:inline-block;margin-top:10px;padding:4px 16px;border-radius:12px;font-size:.72rem;font-weight:600;color:#fff}
.t1{background:#e11d48}.t2{background:#a855f7}.t3{background:#3b82f6}
.c1:hover{border-color:#e11d48;box-shadow:0 12px 40px rgba(225,29,72,.15)}
.c2:hover{border-color:#a855f7;box-shadow:0 12px 40px rgba(168,85,247,.15)}
.c3:hover{border-color:#3b82f6;box-shadow:0 12px 40px rgba(59,130,246,.15)}
.f{margin-top:14px;font-size:.75rem;color:#4a4a60}
@media(max-width:600px){.g{grid-template-columns:1fr;gap:12px}h1{font-size:1.6rem}.cd{padding:22px}}
</style></head>
<body>
<div class="c">
<h1>🎬 Streaming Portal</h1>
<p class="sub">三合一 · 电视 / 电影 / 电台</p>
<div class="g">
<a class="cd c1" href="/tv/"><div class="i">📺</div><h2>全球电视台</h2><p>40,000+ 频道 · m3u8 代理播放</p><span class="t t1">进入 &rarr;</span></a>
<a class="cd c2" href="/movie/"><div class="i">🎬</div><h2>电影放映室</h2><p>152 部经典 · YouTube 嵌入播放</p><span class="t t2">进入 &rarr;</span></a>
<a class="cd c3" href="/radio/"><div class="i">📻</div><h2>全球电台探索</h2><p>RadioBrowser · 地区/类型浏览</p><span class="t t3">进入 &rarr;</span></a>
</div>
<div class="f">单端口部署 · 一键导航</div>
</div>
</body>
</html>"""

@app.get("/")
async def portal_index():
    return HTMLResponse(LANDING_PAGE)

@app.get("/api/portal")
async def portal_status():
    return {"portal": "Streaming Portal", "services": ["tv", "movie", "radio"]}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, log_level="warning",
                server_header=False, date_header=False, access_log=False)
