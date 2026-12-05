FROM python:3.11-slim
WORKDIR /app
COPY collector/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend /app/backend
COPY collector/market_service /app/market_service
ENV PYTHONPATH=/app/backend:/app
EXPOSE 8100
CMD ["uvicorn", "market_service.main:app", "--host", "0.0.0.0", "--port", "8100"]
