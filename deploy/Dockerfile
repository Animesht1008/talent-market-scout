FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY backend/requirements.lock.txt backend/requirements.lock.txt
RUN pip install --no-cache-dir -r backend/requirements.lock.txt   # exact versions the tests ran against
COPY backend/ backend/
COPY frontend/ frontend/
WORKDIR /app/backend
EXPOSE 8000
# ONE worker: MemorySaver lives in-process, so a paused run must resume in the same process.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
