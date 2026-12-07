# 把 Folio 部署到 Railway

应用使用Streamlit 和 SQLite，服务器可接 OpenRouter 或 Google Gemini。Railway 提供 HTTPS 域名；数据库文件位于持久卷内的 `/data/desk.sqlite`。从包含 `app.py` 和 `Dockerfile` 的目录部署。

1. 用 Railway 官方 CLI 登录自己的个人工作区。初次注册可选择免费试用。检查当前套餐和可用额度，免费额度耗尽会影响服务。受限试用可能限制访问 OpenRouter。已经有项目时，选择专用于本作业的空服务。
2. 新项目可使用下面的命令建立服务并挂载卷。每个服务只需要创建一次卷，重复部署前用 `railway volume list` 查看当前挂载。于 Railway 服务的 **Variables** 中填入新生成的 `OPENROUTER_API_KEY`；在服务端保存。上次聊天中贴过的旧 key 应撤销。默认使用具备工具调用能力的免费模型，也可显式设置 `OPENROUTER_MODEL`。
3. 设置 `PORT=8501` 和 `RAILWAY_RUN_UID=0`。平台挂载的卷初始属于 root，启动脚本只为该卷设置权限，然后降为 UID 10001 启动应用。如果缺少挂载，Railway 启动会报错，以避免把订单写入临时磁盘。
4. 部署并生成域名，使用 Railway 实际返回的网址。项目开启公开服务后，网页仍要求顾客输入专属邀请码。操作员在私人终端运行 `railway ssh python -m retail issue-login C001` 取得测试用邀请码；重新签发会替换该顾客现有的邀请码。请单独为每位演示顾客分配账号。

```sh
railway login
railway init --name folio-retail-agent
railway add --service folio
railway volume add --mount-path /data
railway variable set PORT=8501 RAILWAY_RUN_UID=0
# 在服务的 Variables 中配置新的 OPENROUTER_API_KEY 后继续
railway up
railway domain --port 8501
```

## 接入 Google Gemini Flash

在 Folio 服务的 **Variables** 里加入 `GEMINI_API_KEY` 和 `FOLIO_LLM_PROVIDER=gemini`。如需指定 Flash 版本，设置 `GEMINI_MODEL`。部署后用顾客码登录，发送 `Track O1002`。同一轮的 **Request activity** 应显示 **Model response**、**Proposed task · lookup_order** 和订单状态。针对 OpenRouter 的历史评测仍使用原来的模型配置。[Google Gemini API 密钥](https://aistudio.google.com/docs/api-key)

## 已上线的课堂演示

[打开 Folio 公网应用](https://folio-production-4a2810e9.up.railway.app)。输入操作员单独给你的顾客码。真实模型订单查询、确认后取消、双账户隔离和云端重启持久性均已验证。[公网验收记录](../evidence/deployment.json)

## 核对线上运行

先从另一台设备打开公网 HTTPS 网址，用 C001 登录，追踪 O1001。在一个专门的、尚未修改的演示账号上提出取消，点确认前后分别在云容器运行第一条命令。应从 unshipped、零条取消记录变成 cancelled、恰好一条已确认记录。随后重启服务，等待上线，再运行同一条查询并在全新浏览器会话登录。重复查询应得到相同状态与记录数。只有登录、真实模型调用、数据库写入以及重启后的查询都成功，才能确认公网部署通过验收。

```sh
railway ssh python -m demo_operator inspect-order C001 O1001
railway restart
railway ssh python -m demo_operator inspect-order C001 O1001
```

其他操作、独立浏览器烟雾测试和按顾客重置的命令见 [部署指南](README.md)。计费、持久卷和域名细节见 [免费方案](https://docs.railway.com/pricing/free-plan)、[卷的使用](https://docs.railway.com/volumes) 和 [服务域名](https://docs.railway.com/cli/domain)。
