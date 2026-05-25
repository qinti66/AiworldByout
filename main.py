from fastapi import FastAPI, BackgroundTasks, HTTPException, Depends, Header
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from openai import OpenAI
import os
import time
import json
import hashlib
import jwt
from datetime import datetime, timedelta

# ==========================================
# 0. 环境初始化与多租户沙箱隔离
# ==========================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.join(BASE_DIR, "data")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
CONFIGS_DIR = os.path.join(DATA_DIR, "configs")
WORKSPACES_DIR = os.path.join(DATA_DIR, "workspaces")
LIBRARY_DIR = os.path.join(DATA_DIR, "library")

for d in [STATIC_DIR, DATA_DIR, CONFIGS_DIR, WORKSPACES_DIR, LIBRARY_DIR]:
    if not os.path.exists(d): os.makedirs(d)

if not os.path.exists(USERS_FILE):
    with open(USERS_FILE, "w", encoding="utf-8") as f: json.dump({}, f)

app = FastAPI()
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
tasks_db = {} 

# --- JWT 安全防线配置 ---
SECRET_KEY = "Matrix_Novel_SaaS_2026_Secure_Ultimate"
ALGORITHM = "HS256"

def hash_password(password: str): return hashlib.sha256(password.encode()).hexdigest()
def create_jwt_token(data: dict): return jwt.encode(data, SECRET_KEY, algorithm=ALGORITHM)

