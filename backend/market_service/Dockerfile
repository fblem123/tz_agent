FROM python:3.11-slim
WORKDIR /app
COPY market_service/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY market_service ./market_service
COPY integrations/http_client.py ./integrations/http_client.py
COPY integrations/market ./integrations/market
COPY shared/assets/codes.py ./shared/assets/codes.py
COPY features/telemetry/metrics.py ./features/telemetry/metrics.py

EXPOSE 8100
CMD ["uvicorn", "market_service.api:app", "--host", "0.0.0.0", "--port", "8100", "--no-access-log"]
