# AiworldByout 项目说明

AiworldByout 是一个基于 FastAPI 的多用户 AI 小说创作平台。项目提供登录注册、AI 算力配置、小说自动生成、专家精修、草稿自动保存、专属书库、在线阅读和 TXT 下载等功能。

## 一、项目用途

这个项目主要用于搭建一个“AI 小说工厂”：

- 用户注册并登录自己的账号。
- 每个用户配置自己的 AI API Key。
- 系统调用多个 AI 模型协作生成网文小说。
- 支持中文原稿生成，也支持翻译成英文、日文、韩文、西班牙语、泰语、越南语、印尼语、法语、德语、俄语、葡萄牙语、阿拉伯语等语言。
- 生成后的小说会保存为 TXT 文件，并展示在用户自己的书库里。

## 二、技术栈

- 后端框架：FastAPI
- 前端页面：HTML + Tailwind CSS CDN + 原生 JavaScript
- 数据校验：Pydantic
- AI SDK：OpenAI Python SDK 兼容接口
- 身份认证：JWT
- 数据存储：本地 JSON 文件 + TXT 文件

## 三、目录结构

```text
AiworldByout/
├── main.py              # 后端入口，包含 API 路由、鉴权、AI 调用和文件读写逻辑
├── requirements.txt     # Python 依赖
├── README.md            # 项目说明文档
├── static/
│   ├── index.html       # 生产车间：首页，支持全自动和专家精修模式
│   ├── login.html       # 登录/注册页
│   ├── settings.html    # AI API Key 和角色人设配置页
│   ├── library.html     # 用户书库页
│   └── viewer.html      # 在线阅读器
└── data/                # 运行时数据目录，不建议提交到 Git
    ├── users.json       # 用户账号数据
    ├── configs/         # 每个用户的 AI 配置
    ├── workspaces/      # 专家精修模式草稿
    └── library/         # 生成后的小说 TXT 文件
```

当前 `.gitignore` 已忽略：

```text
/.DS_Store
/Matrix_Deploy.zip
/__pycache__
/data
/venv
```

## 四、核心逻辑

### 1. 用户认证

后端提供注册和登录接口：

```text
POST /api/auth/register
POST /api/auth/login
```

登录成功后，后端返回 JWT Token。前端会把 Token 保存到浏览器的 `localStorage` 中。

后续需要登录权限的请求都会携带：

```http
Authorization: Bearer <token>
```

用户账号数据保存在：

```text
data/users.json
```

### 2. AI 算力配置

配置页面：

```text
/settings
```

支持配置三个 AI Provider：

| Provider | 职责 | 默认模型 |
| --- | --- | --- |
| Kimi / Moonshot | 核心主笔，负责大纲、初稿、重写 | moonshot-v1-32k |
| DeepSeek | 逻辑品控，负责检查漏洞和主线偏离 | deepseek-chat |
| MiniMax | 翻译和本地化发行 | abab6.5s-chat |

相关接口：

```text
GET  /api/config/load
POST /api/config/save
POST /api/config/test
```

每个用户的配置会保存到：

```text
data/configs/{username}.json
```

### 3. 全自动托管模式

首页生产车间支持“全自动托管”。

用户输入：

- 核心创意主题
- 故事主线
- 单章字数
- 总章数
- 目标语言

前端调用：

```text
POST /api/start_job
```

后端流程：

1. Kimi 根据主题和主线生成全局大纲。
2. 循环生成每一章：
   - Kimi 起草正文。
   - DeepSeek 进行逻辑品控。
   - 如果 DeepSeek 没有返回 `[PASS]`，Kimi 根据反馈重写。
   - 如果目标语言不是中文，MiniMax 翻译为目标语言。
3. 每章写入用户书库 TXT 文件。
4. 前端轮询任务状态接口显示实时日志。

任务状态接口：

```text
GET /api/task_status/{task_id}
```

生成文件保存到：

```text
data/library/{username}/Matrix_{timestamp}.txt
```

### 4. 专家精修模式

首页也支持“专家精修”。这个模式适合人工逐章把控。

主要流程：

1. 生成大纲。
2. 逐章生成中文原稿。
3. 人工编辑或填写反馈后打回重写。
4. 确认章节定稿。
5. 如选择外语，保存章节时再翻译。
6. 最终写入书库 TXT 文件。

