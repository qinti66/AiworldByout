import os
from sqlalchemy import create_engine, Column, Integer, String, Text, Float, DateTime, ForeignKey, Boolean
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from datetime import datetime

# ==========================================
# 数据库配置 (默认使用项目目录下的 data/app.db)
# ==========================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

SQLALCHEMY_DATABASE_URL = f"sqlite:///{os.path.join(DATA_DIR, 'app.db')}"

# 创建数据库引擎 (check_same_thread=False 允许在 FastAPI 的异步环境中使用 SQLite)
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

# ==========================================
# 数据表定义 (ORM 模型)
# ==========================================

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    password_hash = Column(String(128), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # 关联
    workspaces = relationship("Workspace", back_populates="owner")
    task_logs = relationship("TaskLog", back_populates="user")

class Workspace(Base):
    __tablename__ = "workspaces"
    id = Column(String(50), primary_key=True, index=True) # 使用前端生成的 ws_ID
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    theme = Column(String(255), nullable=False)
    mainline = Column(Text, default="")
    target_lang = Column(String(50), default="中文 (不翻译)")
    word_count = Column(Integer, default=2000)
    chapter_count = Column(Integer, default=3)
    
    outline = Column(Text, default="")
    current_step_chapter = Column(Integer, default=1)
    last_tail = Column(Text, default="")
    step_chapter_content = Column(Text, default="")
    step_feedback = Column(Text, default="")
    filename = Column(String(100), default="")
    
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # 关联
    owner = relationship("User", back_populates="workspaces")

class TaskLog(Base):
    """
    核心监控表：记录每一次调用的结果与成本
    """
    __tablename__ = "task_logs"
    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(String(100), index=True, nullable=False) # 追踪批次号
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    action_type = Column(String(50), nullable=False) # 例如：'generate_outline', 'generate_chapter', 'auto_pipeline'
    status = Column(String(20), default="running")   # running, completed, failed
    model_used = Column(String(50), default="gemini-2.5-flash") 
    
    # 成本核算字段
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    
    error_message = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)

    # 关联
    user = relationship("User", back_populates="task_logs")

# ==========================================
# 数据库初始化与依赖注入
# ==========================================
def init_db():
    """建表操作"""
    Base.metadata.create_all(bind=engine)
    print("✅ 数据库核心表结构已成功初始化落盘。")

def get_db():
    """FastAPI 依赖注入，用于获取数据库会话"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

# 独立运行时直接初始化数据库
if __name__ == "__main__":
    init_db()