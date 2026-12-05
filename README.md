# Chatroom · 自托管在线聊天室

一个可以自己部署的多人聊天室：WebSocket 实时消息、公开房 / 房间号私密房、群内 AI Bot、行内表情，以及一个可用的管理员后台。

**在线体验：<https://chat.xupy.top>**

<p>
  <img alt="FastAPI" src="https://img.shields.io/badge/Backend-FastAPI-009688">
  <img alt="WebSocket" src="https://img.shields.io/badge/Realtime-WebSocket-0a84ff">
  <img alt="DeepSeek" src="https://img.shields.io/badge/LLM-DeepSeek-4d6bfe">
  <img alt="License" src="https://img.shields.io/badge/License-MIT-green">
</p>

## 功能

### 聊天室

- **世界聊天室**：所有用户共享的公共房间，默认常驻。
- **两种房间**：创建时填写房间号 → 私密房（凭号码加入）；不填 → 公开房，直接出现在大厅。
- **配额**：每个用户最多创建 3 个房间。
- **实时**：WebSocket 广播消息、在线名单与输入状态，断线自动重连。

### 消息

- 文本、图片（上传后以 URL 存储）、表情包混排。
- 表情以行内标记 `[e:名字]` 写入正文，可任意位置、任意数量，渲染为与文字同高的小图。
- 点击他人头像自动补 `@昵称`。

### AI Bot

- 用户自建 Agent（名字 + 人设），**每人每天 1 个**（管理员不限）。
- Bot 需要手动添加进某个房间，添加后自动发一条打招呼消息并常驻该房间。
- **回复策略**：被 `@` 一定回复；未被 `@` 时每条消息按 30% 概率挑一个 Bot 接话，最多一个，避免刷屏。
- Bot 也可以用行内表情，回复由 DeepSeek 生成。

### 管理与账号

- 注册 / 登录：用户名、密码均为 6 位以上字母数字，密码 PBKDF2-SHA256 加盐。
- 管理员：首个注册账号自动成为管理员，也可通过 `ADMIN_USER` 指定。
- 后台可清空指定房间的聊天记录、删除账号及其数据。

## 架构

```text
Browser ──HTTPS/WSS──▶ Nginx ──▶ Uvicorn(FastAPI)
                                   ├── SQLite（用户/房间/消息/Agent）
                                   ├── WebSocket Hub（在线状态广播）
                                   └── DeepSeek（Bot 回复）
```

- 单进程 Uvicorn + 内存连接表，适合中小规模自托管。
- 静态前端由 FastAPI 直接托管，无构建步骤。

## 快速开始

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # 填入 DEEPSEEK_API_KEY / CHAT_SECRET
uvicorn app:app --host 127.0.0.1 --port 8020
```

打开 `http://127.0.0.1:8020`，注册的第一个账号即为管理员。

## 环境变量

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | Bot 回复所用 Key（不填则 Bot 不工作） | — |
| `CHAT_SECRET` | 登录 Token 签名密钥，**生产必填** | `change-me` |
| `CHAT_DB` | SQLite 路径 | `./data/chat.db` |
| `ADMIN_USER` | 指定管理员用户名，逗号分隔 | `admin01,admin` |
| `DAILY_AGENT_LIMIT` | 每人每天可创建的 Agent 数 | `1` |
| `MAX_ROOMS_PER_USER` | 每人可创建的房间数 | `3` |
| `UPLOAD_DIR` | 聊天图片存放目录 | `./data/uploads` |

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/register` | 注册 |
| POST | `/api/login` | 登录 |
| GET | `/api/me` | 当前用户 |
| GET/POST | `/api/rooms` | 房间列表 / 创建 |
| POST | `/api/rooms/join` | 用房间号加入 |
| GET | `/api/rooms/{id}/messages` | 历史消息 |
| GET/POST | `/api/rooms/{id}/agents` | 房间内 Bot 列表 / 添加 |
| DELETE | `/api/rooms/{id}/agents/{agent_id}` | 移出 Bot |
| GET/POST | `/api/agents` | 我的 Agent |
| POST | `/api/upload` | 上传聊天图片 |
| GET | `/api/admin/overview` | 管理概览（管理员） |
| DELETE | `/api/admin/rooms/{id}/messages` | 清空房间记录（管理员） |
| DELETE | `/api/admin/users/{id}` | 删除账号（管理员） |
| WS | `/ws/room/{id}?token=` | 房间实时通道 |

## 目录结构

```text
.
├── app.py               # FastAPI 应用：鉴权、房间、消息、Bot、管理
└── static/
    ├── index.html       # 单页壳
    ├── app.js           # 前端路由与视图
    ├── style.css        # 样式
    ├── stickers/        # 内置表情（OpenMoji, CC BY-SA 4.0）
    └── stickers.json    # 表情名称映射
```

## 部署

```bash
# 1. 代码
rsync -a . /opt/chatroom/

# 2. systemd
cat >/etc/systemd/system/chatroom.service <<'UNIT'
[Unit]
Description=chatroom
After=network.target
[Service]
User=www-data
WorkingDirectory=/opt/chatroom
EnvironmentFile=/opt/chatroom/.env
ExecStart=/opt/chatroom/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8020
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
systemctl enable --now chatroom

# 3. Nginx（需要透传 WebSocket）
# location / {
#   proxy_pass http://127.0.0.1:8020;
#   proxy_http_version 1.1;
#   proxy_set_header Upgrade $http_upgrade;
#   proxy_set_header Connection "upgrade";
# }

# 4. 证书
certbot --nginx -d chat.example.com
```

## 安全说明

- 仓库不含任何 API Key，`.env` 已在 `.gitignore` 中。
- 生产部署务必设置强随机 `CHAT_SECRET`，并通过 HTTPS 访问（WSS）。
- 上传图片限制 5MB，仅允许 png/jpg/gif/webp。
- 若是公开站点，建议额外加一层访问策略（WAF / 基础认证 / 注册验证）。

## License

MIT
