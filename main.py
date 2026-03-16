from fastapi import FastAPI, BackgroundTasks, HTTPException, Depends, Header
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from openai import OpenAI
from sqlalchemy.orm import Session
import os
import time
import json
import jwt
from datetime import datetime, timedelta
import httpx
from dotenv import load_dotenv
import bcrypt

# 导入数据库模块
from database import engine, Base, get_db, SessionLocal, User, Workspace, TaskLog

# ==========================================
# 0. 引擎、环境与沙箱初始化
# ==========================================
load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIGS_DIR = os.path.join(DATA_DIR, "configs")
LIBRARY_DIR = os.path.join(DATA_DIR, "library")

# 初始化目录结构
for d in [STATIC_DIR, DATA_DIR, CONFIGS_DIR, LIBRARY_DIR]:
    if not os.path.exists(d): os.makedirs(d)

# 确保数据库表存在 (容错设计)
Base.metadata.create_all(bind=engine)

app = FastAPI()
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# 保留内存字典，仅用于前端实时的打字机日志流式拉取
tasks_db = {} 

# --- 安全与认证配置 ---
SECRET_KEY = "c8f5e1b29c4d8e7a6f3b2a1c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4a3b2c1d0e" 
ALGORITHM = "HS256"

# 引入工业级密码加密 (原生 Bcrypt)
def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))

def get_password_hash(password: str) -> str:
    salt = bcrypt.gensalt()
    hashed_bytes = bcrypt.hashpw(password.encode('utf-8'), salt)
    return hashed_bytes.decode('utf-8')

def create_jwt_token(data: dict): 
    return jwt.encode(data, SECRET_KEY, algorithm=ALGORITHM)

# 🛡️ 鉴权网关：将传入的 Token 直接映射为数据库中的 User 对象
async def get_current_user(authorization: str = Header(None), db: Session = Depends(get_db)):
    if not authorization or not authorization.startswith("Bearer "): raise HTTPException(status_code=401, detail="未授权访问")
    token = authorization.split(" ")[1]
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username = payload.get("sub")
        user = db.query(User).filter(User.username == username).first()
        if not user: raise HTTPException(status_code=401, detail="用户不存在")
        return user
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
# 🔐 身份认证路由 (已接入 DB)
# ==========================================
@app.post("/api/auth/register")
async def register(req: AuthReq, db: Session = Depends(get_db)):
    existing_user = db.query(User).filter(User.username == req.username).first()
    if existing_user: raise HTTPException(status_code=400, detail="该账号已存在，请换一个")
    
    new_user = User(username=req.username, password_hash=get_password_hash(req.password))
    db.add(new_user)
    db.commit()
    
    os.makedirs(os.path.join(LIBRARY_DIR, req.username), exist_ok=True)
    return {"status": "success", "msg": "账号创建成功！"}

@app.post("/api/auth/login")
async def login(req: AuthReq, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == req.username).first()
    if not user or not verify_password(req.password, user.password_hash): 
        raise HTTPException(status_code=401, detail="账号或密码错误")
    
    token = create_jwt_token({"sub": user.username, "exp": datetime.utcnow() + timedelta(days=7)})
    return {"status": "success", "token": token, "username": user.username}

# ==========================================
# ⚙️ 算力配置与网络路由
# ==========================================
def get_user_config_path(username: str): return os.path.join(CONFIGS_DIR, f"{username}.json")

def load_user_config(username: str):
    path = get_user_config_path(username)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f: return json.load(f)
    return {"api_key": "", "role": "你是一个拥有顶级逻辑思维和宏大叙事能力的网文大神，极其擅长构建世界观和悬念。输出纯正文，拒绝剧本格式。"}

def get_ai_client(username: str):
    conf = load_user_config(username)
    if not conf.get("api_key"): raise ValueError("❌ 尚未配置 Gemini API Key")
    use_proxy = os.getenv("USE_PROXY", "False").lower() == "true"
    proxy_url = os.getenv("PROXY_URL", "http://127.0.0.1:7890")

    http_client = httpx.Client(proxy=proxy_url) if use_proxy else None
    return OpenAI(api_key=conf["api_key"], base_url="https://generativelanguage.googleapis.com/v1beta/openai/", http_client=http_client)

@app.get("/api/config/load")
async def api_load_config(user: User = Depends(get_current_user)):
    conf = load_user_config(user.username)
    masked_key = conf["api_key"][:6] + "********" if conf.get("api_key") else ""
    return {"status": "success", "config": {"api_key": masked_key, "role": conf["role"]}}

