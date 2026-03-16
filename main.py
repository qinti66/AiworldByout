from fastapi import FastAPI, BackgroundTasks, HTTPException, Depends, Header
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from openai import OpenAI
import os
import time
import json
import hashlib
import jwt
from datetime import datetime, timedelta
import httpx
from dotenv import load_dotenv

# ==========================================
# 0. 引擎、环境与沙箱初始化 (多租户隔离版)
# ==========================================
# 加载 .env 环境变量配置 (实现本地代理与服务器直连的无缝切换)
load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.join(BASE_DIR, "data")
USERS_FILE = os.path.join(DATA_DIR, "users.json")
CONFIGS_DIR = os.path.join(DATA_DIR, "configs")
WORKSPACES_DIR = os.path.join(DATA_DIR, "workspaces")
LIBRARY_DIR = os.path.join(DATA_DIR, "library")

# 初始化所有沙箱目录
for d in [STATIC_DIR, DATA_DIR, CONFIGS_DIR, WORKSPACES_DIR, LIBRARY_DIR]:
    if not os.path.exists(d): os.makedirs(d)

if not os.path.exists(USERS_FILE):
    with open(USERS_FILE, "w", encoding="utf-8") as f: json.dump({}, f)

app = FastAPI()
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
tasks_db = {} 

# --- 安全与认证配置 (已升级为 64 位强密钥) ---
SECRET_KEY = "c8f5e1b29c4d8e7a6f3b2a1c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a3b2c1d0e" 
ALGORITHM = "HS256"

def hash_password(password: str): return hashlib.sha256(password.encode()).hexdigest()
def create_jwt_token(data: dict): return jwt.encode(data, SECRET_KEY, algorithm=ALGORITHM)

async def get_current_user(authorization: str = Header(None)):
    if not authorization or not authorization.startswith("Bearer "): raise HTTPException(status_code=401, detail="未授权访问")
    token = authorization.split(" ")[1]
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload.get("sub")
    except: raise HTTPException(status_code=401, detail="Token 失效，请重新登录")

# --- 数据模型定义 ---
class AuthReq(BaseModel): username: str; password: str
class StartJobRequest(BaseModel): theme: str; mainline: str = ""; chapter_count: int; word_count: int; target_lang: str
class StepOutlineReq(BaseModel): theme: str; mainline: str = ""; chapter_count: int
class StepChapterReq(BaseModel): global_outline: str; mainline: str = ""; chapter_index: int; word_count: int; target_lang: str; last_tail: str
class StepRefineReq(BaseModel): draft_text: str; user_feedback: str; word_count: int
class StepSaveReq(BaseModel): theme: str; chapter_index: int; chapter_text: str; filename: str
class WorkspaceStateReq(BaseModel): workspace_id: str; theme: str; mainline: str = ""; target_lang: str; word_count: int; chapter_count: int; outline: str; current_step_chapter: int; last_tail: str; step_chapter_content: str; step_feedback: str; filename: str
class AIConfigReq(BaseModel): api_key: str; role: str

# ==========================================
# 🔐 第一道防线：JWT 身份认证网关
# ==========================================
@app.post("/api/auth/register")
async def register(req: AuthReq):
    with open(USERS_FILE, "r", encoding="utf-8") as f: users = json.load(f)
    if req.username in users: raise HTTPException(status_code=400, detail="该账号已存在，请换一个")
    users[req.username] = {"password": hash_password(req.password), "created_at": time.time()}
    with open(USERS_FILE, "w", encoding="utf-8") as f: json.dump(users, f, indent=2)
    os.makedirs(os.path.join(WORKSPACES_DIR, req.username), exist_ok=True)
    os.makedirs(os.path.join(LIBRARY_DIR, req.username), exist_ok=True)
    return {"status": "success", "msg": "账号创建成功！"}

@app.post("/api/auth/login")
async def login(req: AuthReq):
    with open(USERS_FILE, "r", encoding="utf-8") as f: users = json.load(f)
    user = users.get(req.username)
    if not user or user["password"] != hash_password(req.password): raise HTTPException(status_code=401, detail="账号或密码错误")
    token = create_jwt_token({"sub": req.username, "exp": datetime.utcnow() + timedelta(days=7)})
    return {"status": "success", "token": token, "username": req.username}