相关接口：

```text
POST /api/step/outline
POST /api/step/chapter
POST /api/step/refine
POST /api/step/save
```

草稿自动保存接口：

```text
POST /api/workspace/autosave
GET  /api/workspace/list
GET  /api/workspace/load/{workspace_id}
```

草稿保存路径：

```text
data/workspaces/{username}/{workspace_id}.json
```

成品保存路径：

```text
data/library/{username}/Novel_Step_{timestamp}.txt
```

### 5. 书库和阅读器

书库页面：

```text
/library
```

阅读器页面：

```text
/viewer?file=<filename>
```

相关接口：

```text
GET /api/library/list
GET /api/library/read/{filename}
GET /api/library/download/{filename}
```

书库功能包括：

- 查看当前用户生成过的小说。
- 在线阅读 TXT 内容。
- 下载 TXT 原稿。

## 五、本地启动方法

### 1. 进入项目目录

```bash
cd /Users/qin/Desktop/Code/Tool/AiworldByout
```

### 2. 创建虚拟环境

如果本地还没有虚拟环境，可以创建：

```bash
python3 -m venv venv
```

### 3. 激活虚拟环境

macOS / Linux：

```bash
source venv/bin/activate
```

### 4. 安装依赖

```bash
pip install -r requirements.txt
```

### 5. 启动服务

开发模式启动：

```bash
uvicorn main:app --reload
```

如果要指定端口：

```bash
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

局域网访问可以使用：

```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

启动成功后访问：

```text
http://127.0.0.1:8000
```

## 六、使用流程

### 1. 注册账号

访问：

```text
http://127.0.0.1:8000/login
```

点击“没有账号？开通工作室子账号”，注册账号。

### 2. 登录工作台

注册完成后使用账号密码登录，进入首页生产车间。

### 3. 配置 AI Key

访问：

```text
http://127.0.0.1:8000/settings
```

分别填写：

- Kimi API Key
- DeepSeek API Key
- MiniMax API Key

可以点击“测试连接”确认 Key 是否可用。

### 4. 生成小说

回到首页：

```text
http://127.0.0.1:8000/
```

选择模式：

- 全自动托管：输入主题后一次性生成多章。
- 专家精修：先生成大纲，再逐章生成、修改、确认。

### 5. 查看书库

访问：

```text
http://127.0.0.1:8000/library
```

可以阅读或下载生成后的 TXT 小说。

## 七、依赖说明

`requirements.txt` 当前包含：

```text
fastapi>=0.110.0
uvicorn>=0.29.0
pydantic>=2.9.0
openai>=1.50.0
python-dotenv>=1.0.1
httpx>=0.27.0
PyJWT
```

## 八、注意事项

### 1. 不要提交运行时数据

`data/` 中包含用户、API Key 配置、草稿和生成小说，不应该提交到 GitHub。

### 2. 不要提交虚拟环境

`venv/` 是本地 Python 虚拟环境，不应该提交。其他机器拉取项目后重新安装依赖即可。

### 3. API Key 安全

项目目前把用户 API Key 保存在本地 JSON 文件中。生产环境建议：

- 使用数据库保存用户配置。
- 对 API Key 做加密存储。
- 不要把 `SECRET_KEY` 硬编码在源码中。
- 使用环境变量管理密钥。

### 4. 当前存储方式适合轻量使用

当前项目使用本地 JSON 和 TXT 文件保存数据，适合本地或小规模部署。多人高并发生产环境建议换成数据库和对象存储。

## 九、常用命令

查看 Git 状态：

```bash
git status
```

启动开发服务：

```bash
uvicorn main:app --reload
```

安装依赖：

```bash
pip install -r requirements.txt
```

退出虚拟环境：

```bash
deactivate
```

## 十、项目入口汇总

| 页面 | 地址 | 作用 |
| --- | --- | --- |
| 登录注册 | `/login` | 用户登录和注册 |
| 生产车间 | `/` | 小说生成主界面 |
| 算力配置 | `/settings` | 配置 Kimi、DeepSeek、MiniMax |
| 书库 | `/library` | 查看生成的小说 |
| 阅读器 | `/viewer?file=<filename>` | 在线阅读 TXT |

## 十一、GitHub 仓库

当前代码已推送到：

```text
https://github.com/qinti66/AiworldByout
```
