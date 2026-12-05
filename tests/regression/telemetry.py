import asyncio, io, json, logging, os, tempfile, threading, uuid
if hasattr(asyncio, 'WindowsSelectorEventLoopPolicy'):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from fastapi.testclient import TestClient

class Mock(BaseHTTPRequestHandler):
    export = []
    models = 0
    def log_message(self, *_):
        pass
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path == '/api/public/otel/v1/traces':
            self.export.append(payload)
            assert self.headers['x-langfuse-ingestion-version'] == '4'
            result = {}
        else:
            Mock.models += 1
            assert self.headers['Authorization'] == 'Bearer TEST_MODEL_SECRET'
            assert 'TEST_MODEL_SECRET' not in str(payload)
            result = {
                'choices': [{'message': {'content': json.dumps({
                    'operation':'unsupported','limit':None,'explanation_focus':'answer'
                })}}],
                'usage': {'prompt_tokens':10,'completion_tokens':5,'total_tokens':15,'cost_usd':'0.000006'},
            }
        self.send_response(200)
        self.send_header('x-request-id', 'DO_NOT_LOG_PROVIDER')
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())

with tempfile.TemporaryDirectory() as temporary:
    mock = ThreadingHTTPServer(('127.0.0.1',0),Mock)
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    address = f'http://127.0.0.1:{mock.server_port}'
    pg = f"postgresql+psycopg://postgres:obs-fixture@127.0.0.1:{os.environ['OBS_TEST_PG']}/telemetry_final"
    os.environ.update(
        DATABASE_URL=f"sqlite:///{Path(temporary) / 'investment.db'}",
        OBS_DATABASE_URL=pg,
        MODEL_ACCEPT_PROVIDER_USD_COST='true', MODEL_DAILY_LIMIT_MICRO_USD='15',
        MODEL_DAILY_WARN_MICRO_USD='10', MODEL_CHAT_CALL_MAX_MICRO_USD='8',
        AI_MODEL_URL=address+'/chat', AI_MODEL_NAME='fixture', AI_MODEL_API_KEY='TEST_MODEL_SECRET',
        AI_OWNER_ACCESS_TOKEN='owner-fixture-'*4, AI_SESSION_SECURE='false', OBS_METRICS_TOKEN='obs-metrics-'*4,
        LANGFUSE_HOST=address, LANGFUSE_PUBLIC_KEY='EXPORT_PUBLIC', LANGFUSE_SECRET_KEY='EXPORT_SECRET',
    )
    from main import app
    from features.telemetry.metrics import logger
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger.addHandler(handler)
    with TestClient(app) as client:
        assert client.get('/internal/status').status_code == 401
        assert client.post('/api/assistant/session', json={'access_token':os.environ['AI_OWNER_ACCESS_TOKEN']}).status_code == 204
        identifier = str(uuid.uuid4())
        for _ in range(3):
            response = client.post('/api/assistant/query', headers={'x-request-id':identifier},
                                   json={'question':'PRIVATE_QUESTION'})
            assert response.headers['x-request-id'] == identifier
        assert 'model_budget' in response.text, response.text
        assert Mock.models == 2 and len(Mock.export) == 2
        admin = {'Authorization':'Bearer '+os.environ['OBS_METRICS_TOKEN']}
        status = client.get('/internal/status', headers=admin).json()
        usage, = status['model_usage_utc_day']
        assert usage['provider_cost_micro_usd'] == 12 and usage['total_tokens'] == 30
        assert usage['priced_attempts'] == 2 and usage['unpriced_reserved_micro_usd'] == 0
        metrics = client.get('/internal/metrics', headers=admin).text
        assert 'tz_model_seconds_count{kind="chat",outcome="ok"} 2.0' in metrics, metrics
        assert 'tz_api_requests_total{method="POST",route="/api/assistant/query",status="200"} 3.0' in metrics, metrics
    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    calls = [row for row in events if row['event'] == 'model_request']
    assert len(calls) == 2 and all(row['request_id'] == identifier and row['actor'] == 'ledger-owner' for row in calls)
    assert all(row['provider'] == 'openai_chat' and row['error_type'] is None and
               isinstance(row['duration_ms'], int) for row in calls)
    assert any(row['event'] == 'model_budget_warning' for row in events)
    unsafe = ('PRIVATE_QUESTION','TEST_MODEL_SECRET','EXPORT_SECRET','DO_NOT_LOG_PROVIDER',os.environ['AI_OWNER_ACCESS_TOKEN'])
    for secret in unsafe:
        assert secret not in str(Mock.export) + stream.getvalue()
    mock.shutdown()
    import database
    database.engine.dispose()
    print('Telemetry, allow-list export, usage settlement, UTC limit and protected metrics passed')
