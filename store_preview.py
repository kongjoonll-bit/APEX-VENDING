"""APEX STORE 미리보기 서버 (봇 없이 스토어 UI만 확인용)
실행: python store_preview.py  →  http://localhost:5055/store
"""
import os
import sys
import logging

os.environ.setdefault('STORE_BASE_URL', 'http://localhost:5055')

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from flask import Flask, redirect

import database as db
import store_page

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s')
log = logging.getLogger('preview')


def create_app():
    app = Flask(__name__, template_folder=os.path.join(BASE, 'templates'), static_folder=os.path.join(BASE, 'static'))
    app.secret_key = os.getenv('SECRET_KEY') or 'preview-only-secret-key-please-change'
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['PERMANENT_SESSION_LIFETIME'] = 60 * 60 * 24 * 7

    db.init_db()
    store_page.register(app)

    @app.route('/')
    def _root():
        return redirect('/store')

    @app.route('/guide')
    def _guide():
        return """<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>사용 가이드</title>
<style>body{margin:0;background:#070a10;color:#eef2f8;font-family:system-ui,'Malgun Gothic',sans-serif;
line-height:1.75;padding:32px 20px}main{max-width:720px;margin:0 auto}h1{font-size:24px}
h2{font-size:16px;margin-top:26px;color:#3ad6a5}li{margin:6px 0;color:#c9d2e0}
a{color:#3ad6a5}</style></head><body><main>
<h1>APEX 로블쿠키 · 사용 가이드</h1>
<h2>1. 구매</h2><ul><li>스토어에서 상품 선택 → 로그인 → 구매</li>
<li>구매 즉시 전달 페이지 링크와 PIN이 발급됩니다.</li></ul>
<h2>2. 쿠키 적용</h2><ul><li>전달 페이지에서 PIN 입력</li>
<li>쿠키 값 복사</li><li>쿠키 편집 확장 프로그램에서 붙여넣기</li>
<li>로블록스 새로고침 → 계정 전환 확인</li><li>사용 후 로그아웃 권장</li></ul>
<h2>3. 문의</h2><p><a href="https://discord.gg/yJzXhMAETU">디스코드 서버</a>에서 1:1 문의</p>
<p style="color:#6b778c;font-size:12px;margin-top:30px">※ 로컬 미리보기용 페이지입니다. 실제 배포에서는 기존 /guide 페이지가 표시됩니다.</p>
</main></body></html>"""

    @app.route('/healthz')
    def _health():
        return {'ok': True}

    return app


app = create_app()

if __name__ == '__main__':
    port = int(os.getenv('PORT', '5055'))
    log.info(f"APEX STORE preview → http://localhost:{port}/store")
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)
