"""Render 배포용 gunicorn 설정 — 반드시 0.0.0.0:$PORT 로 바인딩"""
import os

_port = (os.environ.get('PORT') or ('10000' if os.environ.get('RENDER') else '5000')).strip()
try:
    _port = int(_port)
except Exception:
    _port = 10000

bind = f"0.0.0.0:{_port}"
worker_class = 'gthread'
workers = 1
threads = 8
keepalive = 30
timeout = 120
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
loglevel = "info"
preload_app = False
