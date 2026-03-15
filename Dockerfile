# 1. 使用官方轻量级 Python 环境作为基础镜像
FROM python:3.12-slim

# 2. 设置工作目录
WORKDIR /app

# 3. 将本地的依赖文件复制到集装箱内
COPY requirements.txt .

# 4. 在集装箱内安装必须的 Python 库 (禁用缓存以减小镜像体积)
RUN pip install --no-cache-dir -r requirements.txt

# 5. 将你的核心代码、前端网页 (static) 全部复制到集装箱内
COPY . .

# 6. 暴露 8000 端口，让外部可以访问网页
EXPOSE 8000

# 7. 设置集装箱启动时默认执行的命令 (无头脱机运行)
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]