@app.post("/api/config/save")
async def api_save_config(req: AIConfigReq, user: User = Depends(get_current_user)):
    conf = load_user_config(user.username)
    if "********" not in req.api_key: conf["api_key"] = req.api_key
    conf["role"] = req.role
    with open(get_user_config_path(user.username), "w", encoding="utf-8") as f: json.dump(conf, f, ensure_ascii=False, indent=2)
    return {"status": "success"}

@app.post("/api/config/test")
async def api_test_config(req: AIConfigReq):
    try:
        use_proxy = os.getenv("USE_PROXY", "False").lower() == "true"
        proxy_url = os.getenv("PROXY_URL", "http://127.0.0.1:7890")
        http_client = httpx.Client(proxy=proxy_url) if use_proxy else None
        
        client = OpenAI(api_key=req.api_key, base_url="https://generativelanguage.googleapis.com/v1beta/openai/", http_client=http_client)
        client.chat.completions.create(model="gemini-2.5-flash", messages=[{"role": "user", "content": "Ping"}], max_tokens=5, timeout=10.0)
        return {"status": "success", "msg": "✅ 连接成功！算力通道已打通。"}
    except Exception as e: return {"status": "failed", "msg": f"❌ 连接失败: {str(e)}"}

# ==========================================
# 🛡️ 异常探针与基础流水线
# ==========================================
def diagnose_api_error(e: Exception) -> str:
    err = str(e).lower()
    if "429" in err or "rate" in err: return "频率超限(429)"
    if "401" in err or "auth" in err: return "Key无效或透支(401)"
    if "timeout" in err: return "响应超时"
    return err[:30] + "..."

def log_to_task(task_id: str, message: str):
    if task_id and task_id in tasks_db: tasks_db[task_id]["logs"].append(message)
    print(f"[{task_id}] {message}")

def safe_chat_completion(username: str, task_id: str, messages: list, temperature=0.7):
    client = get_ai_client(username)
    for attempt in range(3):
        try:
            res = client.chat.completions.create(model="gemini-2.5-pro", messages=messages, temperature=temperature, timeout=90.0)
            return res.choices[0].message.content
        except Exception as e:
            error_msg = f"⚠️ [Pro API] 第{attempt+1}次遇阻: {diagnose_api_error(e)}"
            print(error_msg)
            if task_id: log_to_task(task_id, error_msg)
            time.sleep((attempt + 1) * 3)
    raise Exception("API多次重试崩溃")

def safe_chat_completion_flash(username: str, task_id: str, messages: list, temperature=0.7):
    client = get_ai_client(username)
    for attempt in range(3):
        try:
            res = client.chat.completions.create(model="gemini-2.5-flash", messages=messages, temperature=temperature, timeout=60.0)
            return res.choices[0].message.content
        except Exception as e: 
            error_msg = f"⚠️ [Flash API] 第{attempt+1}次遇阻: {diagnose_api_error(e)}"
            print(error_msg)
            if task_id: log_to_task(task_id, error_msg)
            time.sleep((attempt + 1) * 3)
    raise Exception("API多次重试崩溃")

