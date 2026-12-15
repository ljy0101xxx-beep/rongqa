FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# pip 走清华镜像（国内服务器可直连；覆盖用 --build-arg PIP_INDEX_URL=...）
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL}

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
# 内置语料打进镜像：首启索引为空时按 manifest 自动灌库（见 app/seed.py）
COPY eval/official/raw ./seed/policies
COPY eval/official/manifest.json ./seed/policies/manifest.json

RUN mkdir -p data/uploads data/index logs

ENV SEED_CORPUS_DIR=/app/seed/policies

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
