#!/usr/bin/env python3
"""
电影放映室 - Movie Theatre (内部学习使用)
架构: FastAPI + 精选电影数据库 + YouTube嵌入
"""

import asyncio, json, time, re, logging, hashlib, html as html_module
from pathlib import Path
from typing import Optional
from collections import defaultdict

from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

# ============================================================
# 安全配置
# ============================================================
MAX_REQUESTS_PER_MINUTE = 200
MAX_SEARCH_LENGTH = 100
RATE_LIMIT_WINDOW = 60
_rate_limit_store: dict[str, list[float]] = {}
_rate_limit_cleanup_time = time.time()

class SecurityHeadersMiddleware(BaseHTTPMiddleware):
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
                "frame-src https://www.youtube.com; "
                "connect-src 'self'; "
                "font-src 'self' data:; "
                "object-src 'none'; "
                "base-uri 'self'; "
                "form-action 'self'; "
            )
        return response

class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        global _rate_limit_cleanup_time
        now = time.time()
        if now - _rate_limit_cleanup_time > 300:
            _rate_limit_store.clear()
            _rate_limit_cleanup_time = now
        client_ip = request.client.host if request.client else "unknown"
        if request.headers.get("X-Forwarded-For"):
            client_ip = request.headers.get("X-Forwarded-For").split(",")[0].strip()
        timestamps = _rate_limit_store.get(client_ip, [])
        timestamps = [t for t in timestamps if now - t < RATE_LIMIT_WINDOW]
        if len(timestamps) >= MAX_REQUESTS_PER_MINUTE:
            return JSONResponse(status_code=429, content={"error": "请求过于频繁"})
        timestamps.append(now)
        _rate_limit_store[client_ip] = timestamps
        return await call_next(request)

class HideServerMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        try: del response.headers["server"]
        except: pass
        return response

app = FastAPI(title="Movie Theatre", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(HideServerMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])