# ==========================================
# ⚙️ 第四道防线：租户级独立算力配置 (BYOK) 与 动态网络路由
# ==========================================
def get_user_config_path(username: str): return os.path.join(CONFIGS_DIR, f"{username}.json")

def load_user_config(username: str):
    path = get_user_config_path(username)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f: return json.load(f)
    return {"api_key": "", "role": "你是一个拥有顶级逻辑思维和宏大叙事能力的网文大神，极其擅长构建世界观和悬念。输出纯正文，拒绝剧本格式。"}

def get_ai_client(username: str):
    conf = load_user_config(username)
    if not conf.get("api_key"): 
        raise ValueError("❌ 致命错误：您尚未配置个人的 Gemini API Key，请前往【AI 配置】绑定您的算力。")

    # 核心改造：读取环境变量，动态决定网络通道
    use_proxy = os.getenv("USE_PROXY", "False").lower() == "true"
    proxy_url = os.getenv("PROXY_URL", "http://127.0.0.1:7890")

    if use_proxy:
        print(f"🌐 [网络路由] 当前处于本地代理模式，通过 {proxy_url} 穿透网络...")
        # ⚠️ httpx 新版本要求使用单数形式的 proxy 参数
        http_client = httpx.Client(proxy=proxy_url)
        return OpenAI(
            api_key=conf["api_key"], 
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            http_client=http_client
        )
    else:
        return OpenAI(
            api_key=conf["api_key"], 
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
        )

@app.get("/api/config/load")
async def api_load_config(user: str = Depends(get_current_user)):
    conf = load_user_config(user)
    masked_key = conf["api_key"][:6] + "********" if conf.get("api_key") else ""
    return {"status": "success", "config": {"api_key": masked_key, "role": conf["role"]}}

@app.post("/api/config/save")
async def api_save_config(req: AIConfigReq, user: str = Depends(get_current_user)):
    conf = load_user_config(user)
    if "********" not in req.api_key: conf["api_key"] = req.api_key
    conf["role"] = req.role
    with open(get_user_config_path(user), "w", encoding="utf-8") as f: json.dump(conf, f, ensure_ascii=False, indent=2)
    return {"status": "success"}

@app.post("/api/config/test")
async def api_test_config(req: AIConfigReq):
    try:
        use_proxy = os.getenv("USE_PROXY", "False").lower() == "true"
        proxy_url = os.getenv("PROXY_URL", "http://127.0.0.1:7890")
        
        # ⚠️ httpx 新版本要求使用单数形式的 proxy 参数
        http_client = httpx.Client(proxy=proxy_url) if use_proxy else None
        
        client = OpenAI(api_key=req.api_key, base_url="https://generativelanguage.googleapis.com/v1beta/openai/", http_client=http_client)
        res = client.chat.completions.create(model="gemini-2.5-flash", messages=[{"role": "user", "content": "Ping"}], max_tokens=5, timeout=10.0)
        return {"status": "success", "msg": "✅ 连接成功！您的专属算力通道已打通。"}
    except Exception as e: return {"status": "failed", "msg": f"❌ 连接失败: {str(e)}"}

# ==========================================
# 🛡️ 异常探针与命名空间调度器
# ==========================================
def diagnose_api_error(e: Exception) -> str:
    err = str(e).lower()
    if "429" in err or "rate" in err: return "频率超限(429)"
    if "401" in err or "auth" in err: return "Key无效或透支(401)"
    if "timeout" in err: return "响应超时"
    if "proxy" in err or "connect" in err: return "代理连通性失败"
    return err[:30] + "..."

def log_to_task(task_id: str, message: str):
    if task_id and task_id in tasks_db: tasks_db[task_id]["logs"].append(message)
    print(f"[{task_id}] {message}")