# ==========================================
# 🗄️ 工作区存储引擎 (全面升级 ORM 数据库)
# ==========================================
@app.post("/api/workspace/autosave")
async def workspace_autosave(req: WorkspaceStateReq, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    ws = db.query(Workspace).filter(Workspace.id == req.workspace_id, Workspace.user_id == user.id).first()
    update_data = req.model_dump(exclude={"workspace_id"})
    
    if not ws:
        new_ws = Workspace(id=req.workspace_id, user_id=user.id, **update_data)
        db.add(new_ws)
    else:
        for key, value in update_data.items():
            setattr(ws, key, value)
            
    db.commit()
    return {"status": "success"}

@app.get("/api/workspace/list")
async def workspace_list(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    workspaces = db.query(Workspace).filter(Workspace.user_id == user.id).order_by(Workspace.updated_at.desc()).all()
    results = [{"id": ws.id, "theme": ws.theme[:20] if ws.theme else "未命名项目", "timestamp": ws.updated_at.timestamp()} for ws in workspaces]
    return {"status": "success", "workspaces": results}

@app.get("/api/workspace/load/{workspace_id}")
async def workspace_load(workspace_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    ws = db.query(Workspace).filter(Workspace.id == workspace_id, Workspace.user_id == user.id).first()
    if not ws: raise HTTPException(status_code=404, detail="存档不存在")
    
    data = {column.name: getattr(ws, column.name) for column in ws.__table__.columns}
    data["workspace_id"] = data.pop("id")
    return {"status": "success", "data": data}

# ==========================================
# 🚀 生产调度与审计入库 API
# ==========================================
def production_engine(username: str, user_id: int, task_id: str, req: StartJobRequest):
    db = SessionLocal()
    t_log = TaskLog(task_id=task_id, user_id=user_id, action_type="auto_pipeline", status="running", model_used="gemini-2.5-flash")
    db.add(t_log)
    db.commit()
    
    try:
        user_lib_dir = os.path.join(LIBRARY_DIR, username)
        export_file = os.path.join(user_lib_dir, f"Novel_Auto_{int(time.time())}.txt")
        
        log_to_task(task_id, "📂 正在解析主题，构思大纲...")
        outline_prompt = f"核心主题：【{req.theme}】\n主线：【{req.mainline}】\n构建前 {req.chapter_count} 章细纲。"
        global_outline = safe_chat_completion_flash(username, task_id, [{"role": "user", "content": outline_prompt}])
        
        with open(export_file, "w", encoding="utf-8") as f: f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\n\n")

        last_tail = ""
        for i in range(1, req.chapter_count + 1):
            log_to_task(task_id, f"\n▶️ 开启榨取任务：第 {i} 章")
            draft_prompt = f"核心主线约束：【{req.mainline}】\n全局大纲：\n{global_outline[:1000]}\n上文衔接：{last_tail}\n核心要求：纯正文。字数：{req.word_count}左右。"
            final_text = safe_chat_completion_flash(username, task_id, [{"role": "system", "content": load_user_config(username)["role"]}, {"role": "user", "content": draft_prompt}], temperature=0.7)
            last_tail = final_text[-800:]
            
            with open(export_file, "a", encoding="utf-8") as f: f.write(f"### Chapter {i} ###\n\n{final_text}\n\n" + "-"*50 + "\n\n")
            log_to_task(task_id, f"💾 [资产入库] 第 {i} 章已安全落盘！")
            
        tasks_db[task_id]["status"] = "completed"
        t_log.status = "completed"
        t_log.finished_at = datetime.utcnow()
    except Exception as e:
        log_to_task(task_id, f"❌ [流水线中断] {str(e)}")
        tasks_db[task_id]["status"] = "failed"
        t_log.status = "failed"
        t_log.error_message = str(e)
        t_log.finished_at = datetime.utcnow()
    finally:
        db.commit()
        db.close()

@app.post("/api/start_job")
async def start_job(req: StartJobRequest, background_tasks: BackgroundTasks, user: User = Depends(get_current_user)):
    task_id = f"{user.username}_{int(time.time())}"
    tasks_db[task_id] = {"status": "running", "logs": []}
    background_tasks.add_task(production_engine, user.username, user.id, task_id, req)
    return {"status": "success", "task_id": task_id}

@app.get("/api/task_status/{task_id}")
async def get_task_status(task_id: str, user: User = Depends(get_current_user)):
    if not task_id.startswith(f"{user.username}_") or task_id not in tasks_db: raise HTTPException(status_code=404, detail="任务失效或无权限")
    return tasks_db[task_id]

@app.post("/api/step/outline")
async def step_generate_outline(req: StepOutlineReq, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        t_log = TaskLog(task_id=f"step_{int(time.time())}", user_id=user.id, action_type="generate_outline", model_used="gemini-2.5-pro")
        db.add(t_log)
        
        outline_prompt = f"核心主题：【{req.theme}】\n贯穿主线：【{req.mainline}】\n构建极其详尽的世界观及前 {req.chapter_count} 章细纲。"
        outline = safe_chat_completion(user.username, None, [{"role": "user", "content": outline_prompt}])
        
        filename = f"Novel_Step_{int(time.time())}.txt"
        with open(os.path.join(LIBRARY_DIR, user.username, filename), "w", encoding="utf-8") as f: 
            f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\nMode: 专家精修模式\n\n")
            
        t_log.status = "completed"; t_log.finished_at = datetime.utcnow(); db.commit()
        return {"status": "success", "outline": outline, "filename": filename}
    except Exception as e:
        t_log.status = "failed"; t_log.error_message = str(e); db.commit()
        raise HTTPException(status_code=500, detail=f"大纲调度失败，原因: {str(e)}")

@app.post("/api/step/chapter")
async def step_generate_chapter_stream(req: StepChapterReq, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    t_log = TaskLog(task_id=f"stream_{int(time.time())}", user_id=user.id, action_type="generate_chapter", model_used="gemini-2.5-pro")
    db.add(t_log)
    db.commit()

    async def event_generator():
        try: client = get_ai_client(user.username)
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'content': str(e)})}\n\n"; return
            
        prompt = f"核心主线约束：【{req.mainline}】\n全局大纲：\n{req.global_outline[:2000]}\n上文衔接：{req.last_tail}\n核心要求：直接输出纯正文。字数：{req.word_count}左右。"
        yield f"data: {json.dumps({'type': 'info', 'content': '🚀 正在唤醒您的专属 Gemini 核心引擎...'})}\n\n"
        
        for attempt in range(3):
            try:
                response = client.chat.completions.create(
                    model="gemini-2.5-pro",
                    messages=[{"role": "system", "content": load_user_config(user.username)["role"]}, {"role": "user", "content": prompt}],
                    stream=True, temperature=0.7, timeout=90.0
                )
                yield f"data: {json.dumps({'type': 'success', 'content': '✅ 算力通道建立成功'})}\n\n"
                for chunk in response:
                    if chunk.choices and chunk.choices[0].delta.content:
                        yield f"data: {json.dumps({'type': 'chunk', 'content': chunk.choices[0].delta.content})}\n\n"
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                
                local_db = SessionLocal()
                log = local_db.query(TaskLog).filter(TaskLog.id == t_log.id).first()
                log.status = "completed"; log.finished_at = datetime.utcnow()
                local_db.commit(); local_db.close()
                return 
            except Exception as e:
                yield f"data: {json.dumps({'type': 'warn', 'content': f'⚠️ 请求遇阻({diagnose_api_error(e)}). 重试中...'})}\n\n"
                time.sleep((attempt + 1) * 3)
                
        yield f"data: {json.dumps({'type': 'error', 'content': '❌ 流水线彻底崩溃。'})}\n\n"
        local_db = SessionLocal()
        log = local_db.query(TaskLog).filter(TaskLog.id == t_log.id).first()
        log.status = "failed"; log.finished_at = datetime.utcnow()
        local_db.commit(); local_db.close()

    return StreamingResponse(event_generator(), media_type="text/event-stream")

@app.post("/api/step/refine")
async def step_refine_chapter(req: StepRefineReq, user: User = Depends(get_current_user)):
    refined_text = safe_chat_completion(user.username, None, [{"role": "user", "content": f"初稿：\n{req.draft_text}\n请按意见重写：\n{req.user_feedback}\n字数：{req.word_count}。纯正文。"}], temperature=0.7)
    return {"status": "success", "chapter_text": refined_text, "last_tail": refined_text[-800:]}

@app.post("/api/step/save")
async def step_save_chapter(req: StepSaveReq, user: User = Depends(get_current_user)):
    with open(os.path.join(LIBRARY_DIR, user.username, req.filename), "a", encoding="utf-8") as f: f.write(f"### Chapter {req.chapter_index} ###\n\n{req.chapter_text}\n\n" + "-"*50 + "\n\n")
    return {"status": "success"}

# ==========================================
# 页面与其他静态路由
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

@app.get("/api/library/list")
async def get_library_list(user: User = Depends(get_current_user)):
    user_lib_dir = os.path.join(LIBRARY_DIR, user.username)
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
async def read_novel_file(filename: str, user: User = Depends(get_current_user)):
    if not filename.endswith(".txt") or ".." in filename: raise HTTPException(status_code=400)
    with open(os.path.join(LIBRARY_DIR, user.username, filename), "r", encoding="utf-8") as f: return {"status": "success", "content": f.read()}

# ==========================================
# 📦 新增：资产安全导出接口 (原稿下载)
# ==========================================
@app.get("/api/library/download/{filename}")
async def download_novel_file(filename: str, user: User = Depends(get_current_user)):
    """带权限校验的资产导出接口"""
    # 基础安全防御，防止路径穿越攻击 (Path Traversal)
    if not filename.endswith(".txt") or ".." in filename: 
        raise HTTPException(status_code=400, detail="非法的文件请求")
        
    file_path = os.path.join(LIBRARY_DIR, user.username, filename)
    if not os.path.exists(file_path): 
        raise HTTPException(status_code=404, detail="小说资产不存在或已被删除")
        
    # FileResponse 会自动处理文件流并添加正确的 Content-Disposition 响应头，强制浏览器下载
    return FileResponse(
        path=file_path, 
        filename=filename, 
        media_type="text/plain"
    )