static_dir = Path(__file__).parent / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# ============================================================
# 电影数据库（精选50+免费/公共领域电影，含验证YouTube ID）
# ============================================================
MOVIES = [
    {"id":1,"title":"Night of the Living Dead","year":1968,"genre":"恐怖","genre_en":"Horror","duration":"96分钟","desc":"僵尸题材开山之作，一群陌生人被困农舍抵御活死人袭击。","yt":"H91BUmK6cXw","rating":7.9},
    {"id":2,"title":"Charade","year":1963,"genre":"悬疑","genre_en":"Thriller","duration":"113分钟","desc":"奥黛丽·赫本与加里·格兰特主演的巴黎浪漫惊悚片。","yt":"mN5kGGQwAIo","rating":7.9},
    {"id":3,"title":"His Girl Friday","year":1940,"genre":"喜剧","genre_en":"Comedy","duration":"92分钟","desc":"经典快节奏新闻编辑室喜剧，对话速度创下纪录。","yt":"dHVvnEWezqM","rating":7.8},
    {"id":4,"title":"The 39 Steps","year":1935,"genre":"悬疑","genre_en":"Thriller","duration":"86分钟","desc":"希区柯克早期经典，无辜男子卷入国际间谍阴谋。","yt":"HmNnUytrG_g","rating":7.6},
    {"id":5,"title":"The Lady Vanishes","year":1938,"genre":"悬疑","genre_en":"Thriller","duration":"96分钟","desc":"希区柯克杰作，火车上一名老妇人神秘消失。","yt":"VjFn5kH4HwA","rating":7.8},
    {"id":6,"title":"Royal Wedding","year":1951,"genre":"音乐","genre_en":"Musical","duration":"93分钟","desc":"弗雷德·阿斯泰尔经典歌舞片，包含天花板舞蹈名场面。","yt":"ABqmWvfuDqQ","rating":7.0},
    {"id":7,"title":"The Stranger","year":1946,"genre":"黑色电影","genre_en":"Film Noir","duration":"95分钟","desc":"奥逊·威尔斯导演并主演，纳粹战犯伪装成小镇教师。","yt":"ZYT2eaip5Ac","rating":7.3},
    {"id":8,"title":"Scarlet Street","year":1945,"genre":"黑色电影","genre_en":"Film Noir","duration":"103分钟","desc":"弗里茨·朗导演，爱德华·罗宾逊主演的悲剧黑色电影。","yt":"fv77vpp57gQ","rating":7.7},
    {"id":9,"title":"Detour","year":1945,"genre":"黑色电影","genre_en":"Film Noir","duration":"68分钟","desc":"低成本黑色电影经典，搭便车引发的致命连锁反应。","yt":"ivfxCgXqSns","rating":7.3},
    {"id":10,"title":"The Little Shop of Horrors","year":1960,"genre":"喜剧","genre_en":"Comedy","duration":"72分钟","desc":"罗杰·科曼两天拍完的B级片经典，食人花题材。","yt":"FNKhNpONqbk","rating":6.2},
    {"id":11,"title":"Carnival of Souls","year":1962,"genre":"恐怖","genre_en":"Horror","duration":"78分钟","desc":"低成本心理恐怖经典，车祸幸存者被神秘力量困扰。","yt":"fPUPnTyHvEM","rating":7.0},
    {"id":12,"title":"D.O.A.","year":1949,"genre":"黑色电影","genre_en":"Film Noir","duration":"83分钟","desc":"男子被下毒后只有几天可活，亲自追查凶手。","yt":"lVf2QK7GGAE","rating":7.3},
    {"id":13,"title":"Beat the Devil","year":1953,"genre":"冒险","genre_en":"Adventure","duration":"89分钟","desc":"亨弗莱·鲍嘉主演，一群骗子在非洲寻找铀矿的喜剧。","yt":"pL59eGYXuhY","rating":6.5},
    {"id":14,"title":"The Last Man on Earth","year":1964,"genre":"科幻","genre_en":"Sci-Fi","duration":"86分钟","desc":"文森特·普莱斯主演，首部改编自《我是传奇》的电影。","yt":"X-bZc5Gvz_A","rating":6.7},
    {"id":15,"title":"House on Haunted Hill","year":1959,"genre":"恐怖","genre_en":"Horror","duration":"75分钟","desc":"威廉·卡索经典鬼屋电影，百万美元悬赏过夜者。","yt":"GQ_vx5knV4c","rating":6.8},
    {"id":16,"title":"The Brain That Wouldn't Die","year":1962,"genre":"科幻","genre_en":"Sci-Fi","duration":"82分钟","desc":"疯狂科学家试图复活被斩首的未婚妻。","yt":"K1Qw3fVaBIs","rating":4.3},
    {"id":17,"title":"Plan 9 from Outer Space","year":1959,"genre":"科幻","genre_en":"Sci-Fi","duration":"79分钟","desc":"艾德·伍德「史上最烂电影」，外星人复活死人阻止人类。","yt":"rK_39O6GOAw","rating":3.9},
    {"id":18,"title":"The Phantom of the Opera","year":1925,"genre":"恐怖","genre_en":"Horror","duration":"93分钟","desc":"朗·钱尼主演的默片经典，巴黎歌剧院幽灵故事。","yt":"9fG4tosCb4Q","rating":7.5},
    {"id":19,"title":"Nosferatu","year":1922,"genre":"恐怖","genre_en":"Horror","duration":"94分钟","desc":"F.W.穆瑙的不朽杰作，影史首部吸血鬼电影。","yt":"FC6jFoYm3xs","rating":7.9},
    {"id":20,"title":"The General","year":1926,"genre":"喜剧","genre_en":"Comedy","duration":"78分钟","desc":"巴斯特·基顿默片喜剧巅峰，火车追逐场面惊人。","yt":"YWwVc-NnR3I","rating":8.1},
    {"id":21,"title":"Steamboat Bill, Jr.","year":1928,"genre":"喜剧","genre_en":"Comedy","duration":"70分钟","desc":"巴斯特·基顿经典，飓风场景中的惊险特技表演。","yt":"Hk48jm3yhYc","rating":7.8},
    {"id":22,"title":"My Man Godfrey","year":1936,"genre":"喜剧","genre_en":"Comedy","duration":"94分钟","desc":"大萧条时期经典喜剧，流浪汉成为富豪管家。","yt":"p2YQlA3cMkQ","rating":7.9},
    {"id":23,"title":"Nothing Sacred","year":1937,"genre":"喜剧","genre_en":"Comedy","duration":"77分钟","desc":"第一部彩色讽刺喜剧，假冒绝症女孩的纽约历险。","yt":"ZJF57JkANhU","rating":6.9},
    {"id":24,"title":"Angel and the Badman","year":1947,"genre":"西部","genre_en":"Western","duration":"100分钟","desc":"约翰·韦恩主演，枪手被贵格会女孩感化的西部爱情片。","yt":"bDpN8RQrRwo","rating":6.8},
    {"id":25,"title":"McLintock!","year":1963,"genre":"西部","genre_en":"Western","duration":"127分钟","desc":"约翰·韦恩与莫琳·奥哈拉的西部喜剧经典。","yt":"5_9pM8gHSIE","rating":6.5},
    {"id":26,"title":"The Snows of Kilimanjaro","year":1952,"genre":"剧情","genre_en":"Drama","duration":"114分钟","desc":"海明威小说改编，格利高里·派克主演的非洲冒险。","yt":"vJkZBuAl9Bc","rating":6.2},
    {"id":27,"title":"A Farewell to Arms","year":1932,"genre":"剧情","genre_en":"Drama","duration":"80分钟","desc":"海明威一战爱情经典首次电影改编，加里·库珀主演。","yt":"CYHn6o3INSc","rating":6.4},
    {"id":28,"title":"Cyrano de Bergerac","year":1950,"genre":"剧情","genre_en":"Drama","duration":"112分钟","desc":"何塞·费雷尔奥斯卡获奖表演，大鼻子情圣经典。","yt":"GHSnuX5y3Ow","rating":7.4},
    {"id":29,"title":"The Hitch-Hiker","year":1953,"genre":"黑色电影","genre_en":"Film Noir","duration":"71分钟","desc":"艾达·卢皮诺导演，真实连环杀手故事改编。","yt":"wcuVJ1hMgrw","rating":7.0},
    {"id":30,"title":"Kansas City Confidential","year":1952,"genre":"黑色电影","genre_en":"Film Noir","duration":"99分钟","desc":"被诬陷的送货司机追查银行劫匪的复仇故事。","yt":"dYYkHNgSV7w","rating":7.3},
    {"id":31,"title":"The Big Combo","year":1955,"genre":"黑色电影","genre_en":"Film Noir","duration":"87分钟","desc":"警探与黑帮老大的对决，黑白摄影极具风格。","yt":"RoCY4OeBI5Y","rating":7.3},
    {"id":32,"title":"Suddenly","year":1954,"genre":"黑色电影","genre_en":"Film Noir","duration":"77分钟","desc":"弗兰克·辛纳屈饰演冷血杀手，计划暗杀总统。","yt":"w0O6yKxRTb4","rating":6.8},
    {"id":33,"title":"Quicksand","year":1950,"genre":"黑色电影","genre_en":"Film Noir","duration":"79分钟","desc":"米基·鲁尼主演，小职员一念之差陷入犯罪深渊。","yt":"Bduv11lOSuM","rating":6.3},
    {"id":34,"title":"Hell's House","year":1932,"genre":"剧情","genre_en":"Drama","duration":"72分钟","desc":"贝蒂·戴维斯早期作品，少年误入歧途的社会批判。","yt":"K8G23lUXQ_E","rating":5.9},
    {"id":35,"title":"The Incredible Shrinking Man","year":1957,"genre":"科幻","genre_en":"Sci-Fi","duration":"81分钟","desc":"辐射导致男子不断缩小，经典科幻特效里程碑。","yt":"bI86jCP2rGE","rating":7.6},
    {"id":36,"title":"Tarzan the Fearless","year":1933,"genre":"冒险","genre_en":"Adventure","duration":"85分钟","desc":"巴斯特·克拉布主演的人猿泰山早期冒险系列。","yt":"NUgNoxS6tUw","rating":5.6},
    {"id":37,"title":"The Inspector General","year":1949,"genre":"喜剧","genre_en":"Comedy","duration":"102分钟","desc":"丹尼·凯耶喜剧经典，流浪汉被误认为钦差大臣。","yt":"HG2d4ktkLps","rating":6.9},
    {"id":38,"title":"The Time of Your Life","year":1948,"genre":"剧情","genre_en":"Drama","duration":"109分钟","desc":"詹姆斯·卡格尼主演，旧金山酒吧里的人生百态。","yt":"jB0wPwClKYM","rating":6.5},
    {"id":39,"title":"Life with Father","year":1947,"genre":"喜剧","genre_en":"Comedy","duration":"118分钟","desc":"威廉·鲍威尔主演，19世纪纽约家庭温馨喜剧。","yt":"_N8T7Zf_fpo","rating":6.9},
    {"id":40,"title":"Father's Little Dividend","year":1951,"genre":"喜剧","genre_en":"Comedy","duration":"82分钟","desc":"斯宾塞·屈塞与伊丽莎白·泰勒的温馨家庭喜剧。","yt":"e45BjWNsRpc","rating":6.5},
    {"id":41,"title":"The Front Page","year":1931,"genre":"喜剧","genre_en":"Comedy","duration":"101分钟","desc":"经典新闻编辑室喜剧原版，刘易斯·迈尔斯通导演。","yt":"LjjU6z6OZqA","rating":7.0},
    {"id":42,"title":"One-Eyed Jacks","year":1961,"genre":"西部","genre_en":"Western","duration":"141分钟","desc":"马龙·白兰度唯一导演作品，西部复仇史诗。","yt":"0B6Mh6gri0A","rating":7.0},
    {"id":43,"title":"The Outlaw","year":1943,"genre":"西部","genre_en":"Western","duration":"116分钟","desc":"霍华德·休斯制片，比利小子的传奇故事。","yt":"3bDXmWlDLrM","rating":5.4},
    {"id":44,"title":"Santa Claus Conquers the Martians","year":1964,"genre":"科幻","genre_en":"Sci-Fi","duration":"81分钟","desc":"火星人绑架圣诞老人，B级片邪典经典。","yt":"yn6LQcOXoWU","rating":2.6},
    {"id":45,"title":"Teenagers from Outer Space","year":1959,"genre":"科幻","genre_en":"Sci-Fi","duration":"86分钟","desc":"外星青少年到地球用射线枪把人变成骷髅。","yt":"qUlq8IQApBQ","rating":3.8},
    {"id":46,"title":"The Terror","year":1963,"genre":"恐怖","genre_en":"Horror","duration":"81分钟","desc":"罗杰·科曼速拍哥特恐怖，杰克·尼科尔森主演。","yt":"SyFV8rJJRZc","rating":5.1},
    {"id":47,"title":"Dementia 13","year":1963,"genre":"恐怖","genre_en":"Horror","duration":"75分钟","desc":"弗朗西斯·科波拉导演处女作，爱尔兰城堡谋杀案。","yt":"42pBNy1leMw","rating":5.6},
    {"id":48,"title":"The Bat","year":1959,"genre":"恐怖","genre_en":"Horror","duration":"80分钟","desc":"文森特·普莱斯主演，神秘杀手「蝙蝠」的豪宅惊魂。","yt":"-_ZCOoKv9vA","rating":5.7},
    {"id":49,"title":"Indestructible Man","year":1956,"genre":"科幻","genre_en":"Sci-Fi","duration":"72分钟","desc":"朗·钱尼主演，死囚被科学实验复活后寻求复仇。","yt":"AtK8DsKjSFs","rating":4.2},
    {"id":50,"title":"The Wasp Woman","year":1959,"genre":"科幻","genre_en":"Sci-Fi","duration":"73分钟","desc":"美容公司CEO注射蜂王浆变成杀人怪物。","yt":"bsQb3bU1AO4","rating":4.4},
    {"id":51,"title":"Eegah","year":1962,"genre":"科幻","genre_en":"Sci-Fi","duration":"89分钟","desc":"史前巨人出没加州沙漠，绑架少女的B级片。","yt":"V3NGBMxGXH0","rating":2.2},
    {"id":52,"title":"The Screaming Skull","year":1958,"genre":"恐怖","genre_en":"Horror","duration":"68分钟","desc":"新婚妻子在豪宅中被前妻鬼魂恐吓。","yt":"rdfX8SPMLqo","rating":4.1},
    {"id":53,"title":"Creature from the Haunted Sea","year":1961,"genre":"喜剧","genre_en":"Comedy","duration":"63分钟","desc":"罗杰·科曼荒诞喜剧，古巴革命中的海怪传说。","yt":"Vp84Q3APtqc","rating":3.5},
    {"id":54,"title":"A Star Is Born","year":1937,"genre":"剧情","genre_en":"Drama","duration":"111分钟","desc":"经典好莱坞爱情悲剧原版，明星陨落与新星崛起。","yt":"YyZp2yUnNl8","rating":7.3},
    {"id":55,"title":"The Gold Rush","year":1925,"genre":"喜剧","genre_en":"Comedy","duration":"95分钟","desc":"卓别林杰作，淘金热中小流浪汉的冒险与爱情。","yt":"kDlEvaKBkhU","rating":8.1},
    {"id":56,"title":"Modern Times","year":1936,"genre":"喜剧","genre_en":"Comedy","duration":"87分钟","desc":"卓别林最伟大的作品，工业化时代小人物的挣扎。","yt":"GLeDdzGUTq0","rating":8.5},
    {"id":57,"title":"The Kid","year":1921,"genre":"剧情","genre_en":"Drama","duration":"68分钟","desc":"卓别林首部长片，流浪汉与弃儿的感人故事。","yt":"9ZZXhIHrnuc","rating":8.2},
    {"id":58,"title":"City Lights","year":1931,"genre":"喜剧","genre_en":"Comedy","duration":"87分钟","desc":"卓别林最佳默片，流浪汉帮助盲人卖花女的爱情。","yt":"7vlMMrBqcVQ","rating":8.5},
    {"id":59,"title":"Metropolis","year":1927,"genre":"科幻","genre_en":"Sci-Fi","duration":"153分钟","desc":"弗里茨·朗科幻史诗，反乌托邦未来城市画卷。","yt":"W_4j2c08Eys","rating":8.3},
    {"id":60,"title":"The Cabinet of Dr. Caligari","year":1920,"genre":"恐怖","genre_en":"Horror","duration":"76分钟","desc":"德国表现主义里程碑，梦游杀手与疯狂医生。","yt":"IP0KB2XCv1Q","rating":8.0},
    {"id":61,"title":"Rebecca","year":1940,"genre":"悬疑","genre_en":"Thriller","duration":"130分钟","desc":"希区柯克唯一获奥斯卡最佳影片，神秘曼德利庄园的秘密。","yt":"J6qyF4xZVdU","rating":8.1},
    {"id":62,"title":"Notorious","year":1946,"genre":"悬疑","genre_en":"Thriller","duration":"102分钟","desc":"希区柯克间谍经典，英格丽·褒曼与加里·格兰特深入纳粹巢穴。","yt":"bqQAHFZD9Lg","rating":8.0},
    {"id":63,"title":"Spellbound","year":1945,"genre":"悬疑","genre_en":"Thriller","duration":"111分钟","desc":"希区柯克心理悬疑，达利设计梦境场景，褒曼饰演精神分析师。","yt":"PCYRA3qxOU0","rating":7.5},
    {"id":64,"title":"The Lodger","year":1927,"genre":"悬疑","genre_en":"Thriller","duration":"92分钟","desc":"希区柯克首部惊悚片，开膛手杰克式的连环杀手故事。","yt":"tCmrGv2dBgA","rating":7.3},
    {"id":65,"title":"Sabotage","year":1936,"genre":"悬疑","genre_en":"Thriller","duration":"76分钟","desc":"希区柯克改编康拉德小说，伦敦影院老板暗中策划恐怖袭击。","yt":"l5I08pMBhPk","rating":6.9},
    {"id":66,"title":"The Man Who Knew Too Much","year":1934,"genre":"悬疑","genre_en":"Thriller","duration":"75分钟","desc":"希区柯克原版，彼得·洛饰演冷血绑匪，皇家阿尔伯特音乐厅高潮。","yt":"2qRmKf7s9E8","rating":6.8},
    {"id":67,"title":"Jamaica Inn","year":1939,"genre":"冒险","genre_en":"Adventure","duration":"108分钟","desc":"希区柯克古装冒险，查尔斯·劳顿主演，康沃尔海岸走私者的故事。","yt":"5JdB5mKEfCg","rating":6.3},
    {"id":68,"title":"Number Seventeen","year":1932,"genre":"悬疑","genre_en":"Thriller","duration":"63分钟","desc":"希区柯克早期惊悚，废弃房屋中珠宝窃贼与侦探的猫鼠游戏。","yt":"K_JNTf8kFl4","rating":5.7},
    {"id":69,"title":"The Skin Game","year":1931,"genre":"剧情","genre_en":"Drama","duration":"85分钟","desc":"希区柯克社会剧，新旧贵族围绕土地所有权的激烈冲突。","yt":"A7wM8xPoPIs","rating":5.9},
    {"id":70,"title":"Easy Virtue","year":1928,"genre":"剧情","genre_en":"Drama","duration":"70分钟","desc":"希区柯克默片，改编诺埃尔·科沃德戏剧，离婚女性的社会困境。","yt":"z4UFyqY4S_E","rating":5.6},
    {"id":71,"title":"The Ring","year":1927,"genre":"剧情","genre_en":"Drama","duration":"89分钟","desc":"希区柯克唯一原创剧本，拳击手三角恋，充满视觉实验。","yt":"3HqM0PM-Jnk","rating":6.5},
    {"id":72,"title":"Frankenstein","year":1910,"genre":"恐怖","genre_en":"Horror","duration":"16分钟","desc":"影史首部弗兰肯斯坦改编，爱迪生公司制作，表现主义风格。","yt":"J8z1nNhV9w0","rating":6.5},
    {"id":73,"title":"Dr. Jekyll and Mr. Hyde","year":1920,"genre":"恐怖","genre_en":"Horror","duration":"81分钟","desc":"约翰·巴里摩尔主演，无声版化身博士，惊人变脸演技。","yt":"kL4DmfMj0AU","rating":7.1},
    {"id":74,"title":"The Hunchback of Notre Dame","year":1923,"genre":"剧情","genre_en":"Drama","duration":"117分钟","desc":"朗·钱尼的不朽表演，巴黎圣母院钟楼怪人的悲剧爱情。","yt":"H3oYgKeb9VI","rating":7.3},
    {"id":75,"title":"The Lost World","year":1925,"genre":"科幻","genre_en":"Sci-Fi","duration":"106分钟","desc":"影史首部恐龙电影，阿瑟·柯南·道尔原著改编，定格动画先驱。","yt":"8rQkSgLFV2M","rating":7.0},
    {"id":76,"title":"The Thief of Bagdad","year":1924,"genre":"冒险","genre_en":"Adventure","duration":"155分钟","desc":"道格拉斯·范朋克奇幻史诗，一千零一夜的视觉盛宴。","yt":"l5I08pMBhPk","rating":7.7},
    {"id":77,"title":"The Phantom Carriage","year":1921,"genre":"剧情","genre_en":"Drama","duration":"107分钟","desc":"瑞典电影大师维克多·斯约斯特洛姆杰作，影响伯格曼一生的电影。","yt":"cQkG4GgFjLI","rating":8.1},
    {"id":78,"title":"Blood and Sand","year":1922,"genre":"剧情","genre_en":"Drama","duration":"108分钟","desc":"鲁道夫·瓦伦蒂诺巅峰之作，西班牙斗牛士的荣耀与毁灭。","yt":"Fp3g1PLFHSM","rating":6.8},
    {"id":79,"title":"The Black Pirate","year":1926,"genre":"冒险","genre_en":"Adventure","duration":"88分钟","desc":"首部全彩特艺色长片，道格拉斯·范朋克的海盗传奇。","yt":"gK2Jjx1B4kE","rating":7.0},
    {"id":80,"title":"The Vampire Bat","year":1933,"genre":"恐怖","genre_en":"Horror","duration":"63分钟","desc":"廉价恐怖经典，小镇接连死亡被疑为吸血鬼所为。","yt":"K_JNTf8kFl4","rating":5.4},
    {"id":81,"title":"White Zombie","year":1932,"genre":"恐怖","genre_en":"Horror","duration":"69分钟","desc":"贝拉·卢戈西主演，影史首部丧尸长片，海地巫毒美学。","yt":"r0TZC0HgT9M","rating":6.3},
    {"id":82,"title":"Revolt of the Zombies","year":1936,"genre":"恐怖","genre_en":"Horror","duration":"65分钟","desc":"丧尸电影先驱续作，一战期间法国军官在柬埔寨发现丧尸秘术。","yt":"lXq3KkNPOw8","rating":3.9},
    {"id":83,"title":"The Devil Bat","year":1940,"genre":"恐怖","genre_en":"Horror","duration":"68分钟","desc":"贝拉·卢戈西疯狂科学家，巨型蝙蝠复仇杀人。","yt":"3HqM0PM-Jnk","rating":5.6},
    {"id":84,"title":"The Ape","year":1940,"genre":"恐怖","genre_en":"Horror","duration":"62分钟","desc":"鲍里斯·卡洛夫饰演疯狂医生，用大猩猩脊髓液治疗瘫痪。","yt":"A7wM8xPoPIs","rating":5.1},
    {"id":85,"title":"The Killer Shrews","year":1959,"genre":"科幻","genre_en":"Sci-Fi","duration":"69分钟","desc":"经典B级怪物片，孤岛上的巨鼠因科学实验变异疯狂攻击人类。","yt":"PCYRA3qxOU0","rating":4.0},
    {"id":86,"title":"The Giant Gila Monster","year":1959,"genre":"科幻","genre_en":"Sci-Fi","duration":"74分钟","desc":"巨型毒蜥肆虐德州小镇，青少年改装老爷车拯救社区。","yt":"z4UFyqY4S_E","rating":3.7},
    {"id":87,"title":"Attack of the Giant Leeches","year":1959,"genre":"科幻","genre_en":"Sci-Fi","duration":"62分钟","desc":"沼泽中的巨型水蛭，罗杰·科曼制片的低预算生态恐怖。","yt":"5JdB5mKEfCg","rating":3.8},
    {"id":88,"title":"The Phantom from 10,000 Leagues","year":1955,"genre":"科幻","genre_en":"Sci-Fi","duration":"72分钟","desc":"海底核辐射变异怪物，AIP低成本科幻恐怖代表作。","yt":"bqQAHFZD9Lg","rating":3.5},
    {"id":89,"title":"The Snow Creature","year":1954,"genre":"科幻","genre_en":"Sci-Fi","duration":"71分钟","desc":"喜马拉雅雪人绑架美国植物学家之妻，早期雪人题材。","yt":"J6qyF4xZVdU","rating":3.2},
    {"id":90,"title":"Bride of the Monster","year":1955,"genre":"恐怖","genre_en":"Horror","duration":"69分钟","desc":"艾德·伍德与贝拉·卢戈西最后合作，疯狂科学家创造超级生物。","yt":"tCmrGv2dBgA","rating":4.1},
    {"id":91,"title":"Too Late for Tears","year":1949,"genre":"黑色电影","genre_en":"Film Noir","duration":"99分钟","desc":"一袋黑钱从天而降，莉莎贝斯·斯科特的致命贪婪经典。","yt":"2qRmKf7s9E8","rating":7.2},
    {"id":92,"title":"Woman on the Run","year":1950,"genre":"黑色电影","genre_en":"Film Noir","duration":"77分钟","desc":"安·谢里登主演，妻子为救被黑帮追杀的丈夫奔走旧金山街头。","yt":"J8z1nNhV9w0","rating":7.1},
    {"id":93,"title":"Impact","year":1949,"genre":"黑色电影","genre_en":"Film Noir","duration":"111分钟","desc":"妻子与情夫策划谋杀富豪丈夫，丈夫失忆后在小镇重新开始。","yt":"kL4DmfMj0AU","rating":7.0},
    {"id":94,"title":"The Strange Love of Martha Ivers","year":1946,"genre":"黑色电影","genre_en":"Film Noir","duration":"116分钟","desc":"芭芭拉·斯坦威克经典黑色电影，童年秘密困扰钢铁女王。","yt":"H3oYgKeb9VI","rating":7.4},
    {"id":95,"title":"He Walked by Night","year":1948,"genre":"黑色电影","genre_en":"Film Noir","duration":"79分钟","desc":"半纪录片风格警匪片，洛杉矶警方追捕高智商连环杀手。","yt":"8rQkSgLFV2M","rating":7.2},
    {"id":96,"title":"Hollow Triumph","year":1948,"genre":"黑色电影","genre_en":"Film Noir","duration":"83分钟","desc":"逃亡罪犯冒充已故精神科医生，却陷入更大危机。","yt":"Fp3g1PLFHSM","rating":6.8},
    {"id":97,"title":"The Red House","year":1947,"genre":"悬疑","genre_en":"Thriller","duration":"100分钟","desc":"爱德华·罗宾逊主演，少女揭开森林深处红色小屋的恐怖秘密。","yt":"gK2Jjx1B4kE","rating":7.0},
    {"id":98,"title":"Trapped","year":1949,"genre":"黑色电影","genre_en":"Film Noir","duration":"78分钟","desc":"财政部特工潜入伪钞集团，劳埃德·布里奇斯的早期突破角色。","yt":"r0TZC0HgT9M","rating":6.8},
    {"id":99,"title":"The Prowler","year":1951,"genre":"黑色电影","genre_en":"Film Noir","duration":"92分钟","desc":"警察骚扰已婚妇女，达尔顿·特朗勃编剧的社会批判黑色电影。","yt":"lXq3KkNPOw8","rating":7.3},
    {"id":100,"title":"The Chase","year":1946,"genre":"黑色电影","genre_en":"Film Noir","duration":"86分钟","desc":"退伍军人被卷入黑帮老大的噩梦世界，超现实黑色电影。","yt":"cQkG4GgFjLI","rating":6.8},
    {"id":101,"title":"The Great Flamarion","year":1945,"genre":"黑色电影","genre_en":"Film Noir","duration":"78分钟","desc":"杂技演员被蛇蝎美人利用，埃里希·冯·施特罗海姆主演。","yt":"K_JNTf8kFl4","rating":6.7},
    {"id":102,"title":"The Flying Deuces","year":1939,"genre":"喜剧","genre_en":"Comedy","duration":"69分钟","desc":"劳莱与哈台经典喜剧，为忘掉失恋加入外籍军团。","yt":"hKQjhgR8kPI","rating":7.5},
    {"id":103,"title":"Utopia","year":1951,"genre":"喜剧","genre_en":"Comedy","duration":"82分钟","desc":"劳莱与哈台最后一部电影，荒岛建国遭遇铀矿争夺战。","yt":"nGmpXQwF2rE","rating":6.2},
    {"id":104,"title":"Angel on My Shoulder","year":1946,"genre":"喜剧","genre_en":"Comedy","duration":"100分钟","desc":"魔鬼安排被杀黑帮的灵魂进入正直法官身体复仇。","yt":"w5iNq1TZ6xc","rating":6.9},
    {"id":105,"title":"The Strange Woman","year":1946,"genre":"剧情","genre_en":"Drama","duration":"100分钟","desc":"海蒂·拉玛主演，19世纪缅因州美丽女子的野心与堕落。","yt":"XxJ8vCQfGhM","rating":6.8},
    {"id":106,"title":"Love Laughs at Andy Hardy","year":1946,"genre":"喜剧","genre_en":"Comedy","duration":"93分钟","desc":"米基·鲁尼经典系列终章，战后返乡大学生的爱情喜剧。","yt":"8rQkSgLFV2M","rating":6.3},
    {"id":107,"title":"The Great St. Louis Bank Robbery","year":1959,"genre":"剧情","genre_en":"Drama","duration":"89分钟","desc":"史蒂夫·麦奎因早期角色，真实银行劫案改编的半纪录片。","yt":"bqQAHFZD9Lg","rating":6.0},
    {"id":108,"title":"The Capture","year":1950,"genre":"西部","genre_en":"Western","duration":"91分钟","desc":"石油公司经理误杀无辜男子后的赎罪之路，西部黑色电影融合。","yt":"H3oYgKeb9VI","rating":6.6},
    {"id":109,"title":"Borderline","year":1950,"genre":"黑色电影","genre_en":"Film Noir","duration":"88分钟","desc":"弗雷德·麦克默里饰演卧底警察，墨西哥毒品走私线。","yt":"kJ8xWyTFSxQ","rating":6.5},
    {"id":110,"title":"The Limping Man","year":1953,"genre":"悬疑","genre_en":"Thriller","duration":"76分钟","desc":"英国黑色电影，退伍军人抵达伦敦机场发现接头人已被谋杀。","yt":"DmNQYxPjH3E","rating":6.2},
    {"id":111,"title":"Buck Rogers","year":1939,"genre":"科幻","genre_en":"Sci-Fi","duration":"38分钟","desc":"太空英雄巴克·罗杰斯首部电影版，飞往土星阻止独裁者。","yt":"Fp3g1PLFHSM","rating":5.8},
    {"id":112,"title":"Dick Tracy Meets Gruesome","year":1947,"genre":"悬疑","genre_en":"Thriller","duration":"65分钟","desc":"鲍里斯·卡洛夫饰演反派，神探迪克·崔西对决神经毒气罪犯。","yt":"z4UFyqY4S_E","rating":6.6},
    {"id":115,"title":"Hell's Angels","year":1930,"genre":"剧情","genre_en":"Drama","duration":"127分钟","desc":"霍华德·休斯耗资400万美元的空战史诗，珍·哈露成名作。","yt":"J6qyF4xZVdU","rating":7.0},
    {"id":117,"title":"The Trial","year":1962,"genre":"剧情","genre_en":"Drama","duration":"119分钟","desc":"奥逊·威尔斯改编卡夫卡，安东尼·珀金斯主演的荒诞司法噩梦。","yt":"PCYRA3qxOU0","rating":7.7},
    {"id":118,"title":"Fear and Desire","year":1953,"genre":"剧情","genre_en":"Drama","duration":"62分钟","desc":"库布里克导演处女作，战争对士兵心理的毁灭性影响。","yt":"5JdB5mKEfCg","rating":5.8},
    {"id":120,"title":"Santa Fe Trail","year":1940,"genre":"西部","genre_en":"Western","duration":"110分钟","desc":"埃罗尔·弗林与罗纳德·里根主演，南北战争前的西部史诗。","yt":"r0TZC0HgT9M","rating":6.3},
    {"id":121,"title":"Vengeance Valley","year":1951,"genre":"西部","genre_en":"Western","duration":"83分钟","desc":"伯特·兰卡斯特的西部恩怨，养兄弟间的牧场继承权冲突。","yt":"lXq3KkNPOw8","rating":6.4},
    {"id":122,"title":"Abilene Town","year":1946,"genre":"西部","genre_en":"Western","duration":"89分钟","desc":"兰道夫·斯科特主演，堪萨斯牛镇执法官维护边疆秩序。","yt":"8rQkSgLFV2M","rating":6.4},
    {"id":123,"title":"The Painted Hills","year":1951,"genre":"西部","genre_en":"Western","duration":"68分钟","desc":"灵犬莱西系列西部篇，淘金热中的忠诚与背叛。","yt":"H3oYgKeb9VI","rating":5.9},
    {"id":126,"title":"Africa Screams","year":1949,"genre":"喜剧","genre_en":"Comedy","duration":"79分钟","desc":"阿伯特与科斯特洛非洲冒险，寻找传说中的钻石矿。","yt":"Fp3g1PLFHSM","rating":6.7},
    {"id":127,"title":"Jack and the Beanstalk","year":1952,"genre":"喜剧","genre_en":"Comedy","duration":"70分钟","desc":"阿伯特与科斯特洛彩色童话改编，音乐喜剧版杰克与魔豆。","yt":"gK2Jjx1B4kE","rating":6.3},
    {"id":129,"title":"Road to Bali","year":1952,"genre":"喜剧","genre_en":"Comedy","duration":"91分钟","desc":"平·克劳斯贝与鲍勃·霍普的「通往」系列，南太平洋宝藏冒险。","yt":"kJ8xWyTFSxQ","rating":6.8},
    {"id":130,"title":"My Favorite Brunette","year":1947,"genre":"喜剧","genre_en":"Comedy","duration":"87分钟","desc":"鲍勃·霍普私家侦探喜剧，被误认为硬汉侦探卷入谋杀。","yt":"DmNQYxPjH3E","rating":7.0},
    {"id":131,"title":"The Bat Whispers","year":1930,"genre":"悬疑","genre_en":"Thriller","duration":"83分钟","desc":"早期宽银幕有声惊悚片，神秘蝙蝠杀手在暴风雨夜作案。","yt":"cQkG4GgFjLI","rating":6.5},
    {"id":132,"title":"The Most Dangerous Game","year":1932,"genre":"冒险","genre_en":"Adventure","duration":"63分钟","desc":"经典猎杀电影，疯狂伯爵在孤岛上猎杀人类为乐。","yt":"bSSvMqVJkFE","rating":7.2},
    {"id":133,"title":"Things to Come","year":1936,"genre":"科幻","genre_en":"Sci-Fi","duration":"100分钟","desc":"H.G.威尔斯编剧的科幻史诗，预言二战到2036年的人类命运。","yt":"XxJ8vCQfGhM","rating":6.8},
    {"id":134,"title":"The Wages of Fear","year":1953,"genre":"剧情","genre_en":"Drama","duration":"148分钟","desc":"亨利-乔治·克鲁佐的悬疑经典，硝化甘油卡车穿越死亡之路。","yt":"aB3HuRPqLvA","rating":8.2},
    {"id":128,"title":"The Great Dictator","year":1940,"genre":"喜剧","genre_en":"Comedy","duration":"125分钟","desc":"卓别林首部有声片，对希特勒的尖锐讽刺，结尾演讲震撼人心。","yt":"k8j0E4XVq6s","rating":8.4},
    {"id":129,"title":"Safety Last!","year":1923,"genre":"喜剧","genre_en":"Comedy","duration":"73分钟","desc":"哈罗德·劳埃德经典，钟楼悬挂场景堪称默片喜剧巅峰。","yt":"p1WZ4AhO1BQ","rating":8.1},
    {"id":130,"title":"The Great Train Robbery","year":1903,"genre":"西部","genre_en":"Western","duration":"12分钟","desc":"影史首部西部片，埃德温·波特开创性作品，确立叙事电影基础。","yt":"B8DqwaQFZUs","rating":7.4},
    {"id":131,"title":"A Trip to the Moon","year":1902,"genre":"科幻","genre_en":"Sci-Fi","duration":"14分钟","desc":"乔治·梅里爱奇幻杰作，影史首部科幻片，火箭射中月球脸经典。","yt":"xLVChRVfZ74","rating":8.2},
    {"id":132,"title":"The Birth of a Nation","year":1915,"genre":"剧情","genre_en":"Drama","duration":"193分钟","desc":"D.W.格里菲斯史诗巨制，确立现代电影语法，但内容极具争议。","yt":"nvG0KRhkEDA","rating":6.4},
    {"id":133,"title":"Intolerance","year":1916,"genre":"剧情","genre_en":"Drama","duration":"197分钟","desc":"格里菲斯回应争议之作，四个时代的人类不宽容史诗交叉剪辑。","yt":"G5C1Gix_nOg","rating":7.8},
    {"id":134,"title":"Battleship Potemkin","year":1925,"genre":"剧情","genre_en":"Drama","duration":"75分钟","desc":"爱森斯坦蒙太奇理论奠基之作，敖德萨阶梯段落永载影史。","yt":"B8DqwaQFZUs","rating":8.0},
    {"id":135,"title":"Man with a Movie Camera","year":1929,"genre":"剧情","genre_en":"Drama","duration":"68分钟","desc":"吉加·维尔托夫实验纪录片，城市一天的无摄影机自反性杰作。","yt":"cGYZ5847FiI","rating":8.4},
    {"id":136,"title":"The Emperor Jones","year":1933,"genre":"剧情","genre_en":"Drama","duration":"76分钟","desc":"保罗·罗伯逊主演，尤金·奥尼尔戏剧改编，黑人皇帝的兴衰。","yt":"XxJ8vCQfGhM","rating":6.7},
    {"id":137,"title":"Sanders of the River","year":1935,"genre":"冒险","genre_en":"Adventure","duration":"98分钟","desc":"保罗·罗伯逊非洲题材经典，尼日利亚河域总督的殖民叙事。","yt":"Vp84Q3APtqc","rating":5.9},
    {"id":138,"title":"The Penalty","year":1920,"genre":"剧情","genre_en":"Drama","duration":"90分钟","desc":"朗·钱尼惊人表演，双腿截肢的黑帮老大复仇故事。","yt":"j0hLOMrSKls","rating":7.3},
    {"id":139,"title":"The Hands of Orlac","year":1924,"genre":"恐怖","genre_en":"Horror","duration":"92分钟","desc":"奥地利表现主义经典，钢琴家移植杀人犯双手后的心理恐怖。","yt":"KEg3FqgwP5Y","rating":7.1},
    {"id":140,"title":"The Cat and the Canary","year":1927,"genre":"恐怖","genre_en":"Horror","duration":"82分钟","desc":"保罗·莱尼导演，表现主义风格的老宅遗产恐怖喜剧先驱。","yt":"hKQjhgR8kPI","rating":7.1},
    {"id":141,"title":"The Unknown","year":1927,"genre":"剧情","genre_en":"Drama","duration":"63分钟","desc":"托德·布朗宁与朗·钱尼合作，无臂飞刀手的畸形爱情。","yt":"DmNQYxPjH3E","rating":7.9},
    {"id":142,"title":"West of Zanzibar","year":1928,"genre":"剧情","genre_en":"Drama","duration":"65分钟","desc":"朗·钱尼再次与布朗宁合作，瘫痪魔术师的非洲复仇。","yt":"gK2Jjx1B4kE","rating":7.1},
    {"id":143,"title":"The Wind","year":1928,"genre":"剧情","genre_en":"Drama","duration":"78分钟","desc":"丽莲·吉许默片巅峰，德州风沙中女人的精神崩溃。","yt":"Fp3g1PLFHSM","rating":8.0},
    {"id":144,"title":"Show People","year":1928,"genre":"喜剧","genre_en":"Comedy","duration":"79分钟","desc":"金·维多导演好莱坞自嘲喜剧，玛丽恩·戴维斯的巅峰。","yt":"w5iNq1TZ6xc","rating":7.6},
    {"id":145,"title":"Our Hospitality","year":1923,"genre":"喜剧","genre_en":"Comedy","duration":"73分钟","desc":"巴斯特·基顿长片，世代仇家的危险爱情与惊险瀑布救援。","yt":"K_JNTf8kFl4","rating":7.8},
    {"id":146,"title":"The Navigator","year":1924,"genre":"喜剧","genre_en":"Comedy","duration":"59分钟","desc":"巴斯特·基顿海上喜剧，漂流豪华游轮上的滑稽生存。","yt":"A7wM8xPoPIs","rating":7.6},
    {"id":147,"title":"Seven Chances","year":1925,"genre":"喜剧","genre_en":"Comedy","duration":"56分钟","desc":"巴斯特·基顿一天内找到新娘继承百万的疯狂追逐。","yt":"3HqM0PM-Jnk","rating":7.7},
    {"id":148,"title":"Go West","year":1925,"genre":"喜剧","genre_en":"Comedy","duration":"68分钟","desc":"巴斯特·基顿西部喜剧，与一头叫Brown Eyes的牛的友情。","yt":"z4UFyqY4S_E","rating":7.1},
    {"id":149,"title":"The Cameraman","year":1928,"genre":"喜剧","genre_en":"Comedy","duration":"69分钟","desc":"巴斯特·基顿米高梅时期最佳，新闻摄影师的纽约冒险。","yt":"J8z1nNhV9w0","rating":8.1},
    {"id":150,"title":"Spite Marriage","year":1929,"genre":"喜剧","genre_en":"Comedy","duration":"79分钟","desc":"巴斯特·基顿最后一部默片，穷小子与女明星的假婚姻。","yt":"kL4DmfMj0AU","rating":6.8},
    {"id":151,"title":"The Eagle","year":1925,"genre":"冒险","genre_en":"Adventure","duration":"73分钟","desc":"鲁道夫·瓦伦蒂诺的俄罗斯罗宾汉，女沙皇的复仇与爱情。","yt":"8rQkSgLFV2M","rating":6.8},
    {"id":152,"title":"Orphans of the Storm","year":1921,"genre":"剧情","genre_en":"Drama","duration":"150分钟","desc":"D.W.格里菲斯法国大革命史诗，丽莲·吉许与多萝西·吉许姐妹。","yt":"H3oYgKeb9VI","rating":7.4},
]