# ==========================================
# ⚙️ 双轨流水线 (强制控制台曝光)
# ==========================================
def safe_chat_completion(username: str, task_id: str, messages: list, temperature=0.7):
    client = get_ai_client(username)
    for attempt in range(3):
        try:
            res = client.chat.completions.create(model="gemini-2.5-pro", messages=messages, temperature=temperature, timeout=90.0)
            return res.choices[0].message.content
        except Exception as e:
            error_msg = f"⚠️ [Pro API预警] 第{attempt+1}次调用遇阻: {str(e)} | 诊断: {diagnose_api_error(e)}"
            print(error_msg)
            if task_id: log_to_task(task_id, error_msg)
            time.sleep((attempt + 1) * 3)
    raise Exception("Gemini Pro 节点多次重试后彻底崩溃，请检查网络或代理配置。")

def safe_chat_completion_flash(username: str, task_id: str, messages: list, temperature=0.7):
    client = get_ai_client(username)
    for attempt in range(3):
        try:
            res = client.chat.completions.create(model="gemini-2.5-flash", messages=messages, temperature=temperature, timeout=60.0)
            return res.choices[0].message.content
        except Exception as e: 
            error_msg = f"⚠️ [Flash API预警] 第{attempt+1}次调用遇阻: {str(e)} | 诊断: {diagnose_api_error(e)}"
            print(error_msg)
            if task_id: log_to_task(task_id, error_msg)
            time.sleep((attempt + 1) * 3)
    raise Exception("Gemini Flash 节点多次重试后彻底崩溃，请检查网络或代理配置。")

def generate_chapter_auto(username: str, task_id: str, chapter_index: int, word_count: int, target_lang: str, global_outline: str, last_tail: str, mainline: str):
    log_to_task(task_id, f"   ⚡️ [引擎调度] 正在极速起草第 {chapter_index} 章...")
    draft_prompt = f"核心主线约束：【{mainline}】\n全局大纲：\n{global_outline[:1000]}\n上文衔接：{last_tail}\n核心要求：贴合主线，拉满爽感。直接输出纯正文。字数：{word_count}左右。"
    final_text = safe_chat_completion_flash(username, task_id, [{"role": "system", "content": load_user_config(username)["role"]}, {"role": "user", "content": draft_prompt}], temperature=0.7)
    new_tail = final_text[-800:]
    
    if target_lang == "中文 (不翻译)": return final_text, new_tail
    else:
        log_to_task(task_id, f"   🌐 [引擎调度] 启动 {target_lang} 本地化出海翻译...")
        trans_prompt = f"极其地道翻译为 {target_lang}，纯正文输出：\n\n{final_text}"
        final_en = safe_chat_completion_flash(username, task_id, [{"role": "system", "content": "出海翻译专家"}, {"role": "user", "content": trans_prompt}], temperature=0.3)
        return final_en, new_tail

def production_engine(username: str, task_id: str, req: StartJobRequest):
    try:
        user_lib_dir = os.path.join(LIBRARY_DIR, username)
        os.makedirs(user_lib_dir, exist_ok=True)
        export_file = os.path.join(user_lib_dir, f"Novel_Auto_{int(time.time())}.txt")
        
        log_to_task(task_id, "📂 [引擎调度] 正在解析主题，构思大纲...")
        outline_prompt = f"核心主题：【{req.theme}】\n贯穿主线：【{req.mainline}】\n严格围绕主线构建前 {req.chapter_count} 章细纲。"
        global_outline = safe_chat_completion_flash(username, task_id, [{"role": "user", "content": outline_prompt}])
        
        with open(export_file, "w", encoding="utf-8") as f: f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\n\n")

        last_tail = ""
        for i in range(1, req.chapter_count + 1):
            log_to_task(task_id, f"\n▶️ 开启榨取任务：第 {i} 章")
            final_text, last_tail = generate_chapter_auto(username, task_id, i, req.word_count, req.target_lang, global_outline, last_tail, req.mainline)
            with open(export_file, "a", encoding="utf-8") as f: f.write(f"### Chapter {i} ###\n\n{final_text}\n\n" + "-"*50 + "\n\n")
            log_to_task(task_id, f"💾 [资产入库] 第 {i} 章已安全落盘！")
        tasks_db[task_id]["status"] = "completed"
    except Exception as e:
        log_to_task(task_id, f"❌ [流水线中断] {str(e)}")
        tasks_db[task_id]["status"] = "failed"

