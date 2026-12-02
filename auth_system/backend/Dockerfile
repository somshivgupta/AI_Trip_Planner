FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY auth_system/backend/requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Copy travel agent modules
COPY agent/ ./agent/
COPY config/ ./config/
COPY prompt_library/ ./prompt_library/
COPY tools/ ./tools/
COPY utils/ ./utils/

# Copy backend auth and api code
COPY auth_system/backend/auth.py ./
COPY auth_system/backend/main.py ./

ENV PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=20s --timeout=5s --retries=5 \
    CMD curl -sf http://localhost:8000/health || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
