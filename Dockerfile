FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs npm ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock README.md /app/
COPY src /app/src
COPY agent_os_app.py /app/agent_os_app.py

RUN pip install --upgrade pip \
    && pip install .

EXPOSE 6006

CMD ["sh", "-c", "uvicorn agent_os_app:app --host 0.0.0.0 --port 6006"]
