from fastapi import FastAPI, BackgroundTasks, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from openai import OpenAI
import os
import time
import json
from dotenv import load_dotenv

# ==========================================
# 0. 引擎、环境与数据库初始化
# ==========================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
WORKSPACE_DIR = os.path.join(BASE_DIR, "workspaces")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

for d in [STATIC_DIR, WORKSPACE_DIR]:
    if not os.path.exists(d): os.makedirs(d)

app = FastAPI()
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
tasks_db = {} 

# --- 数据模型定义 ---
class StartJobRequest(BaseModel): theme: str; mainline: str = ""; chapter_count: int; word_count: int; target_lang: str
class StepOutlineReq(BaseModel): theme: str; mainline: str = ""; chapter_count: int
class StepChapterReq(BaseModel): global_outline: str; mainline: str = ""; chapter_index: int; word_count: int; target_lang: str; last_tail: str
class StepRefineReq(BaseModel): draft_text: str; user_feedback: str; word_count: int
class StepSaveReq(BaseModel): theme: str; chapter_index: int; chapter_text: str; filename: str
class WorkspaceStateReq(BaseModel): workspace_id: str; theme: str; mainline: str = ""; target_lang: str; word_count: int; chapter_count: int; outline: str; current_step_chapter: int; last_tail: str; step_chapter_content: str; step_feedback: str; filename: str
class AIConfigReq(BaseModel): provider: str; api_key: str; role: str

# ==========================================
# ⚙️ 核心：Gemini 单核配置引擎
# ==========================================
def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f: return json.load(f)
    return {
        "gemini": {"api_key": "", "role": "你是一个拥有顶级逻辑思维和宏大叙事能力的网文大神，极其擅长构建世界观和悬念。输出内容必须是纯正文，拒绝任何剧本格式。"}
    }

def get_ai_client():
    conf = load_config().get("gemini", {})
    api_key = conf.get("api_key", "")
    if not api_key: raise ValueError("❌ 致命错误：尚未配置 Gemini API Key")
    return OpenAI(api_key=api_key, base_url="https://generativelanguage.googleapis.com/v1beta/openai/")

@app.get("/api/config/load")
async def api_load_config():
    conf = load_config()
    safe_conf = {}
    for k, v in conf.items():
        masked_key = v["api_key"][:6] + "********" if v["api_key"] else ""
        safe_conf[k] = {"api_key": masked_key, "role": v["role"], "has_key": bool(v["api_key"])}
    return {"status": "success", "config": safe_conf}

@app.post("/api/config/save")
async def api_save_config(req: AIConfigReq):
    conf = load_config()
    if req.provider not in conf: conf[req.provider] = {}
    if "********" not in req.api_key: conf[req.provider]["api_key"] = req.api_key
    conf[req.provider]["role"] = req.role
    with open(CONFIG_FILE, "w", encoding="utf-8") as f: json.dump(conf, f, ensure_ascii=False, indent=2)
    return {"status": "success"}