# ==========================================
# 页面与鉴权路由
# ==========================================
@app.get("/")
async def read_index(): return FileResponse(os.path.join(STATIC_DIR, "index.html"))
@app.get("/login")
async def read_login(): return FileResponse(os.path.join(STATIC_DIR, "login.html"))
@app.get("/library")
async def read_library(): return FileResponse(os.path.join(STATIC_DIR, "library.html"))
@app.get("/viewer")
async def read_viewer(): return FileResponse(os.path.join(STATIC_DIR, "viewer.html"))
@app.get("/settings")
async def read_settings(): return FileResponse(os.path.join(STATIC_DIR, "settings.html"))

# ==========================================
# 🗄️ 第二道防线：物理级的文件沙箱隔离 API
# ==========================================
@app.post("/api/workspace/autosave")
async def workspace_autosave(req: WorkspaceStateReq, user: str = Depends(get_current_user)):
    user_ws_dir = os.path.join(WORKSPACES_DIR, user)
    os.makedirs(user_ws_dir, exist_ok=True)
    with open(os.path.join(user_ws_dir, f"{req.workspace_id}.json"), "w", encoding="utf-8") as f: json.dump(req.model_dump(), f, ensure_ascii=False, indent=2)
    return {"status": "success"}

@app.get("/api/workspace/list")
async def workspace_list(user: str = Depends(get_current_user)):
    user_ws_dir = os.path.join(WORKSPACES_DIR, user)
    if not os.path.exists(user_ws_dir): return {"status": "success", "workspaces": []}
    workspaces = []
    for fn in os.listdir(user_ws_dir):
        if fn.endswith(".json"):
            fp = os.path.join(user_ws_dir, fn)
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    data = json.load(f); workspaces.append({"id": data.get("workspace_id"), "theme": data.get("theme", "未命名项目")[:20], "timestamp": os.path.getmtime(fp)})
            except: pass
    workspaces.sort(key=lambda x: x["timestamp"], reverse=True); return {"status": "success", "workspaces": workspaces}

@app.get("/api/workspace/load/{workspace_id}")
async def workspace_load(workspace_id: str, user: str = Depends(get_current_user)):
    fp = os.path.join(WORKSPACES_DIR, user, f"{workspace_id}.json")
    if not os.path.exists(fp): raise HTTPException(status_code=404, detail="存档不存在")
    with open(fp, "r", encoding="utf-8") as f: return {"status": "success", "data": json.load(f)}

# ==========================================
# 🚀 任务调度与生成 API
# ==========================================
@app.post("/api/start_job")
async def start_job(req: StartJobRequest, background_tasks: BackgroundTasks, user: str = Depends(get_current_user)):
    task_id = f"{user}_{int(time.time())}"
    tasks_db[task_id] = {"status": "running", "logs": []}
    background_tasks.add_task(production_engine, user, task_id, req)
    return {"status": "success", "task_id": task_id}

@app.get("/api/task_status/{task_id}")
async def get_task_status(task_id: str, user: str = Depends(get_current_user)):
    if not task_id.startswith(f"{user}_") or task_id not in tasks_db: raise HTTPException(status_code=404, detail="任务失效或无权限")
    return tasks_db[task_id]

@app.post("/api/step/outline")
async def step_generate_outline(req: StepOutlineReq, user: str = Depends(get_current_user)):
    try:
        outline_prompt = f"核心主题：【{req.theme}】\n贯穿主线：【{req.mainline}】\n请严格围绕主线，构建极其详尽的世界观及前 {req.chapter_count} 章细纲。"
        # 异常阻断：一旦失败，立刻打断前端，拒绝挂起死等
        outline = safe_chat_completion(user, None, [{"role": "user", "content": outline_prompt}])
        
        filename = f"Novel_Step_{int(time.time())}.txt"
        user_lib_dir = os.path.join(LIBRARY_DIR, user)
        os.makedirs(user_lib_dir, exist_ok=True)
        with open(os.path.join(user_lib_dir, filename), "w", encoding="utf-8") as f: 
            f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\nMode: 专家精修模式\n\n")
            
        return {"status": "success", "outline": outline, "filename": filename}
    except Exception as e:
        # 直接甩给前端 500 状态，终止 "⏳ 算力调度中..." 动画
        raise HTTPException(status_code=500, detail=f"大纲调度失败，原因: {str(e)}")

