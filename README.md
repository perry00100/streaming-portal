# Streaming Portal — 全球电视 / 电影 / 电台门户

统一流媒体门户，单端口部署，包含三大模块：

| 模块 | 路径 | 数据源 | 说明 |
|------|------|--------|------|
| 全球电视台 | `/tv/` | iptv-org | 40,000+ 频道，m3u8 代理穿透 CORS |
| 电影放映室 | `/movie/` | 内置片库 | 152 部经典影片，YouTube 嵌入播放 |
| 全球电台 | `/radio/` | RadioBrowser | 按地区 / 类型浏览，数万电台 |

## 本地运行

```bash
pip install -r requirements.txt
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

打开 http://localhost:8000

## 部署（国际 PaaS，配合国际域名）

已在仓库根目录提供 `Procfile`，可直接部署到 Railway / Render / Fly.io 等：

1. 将本仓库推送到 GitHub（已关联 `origin`）
2. 在 Railway/Render 新建项目 → 连接 GitHub 仓库 `perry00100/streaming-portal`
3. 平台会自动识别 `Procfile` 与 `requirements.txt` 并构建
4. 平台分配临时域名后，在「Custom Domain」填入你申请的国际域名并配置 DNS CNAME

> 门户所有路由基于相对前缀（`/tv`、`/movie`、`/radio`），**绑定任意国际域名均无需改代码**，直接 CNAME 解析即可。

## 安全说明

- TV 流代理已加入内网 / 私有地址（SSRF）拦截，禁止访问 `127.0.0.1`、`169.254.169.254`、`10.x`、`192.168.x` 等
- Radio 缓存目录改为脚本相对路径 `radio/cache/`，跨平台安全
- 全局安全响应头：CSP、X-Frame-Options、Referrer-Policy 等

## 修复记录

- radio 静态目录硬编码 `/workspace/...` → 改为脚本相对路径
- radio `countries/tags/languages`（列表型）缓存写入崩溃 → 统一包装结构修复
- 三大前端绝对 `/api` 路径 → 改为 `location.pathname` 动态前缀（门户与独立运行均可用）
- 电影库 id 128–134 重复 → 重编号为 153–159，保证唯一
- TV 代理补充 SSRF 防护
