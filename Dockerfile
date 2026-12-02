FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY rule_agent ./rule_agent
COPY scripts ./scripts
# 조문·별표로 정리한 데이터(공공데이터)만 이미지에 넣는다. API 키는 실행할 때 --env-file .env 로 넘긴다.
COPY data/processed ./data/processed
COPY data/eval ./data/eval
EXPOSE 8000
CMD ["uvicorn", "rule_agent.web:app", "--host", "0.0.0.0", "--port", "8000"]