@app.post("/api/step/chapter")
async def step_generate_chapter_stream(req: StepChapterReq, user: str = Depends(get_current_user)):
    async def event_generator():
        try: client = get_ai_client(user)
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'content': str(e)})}\n\n"; return
            
        prompt = f"核心主线约束：【{req.mainline}】\n全局大纲：\n{req.global_outline[:2000]}\n上文衔接：{req.last_tail}\n核心要求：贴合主线，直接输出纯正文。字数：{req.word_count}左右。"
        yield f"data: {json.dumps({'type': 'info', 'content': '🚀 正在唤醒您的专属 Gemini 核心引擎...'})}\n\n"
        
        for attempt in range(3):
            try:
                response = client.chat.completions.create(
                    model="gemini-2.5-pro",
                    messages=[{"role": "system", "content": load_user_config(user)["role"]}, {"role": "user", "content": prompt}],
                    stream=True, temperature=0.7, timeout=90.0
                )
                yield f"data: {json.dumps({'type': 'success', 'content': '✅ 算力通道建立成功'})}\n\n"
                for chunk in response:
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield f"data: {json.dumps({'type': 'chunk', 'content': chunk.choices[0].delta.content})}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return 
            except Exception as e:
                yield f"data: {json.dumps({'type': 'warn', 'content': f'⚠️ 请求遇阻({diagnose_api_error(e)}). 正在重试...'})}\n\n"
                time.sleep((attempt + 1) * 3)
        yield f"data: {json.dumps({'type': 'error', 'content': '❌ 流水线彻底崩溃：请检查 API 额度与网络。'})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")

@app.post("/api/step/refine")
async def step_refine_chapter(req: StepRefineReq, user: str = Depends(get_current_user)):
    refined_text = safe_chat_completion(user, None, [{"role": "user", "content": f"初稿：\n{req.draft_text}\n请按意见重写：\n{req.user_feedback}\n字数：{req.word_count}。纯正文。"}], temperature=0.7)
    return {"status": "success", "chapter_text": refined_text, "last_tail": refined_text[-800:]}

@app.post("/api/step/save")
async def step_save_chapter(req: StepSaveReq, user: str = Depends(get_current_user)):
    with open(os.path.join(LIBRARY_DIR, user, req.filename), "a", encoding="utf-8") as f: f.write(f"### Chapter {req.chapter_index} ###\n\n{req.chapter_text}\n\n" + "-"*50 + "\n\n")
    return {"status": "success"}

@app.get("/api/library/list")
async def get_library_list(user: str = Depends(get_current_user)):
    user_lib_dir = os.path.join(LIBRARY_DIR, user)
    if not os.path.exists(user_lib_dir): return {"status": "success", "files": []}
    files_data = []
    for fn in os.listdir(user_lib_dir):
        if fn.startswith("Novel_") and fn.endswith(".txt"):
            fp = os.path.join(user_lib_dir, fn)
            theme = "未命名作品"
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    fl = f.readline()
                    if fl.startswith("Theme:"): theme = fl.replace("Theme:", "").strip()
            except: pass
            files_data.append({"filename": fn, "theme": theme, "size_kb": round(os.path.getsize(fp) / 1024, 2), "timestamp": os.path.getmtime(fp)})
    files_data.sort(key=lambda x: x["timestamp"], reverse=True); return {"status": "success", "files": files_data}

@app.get("/api/library/read/{filename}")
async def read_novel_file(filename: str, user: str = Depends(get_current_user)):
    if not filename.endswith(".txt") or ".." in filename: raise HTTPException(status_code=400)
    with open(os.path.join(LIBRARY_DIR, user, filename), "r", encoding="utf-8") as f: return {"status": "success", "content": f.read()}