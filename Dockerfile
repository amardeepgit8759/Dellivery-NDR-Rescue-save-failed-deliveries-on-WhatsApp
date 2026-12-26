FROM python:3.11-slim

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY backend/seed_demo.py ./seed_demo.py

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["sh", "-c", "python seed_demo.py && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