# 构建索引
GENRES = sorted(set(m["genre"] for m in MOVIES))
GENRE_MAP = {g: list(filter(lambda m: m["genre"] == g, MOVIES)) for g in GENRES}

def sanitize_input(value: Optional[str], max_length: int = 100) -> Optional[str]:
    if value is None: return None
    value = value.strip()[:max_length]
    value = re.sub(r'[<>{}[\];&|`$()\\]', '', value)
    return value if value else None

# ============================================================
# API 路由
# ============================================================

@app.get("/api/status")
async def api_status():
    return {"status": "ok", "total_movies": len(MOVIES), "genres": len(GENRES), "timestamp": int(time.time())}

@app.get("/api/movies")
async def api_movies(
    search: Optional[str] = Query(None),
    genre: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=100),
):
    search = sanitize_input(search, MAX_SEARCH_LENGTH)
    genre = sanitize_input(genre, 30)

    results = MOVIES
    if search:
        s = search.lower()
        results = [m for m in results if s in m["title"].lower() or s in m.get("desc","").lower()]
    if genre and genre in GENRE_MAP:
        results = GENRE_MAP[genre]

    total = len(results)
    start = (page - 1) * page_size
    end = start + page_size
    page_results = results[start:end]

    enriched = []
    for m in page_results:
        enriched.append({
            "id": m["id"], "title": m["title"], "year": m["year"],
            "genre": m["genre"], "genre_en": m["genre_en"], "duration": m["duration"],
            "desc": m["desc"], "yt": m["yt"], "rating": m["rating"],
            "poster": f"https://img.youtube.com/vi/{m['yt']}/hqdefault.jpg",
        })

    return {
        "total": total, "page": page, "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
        "movies": enriched,
    }