@app.post("/api/config/test")
async def api_test_config(req: AIConfigReq):
    try:
        client = OpenAI(api_key=req.api_key, base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
        res = client.chat.completions.create(model="gemini-2.5-flash", messages=[{"role": "user", "content": "Ping"}], max_tokens=5, timeout=10.0)
        return {"status": "success", "msg": "✅ 连接成功！算力节点响应极速。"}
    except Exception as e: return {"status": "failed", "msg": f"❌ 连接失败: {str(e)}"}

# ==========================================
# 🛡️ 异常探针嗅探器 (精准诊断报错原因)
# ==========================================
def diagnose_api_error(e: Exception) -> str:
    err_str = str(e).lower()
    if "429" in err_str or "rate" in err_str: return "API调用频率超限 (429)"
    if "401" in err_str or "auth" in err_str: return "API Key 无效或已透支 (401)"
    if "timeout" in err_str: return "大模型响应超时 (Timeout)"
    if "500" in err_str or "503" in err_str: return "Gemini 官方服务器宕机"
    return err_str[:40] + "..."

def log_to_task(task_id: str, message: str):
    if task_id and task_id in tasks_db: tasks_db[task_id]["logs"].append(message)
    print(f"[{task_id if task_id else 'STEP-MODE'}] {message}")

# ==========================================
# ⚙️ 基础算力调用 (Pro - 显性日志版)
# ==========================================
def safe_chat_completion(task_id: str, messages: list, temperature=0.7):
    client = get_ai_client()
    model = "gemini-2.5-pro"
    for attempt in range(3):
        try:
            res = client.chat.completions.create(model=model, messages=messages, temperature=temperature, timeout=90.0)
            return res.choices[0].message.content
        except Exception as e:
            reason = diagnose_api_error(e)
            if task_id: log_to_task(task_id, f"   ⚠️ [Pro预警] 第{attempt+1}次请求被阻截：{reason}。3秒后重试...")
            time.sleep((attempt + 1) * 3)
    if task_id: log_to_task(task_id, "   ❌ [致命错误] Pro 节点连续重试失败。")
    raise Exception(f"Gemini Pro 节点崩溃")

# ==========================================
# ⚙️ 流水线 A：托管模式 (Flash - 显性日志版)
# ==========================================
def safe_chat_completion_flash(task_id: str, messages: list, temperature=0.7):
    client = get_ai_client()
    model = "gemini-2.5-flash"
    for attempt in range(3):
        try:
            res = client.chat.completions.create(model=model, messages=messages, temperature=temperature, timeout=60.0)
            return res.choices[0].message.content
        except Exception as e: 
            reason = diagnose_api_error(e)
            log_to_task(task_id, f"   ⚠️ [Flash预警] 第{attempt+1}次请求被阻截：{reason}。3秒后重试...")
            time.sleep((attempt + 1) * 3)
    log_to_task(task_id, "   ❌ [致命错误] Flash 节点连续重试失败。")
    raise Exception(f"Gemini Flash 节点崩溃")

def generate_chapter_auto(task_id: str, chapter_index: int, word_count: int, target_lang: str, global_outline: str, last_tail: str, mainline: str):
    log_to_task(task_id, f"   ⚡️ [引擎调度] 正在极速起草第 {chapter_index} 章...")
    draft_prompt = f"核心主线约束：【{mainline}】\n全局大纲：\n{global_outline[:1000]}\n上文衔接：{last_tail}\n核心要求：必须严格贴合主线，拉满爽感与情绪。绝对禁止出现“场景一”、“视角切换”等剧本式标记。直接输出纯正文。字数：{word_count}左右。"
    final_text = safe_chat_completion_flash(task_id, [{"role": "system", "content": load_config().get("gemini", {}).get("role", "")}, {"role": "user", "content": draft_prompt}], temperature=0.7)
    new_tail = final_text[-800:]
    
    if target_lang == "中文 (不翻译)": 
        return final_text, new_tail
    else:
        log_to_task(task_id, f"   🌐 [引擎调度] 启动 {target_lang} 本地化出海翻译...")
        trans_prompt = f"极其地道翻译为 {target_lang}，直接输出纯正文，禁止解释：\n\n{final_text}"
        final_en = safe_chat_completion_flash(task_id, [{"role": "system", "content": "你是出海翻译专家。"}, {"role": "user", "content": trans_prompt}], temperature=0.3)
        return final_en, new_tail

def production_engine(task_id: str, req: StartJobRequest):
    try:
        log_to_task(task_id, "📂 [引擎调度] 正在解析主题，构思大纲...")
        outline_prompt = f"核心主题：【{req.theme}】\n贯穿主线：【{req.mainline}】\n请严格围绕主线，构建世界观及前 {req.chapter_count} 章细纲。"
        global_outline = safe_chat_completion_flash(task_id, [{"role": "user", "content": outline_prompt}])
        
        export_file = os.path.join(STATIC_DIR, f"Novel_Auto_{task_id}.txt")
        with open(export_file, "w", encoding="utf-8") as f: f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\n\n")

        last_tail = ""
        for i in range(1, req.chapter_count + 1):
            log_to_task(task_id, f"\n▶️ 开启榨取任务：第 {i} 章")
            final_text, last_tail = generate_chapter_auto(task_id, i, req.word_count, req.target_lang, global_outline, last_tail, req.mainline)
            with open(export_file, "a", encoding="utf-8") as f: f.write(f"### Chapter {i} ###\n\n{final_text}\n\n" + "-"*50 + "\n\n")
            log_to_task(task_id, f"💾 [资产入库] 第 {i} 章已安全落盘！")
        tasks_db[task_id]["status"] = "completed"
    except Exception as e:
        log_to_task(task_id, f"❌ [流水线中断] {str(e)}")
        tasks_db[task_id]["status"] = "failed"

# ==========================================
# 页面及API路由
# ==========================================
@app.get("/")
async def read_index(): return FileResponse(os.path.join(STATIC_DIR, "index.html"))
@app.get("/library")
async def read_library(): return FileResponse(os.path.join(STATIC_DIR, "library.html"))
@app.get("/viewer")
async def read_viewer(): return FileResponse(os.path.join(STATIC_DIR, "viewer.html"))
@app.get("/settings")
async def read_settings(): return FileResponse(os.path.join(STATIC_DIR, "settings.html"))

@app.post("/api/workspace/autosave")
async def workspace_autosave(req: WorkspaceStateReq):
    filepath = os.path.join(WORKSPACE_DIR, f"{req.workspace_id}.json")
    with open(filepath, "w", encoding="utf-8") as f: json.dump(req.model_dump(), f, ensure_ascii=False, indent=2)
    return {"status": "success"}

@app.get("/api/workspace/list")
async def workspace_list():
    workspaces = []
    for filename in os.listdir(WORKSPACE_DIR):
        if filename.endswith(".json"):
            filepath = os.path.join(WORKSPACE_DIR, filename)
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    data = json.load(f); workspaces.append({"id": data.get("workspace_id"), "theme": data.get("theme", "未命名项目")[:20], "timestamp": os.path.getmtime(filepath)})
            except: pass
    workspaces.sort(key=lambda x: x["timestamp"], reverse=True); return {"status": "success", "workspaces": workspaces}

@app.get("/api/workspace/load/{workspace_id}")
async def workspace_load(workspace_id: str):
    filepath = os.path.join(WORKSPACE_DIR, f"{workspace_id}.json")
    if not os.path.exists(filepath): raise HTTPException(status_code=404, detail="存档不存在")
    with open(filepath, "r", encoding="utf-8") as f: return {"status": "success", "data": json.load(f)}

@app.post("/api/start_job")
async def start_job(req: StartJobRequest, background_tasks: BackgroundTasks):
    task_id = str(int(time.time())); tasks_db[task_id] = {"status": "running", "logs": []}
    background_tasks.add_task(production_engine, task_id, req); return {"status": "success", "task_id": task_id}

@app.get("/api/task_status/{task_id}")
async def get_task_status(task_id: str):
    if task_id not in tasks_db: raise HTTPException(status_code=404, detail="任务失效")
    return tasks_db[task_id]

# ==========================================
# 🌟 流水线 B：精修模式 (强力显性打字机版)
# ==========================================
@app.post("/api/step/outline")
async def step_generate_outline(req: StepOutlineReq):
    outline_prompt = f"核心主题：【{req.theme}】\n贯穿主线：【{req.mainline}】\n请严格围绕主线，构建极其详尽的世界观及前 {req.chapter_count} 章细纲。"
    outline = safe_chat_completion(None, [{"role": "user", "content": outline_prompt}])
    filename = f"Novel_Step_{int(time.time())}.txt"
    with open(os.path.join(STATIC_DIR, filename), "w", encoding="utf-8") as f: f.write(f"Theme: {req.theme}\nMainline: {req.mainline}\nMode: 专家精修模式\n\n")
    return {"status": "success", "outline": outline, "filename": filename}

@app.post("/api/step/chapter")
async def step_generate_chapter_stream(req: StepChapterReq):
    async def event_generator():
        client = get_ai_client()
        prompt = f"核心主线约束：【{req.mainline}】\n全局大纲：\n{req.global_outline[:2000]}\n上文衔接：{req.last_tail}\n核心要求：必须严格贴合核心主线。绝对禁止出现“场景一”、“视角切换”等剧本式标记或旁白。直接输出纯正文。字数：{req.word_count}左右。"
        
        yield f"data: {json.dumps({'type': 'info', 'content': '🚀 正在唤醒 Gemini 2.5 Pro 核心引擎...'})}\n\n"
        
        for attempt in range(3):
            try:
                response = client.chat.completions.create(
                    model="gemini-2.5-pro",
                    messages=[
                        {"role": "system", "content": load_config().get("gemini", {}).get("role", "")},
                        {"role": "user", "content": prompt}
                    ],
                    stream=True, 
                    temperature=0.7,
                    timeout=90.0
                )
                
                # 只要连接成功，立刻清除警告
                yield f"data: {json.dumps({'type': 'success', 'content': '✅ 算力通道已建立，正在源源不断榨取资产...'})}\n\n"
                
                for chunk in response:
                    if chunk.choices and chunk.choices[0].delta.content:
                        text_chunk = chunk.choices[0].delta.content
                        yield f"data: {json.dumps({'type': 'chunk', 'content': text_chunk})}\n\n"
                        
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return # 成功就退出重试循环
                
            except Exception as e:
                reason = diagnose_api_error(e)
                # 🌟 核心改进：在流式输出中，将每次 API 断连的预警直接广播到前端
                yield f"data: {json.dumps({'type': 'warn', 'content': f'⚠️ 第{attempt+1}次请求遇阻 ({reason})。系统正在静默重试...'})}\n\n"
                time.sleep((attempt + 1) * 3)
                
        # 3次都失败
        yield f"data: {json.dumps({'type': 'error', 'content': '❌ 流水线彻底崩溃：连续多次请求失败，请检查账单额度或代理节点。'})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")

