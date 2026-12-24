---
title: LanYan Pose Monitor
emoji: 🏊
colorFrom: blue
colorTo: green
sdk: docker
app_port: 7860
pinned: false
license: mit
---

# 澜眼 · 姿态力线与动作评估（公网部署包）

纯 Python 标准库后端 + 原生前端，零第三方依赖，可以直接跑在任意支持容器的平台上。
启动后根路径 `/` 是入口页，`/live.html` 初测、`/retest.html` 复测。

## 方式一：Hugging Face Spaces（免费、不用信用卡）

1. 注册 / 登录 https://huggingface.co
2. 打开 https://huggingface.co/new-space ，填 Space 名称，SDK 选 **Docker**，模板选 **Blank**，Public
3. 进入 Space → Files → Add file → Upload files，把本目录里的所有文件拖进去（含 `web/` 整个文件夹）
4. 等 2–3 分钟构建，地址是 `https://用户名-空间名.hf.space`

## 方式二：Render（免费层，支持 Docker）

1. 登录 https://render.com
2. New → Web Service → 连接一个包含本目录的 Git 仓库（或直接用 Public Git URL）
3. Runtime 选 **Docker**，Plan 选 Free，端口填 7860
4. 地址形如 `https://xxxx.onrender.com`
   - 免费层 15 分钟无人访问会休眠，第一次打开要等 30–60 秒，之后就快了

## 方式三：自己的云服务器（最稳，可绑自己的域名）

服务器上装 Docker 后：

```bash
# 把本目录传到服务器，例如 /opt/lanyan
cd /opt/lanyan
docker build -t lanyan .
docker run -d --name lanyan --restart always -p 80:7860 lanyan
```

然后用 `http://服务器IP/` 打开；有域名就在 Nginx 上反代到 `127.0.0.1:80`，并申请 https 证书（手机端「视频拍摄」需要 https）。

不用 Docker 也行：

```bash
python3 server.py --port 80 --no-db
```

## 说明

- 数据是内置模型实时模拟生成的（响应式相位推进 + 个体特征参数），不依赖任何外部接口，断网也能跑。
- 姿态检测用的 MediaPipe 运行时和模型都在 `web/vendor/` 里，前端零外链。
- 端口读取顺序：`--port` 参数 > `PORT` 环境变量 > 8080。