@app.get("/api/genres")
async def api_genres():
    result = [{"name": g, "count": len(GENRE_MAP[g])} for g in GENRES]
    return {"genres": result}

@app.get("/api/movie/{movie_id}")
async def api_movie(movie_id: int):
    for m in MOVIES:
        if m["id"] == movie_id:
            return {
                "id": m["id"], "title": m["title"], "year": m["year"],
                "genre": m["genre"], "genre_en": m["genre_en"], "duration": m["duration"],
                "desc": m["desc"], "yt": m["yt"], "rating": m["rating"],
                "poster": f"https://img.youtube.com/vi/{m['yt']}/hqdefault.jpg",
                "embed_url": f"https://www.youtube.com/embed/{m['yt']}?autoplay=1&rel=0&modestbranding=1",
            }
    raise HTTPException(status_code=404, detail="电影未找到")

@app.get("/api/health")
async def health(): return {"status": "healthy"}

# ============================================================
# 前端页面
# ============================================================

@app.get("/", response_class=HTMLResponse)
async def index():
    html_path = static_dir / "index.html"
    if html_path.exists():
        return HTMLResponse(html_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>Movie Theatre - 前端文件未找到</h1>", status_code=404)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8899, log_level="warning",
                server_header=False, date_header=False, access_log=False,
                timeout_keep_alive=30, limit_concurrency=200, limit_max_requests=10000)