@app.post("/api/step/refine")
async def step_refine_chapter(req: StepRefineReq):
    refined_text = safe_chat_completion(None, [{"role": "user", "content": f"初稿：\n{req.draft_text}\n请按意见重写：\n{req.user_feedback}\n字数：{req.word_count}。直接输出纯正文。"}], temperature=0.7)
    return {"status": "success", "chapter_text": refined_text, "last_tail": refined_text[-800:]}

@app.post("/api/step/save")
async def step_save_chapter(req: StepSaveReq):
    with open(os.path.join(STATIC_DIR, req.filename), "a", encoding="utf-8") as f: f.write(f"### Chapter {req.chapter_index} ###\n\n{req.chapter_text}\n\n" + "-"*50 + "\n\n")
    return {"status": "success"}

@app.get("/api/library/list")
async def get_library_list():
    files_data = []
    for fn in os.listdir(STATIC_DIR):
        if fn.startswith("Novel_") and fn.endswith(".txt"):
            fp = os.path.join(STATIC_DIR, fn)
            theme = "未命名作品"
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    fl = f.readline()
                    if fl.startswith("Theme:"): theme = fl.replace("Theme:", "").strip()
            except: pass
            files_data.append({"filename": fn, "theme": theme, "size_kb": round(os.path.getsize(fp) / 1024, 2), "timestamp": os.path.getmtime(fp)})
    files_data.sort(key=lambda x: x["timestamp"], reverse=True); return {"status": "success", "files": files_data}

@app.get("/api/library/read/{filename}")
async def read_novel_file(filename: str):
    if not filename.endswith(".txt") or ".." in filename: raise HTTPException(status_code=400)
    with open(os.path.join(STATIC_DIR, filename), "r", encoding="utf-8") as f: return {"status": "success", "content": f.read()}