async def get_current_user(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "): raise HTTPException(status_code=401, detail="未授权访问，请先登录")
    token = authorization.split(" ")[1]
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload.get("sub")
    except: raise HTTPException(status_code=401, detail="Token 校验失败或已过期")

# --- 数据交互模型 ---
class AuthReq(BaseModel): username: str; password: str
class StartJobRequest(BaseModel): theme: str; mainline: str = ""; chapter_count: int; word_count: int; target_lang: str
class StepOutlineReq(BaseModel): theme: str; mainline: str = ""; chapter_count: int
class StepChapterReq(BaseModel): global_outline: str; mainline: str = ""; chapter_index: int; word_count: int; target_lang: str; last_tail: str
class StepRefineReq(BaseModel): draft_text: str; user_feedback: str; word_count: int
class StepSaveReq(BaseModel): theme: str; chapter_index: int; chapter_text: str; filename: str; target_lang: str
class WorkspaceStateReq(BaseModel): workspace_id: str; theme: str; mainline: str = ""; target_lang: str; word_count: int; chapter_count: int; outline: str; current_step_chapter: int; last_tail: str; step_chapter_content: str; step_feedback: str; filename: str
class AIConfigReq(BaseModel): provider: str; api_key: str; role: str

# ==========================================
# ⚙️ 核心：多租户算力中枢 (BYOK)
# ==========================================
def load_user_config(user: str):
    path = os.path.join(CONFIGS_DIR, f"{user}.json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f: return json.load(f)
    return {
        "kimi": {"api_key": "", "role": "你是一个顶级网文作家，擅长拉扯情绪。"},
        "deepseek": {"api_key": "", "role": "你是冷酷无情的网文逻辑品控官，严查逻辑漏洞。"},
        "minimax": {"api_key": "", "role": "你是精通网文出海的母语级本地化专家。"}
    }

def get_ai_client(user: str, provider: str):
    conf = load_user_config(user).get(provider, {})
    if not conf.get("api_key"): raise ValueError(f"尚未配置 {provider} 的密钥")
    base_urls = {"kimi": "https://api.moonshot.cn/v1", "deepseek": "https://api.deepseek.com", "minimax": "https://api.minimax.chat/v1"}
    return OpenAI(api_key=conf["api_key"], base_url=base_urls[provider])

# ==========================================
# ⚙️ 核心：多 Agent 三擎协作流水线
# ==========================================
def safe_chat_completion(user: str, provider: str, model: str, messages: list, temperature=0.7):
    client = get_ai_client(user, provider)
    for attempt in range(3):
        try:
            res = client.chat.completions.create(model=model, messages=messages, temperature=temperature)
            return res.choices[0].message.content
        except: time.sleep(3)
    raise Exception(f"{provider} 算力节点响应异常")

def generate_chapter_core(user: str, task_id: str, chapter_index: int, word_count: int, target_lang: str, global_outline: str, last_tail: str, mainline: str):
    log_to_task(task_id, f"   ✍️ [Kimi] 起草第 {chapter_index} 章...")
    draft_prompt = f"核心主线约束：【{mainline}】\n大纲：\n{global_outline[:1000]}\n上文：{last_tail}\n核心要求：死死扣住核心主线，纯正文输出，绝不出现剧本式标题。字数：{word_count}。"
    draft_text = safe_chat_completion(user, "kimi", "moonshot-v1-32k", [{"role": "system", "content": load_user_config(user)["kimi"]["role"]}, {"role": "user", "content": draft_prompt}])

    log_to_task(task_id, "   🧐 [DeepSeek] 逻辑品控审查...")
    feedback = safe_chat_completion(user, "deepseek", "deepseek-chat", [{"role": "system", "content": load_user_config(user)["deepseek"]["role"]}, {"role": "user", "content": f"主线要求：{mainline}\n初稿：\n{draft_text}\n查是否偏离主线或有漏洞。无漏洞回复[PASS]，有则提意见。"}], temperature=0.1)

    final_zh = draft_text
    if "[PASS]" not in feedback.upper():
        log_to_task(task_id, "   🔨 [Kimi] 根据品控意见回炉重写...")
        final_zh = safe_chat_completion(user, "kimi", "moonshot-v1-32k", [{"role": "user", "content": f"初稿：{draft_text}\n品控意见：{feedback}\n请重写，必须扣紧主线【{mainline}】。纯正文输出。"}])

    if target_lang == "中文 (不翻译)": 
        return final_zh, final_zh[-800:]
    else:
        log_to_task(task_id, f"   🌐 [MiniMax] 彻底本地化翻译为 {target_lang}...")
        trans_prompt = f"""请将以下小说内容【全部且彻底】翻译为目标语言：{target_lang}。

⚠️ 极度严苛约束：
1. 绝对纯净：译文中【绝对禁止】残留任何中文字符！绝不允许中外语种夹杂缝合！
2. 专有名词：中国人名（如李明等）请直接进行标准音译（如 Li Ming），或进行符合 {target_lang} 习惯的本地化处理。
3. 格式要求：直接输出纯正文，不要包含任何多余的翻译解释、开头问候或原文对照。

原文内容：
{final_zh}"""
        final_en = safe_chat_completion(user, "minimax", "abab6.5s-chat", [{"role": "user", "content": trans_prompt}], temperature=0.2)
        return final_en, final_zh[-800:]

def log_to_task(task_id: str, message: str):
    if task_id and task_id in tasks_db: tasks_db[task_id]["logs"].append(message)

# ==========================================
# 🚀 API 路由 (网关鉴权版)
# ==========================================
@app.post("/api/auth/register")
async def register(req: AuthReq):
    with open(USERS_FILE, "r", encoding="utf-8") as f: users = json.load(f)
    if req.username in users: raise HTTPException(status_code=400, detail="用户已存在")
    users[req.username] = {"password": hash_password(req.password)}
    with open(USERS_FILE, "w", encoding="utf-8") as f: json.dump(users, f, indent=2)
    return {"status": "success"}

@app.post("/api/auth/login")
async def login(req: AuthReq):
    with open(USERS_FILE, "r", encoding="utf-8") as f: users = json.load(f)
    user = users.get(req.username)
    if not user or user["password"] != hash_password(req.password): raise HTTPException(status_code=401, detail="账号或密码错误")
    token = create_jwt_token({"sub": req.username, "exp": datetime.utcnow() + timedelta(days=7)})
    return {"status": "success", "token": token, "username": req.username}

@app.get("/api/config/load")
async def api_load_config(user: str = Depends(get_current_user)):
    conf = load_user_config(user); safe_conf = {}
    for k, v in conf.items():
        masked_key = v["api_key"][:6] + "********" if v["api_key"] else ""
        safe_conf[k] = {"api_key": masked_key, "role": v["role"], "has_key": bool(v["api_key"])}
    return {"status": "success", "config": safe_conf}

@app.post("/api/config/save")
async def api_save_config(req: AIConfigReq, user: str = Depends(get_current_user)):
    conf = load_user_config(user)
    if "********" not in req.api_key: conf[req.provider]["api_key"] = req.api_key
    conf[req.provider]["role"] = req.role
    with open(os.path.join(CONFIGS_DIR, f"{user}.json"), "w", encoding="utf-8") as f: json.dump(conf, f, ensure_ascii=False, indent=2)
    return {"status": "success"}

@app.post("/api/config/test")
async def api_test_config(req: AIConfigReq):
    try:
        base_urls = {"kimi": "https://api.moonshot.cn/v1", "deepseek": "https://api.deepseek.com", "minimax": "https://api.minimax.chat/v1"}
        models = {"kimi": "moonshot-v1-8k", "deepseek": "deepseek-chat", "minimax": "abab6.5s-chat"}
        client = OpenAI(api_key=req.api_key, base_url=base_urls[req.provider])
        client.chat.completions.create(model=models[req.provider], messages=[{"role": "user", "content": "Ping"}], max_tokens=5)
        return {"status": "success", "msg": "✅ 连接成功！算力节点响应正常。"}
    except Exception as e: return {"status": "failed", "msg": f"❌ 连接失败: {str(e)}"}

@app.post("/api/workspace/autosave")
async def ws_save(req: WorkspaceStateReq, user: str = Depends(get_current_user)):
    user_dir = os.path.join(WORKSPACES_DIR, user); os.makedirs(user_dir, exist_ok=True)
    with open(os.path.join(user_dir, f"{req.workspace_id}.json"), "w", encoding="utf-8") as f: json.dump(req.model_dump(), f, ensure_ascii=False, indent=2)
    return {"status": "success"}

@app.get("/api/workspace/list")
async def ws_list(user: str = Depends(get_current_user)):
    user_dir = os.path.join(WORKSPACES_DIR, user); workspaces = []
    if os.path.exists(user_dir):
        for fn in os.listdir(user_dir):
            if fn.endswith(".json"):
                with open(os.path.join(user_dir, fn), "r", encoding="utf-8") as f:
                    d = json.load(f); workspaces.append({"id": d["workspace_id"], "theme": d.get("theme", "未命名项目")[:20], "timestamp": os.path.getmtime(os.path.join(user_dir, fn))})
    return {"status": "success", "workspaces": sorted(workspaces, key=lambda x: x["timestamp"], reverse=True)}

@app.get("/api/workspace/load/{workspace_id}")
async def ws_load(workspace_id: str, user: str = Depends(get_current_user)):
    path = os.path.join(WORKSPACES_DIR, user, f"{workspace_id}.json")
    if not os.path.exists(path): raise HTTPException(status_code=404)
    with open(path, "r", encoding="utf-8") as f: return {"status": "success", "data": json.load(f)}

@app.post("/api/start_job")
async def api_start(req: StartJobRequest, bt: BackgroundTasks, user: str = Depends(get_current_user)):
    task_id = f"{user}_{int(time.time())}"; tasks_db[task_id] = {"status": "running", "logs": []}
    def task_wrapper():
        try:
            user_lib = os.path.join(LIBRARY_DIR, user); os.makedirs(user_lib, exist_ok=True)
            export_file = os.path.join(user_lib, f"Matrix_{int(time.time())}.txt")
            
            with open(export_file, "w", encoding="utf-8") as f: 
                f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\nMode: 全自动托管\n\n")

            log_to_task(task_id, "📂 正在构思全局大纲...")
            outline = safe_chat_completion(user, "kimi", "moonshot-v1-32k", [{"role": "user", "content": f"主题：【{req.theme}】\n贯穿主线：【{req.mainline}】\n构思前 {req.chapter_count} 章细纲。"}])
            last_tail = ""
            for i in range(1, req.chapter_count + 1):
                text, last_tail = generate_chapter_core(user, task_id, i, req.word_count, req.target_lang, outline, last_tail, req.mainline)
                with open(export_file, "a", encoding="utf-8") as f: f.write(f"### Chapter {i} ###\n\n{text}\n\n")
                log_to_task(task_id, f"💾 第 {i} 章已落盘")
            tasks_db[task_id]["status"] = "completed"
        except Exception as e:
            log_to_task(task_id, f"❌ 失败: {str(e)}"); tasks_db[task_id]["status"] = "failed"
    bt.add_task(task_wrapper); return {"status": "success", "task_id": task_id}

@app.get("/api/task_status/{task_id}")
async def api_status(task_id: str, user: str = Depends(get_current_user)):
    if not task_id.startswith(user): raise HTTPException(status_code=403)
    return tasks_db.get(task_id, {"status": "not_found", "logs": []})

@app.post("/api/step/outline")
async def api_step_outline(req: StepOutlineReq, user: str = Depends(get_current_user)):
    outline = safe_chat_completion(user, "kimi", "moonshot-v1-32k", [{"role": "user", "content": f"主题：【{req.theme}】\n贯穿主线：【{req.mainline}】\n详尽构思前 {req.chapter_count} 章大纲。"}])
    user_lib = os.path.join(LIBRARY_DIR, user); os.makedirs(user_lib, exist_ok=True)
    filename = f"Novel_Step_{int(time.time())}.txt"
    with open(os.path.join(user_lib, filename), "w", encoding="utf-8") as f: f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\nMode: 专家精修模式\n\n")
    return {"status": "success", "outline": outline, "filename": filename}

@app.post("/api/step/chapter")
async def api_step_chap(req: StepChapterReq, user: str = Depends(get_current_user)):
    text, tail = generate_chapter_core(user, None, req.chapter_index, req.word_count, req.target_lang, req.global_outline, req.last_tail, req.mainline)
    return {"status": "success", "chapter_text": text, "last_tail": tail}

@app.post("/api/step/refine")
async def api_step_refine(req: StepRefineReq, user: str = Depends(get_current_user)):
    refined_text = safe_chat_completion(user, "kimi", "moonshot-v1-32k", [{"role": "user", "content": f"初稿：\n{req.draft_text}\n意见：\n{req.user_feedback}\n重写。纯正文输出，字数：{req.word_count}。"}])
    return {"status": "success", "chapter_text": refined_text, "last_tail": refined_text[-800:]}

@app.post("/api/step/save")
async def api_step_save(req: StepSaveReq, user: str = Depends(get_current_user)):
    final_text = req.chapter_text
    
    if req.target_lang != "中文 (不翻译)":
        trans_prompt = f"""请将以下小说内容【全部且彻底】翻译为目标语言：{req.target_lang}。

⚠️ 极度严苛约束：
1. 绝对纯净：译文中【绝对禁止】残留任何中文字符！绝不允许中外语种夹杂缝合！
2. 专有名词：中国人名请直接进行标准音译，或进行符合 {req.target_lang} 习惯的本地化处理。
3. 格式要求：直接输出纯正文，不要包含任何多余的翻译解释、开头问候或原文对照。

原文内容：
{req.chapter_text}"""
        final_text = safe_chat_completion(user, "minimax", "abab6.5s-chat", [{"role": "user", "content": trans_prompt}], temperature=0.2)

    with open(os.path.join(LIBRARY_DIR, user, req.filename), "a", encoding="utf-8") as f: 
        f.write(f"### Chapter {req.chapter_index} ###\n\n{final_text}\n\n" + "-"*50 + "\n\n")
    return {"status": "success"}

@app.get("/api/library/list")
async def lib_list(user: str = Depends(get_current_user)):
    user_lib = os.path.join(LIBRARY_DIR, user); files = []
    if os.path.exists(user_lib):
        for fn in os.listdir(user_lib):
            if fn.endswith(".txt"):
                path = os.path.join(user_lib, fn)
                theme = "未命名"
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        line = f.readline()
                        if line.startswith("Theme:"): theme = line.replace("Theme:", "").strip()
                except: pass
                files.append({"filename": fn, "theme": theme, "size_kb": round(os.path.getsize(path)/1024, 2), "timestamp": os.path.getmtime(path)})
    return {"status": "success", "files": sorted(files, key=lambda x: x["timestamp"], reverse=True)}

@app.get("/api/library/read/{filename}")
async def lib_read(filename: str, user: str = Depends(get_current_user)):
    path = os.path.join(LIBRARY_DIR, user, filename)
    if not os.path.exists(path): raise HTTPException(status_code=404, detail="文件不存在或无权限")
    with open(path, "r", encoding="utf-8") as f: return {"status": "success", "content": f.read()}

# ==========================================
# 🌟 新增：强制下载 TXT 原稿接口 🌟
# ==========================================
@app.get("/api/library/download/{filename}")
async def lib_download(filename: str, user: str = Depends(get_current_user)):
    path = os.path.join(LIBRARY_DIR, user, filename)
    if not os.path.exists(path): 
        raise HTTPException(status_code=404, detail="文件不存在或无权限")
    return FileResponse(path=path, filename=filename, media_type='text/plain')

# ==========================================
# 🚀 静态前端路由映射
# ==========================================
@app.get("/")
async def read_index(): return FileResponse(os.path.join(STATIC_DIR, "index.html"))
@app.get("/login")
async def read_login(): return FileResponse(os.path.join(STATIC_DIR, "login.html"))
@app.get("/settings")
async def read_settings(): return FileResponse(os.path.join(STATIC_DIR, "settings.html"))
@app.get("/library")
async def read_library(): return FileResponse(os.path.join(STATIC_DIR, "library.html"))
@app.get("/viewer")
async def read_viewer(): return FileResponse(os.path.join(STATIC_DIR, "viewer.html"))