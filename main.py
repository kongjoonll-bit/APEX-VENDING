
# ===== Render 포트 스캔 통과용 초기 리스너 =====
# 무거운 앱 초기화 전에 PORT 를 먼저 열어 "No open HTTP ports" 를 방지한다.
# 실제 서버가 뜨기 직전에 닫고 포트를 넘겨준다.
_STUB = {'srv': None}


def _start_early_listener():
    import socket
    import threading
    try:
        port = int(os.environ.get('PORT') or (10000 if os.environ.get('RENDER') else 0) or 0)
    except Exception:
        port = 0
    if not port:
        return
    try:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"ok":true,"booting":true}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_HEAD(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(('0.0.0.0', port), _H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True, name='early-port').start()
        _STUB['srv'] = srv
        print("[BOOT] early listener on 0.0.0.0:%d" % port, flush=True)
    except OSError as e:
        print("[BOOT] early listener skip (port busy): %s" % e, flush=True)


def _stop_early_listener():
    srv = _STUB.get('srv')
    if not srv:
        return
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass
    _STUB['srv'] = None


if __name__ == '__main__':
    _start_early_listener()

import os
import sys

# Windows 콘솔(cp949)에서 이모지/한글 출력 크래시 방지
for _stream in (sys.stdout, sys.stderr):
    try:
        if _stream and hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import io
import logging
import threading
import uuid
import time
import asyncio
import re
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

from flask import Flask, render_template, request, jsonify, session, redirect, url_for, send_file, abort
from functools import wraps
import requests
import discord

import importlib
import database as db

# ============ 지연 로딩 (Render 포트 인식 속도 확보) ============
# Render 무료 플랜(0.1 vCPU)에서는 discord/Pillow import 만으로 수십 초가 걸려
# "No open HTTP ports detected"(포트 스캔 60초)가 발생한다.
# → 웹(Flask)은 가볍게 즉시 뜨고, 무거운 모듈은 백그라운드에서 필요할 때 로드한다.
class _LazyModule:
    """모듈을 처음 접근할 때 import 하는 프록시"""
    def __init__(self, name):
        object.__setattr__(self, '_name', name)
        object.__setattr__(self, '_mod', None)

    def _load(self):
        mod = object.__getattribute__(self, '_mod')
        if mod is None:
            mod = importlib.import_module(object.__getattribute__(self, '_name'))
            object.__setattr__(self, '_mod', mod)
        return mod

    def __getattr__(self, item):
        return getattr(self._load(), item)

    def __call__(self, *args, **kwargs):
        return self._load()(*args, **kwargs)


discord = _LazyModule('discord')
cookie_util = _LazyModule('roblox_cookie')

# bot.py 상수와 동일한 값 (지연 로딩 동안 기본값으로 사용)
BOT_NAME = 'APEX VENDING'
MAX_KEY_FILE_BYTES = 8 * 1024 * 1024

def brand_color(*args, **kwargs):
    """브랜드 색상(int) — JSON 직렬화 안전하게 항상 정수로 반환"""
    from bot import brand_color as _brand_color
    try:
        return int(_brand_color(*args, **kwargs))
    except Exception:
        return 0x2ECC91

def human_size(num):
    from bot import human_size as _human_size
    return _human_size(num)

def VendingBot():
    from bot import VendingBot as _VendingBot
    return _VendingBot()

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s'
)
logger = logging.getLogger(__name__)

# Initialize database
# Render 무료 플랜은 재시작/재배포 시 디스크가 git 스냅샷으로 되돌아간다.
# → 백업 채널의 최신본이 로컬보다 데이터가 많으면 자동으로 복원한다.
_DB_RESTORED = False
# ⚠️ 복원은 네트워크 대기(재시도 30회)로 수 분 걸릴 수 있다.
#    import 단계에서 붙잡으면 Render 포트 스캔(No open ports)에 실패하므로
#    로컬 DB로 먼저 부팅하고 복원은 백그라운드에서 수행한다.
try:
    import db_persistence

    def _bg_restore():
        global _DB_RESTORED
        try:
            _DB_RESTORED = db_persistence.restore_if_newer(db.DB_PATH)
            if _DB_RESTORED:
                print("[DB] 백업 채널에서 최신 DB 자동 복원 완료")
                try:
                    db.init_db()
                except Exception as _ie:
                    print(f"[DB] 복원 후 재초기화 실패: {_ie}")
        except Exception as _e:
            print(f"[DB] 백업 복원 건너뜀: {_e}")

    threading.Thread(target=_bg_restore, daemon=True, name='db-restore').start()
except Exception as _e:
    print(f"[DB] 백업 모듈 로드 실패: {_e}")

db.init_db()

# APEX VENDING 리브랜드: 레거시(냥코) 제목 오타 자동교정 로직은 제거되었습니다.

# 대시보드 URL 자동 정규화: '/dashboard' 경로로 저장된 값을 루트 URL로 교정 (ping/웹훅 404 방지)
_saved_dash_url = (db.get_setting('dashboard_url', '') or '').strip().rstrip('/')
try:
    if _saved_dash_url.endswith('/store'):
        _saved_dash_url = _saved_dash_url[:-len('/store')]
    if _saved_dash_url and 'apex-cookie.shop' not in _saved_dash_url:
        logger.info(f"도메인 고정: {_saved_dash_url} → https://apex-cookie.shop")
        _saved_dash_url = 'https://apex-cookie.shop'
        db.set_setting('dashboard_url', _saved_dash_url)
except Exception:
    pass
if _saved_dash_url.endswith('/dashboard'):
    db.set_setting('dashboard_url', _saved_dash_url[:-len('/dashboard')])
    logger.info(f"대시보드 URL 자동 정규화: /dashboard 제거 -> {db.get_setting('dashboard_url', '')}")

def _bot_loop():
    """봇 이벤트 루프 (없으면 None)"""
    try:
        loop = getattr(bot, 'bot_loop', None)
        if loop is not None and not loop.is_closed():
            return loop
    except Exception:
        pass
    try:
        loop = getattr(bot, 'loop', None)
        if loop is not None and not loop.is_closed():
            return loop
    except Exception:
        pass
    return None


def _json_embed(embed_dict):
    """임베드 dict를 JSON 직렬화 가능하게 정리 (Colour/datetime → int/str)"""
    if not embed_dict:
        return embed_dict
    d = dict(embed_dict)
    c = d.get('color')
    if c is not None:
        try:
            d['color'] = int(c)
        except Exception:
            try:
                d['color'] = int(getattr(c, 'value', 0))
            except Exception:
                d.pop('color', None)
    ts = d.get('timestamp')
    if ts is not None and not isinstance(ts, str):
        try:
            d['timestamp'] = ts.isoformat()
        except Exception:
            d.pop('timestamp', None)
    return d


def _bot_online():
    """봇 온라인 판정 — 같은 프로세스 is_ready() 또는 최근 하트비트(DB) 기준"""
    try:
        if bot.is_ready():
            return True
    except Exception:
        pass
    try:
        hb = int(db.get_setting('bot_heartbeat', '0') or 0)
        return (time.time() - hb) < 120
    except Exception:
        return False


def _fire_stock_notice(product, count):
    """대시보드 입고 알림 → DB 대기열 등록

    봇 이벤트 루프와 Flask 워커가 다른 스레드/프로세스여도 반드시 전달되도록
    '대기열'을 주 경로로 사용한다. 봇의 stock_notice_queue_loop 가 5초 내 발송.
    """
    name = (product or {}).get('name', '')
    pid = (product or {}).get('id', 0)
    try:
        db.queue_stock_notice(pid, count, '대시보드 입고', name)
        logger.info(f"[입고알림] 대기열 등록: {name} +{count} → 봇이 5초 내 발송")
        return True
    except Exception as e:
        logger.error(f"[입고알림] 대기열 등록 실패: {e}")
        return False


# Create Flask app
app = Flask(__name__)
import security as _sec
from datetime import timedelta as _timedelta

app.secret_key = _sec.get_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=True,
    PERMANENT_SESSION_LIFETIME=_timedelta(hours=8),
    MAX_CONTENT_LENGTH=32 * 1024 * 1024,
    TRAP_HTTP_EXCEPTIONS=False,
)
_sec.add_security_headers(app)

# 관리자 패널 비밀 경로 (예: /console-3f9a1c2b) — 주소를 모르면 접근 불가
ADMIN_PATH = _sec.ensure_admin_path()
logger.info(f"[SECURITY] 관리자 패널 경로: /{ADMIN_PATH}")


@app.before_request
def _security_guard():
    """POST/PUT/DELETE 교차 출처 차단 (CSRF 완화)"""
    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
        if not _sec.same_origin(request):
            logger.warning(
                "[SECURITY] 교차 출처 요청 차단: %s %s | Origin=%s | Host=%s",
                request.method, request.path,
                request.headers.get('Origin') or request.headers.get('Referer'),
                request.host)
            abort(403)


@app.errorhandler(403)
def _forbidden(e):
    return ("<!doctype html><meta charset='utf-8'><title>403</title>"
            "<body style='background:#0b0f14;color:#eef3f9;font-family:sans-serif;"
            "display:grid;place-items:center;height:100vh;margin:0'>"
            "<div style='text-align:center'><h1 style='font-size:44px;margin:0'>403</h1>"
            "<p style='color:#8ea1b8'>접근이 거부되었습니다.</p></div></body>"), 403


@app.errorhandler(404)
def _not_found(e):
    return ("<!doctype html><meta charset='utf-8'><title>404</title>"
            "<body style='background:#0b0f14;color:#eef3f9;font-family:sans-serif;"
            "display:grid;place-items:center;height:100vh;margin:0'>"
            "<div style='text-align:center'><h1 style='font-size:44px;margin:0'>404</h1>"
            "<p style='color:#8ea1b8'>페이지를 찾을 수 없습니다.</p></div></body>"), 404

# 구매 후 웹 전달 페이지 (/p/<token>) — PIN 보호 + 복사 버튼
try:
    import delivery_page
    delivery_page.register(app)
    logger.info("[DELIVERY] 웹 전달 페이지 라우트 등록 완료")
except Exception as _e:
    logger.warning(f"[DELIVERY] 등록 실패: {_e}")

# 쿠키 사용법 페이지 (/guide)
try:
    import guide_page
    guide_page.register(app)
    logger.info("[GUIDE] 사용법 페이지 라우트 등록 완료")
except Exception as _e:
    logger.warning(f"[GUIDE] 등록 실패: {_e}")

# 고객용 웹 스토어 (/store)
try:
    import store_page
    store_page.register(app)
    logger.info("[STORE] 웹 스토어 등록 완료")
except Exception as _store_err:
    logger.warning(f"[STORE] 스토어 등록 실패: {_store_err}")


# ============ 한국 시간(KST) 표시 ============
def to_kst(value):
    """DB의 UTC 시각('YYYY-MM-DD HH:MM:SS') → KST 문자열"""
    from datetime import datetime as _dt, timedelta as _td
    if not value:
        return ''
    raw = str(value).strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M:%S.%f'):
        try:
            return (_dt.strptime(raw[:26] if '.' in raw else raw[:19], fmt) + _td(hours=9)).strftime('%Y-%m-%d %H:%M')
        except ValueError:
            continue
    return raw


app.jinja_env.filters['kst'] = to_kst

# ============ PERMANENT SESSION (로그인 유지) ============
from datetime import timedelta
app.permanent_session_lifetime = timedelta(days=365)  # 1년간 로그인 유지
import secrets
def _generate_session_token():
    """세션 토큰 생성"""
    return secrets.token_hex(32)

def _validate_session_token(token):
    """세션 토큰 검증"""
    if not token:
        return False
    saved_token = db.get_setting('admin_session_token', '')
    return saved_token == token

# Global bot instance (지연 생성: 첫 접근 시 bot 모듈을 import)
class _LazyBot:
    """VendingBot 인스턴스를 첫 사용 시점에 만든다 (import 지연으로 포트 인식 확보)

    스레드 안전: 웹 요청과 백그라운드 시작 스레드가 동시에 접근해
    인스턴스가 2개 만들어지면 "봇 오프라인"처럼 보이는 버그가 생기므로 락으로 보호한다.
    """
    def __init__(self):
        object.__setattr__(self, '_inst', None)
        object.__setattr__(self, '_lock', threading.Lock())

    def _get(self):
        inst = object.__getattribute__(self, '_inst')
        if inst is not None:
            return inst
        lock = object.__getattribute__(self, '_lock')
        with lock:
            inst = object.__getattribute__(self, '_inst')
            if inst is None:
                from bot import VendingBot as _VendingBot
                inst = _VendingBot()
                object.__setattr__(self, '_inst', inst)
        return inst

    def instance_or_none(self):
        """이미 만들어진 인스턴스만 반환 (없으면 None) — 상태 조회용"""
        return object.__getattribute__(self, '_inst')

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __bool__(self):
        return True


class _LazyTossMonitor:
    """TossDepositMonitor 를 첫 사용 시점에 만든다"""
    def __init__(self):
        object.__setattr__(self, '_inst', None)

    def _get(self):
        inst = object.__getattribute__(self, '_inst')
        if inst is None:
            from toss_deposit import TossDepositMonitor as _Toss
            inst = _Toss()
            object.__setattr__(self, '_inst', inst)
        return inst

    def __getattr__(self, name):
        return getattr(self._get(), name)

    def __setattr__(self, name, value):
        if name.startswith('_'):
            object.__setattr__(self, name, value)
        else:
            setattr(self._get(), name, value)


bot = _LazyBot()
# 토스 입금 알림 전용 모니터 (Tasker 웹훅 전용 — Pushbullet 사용 안 함)
# 콜백(handle_deposit)은 아래 DEPOSIT HANDLER 정의 후 연결됨
toss_monitor = _LazyTossMonitor()

# ============ PING KEEPER (5분마다) ============
def _get_ping_url():
    """핑 대상 URL 조회: 설정의 dashboard_url 우선, 없으면 Render 외부 URL(RENDER_EXTERNAL_URL) 자동 사용

    설정값에 /dashboard 경로가 포함돼 있어도 /ping 404가 나지 않도록 루트 경로로 정규화한다.
    """
    url = db.get_setting('dashboard_url', '')
    if not url:
        url = os.environ.get('RENDER_EXTERNAL_URL', '')
    url = (url or '').strip().rstrip('/')
    if url.endswith('/dashboard'):
        url = url[:-len('/dashboard')]
    return url

def ping_keeper():
    """5분마다 서비스에 핑 전송 (Render 무료 플랜 슬립 방지)

    부팅 직후에는 워커가 아직 준비되지 않아 self-ping 이 타임아웃되기 쉬우므로
    첫 핑은 60초 뒤에 보낸다.
    Render 무료 플랜에서 자기 공개 URL 로 가는 요청이 막히면 계속 실패하므로,
    3회 연속 실패하면 로그를 줄이고 30분 간격으로만 재시도한다.
    """
    time.sleep(60)
    fails = 0
    while True:
        sleep_for = 300
        try:
            url = _get_ping_url()
            if url:
                resp = requests.get(url + '/ping', timeout=10)
                logger.info(f"[PING] {url}/ping -> {resp.status_code} (5분 후 재전송)")
                fails = 0
            else:
                logger.warning("[PING] 핑 URL 미설정! 대시보드 설정에서 '대시보드 URL'을 저장하거나 RENDER_EXTERNAL_URL 환경변수가 필요합니다.")
                fails = 0
        except Exception as e:
            fails += 1
            if fails < 3:
                logger.warning(f"[PING] error: {e}")
            elif fails == 3:
                logger.warning(
                    "[PING] 자기 URL 접속이 계속 실패합니다(렌더 라우팅 문제 가능). "
                    "자동 핑을 30분 간격으로 줄입니다. "
                    "슬립 방지는 UptimeRobot 같은 외부 모니터 사용을 권장합니다. "
                    f"(마지막 오류: {e})"
                )
                sleep_for = 1800
            else:
                sleep_for = 1800
        time.sleep(sleep_for)  # 정상 5분 / 연속 실패 시 30분

# ============ SAFE DISCORD SENDERS (로그 전송 실패 시 반드시 기록) ============
def _admin_alert(text, mention='', webhook_event='alert', extra=None, dm=True):
    """관리자 알림 공통 (DM + 채널 + 웹훅/SMS)"""
    if _dm_blocked():
        return
    try:
        if str(db.get_setting('admin_stock_alert', '1') or '1').lower() in ('0', 'false', 'off', 'no'):
            return
    except Exception:
        pass
    body = ((mention + ' ') if mention else '') + str(text)
    if dm:
        raw_ids = str(db.get_setting('admin_alert_dm_ids', '') or '')
        ids = [x for x in raw_ids.replace(',', ' ').split() if x.strip().isdigit()]
        if not ids:
            try:
                ids = [str(a.get('user_id') if isinstance(a, dict) else a[0]) for a in (db.get_admins() or [])]
                ids = [x for x in ids if str(x).isdigit()]
            except Exception:
                ids = []
        for uid in ids[:5]:
            try:
                send_dm_with_file(uid, None, content=body)
            except Exception as e:
                logger.warning(f"[ALERT] DM 실패 {uid}: {e}")
    try:
        cid = (str(db.get_setting('admin_stock_alert_channel', '') or '').strip()
               or str(db.get_setting('stock_channel_id', '') or '').strip())
    except Exception:
        cid = ''
    if cid.isdigit():
        try:
            token = (os.getenv('DISCORD_TOKEN') or '').strip() or str(db.get_setting('discord_token', '') or '').strip()
            if token:
                requests.post(f'https://discord.com/api/v10/channels/{cid}/messages',
                              headers={'Authorization': f'Bot {token}', 'Content-Type': 'application/json'},
                              json={'content': body[:1900]}, timeout=10)
        except Exception as e:
            logger.warning(f"[ALERT] 채널 실패: {e}")
    try:
        hook = str(db.get_setting('admin_stock_alert_webhook', '') or '').strip()
        if hook.startswith('http'):
            payload = {'event': webhook_event, 'text': body, 'message': str(text)}
            if extra:
                payload.update(extra)
            requests.post(hook, json=payload, timeout=8)
    except Exception as e:
        logger.warning(f"[ALERT] 웹훅 실패: {e}")



def _dm_blocked():
    """봇 DM/알림 일시중지 여부 (사이트 전용 모드)"""
    try:
        if str(db.get_setting('dm_paused', '0') or '0').strip().lower() in ('1', 'true', 'on', 'yes'):
            return True
    except Exception:
        pass
    return False


def _notify_restock_subscribers(product, added):
    """재입고 알림 신청자에게만 DM (카드 이미지 + 실시간 재고 링크)"""
    if _dm_blocked():
        return
    try:
        pid = (product or {}).get('id')
        conn = db.get_conn()
        try:
            conn.execute("ALTER TABLE stock_requests ADD COLUMN product_id INTEGER DEFAULT 0")
            conn.commit()
        except Exception:
            pass
        name_q = str((product or {}).get('name') or '')
        try:
            rows = conn.execute("SELECT user_id FROM stock_requests WHERE "
                                "(product_id=? OR (IFNULL(product_id,0)=0 AND product_hint=?)) "
                                "AND COALESCE(status,'pending')='pending'",
                                (pid, name_q)).fetchall()
        except Exception:
            try:
                rows = conn.execute("SELECT user_id FROM stock_requests WHERE product_hint=? "
                                    "AND COALESCE(status,'pending')='pending'", (name_q,)).fetchall()
            except Exception:
                rows = []
        try:
            conn.execute("UPDATE stock_requests SET status='done' WHERE product_id=? "
                         "AND COALESCE(status,'pending')='pending'", (pid,))
            conn.commit()
        except Exception:
            pass
        conn.close()
    except Exception as ex:
        logger.warning(f"[RESTOCK-DM] 조회 실패: {ex}")
        return
    if not rows:
        return

    name = str((product or {}).get('name') or '상품')
    price = int((product or {}).get('price') or 0)
    category = str((product or {}).get('category') or '')
    base = (db.get_setting('dashboard_url', '') or 'https://apex-cookie.shop').rstrip('/')
    live_ch = str(db.get_setting('stock_channel_id', '') or '').strip()
    try:
        total = db.count_available_keys(pid)
    except Exception:
        total = 0

    # 카드 이미지 (실패해도 임베드만 전송)
    png = None
    try:
        import card_render as cards
        if cards.available():
            png = cards.render_card(cards.stock_spec(
                'APEX VENDING', name, category, price, added, total,
                description=(product or {}).get('description', '')))
    except Exception as e:
        logger.warning(f"[RESTOCK-DM] 카드 생성 실패: {e}")

    embed = {
        'title': '🍪 입고 알림',
        'description': ('요청하신 상품이 입고되었습니다.\n'
                        '지금 자판기에서 구매하실 수 있어요.'),
        'color': 0x2ECC71,
        'fields': [
            {'name': '상품', 'value': name, 'inline': True},
            {'name': '가격', 'value': f'{price:,}원', 'inline': True},
            {'name': '실시간 재고',
             'value': (f'<#{live_ch}>' if live_ch.isdigit() else '자판기에서 확인'),
             'inline': False},
        ],
        'footer': {'text': 'APEX VENDING · RESTOCK'},
    }

    # 웹푸시 (앱/브라우저 알림) — 신청자에게만
    _push_restock(rows, name, price, added, total)
    cnt = 0
    if _dm_blocked():
        return
    seen = set()
    for r in rows:
        uid = str((r['user_id'] if not isinstance(r, dict) else r.get('user_id')) or '').strip()
        if not uid.isdigit() or uid in seen:
            continue
        seen.add(uid)
        try:
            if png:
                send_dm_with_file(uid, png, embed_dict=embed, filename='restock.png')
            else:
                send_dm_with_file(uid, None, content='🍪 입고 알림\n%s (%s원) 재입고!' % (name, f'{price:,}'))
            cnt += 1
            time.sleep(0.6)
        except Exception:
            pass
    if cnt:
        logger.info(f"[RESTOCK-DM] {name} 재입고 DM {cnt}명 발송")


def _push_restock(rows, name, price, added=0, total=0):
    """신청자 브라우저/앱으로 웹푸시 발송"""
    try:
        import json as _json
        import store_page as _sp
        pub, priv = _sp._ensure_vapid()
        if not pub or not priv:
            return
        from pywebpush import webpush, WebPushException
        uids = []
        for r in rows:
            u = str((r['user_id'] if not isinstance(r, dict) else r.get('user_id')) or '').strip()
            if u and u not in uids:
                uids.append(u)
        if not uids:
            return
        conn = db.get_conn()
        qs = ",".join("?" * len(uids))
        subs = conn.execute(f"SELECT endpoint, data FROM push_subs WHERE user_id IN ({qs})",
                            tuple(uids)).fetchall()
        conn.close()
        base = (db.get_setting('dashboard_url', '') or 'https://apex-cookie.shop').rstrip('/')
        payload = _json.dumps({
            'title': 'Apex로블쿠키',
            'body': '%s 가 입고되었습니다!' % name,
            'url': base + '/store/',
        }, ensure_ascii=False)
        sent = 0
        for sub in subs:
            try:
                webpush(subscription_info=_json.loads(sub['data']),
                        data=payload,
                        vapid_private_key=priv,
                        vapid_claims={'sub': 'mailto:admin@apex-cookie.shop'},
                        timeout=10)
                sent += 1
            except Exception:
                pass
        if sent:
            logger.info(f"[PUSH] {name} 재입고 푸시 {sent}건 발송")
    except Exception as e:
        logger.warning(f"[PUSH] 발송 실패: {e}")


def _notify_admin_restock(product, added, total_stock=None):
    """입고 알림 → 관리자 DM + 지정 채널 + 외부 웹훅(문자/Tasker 등)"""
    try:
        on = str(db.get_setting('admin_stock_alert', '1') or '1').strip().lower()
        if on in ('0', 'false', 'off', 'no'):
            return
    except Exception:
        pass
    name = str((product or {}).get('name') or '상품')
    try:
        pid = (product or {}).get('id')
        if total_stock is not None:
            stock = int(total_stock)
        else:
            _c = db.get_conn()
            stock = _c.execute("SELECT COUNT(*) FROM keys WHERE product_id=? AND used=0 "
                               "AND IFNULL(invalid,0)=0", (pid,)).fetchone()[0]
            _c.close()
            stock = int(stock or 0)
    except Exception:
        stock = 0
    text = ("입고 알림\n상품: %s\n추가: %s개\n현재 재고: %s개"
            % (name, added, stock))

    # 입고 카드 이미지 (봇과 동일 렌더러)
    _png = None
    try:
        import card_render as _cards
        if _cards.available():
            _png = _cards.render_card(_cards.stock_spec(
                'Apex로블쿠키', name, str((product or {}).get('category') or ''),
                int((product or {}).get('price') or 0), int(added or 0), int(stock)))
    except Exception as _ce:
        logger.warning(f"[RESTOCK] 카드 생성 실패: {_ce}")

    # 1) 관리자 DM 은 보내지 않음 (채널 알림만)

    # 2) 지정 채널(또는 재고 채널) — 멘션 + 안내 + 이미지 카드
    try:
        cid = (str(db.get_setting('admin_stock_alert_channel', '') or '').strip()
               or str(db.get_setting('stock_channel_id', '') or '').strip())
    except Exception:
        cid = ''
    if cid.isdigit():
        try:
            import store_page as _sp3
            role = str(db.get_setting('stock_ping_role_id', '') or '').strip()
            req_ch = str(db.get_setting('stock_request_channel_id', '') or '').strip()
            use_ping = str(db.get_setting('stock_ping_role_mention', '1') or '1') not in ('0', 'false', 'off')
            lines = []
            if use_ping and role.isdigit():
                lines.append('<@&%s>' % role)
            price = int((product or {}).get('price') or 0)
            lines.append('')
            lines.append('**%s %s개 입고완료**' % (name, int(added or 0)))
            lines.append('입고 +%s개 · 현재 %s개 · %s원' % (int(added or 0), int(stock), format(price, ',')))
            lines.append('')
            lines.append('> 대시보드 입고')
            # 멘션만 content(핑용), 요약 텍스트는 임베드 description 안으로
            ping = ''
            for ln in lines:
                if ln.startswith('<@&') or ln.startswith('<#'):
                    ping = (ping + ' ' + ln).strip()
            desc_lines = ['**%s %s개 입고완료**' % (name, int(added or 0)),
                          '입고 +%s개 · 현재 %s개 · %s원' % (int(added or 0), int(stock), format(price, ','))]
            embed = {
                'color': 0x3AD6A5,
                'author': {'name': 'APEX VENDING · 재고 입고'},
                'description': '\n'.join(desc_lines) + '\n\n> 대시보드 입고',
                'footer': {'text': 'Apex로블쿠키 · 재고 입고'},
                'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            }
            if _png:
                embed['image'] = {'url': 'attachment://restock.png'}
                _sp3._discord_post_file(cid, _png, embed, filename='restock.png',
                                        content=(ping or None))
            else:
                _sp3._discord_post(cid, embed=embed, content=(ping or None))
        except Exception as e:
            logger.warning(f"[RESTOCK] 채널 실패: {e}")


    # 요청자에게 1회 알림 (재고요청한 사람만)
    try:
        conn = db.get_conn()
        reqs = conn.execute(
            "SELECT id, user_id FROM stock_requests WHERE status='open' AND (product_hint=? OR product_hint LIKE ?)",
            (name, '%' + name + '%')).fetchall()
        for rq in reqs:
            uid = str(rq['user_id'] or '')
            if uid.isdigit():
                try:
                    if _png:
                        send_dm_with_file(uid, _png, embed_dict={
                            'color': 0x3AD6A5,
                            'author': {'name': 'APEX VENDING · 재고 입고'},
                            'description': '요청하신 **%s** 가 입고되었습니다!' % name,
                            'image': {'url': 'attachment://restock.png'},
                        }, filename='restock.png')
                    else:
                        send_dm_with_file(uid, None, content='요청하신 %s 가 입고되었습니다!' % name)
                except Exception:
                    pass
            conn.execute("UPDATE stock_requests SET status='notified' WHERE id=?", (rq['id'],))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"[RESTOCK] 요청자 알림: {e}")

    # 3) 외부 웹훅 (문자/SMS 게이트웨이 · Tasker · Zapier 등)
    try:
        hook = str(db.get_setting('admin_stock_alert_webhook', '') or '').strip()
        if hook.startswith('http'):
            requests.post(hook, json={'event': 'restock', 'product': name,
                                      'added': int(added or 0), 'stock': stock,
                                      'time': datetime.now().isoformat(timespec='seconds')},
                          timeout=8)
    except Exception as e:
        logger.warning(f"[RESTOCK] 웹훅 실패: {e}")




def send_to_discord_channel(setting_key, embed=None, content=None):
    """설정된 채널로 메시지 전송 (봇 이벤트 루프에서 안전 실행 + 모든 실패 원인 로깅)
    
    기존 문제 수정:
    - get_channel 캐시 미스 시 fetch_channel로 재시도
    - run_coroutine_threadsafe 결과 확인 → 전송 실패 사유를 터미널 로그에 기록
    - 채널 ID 미설정/봇 미준비 시에도 경고 로그 남김 (조용히 실패하지 않음)
    """
    cid = db.get_setting(setting_key, '')
    if not cid:
        logger.warning(f"[DISCORD] '{setting_key}' 채널 ID가 미설정이라 전송 생략! (대시보드 설정에서 채널 ID를 저장하세요)")
        return False
    if not bot.is_ready():
        logger.warning(f"[DISCORD] 봇이 아직 준비되지 않아 '{setting_key}' 채널 전송 생략")
        return False

    async def _do_send():
        try:
            channel = bot.get_channel(int(cid))
            if not channel:
                channel = await bot.fetch_channel(int(cid))
        except discord.NotFound:
            logger.error(f"[DISCORD] '{setting_key}' 채널(ID:{cid})을 찾을 수 없습니다! 채널 ID를 확인하세요.")
            return False
        except discord.Forbidden:
            logger.error(f"[DISCORD] '{setting_key}' 채널(ID:{cid}) 접근 권한이 없습니다! 봇 권한을 확인하세요.")
            return False
        except Exception as e:
            logger.error(f"[DISCORD] '{setting_key}' 채널 조회 오류: {e}")
            return False

        if not channel:
            logger.error(f"[DISCORD] '{setting_key}' 채널(ID:{cid})을 찾을 수 없습니다!")
            return False

        try:
            if embed and content:
                await channel.send(content=content, embed=embed)
            elif embed:
                await channel.send(embed=embed)
            elif content:
                await channel.send(content)
            logger.info(f"[DISCORD] '{setting_key}' 채널로 로그 전송 성공")
            return True
        except Exception as e:
            logger.error(f"[DISCORD] '{setting_key}' 채널 전송 오류: {e}")
            return False

    try:
        future = asyncio.run_coroutine_threadsafe(_do_send(), _bot_loop())
        return bool(future.result(timeout=20))
    except Exception as e:
        logger.error(f"[DISCORD] '{setting_key}' 전송 스케줄 오류: {e}")
        return False


def send_dm_safe(user_id, embed=None, content=None):
    """DM 전송 (봇 이벤트 루프에서 안전하게 실행 - 기존 별도 루프 방식의 버그 수정)"""
    if not bot.is_ready():
        logger.warning("[DISCORD] 봇이 아직 준비되지 않아 DM 전송 생략")
        return False

    async def _do_send():
        return await bot.send_dm(user_id, content=content, embed=embed)

    try:
        future = asyncio.run_coroutine_threadsafe(_do_send(), _bot_loop())
        ok = future.result(timeout=20)
        if not ok:
            logger.warning(f"[DISCORD] DM 전송 실패 (유저 ID: {user_id}) - DM 차단 또는 잘못된 ID일 수 있음")
        return bool(ok)
    except Exception as e:
        logger.error(f"[DISCORD] DM 전송 오류 (유저 ID: {user_id}): {e}")
        return False

def _kst_now():
    """현재 시각(KST) — Render 서버는 UTC 기준으로 동작"""
    try:
        return datetime.utcnow() + _timedelta(hours=9)
    except Exception:
        return datetime.now()


def _discord_headers(json_body=True):
    token = ''
    for k in ('DISCORD_TOKEN', 'DISCORD_BOT_TOKEN', 'BOT_TOKEN', 'TOKEN'):
        v = (os.getenv(k) or '').strip()
        if v:
            token = v
            break
    if not token:
        try:
            token = str(db.get_setting('discord_token', '') or '').strip()
        except Exception:
            token = ''
    if not token:
        logger.warning("[DM] 디스코드 토큰을 찾지 못했습니다 (DISCORD_TOKEN/BOT_TOKEN/db 설정)")
    h = {'Authorization': f'Bot {token}'}
    if json_body:
        h['Content-Type'] = 'application/json'
    return h


def send_dm_with_file(user_id, png_bytes, content=None, embed_dict=None, filename='charge.png'):
    """이벤트 루프 없이 Discord REST로 파일 DM 전송 (웹훅 스레드에서도 동작)"""
    try:
        import json as _json
        dm = requests.post('https://discord.com/api/v10/users/@me/channels',
                           headers=_discord_headers(), json={'recipient_id': str(user_id)}, timeout=15)
        if dm.status_code not in (200, 201):
            logger.warning(f"[DM] 채널 생성 실패 {dm.status_code}: {dm.text[:160]}")
            return False
        cid = dm.json().get('id')
        if not cid:
            return False
        if png_bytes is None:
            payload = {'content': content or ''}
            if embed_dict:
                payload['embeds'] = [embed_dict]
            r = requests.post(f'https://discord.com/api/v10/channels/{cid}/messages',
                              headers=_discord_headers(), json=payload, timeout=20)
            if r.status_code in (200, 201):
                return True
            logger.warning(f"[DM] 텍스트 전송 실패 {r.status_code}: {r.text[:200]}")
            return False
        payload = {'content': content or '',
                   'attachments': [{'id': 0, 'filename': filename}]}
        if embed_dict:
            payload['embeds'] = [embed_dict]
        r = requests.post(
            f'https://discord.com/api/v10/channels/{cid}/messages',
            headers=_discord_headers(json_body=False),
            data={'payload_json': _json.dumps(payload, ensure_ascii=False)},
            files={'files[0]': (filename, png_bytes, 'image/png')},
            timeout=30)
        if r.status_code in (200, 201):
            return True
        logger.warning(f"[DM] 파일 전송 실패 {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"[DM] 파일 전송 오류 (유저 {user_id}): {e}")
        return False


def _charge_card_png_fallback(amount, depositor, balance, username, when=None, topup_id=None):
    """card_render 사용 불가 시 대체 이미지 (간단 렌더)"""
    try:
        from PIL import Image, ImageDraw
        try:
            import card_render as _cr

            def font(size, bold=False):
                return _cr.font('bold' if bold else 'regular', size)
        except Exception:
            font = bot._font
            from PIL import ImageFont
            def font(size, bold=False):
                try:
                    return ImageFont.load_default(size)
                except Exception:
                    return ImageFont.load_default()

        W, H = 1000, 620
        BG, CARD, MINT = (15, 17, 21), (23, 26, 32), (46, 204, 145)
        WHITE, GRAY, LINE = (245, 247, 250), (156, 165, 180), (38, 42, 50)

        img = Image.new('RGB', (W, H), BG)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([24, 20, W - 24, H - 20], radius=28, fill=CARD)
        d.rounded_rectangle([24, 20, 34, H - 20], radius=6, fill=MINT)

        d.rounded_rectangle([62, 56, 108, 102], radius=12, outline=MINT, width=2)
        d.text((74, 66), "A", font=font(30, True), fill=MINT)
        d.text((124, 68), "APEX VENDING", font=font(28, True), fill=WHITE)
        d.text((124, 104), "POINT CHARGE RECEIPT", font=font(16), fill=GRAY)
        d.rounded_rectangle([W - 268, 56, W - 62, 104], radius=18, fill=(26, 46, 38))
        d.text((W - 242, 68), "결제 완료", font=font(24, True), fill=MINT)

        d.text((62, 150), "충전 완료", font=font(62, True), fill=WHITE)
        d.text((64, 234), "입금이 확인되어 포인트가 자동 충전되었습니다", font=font(24), fill=GRAY)

        d.rounded_rectangle([52, 296, W - 52, 442], radius=22, fill=(19, 22, 27))
        d.text((88, 316), "충전 금액", font=font(22), fill=GRAY)
        d.text((88, 348), f"{int(amount):,}P", font=font(74, True), fill=MINT)
        d.text((W - 92 - int(d.textlength("입금 확인", font=font(22))), 320), "입금 확인", font=font(22), fill=GRAY)
        d.text((W - 92 - int(d.textlength(f"+{int(amount):,}", font=font(38, True))), 366),
               f"+{int(amount):,}", font=font(38, True), fill=WHITE)

        rows = [("입금자명", str(depositor or '-')), ("입금 금액", f"{int(amount):,}원")]
        y = 462
        for label, value in rows:
            d.text((62, y), label, font=font(20), fill=GRAY)
            d.text((W - 62 - int(d.textlength(value, font=font(24, True))), y - 4),
                   value, font=font(24, True), fill=WHITE)
            y += 40
        d.line([62, y + 4, W - 62, y + 4], fill=LINE, width=1)
        y += 22
        rows = [("충전 후 잔액", f"{int(balance):,}P"), ("충전 방식", "자동 충전 · 계좌 입금")]
        for label, value in rows:
            d.text((62, y), label, font=font(20), fill=GRAY)
            d.text((W - 62 - int(d.textlength(value, font=font(24, True))), y - 4),
                   value, font=font(24, True), fill=WHITE)
            y += 38

        stamp = (when or _kst_now()).strftime('%Y.%m.%d %H:%M')
        d.text((62, H - 62), f"{stamp}  ·  {username or '회원'}", font=font(18), fill=GRAY)
        tid = f"#{topup_id}" if topup_id else ""
        d.text((W - 62 - int(d.textlength(tid, font=font(18))), H - 62), tid, font=font(18), fill=GRAY)

        buf = io.BytesIO()
        img.save(buf, format='PNG', optimize=True)
        return buf.getvalue()
    except Exception as e:
        logger.warning(f"[충전카드] 이미지 생성 실패: {e}")
        return None


def _charge_card_png(amount, depositor, balance, username, when=None, topup_id=None):
    """자동 충전 완료 카드 → PNG bytes (구매/재고 카드와 동일한 Apex 디자인)"""
    try:
        import card_render as _cards
        spec = _cards.charge_spec(
            "APEX VENDING", depositor, amount, balance,
            username=username, charge_id=topup_id,
            at=when.strftime('%Y. %m. %d. %H:%M') if when else None)
        png = _cards.render_card(spec)
        if png:
            return png
        logger.warning("[충전카드] card_render 사용 불가 → 기본 렌더러로 대체")
    except Exception as e:
        logger.warning(f"[충전카드] card_render 실패: {e}")
    return _charge_card_png_fallback(amount, depositor, balance, username, when, topup_id)


def _bot_channel_send(channel_id, embed_dict=None, png=None, filename='charge-complete.png', content=None):
    """봇 이벤트 루프로 채널 전송 (REST 실패 시 폴백)"""
    try:
        loop = _bot_loop()
        if loop is None:
            logger.warning("[알림채널] 봇 루프 없음 → 봇 폴백 불가")
            return False
        cid = int(str(channel_id))

        async def _do():
            ch = bot.get_channel(cid)
            if ch is None:
                try:
                    ch = await bot.fetch_channel(cid)
                except Exception:
                    ch = None
            if ch is None:
                return False
            kwargs = {}
            if content:
                kwargs['content'] = content
            if embed_dict:
                kwargs['embed'] = discord.Embed.from_dict(embed_dict)
            if png:
                kwargs['file'] = discord.File(io.BytesIO(png), filename=filename)
            if not kwargs:
                return False
            await ch.send(**kwargs)
            return True

        return bool(asyncio.run_coroutine_threadsafe(_do(), loop).result(timeout=25))
    except Exception as e:
        logger.warning(f"[알림채널] 봇 루프 전송 실패: {e}")
        return False


def send_channel_with_file(channel_id, png_bytes, embed_dict=None, filename='charge-complete.png', content=None):
    """채널에 이미지 + 임베드 전송 (이벤트 루프 불필요)"""
    try:
        import json as _json
        cid = str(channel_id or '').strip()
        if not cid.isdigit():
            return False
        if png_bytes is None:
            payload = {'content': content or ''}
            if embed_dict:
                payload['embeds'] = [embed_dict]
            r = requests.post(f'https://discord.com/api/v10/channels/{cid}/messages',
                              headers=_discord_headers(), json=payload, timeout=20)
            return r.status_code in (200, 201)
        payload = {'content': content or '',
                   'attachments': [{'id': 0, 'filename': filename}]}
        if embed_dict:
            payload['embeds'] = [embed_dict]
        r = requests.post(
            f'https://discord.com/api/v10/channels/{cid}/messages',
            headers=_discord_headers(json_body=False),
            data={'payload_json': _json.dumps(payload, ensure_ascii=False)},
            files={'files[0]': (filename, png_bytes, 'image/png')},
            timeout=30)
        if r.status_code in (200, 201):
            return True
        logger.warning(f"[알림채널] REST 전송 실패 {r.status_code}: {r.text[:200]} → 봇 폴백 시도")
        return _bot_channel_send(channel_id, embed_dict=embed_dict, png=png_bytes,
                                 filename=filename, content=content)
    except Exception as e:
        logger.error(f"[알림채널] 전송 오류: {e}")
        return _bot_channel_send(channel_id, embed_dict=embed_dict, png=png_bytes,
                                 filename=filename, content=content)


def notify_charge_complete(user_id, username, amount, depositor, balance, topup_id=None):
    """자동충전 완료 DM: 이미지 카드 + 임베드 (이벤트 루프 불필요)"""
    _stamp = _kst_now().strftime('%Y.%m.%d %H:%M')
    embed = {
        'title': '충전 완료',
        'description': (f"입금이 확인되어 **{int(amount):,}원**이 충전되었습니다.\n"
                        f"-# 처리 시각 · {_stamp} (KST)"),
        'color': brand_color('success'),
        'author': {'name': 'APEX VENDING · 자동 충전'},
        'fields': [
            {'name': '▸ 입금자명', 'value': f"`{depositor or '-'}`", 'inline': True},
            {'name': '▸ 입금 금액', 'value': f"**{int(amount):,}원**", 'inline': True},
            {'name': '▸ 충전 후 잔액', 'value': f"**{int(balance):,}P**", 'inline': True},
            {'name': '▸ 충전 방식', 'value': '자동 충전 · 계좌 입금', 'inline': False},
            {'name': '▸ 안내',
             'value': '충전된 포인트로 자판기에서 바로 구매할 수 있습니다.',
             'inline': False},
        ],
        'footer': {'text': (f"APEX VENDING · 충전 #{topup_id}" if topup_id
                            else 'APEX VENDING · 충전')},
    }

    png = _charge_card_png(amount, depositor, balance, username, topup_id=topup_id)
    logger.info(f"[충전카드] png_bytes={len(png) if png else 0}")
    ok = False
    if png:
        # 카드 이미지를 임베드 안에 인라인 표시
        embed['image'] = {'url': 'attachment://charge-complete.png'}
        ok = send_dm_with_file(user_id, png, embed_dict=embed, filename='charge-complete.png')
    if not ok:
        # 이미지 실패 → 임베드 카드만 전송 (텍스트 한 줄 아님)
        embed.pop('image', None)
        ok = send_dm_with_file(user_id, None, embed_dict=embed)
    if not ok and png:
        # 임베드+첨부 동시 전송 실패 → 이미지 파일 단독 전송
        ok = send_dm_with_file(user_id, png, embed_dict=None, filename='charge-complete.png')

    # 관리자 확인용: 입금로그 채널에도 동일 카드 게시 (누가 얼마 충전했는지)
    try:
        # 충전 완료 카드 → 입금로그 채널 (관리자 확인용)
        admin_cid = (db.get_setting('deposit_log_channel_id', '') or '').strip()
        if admin_cid.isdigit():
            _admin_embed = dict(embed)
            _admin_embed['author'] = {'name': f"APEX VENDING · 충전 완료 · {username or user_id}"}
            if png:
                _admin_embed['image'] = {'url': 'attachment://charge-complete.png'}
            _admin_ok = send_channel_with_file(admin_cid, png, embed_dict=_admin_embed,
                                               filename='charge-complete.png')
            logger.info(f"[충전DM] 관리자 채널({admin_cid}) 게시={_admin_ok}")
    except Exception as _ae:
        logger.warning(f"[충전DM] 관리자 채널 전송 실패: {_ae}")

    logger.info(f"[충전DM] user={user_id} amount={int(amount):,} image={bool(png)} sent={ok}")
    return ok


# ============ DEPOSIT HANDLER ============
def handle_deposit(amount, text, depositor=None):
    """Handle detected deposit - auto point award when amount AND depositor name match"""
    logger.info(f"Processing deposit: {amount}원, depositor: {depositor}, text: {text[:100]}")
    _record_webhook_log('deposit', f"입금 감지: {amount:,}원 / 입금자: {depositor or '파싱실패'}")
    
    expire_minutes = _get_charge_expire_minutes()
    pending_charges = db.get_pending_charge_requests()
    from datetime import datetime, timedelta
    # SQLite CURRENT_TIMESTAMP는 UTC로 저장되므로 UTC 기준으로 비교해야 함
    now = datetime.utcnow()
    
    # Find matching pending charge request first
    for charge in pending_charges:
        # 만료 검사: expires_at(웹 신청 5분) 우선, 없으면 설정값(분)
        expired = False
        try:
            _exp_raw = str((charge.get('expires_at') if hasattr(charge, 'get') else charge['expires_at']) or '').strip()
        except Exception:
            _exp_raw = ''
        try:
            if _exp_raw:
                _exp_dt = datetime.strptime(_exp_raw[:19], '%Y-%m-%d %H:%M:%S')
                if now > _exp_dt:
                    expired = True
            else:
                created_at = datetime.strptime(charge['created_at'], '%Y-%m-%d %H:%M:%S')
                if now - created_at > timedelta(minutes=expire_minutes):
                    expired = True
        except Exception:
            pass
        if expired:
            db.cancel_charge_request(charge['id'])
            logger.info(f"Charge request #{charge['id']} expired (5분/설정 만료)")
            _record_webhook_log('info', f"충전요청 #{charge['id']} 만료 취소 ({expire_minutes}분 경과, {charge['amount']:,}원)")
            continue
        
        # AMOUNT must match
        if charge['amount'] != amount:
            logger.debug(f"Amount mismatch: request={charge['amount']}, deposit={amount}")
            continue
        
        request_depositor = charge['depositor_name'].lower().strip()
        text_lower = text.lower()
        
        # 입금자명 정규화: 숫자, "입금", "원" 등 불필요한 단어 제거
        # 예: "2000원 입금 공예준" → "공예준"
        import re as _re
        request_depositor_clean = _re.sub(r'[\d,]+원?', '', request_depositor)
        request_depositor_clean = _re.sub(r'입금|충전|계좌|이체|송금', '', request_depositor_clean).strip()
        
        # DEPOSITOR NAME must match - flexible matching:
        # 1. Exact extraction match (e.g., depositor="홍길동" matches request)
        # 2. Depositor name appears in notification text (e.g., "입금홍길동" contains "홍길동")
        # 3. Text contains the depositor name (e.g., "입금자: 홍길동", "홍길동님 입금")
        # 4. Cleaned depositor name (숫자/입금 제거) appears in text
        depositor_matched = False
        
        if request_depositor:
            if depositor and depositor.lower().strip() == request_depositor:
                depositor_matched = True
            elif request_depositor in text_lower:
                depositor_matched = True
            elif request_depositor_clean and request_depositor_clean in text_lower:
                depositor_matched = True
            elif depositor and request_depositor_clean and depositor.lower().strip() == request_depositor_clean:
                depositor_matched = True
        
        if not depositor_matched:
            logger.info(f"Depositor name mismatch: request depositor={charge['depositor_name']}, extracted depositor={depositor}, text contains?={request_depositor in text_lower}")
            continue
        
        # BOTH amount AND depositor name matched - automatically award points
        logger.info(f"MATCHED! Charge request #{charge['id']} - amount: {amount:,}원, depositor: {charge['depositor_name']}")
        _record_webhook_log('match', f"자동 충전 성공! 요청 #{charge['id']} ({charge['username']}) {amount:,}원 / 입금자 {charge['depositor_name']}")
        
        # Add points to user (AUTOMATIC)
        new_balance = db.add_balance(
            charge['user_id'],
            charge['username'],
            amount,
            trans_type='charge',
            description=f"입금 충전 ({charge['depositor_name']}, {amount:,}원)"
        )
        
        # Complete charge request
        db.complete_charge_request(charge['id'])
        
        # 충전 완료 DM (이미지 카드)
        try:
            notify_charge_complete(charge['user_id'], charge['username'], amount,
                                   charge['depositor_name'], new_balance, topup_id=charge['id'])
        except Exception as _de:
            logger.error(f"[충전DM] 실패: {_de}")

        # 충전 완료 앱 푸시 (웹/PWA)
        try:
            _push_to_users([str(charge['user_id'])], '포인트 충전완료',
                           f"{int(amount):,}P 충전 완료 · 잔액 {int(new_balance):,}P")
        except Exception as _pe:
            logger.warning(f"[충전푸시] {_pe}")
        
        # (입금 로그는 _record_webhook_log가 디코 deposit_log_channel_id로 자동 미러링)
        
        # Notify admin channel (always for tracking)
        send_to_discord_channel('admin_channel_id',
            content=f"**충전 완료!**\n{charge['username']} 님이 {amount:,}포인트 충전\n입금자명: {charge['depositor_name']}")
        
        return  # Deposit processed, don't continue to unallocated
    
    # If no matching charge request found with both amount+name, send unallocated log
    logger.info(f"No matching charge request for {amount:,}원 (depositor: {depositor})")
    _record_webhook_log('warn', f"미할당 입금: {amount:,}원 (입금자: {depositor or '파싱실패'}) - 금액/입금자명 일치 대기요청 없음")
    
    # (입금 로그는 _record_webhook_log가 디코 deposit_log_channel_id로 자동 미러링)
    
    # Notify admin channel about unallocated deposit
    send_to_discord_channel('admin_channel_id',
        content=f"**입금 감지됨 (미할당)**\n금액: {amount:,}원\n내용: {text[:100]}\n\n대시보드에서 유저에게 포인트를 지급해주세요!")

# 토스 입금 모니터에 입금 처리 콜백 연결
toss_monitor.on_deposit = handle_deposit

@app.route('/healthz')
def healthz():
    """Render 포트 헬스체크용 (DB/봇과 무관하게 즉시 200)"""
    return jsonify({'ok': True, 'ts': int(time.time())})


# ============ AUTH DECORATOR ============
def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return redirect(url_for('login'))
        try:
            _need = str(db.get_setting('admin_username', 'kongqn0423') or 'kongqn0423').strip().lower()
            if str(session.get('admin_user') or '').strip().lower() != _need:
                session.clear()
                return redirect(url_for('login'))
        except Exception:
            pass
        # 세션 영구 유지 설정 (로그아웃 전까지 로그인 유지)
        session.permanent = True
        return f(*args, **kwargs)
    return decorated

# ============ ROUTES ============

@app.route('/')
def index():
    """루트 접속 → 브랜드/디스코드 홍보 랜딩 (404 아님)"""
    try:
        import landing_page
        return landing_page.render()
    except Exception as e:
        logger.warning(f"[LANDING] 렌더 실패 → /store 로 이동: {e}")
        return redirect('/store')


@app.route('/dashboard')
@app.route('/login')
@app.route('/logout')
def _hidden_admin_routes():
    """기존 경로는 숨김 (404) — 실제 패널은 비밀 경로에서만"""
    abort(404)


_ADMIN_2FA_SENT = {'at': 0}


def _render_2fa(error=''):
    return f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>관리자 인증</title>
<style>body{{margin:0;background:#070a10;color:#eef2f8;font-family:system-ui,'Malgun Gothic',sans-serif;
display:grid;place-items:center;min-height:100vh}}form{{width:min(360px,90vw);background:#11161f;
border:1px solid rgba(148,163,184,.18);border-radius:18px;padding:26px}}
h2{{margin:0 0 6px;font-size:18px}}p{{margin:0 0 16px;font-size:12.5px;color:#8d99ad;line-height:1.6}}
input{{width:100%;box-sizing:border-box;padding:13px;border-radius:12px;border:1px solid rgba(148,163,184,.2);
background:#0b1017;color:#fff;font-size:20px;letter-spacing:.35em;text-align:center;font-weight:800}}
button{{width:100%;margin-top:12px;padding:13px;border:0;border-radius:12px;cursor:pointer;font-weight:800;
background:linear-gradient(135deg,#3ad6a5,#20b98a);color:#03271c;font-size:14px}}
.err{{color:#ff9f9f;font-size:12px;margin-top:10px}}</style></head><body>
<form method="post" action="/{ADMIN_PATH}/login/2fa">
<h2>2차 인증</h2>
<p>디스코드 DM으로 받은 <b>6자리 번호</b>를 입력하세요.<br>(10분 만료 · 발송은 10분에 1회)</p>
<input name="code" inputmode="numeric" maxlength="6" autofocus required>
<button>인증하고 로그인</button>
{'<div class="err">' + error + '</div>' if error else ''}
</form></body></html>"""


@app.route(f'/{ADMIN_PATH}/login/2fa', methods=['POST'])
def login_2fa():
    if not session.get('pre_admin_login'):
        return redirect(url_for('login'))
    code = (request.form.get('code') or '').strip()
    real = str(session.get('admin_2fa_code') or '')
    exp = float(session.get('admin_2fa_exp') or 0)
    if not real or code != real or exp < time.time():
        return _render_2fa('인증번호가 올바르지 않거나 만료되었습니다.')
    remember = bool(session.get('pre_admin_remember'))
    pre_user = str(session.get('pre_admin_user') or '') or str(db.get_setting('admin_username', 'kongqn0423') or 'kongqn0423')
    session.clear()
    session['admin_logged_in'] = True
    session['admin_user'] = pre_user
    session.permanent = remember
    logger.info("[2FA] 관리자 2차 인증 성공")
    return redirect(url_for('dashboard'))


@app.route(f'/{ADMIN_PATH}/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        ip = (request.headers.get('X-Forwarded-For', request.remote_addr) or '').split(',')[0].strip()
        if _sec.login_limiter.blocked(ip):
            return render_template('login.html', error='시도 횟수를 초과했습니다. 15분 후 다시 시도해주세요.')

        username = (request.form.get('username', '') or '').strip()
        password = request.form.get('password', '')
        stored = db.get_setting('admin_password', '') or ''
        need_user = str(db.get_setting('admin_username', 'kongqn0423') or 'kongqn0423').strip()

        if username.lower() == need_user.lower() and _sec.verify_password(stored, password):
            _sec.login_limiter.reset(ip)
            remember = bool(request.form.get('remember'))

            # ── 관리자 2차 인증 (DM 코드, 계정당 10분 1회 발송) ──
            twofa_on = str(db.get_setting('admin_2fa_enabled', '1')).strip().lower() in ('1', 'true', 'on', 'yes')
            if twofa_on:
                try:
                    aid = ''
                    try:
                        admins = db.get_admins() or []
                        if admins:
                            aid = str(admins[0]['user_id'])
                    except Exception:
                        aid = ''
                    aid = aid or str(db.get_setting('admin_2fa_discord_id', '') or '').strip()
                    if not aid.isdigit():
                        # 받을 관리자 ID가 없으면 2FA 생략 (잠금 방지)
                        logger.warning("[2FA] 대상 디스코드 ID 없음 → 2FA 생략")
                    else:
                        session['pre_admin_login'] = True
                        session['pre_admin_remember'] = remember
                        session['pre_admin_user'] = need_user
                        code = str(session.get('admin_2fa_code') or '')
                        exp = float(session.get('admin_2fa_exp') or 0)
                        if (not code) or exp < time.time():
                            if time.time() - float(_ADMIN_2FA_SENT.get('at', 0) or 0) < 600:
                                return _render_2fa('인증번호는 10분에 1회만 발송됩니다. 잠시 후 다시 시도해주세요.')
                            code = f"{secrets.randbelow(900000) + 100000}"
                            session['admin_2fa_code'] = code
                            session['admin_2fa_exp'] = time.time() + 43200   # 12시간 유지 (새로고침 재인증 방지)
                            _ADMIN_2FA_SENT['at'] = time.time()
                            _site = (db.get_setting('dashboard_url', '') or '').rstrip('/')
                            ok = send_dm_with_file(aid, None, embed_dict={
                                'title': '관리자 로그인 인증',
                                'description': f"인증번호: **`{code}`**\n-# 10분 내 입력 · 발송은 10분에 1회",
                                'color': 0x3AD6A5,
                                'fields': [
                                    {'name': '▸ 사이트', 'value': f'{_site}/store' if _site else '-', 'inline': False},
                                    {'name': '▸ 주의', 'value': '본인이 요청하지 않았다면 즉시 비밀번호를 변경하세요.', 'inline': False},
                                ],
                                'footer': {'text': 'APEX 로블쿠키 · 보안'},
                            })
                            if not ok:
                                # DM 실패 → 2FA는 그대로 요구하되, Render 로그에만 코드 노출 (로그 접근자만 확인 가능)
                                logger.warning("[2FA] DM 발송 실패 — 서버 로그 백업 코드: %s (10분 유효)" % code)
                        return _render_2fa('')
                except Exception as _2fa_err:
                    logger.warning(f"[2FA] 처리 오류 → 2FA 생략: {_2fa_err}")

            session.clear()                     # 세션 고정(fixation) 방지
            session['admin_logged_in'] = True
            session['admin_user'] = need_user
            session.permanent = bool(remember)
            try:
                app.config.setdefault('PERMANENT_SESSION_LIFETIME', _timedelta(days=30))
            except Exception:
                pass
            # 평문으로 저장돼 있으면 즉시 해시로 교체
            if not _sec.is_hashed(stored):
                db.set_setting('admin_password', _sec.hash_password(password))
                logger.info("[SECURITY] 관리자 비밀번호를 해시로 전환했습니다.")
            return redirect(url_for('dashboard'))

        _sec.login_limiter.hit(ip)
        left = _sec.login_limiter.remaining(ip)
        return render_template('login.html',
                               error=f'아이디 또는 비밀번호가 올바르지 않습니다. (남은 시도 {left}회)')
    return render_template('login.html')


@app.route(f'/{ADMIN_PATH}/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/ping')
def ping():
    return jsonify({'status': 'ok', 'time': datetime.now().isoformat()})

# ============ DASHBOARD ============

@app.route(f'/{ADMIN_PATH}')
@login_required
def dashboard():
    stats = db.get_order_stats()
    total_revenue = db.get_total_revenue()
    products = db.get_products()
    for _p in products:
        _p['available_keys'] = db.count_available_keys(_p['id'])
    pending_orders = db.get_pending_orders()
    # 웹훅 키 보장 (없으면 생성) - 설정 화면에서 항상 확인 가능하게
    webhook_key = _get_or_create_webhook_key()
    settings = db.get_all_settings()
    # 자동입금 확인 현황 (대시보드 표시용)
    pending_charges = db.get_recent_charge_requests(10)
    charge_expire_minutes = _get_charge_expire_minutes()

    # 웹훅 전체 URL 만들기: 대시보드 URL → Render 외부 URL → 로컬 순
    # (dashboard_url에 /dashboard 경로가 포함돼 있으면 정규화 - _get_ping_url 이 루트로 변환)
    _base = _get_ping_url() or f"http://localhost:{os.environ.get('PORT', '5001')}"
    webhook_full_url = f"{_base}/api/deposit-webhook?key={webhook_key}"

    # Bot status
    bot_status = 'online' if _bot_online() else 'offline'

    # 재고 요청 현황 (재고요청 채널/패널 자동 접수)
    try:
        stock_requests = db.get_stock_requests(limit=60)
        open_stock_requests = db.count_open_stock_requests()
    except Exception:
        stock_requests, open_stock_requests = [], 0

    # 누적구매 티어 설정
    tier_cfg = {}
    for _i in range(1, 6):
        tier_cfg[_i] = {
            'name': settings.get(f'tier{_i}_name', ''),
            'amount': settings.get(f'tier{_i}_amount', settings.get(f'tier{_i}_count', '')),
            'discount': settings.get(f'tier{_i}_discount', ''),
            'role_id': settings.get(f'tier{_i}_role_id', ''),
        }

    # 파트너 숨김 채널 목록 (대시보드 관리)
    partner_hide_channels = [
        t for t in str(settings.get('partner_hide_channel_ids', '') or '')
        .replace('\n', ' ').replace(',', ' ').replace(';', ' ').split() if t.isdigit()
    ]

    return render_template('dashboard.html',
        stats=stats,
        total_revenue=total_revenue,
        products=products,
        pending_orders=pending_orders,
        settings=settings,
        bot_status=bot_status,
        bot_name=settings.get('bot_name', BOT_NAME),
        webhook_full_url=webhook_full_url,
        pending_charges=pending_charges,
        charge_expire_minutes=charge_expire_minutes,
        stock_requests=stock_requests,
        open_stock_requests=open_stock_requests,
        tier_cfg=tier_cfg,
        partner_hide_channels=partner_hide_channels
    )

# ============ API ROUTES ============

# --- Notice (공지) ---
@app.route('/api/notice/send', methods=['POST'])
@login_required
def api_send_notice():
    """공지 채널에 임베드 공지 전송 (이미지 파일 지원)"""
    # JSON 또는 multipart/form-data 모두 지원
    if request.is_json:
        data = request.json
        title = data.get('title', '').strip()
        content = data.get('content', '').strip()
        color = data.get('color', '')
        image_file = None
    else:
        title = request.form.get('title', '').strip()
        content = request.form.get('content', '').strip()
        color = request.form.get('color', '').strip()
        image_file = None
        temp_path = None
        if 'image' in request.files:
            f = request.files['image']
            if f and f.filename:
                import tempfile
                ext = os.path.splitext(f.filename)[1] or '.png'
                fd, temp_path = tempfile.mkstemp(suffix=ext)
                f.save(temp_path)
                image_file = temp_path
    
    if not title or not content:
        return jsonify({'error': '제목과 내용을 입력해주세요.'}), 400
    
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        success, msg = loop.run_until_complete(bot.send_notice(title, content, color, image_file))
        loop.close()
        
        # 임시 파일 삭제
        if not request.is_json and temp_path:
            try:
                os.remove(temp_path)
            except:
                pass
        
        return jsonify({'success': success, 'message': msg})
    except Exception as e:
        logger.error(f"Send notice error: {e}")
        if not request.is_json and temp_path:
            try:
                os.remove(temp_path)
            except:
                pass
        return jsonify({'success': False, 'message': str(e)}), 500

# --- Products ---
@app.route('/api/products', methods=['GET'])
@login_required
def api_get_products():
    products = db.get_products()
    for p in products:
        p['available_keys'] = db.count_available_keys(p['id'])
    return jsonify(products)

@app.route('/api/products', methods=['POST'])
@login_required
def api_add_product():
    data = request.json
    name = data.get('name', '').strip()
    price = data.get('price', 0)
    description = data.get('description', '')
    category = data.get('category', '').strip()
    if not name or price <= 0:
        return jsonify({'error': '상품명과 가격을 확인해주세요.'}), 400
    pid = db.add_product(name, price, description, category=category)
    try:
        if data.get('discount') is not None or data.get('hot') is not None:
            db.update_product(pid, discount=data.get('discount') or 0, hot=data.get('hot') or 0)
    except Exception:
        pass
    return jsonify({'success': True, 'id': pid})

@app.route('/api/products/<int:pid>', methods=['PUT'])
@login_required
def api_update_product(pid):
    data = request.json
    db.update_product(
        pid,
        name=data.get('name'),
        price=data.get('price'),
        description=data.get('description'),
        active=data.get('active'),
        category=data.get('category', ''),
        discount=data.get('discount'),
        hot=data.get('hot')
    )
    # 할인 설정 → 관리자 문자 알림 (웹훅) + 원하면 전체 유저 공지
    try:
        disc = data.get('discount')
        if disc is not None and str(disc).strip() not in ('', '0'):
            prods = {p['id']: p for p in (db.get_products() or []) if p.get('id')}
            pname = (prods.get(pid) or {}).get('name') or ('상품 #%s' % pid)
            text = "할인 적용\n상품: %s\n할인율: %s%%" % (pname, disc)
            _admin_alert(text, webhook_event='discount',
                         extra={'product': pname, 'discount': disc})
    except Exception as _e:
        logger.warning(f"[DISCOUNT] 알림 실패: {_e}")
    return jsonify({'success': True})

@app.route('/api/products/<int:pid>', methods=['DELETE'])
@login_required
def api_delete_product(pid):
    db.delete_product(pid)
    return jsonify({'success': True})

# --- Keys ---
@app.route('/api/products/<int:pid>/keys', methods=['POST'])
@login_required
def api_add_keys(pid):
    """텍스트 재고 입력 → TXT 파일로 변환해 재고에 추가"""
    data = request.json
    keys_text = data.get('keys', '')
    key_list = [k.strip() for k in keys_text.split('\n') if k.strip()]
    if not key_list:
        return jsonify({'error': '키를 입력해주세요.'}), 400

    db.add_keys(pid, key_list)
    try:
        _pv = db.get_product(pid) or {}
        _notify_admin_restock(_pv, len(key_list))
    except Exception as _re:
        logger.warning('[RESTOCK] hook %s' % _re)
    try:
        _stock_board_sync()
    except Exception:
        pass
    count = len(key_list)

    product = db.get_product(pid)
    notice_ok = _fire_stock_notice(product, count) if product else False
    try:
        if product and count:
            _notify_restock_subscribers(product, count)
    except Exception as _e:
        logger.warning(f"[RESTOCK] 알림 실패: {_e}")
    if product and bot.is_ready():
        try:
            asyncio.run_coroutine_threadsafe(bot.refresh_vending_machines(), _bot_loop())
            asyncio.run_coroutine_threadsafe(bot.check_all_cookies(), _bot_loop())
        except Exception as e:
            logger.error(f"Stock refresh error: {e}")

    return jsonify({'success': True, 'count': count, 'notice': notice_ok})

@app.route('/api/products/<int:pid>/keyfiles', methods=['POST'])
@login_required
def api_add_key_files(pid):
    """파일(txt 등) 재고 업로드 — multipart/form-data, 필드명 'files' (다중 선택 가능)"""
    product = db.get_product(pid)
    if not product:
        return jsonify({'error': '상품을 찾을 수 없습니다.'}), 404

    uploaded = request.files.getlist('files') or request.files.getlist('file')
    entries = []
    skipped = []
    for f in uploaded:
        if not f or not f.filename:
            continue
        data = f.read()
        if not data:
            skipped.append('%s (빈 파일)' % f.filename)
            continue
        if len(data) > MAX_KEY_FILE_BYTES:
            skipped.append('%s (최대 %s 초과)' % (f.filename, human_size(MAX_KEY_FILE_BYTES)))
            continue
        entries.append((os.path.basename(f.filename), data))

    if not entries:
        return jsonify({'error': '업로드할 파일을 선택해주세요.', 'skipped': skipped}), 400

    count = db.add_key_files(pid, entries)
    try:
        _pv = db.get_product(pid) or {}
        _notify_admin_restock(_pv, count)
    except Exception as _re:
        logger.warning('[RESTOCK] hook %s' % _re)
    try:
        _stock_board_sync()
    except Exception:
        pass

    # 관리자 입고 알림 (DM/채널/웹훅)
    try:
        if count:
            _notify_restock_subscribers(product, count)
    except Exception as _e:
        logger.warning(f"[RESTOCK] 알림 실패: {_e}")

    # 입고 채널 공지 → 실패 시 대기열로 자동 재시도
    notice_ok = False

    # 자판기 새로고침 + 즉시 쿠키 검사 (봇이 실행 중일 때만)
    if bot.is_ready():
        try:
            asyncio.run_coroutine_threadsafe(bot.refresh_vending_machines(), _bot_loop())
            # 새로 등록한 파일은 즉시 쿠키 검사 (검사 전에는 판매되지 않음)
            asyncio.run_coroutine_threadsafe(bot.check_all_cookies(), _bot_loop())
        except Exception as e:
            logger.error(f"Stock refresh error: {e}")

    split_stats = db.get_last_split_stats() if hasattr(db, 'get_last_split_stats') else {}
    return jsonify({'success': True, 'count': count, 'skipped': skipped, 'notice': notice_ok,
                    'split': split_stats})

@app.route('/api/keys/<int:kid>/download')
@login_required
def api_download_key_file(kid):
    """재고(키)에 첨부된 파일 다운로드 (관리자 전용)"""
    info = db.get_key_file(kid)
    if not info:
        return jsonify({'error': '첨부된 파일이 없습니다.'}), 404
    name, data = info
    return send_file(io.BytesIO(data), mimetype='application/octet-stream',
                     as_attachment=True, download_name=name)

# --- 자판기 하단 배너 이미지 ---
ALLOWED_IMAGE_EXT = ('.png', '.jpg', '.jpeg', '.gif', '.webp')

@app.route('/api/vending/banner', methods=['POST'])
@login_required
def api_upload_vending_banner():
    """자판기 하단 배너 이미지 업로드 → static/uploads 저장 후 URL을 설정에 반영"""
    file = request.files.get('image') or request.files.get('file')
    if not file or not file.filename:
        return jsonify({'success': False, 'message': '이미지를 선택해주세요.'}), 400

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_IMAGE_EXT:
        return jsonify({'success': False, 'message': 'png / jpg / gif / webp 만 업로드할 수 있습니다.'}), 400

    data = file.read()
    if not data:
        return jsonify({'success': False, 'message': '빈 파일입니다.'}), 400
    if len(data) > 8 * 1024 * 1024:
        return jsonify({'success': False, 'message': '이미지는 최대 8MB까지 업로드할 수 있습니다.'}), 400

    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads')
    os.makedirs(folder, exist_ok=True)
    filename = 'banner_%s%s' % (uuid.uuid4().hex[:12], ext)
    with open(os.path.join(folder, filename), 'wb') as out:
        out.write(data)

    url = request.host_url.rstrip('/') + '/static/uploads/' + filename
    db.set_setting('vending_banner_url', url)

    # 자판기 즉시 갱신
    if bot.is_ready():
        try:
            asyncio.run_coroutine_threadsafe(bot.refresh_vending_machines(force_edit=True), _bot_loop())
        except Exception as e:
            logger.error(f"Banner refresh error: {e}")

    return jsonify({'success': True, 'url': url})

# --- 로블록스 쿠키 유효성 검사 ---
@app.route('/api/cookie-status', methods=['GET'])
@login_required
def api_cookie_status():
    """쿠키 재고 현황 (유효/무효/미검사)"""
    return jsonify(db.count_cookie_status())

@app.route('/api/cookies/recheck', methods=['POST'])
@login_required
def api_recheck_cookies():
    """미사용 파일 재고의 쿠키를 즉시 재검사 (봇 루프가 5초 내 처리)"""
    try:
        db.set_setting('cookie_recheck_req', '1')
        loop = _bot_loop()
        if loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(bot.check_all_cookies(), loop)
            except Exception as e:
                logger.warning(f"[쿠키검사] 즉시 예약 실패 → 대기열 처리: {e}")
        return jsonify({'success': True,
                        'message': '쿠키 재검사를 시작했습니다. (최대 5초 내 시작, 진행 상황은 재고 목록에서 확인)'})
    except Exception as e:
        logger.error(f"Cookie recheck error: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/keys/<int:kid>/check', methods=['POST'])
@login_required
def api_check_key_cookie(kid):
    """재고 파일 1건의 쿠키 유효성 즉시 검사"""
    info = db.get_key_file(kid)
    if not info:
        return jsonify({'success': False, 'message': '파일 재고가 아닙니다.'}), 400
    _, data = info
    try:
        text = data.decode('utf-8', 'ignore')
    except Exception:
        text = ''
    cookie = cookie_util.extract_cookie(text)
    if not cookie:
        return jsonify({'success': False, 'message': '파일에서 쿠키(_|WARNING)를 찾지 못했습니다.'}), 400

    result = cookie_util.check_cookie(cookie)
    db.set_key_cookie_status(
        kid, result.get('valid'),
        username=result.get('username', ''),
        user_id=result.get('user_id', ''),
        error=result.get('error', ''),
        touch_time=(result.get('valid') is not None),
    )
    return jsonify({
        'success': True,
        'valid': result.get('valid'),
        'username': result.get('username', ''),
        'user_id': result.get('user_id', ''),
        'error': result.get('error', ''),
        'length': len(cookie),
        'preview': cookie_util.cookie_preview(cookie),
    })

@app.route('/api/keys', methods=['GET'])
@login_required
def api_get_keys():
    product_id = request.args.get('product_id', type=int)
    used = request.args.get('used', type=int)
    keys = db.get_keys(product_id=product_id, used=used)
    return jsonify(keys)

@app.route('/api/keys/<int:kid>', methods=['DELETE'])
@login_required
def api_delete_key(kid):
    db.delete_key(kid)
    return jsonify({'success': True})

# --- Orders ---
@app.route('/api/orders', methods=['GET'])
@login_required
def api_get_orders():
    status = request.args.get('status')
    source = (request.args.get('source') or '').strip().lower()
    include_keys = request.args.get('include_keys', 'false').lower() == 'true'
    if include_keys:
        orders = db.get_orders_with_keys(status=status, limit=200)
    else:
        orders = db.get_orders(status=status, limit=200)
    # 웹/봇 분리 필터
    for o in orders:
        try:
            o['source'] = (o.get('source') or 'bot')
        except Exception:
            pass
    if source in ('web', 'bot'):
        orders = [o for o in orders if str(o.get('source') or 'bot') == source]
    return jsonify(orders)

@app.route('/api/orders/<int:oid>/key', methods=['GET'])
@login_required
def api_get_order_key(oid):
    order = db.get_order_with_key(oid)
    if not order:
        return jsonify({'error': '주문을 찾을 수 없습니다.'}), 404
    return jsonify(order)

@app.route('/api/orders/<int:oid>/confirm', methods=['POST'])
@login_required
def api_confirm_order(oid):
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        success, msg = loop.run_until_complete(bot.confirm_order(oid))
        loop.close()
        return jsonify({'success': success, 'message': msg})
    except Exception as e:
        logger.error(f"Confirm order error: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/orders/<int:oid>/cancel', methods=['POST'])
@login_required
def api_cancel_order(oid):
    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        success, msg = loop.run_until_complete(bot.cancel_order(oid))
        loop.close()
        return jsonify({'success': success, 'message': msg})
    except Exception as e:
        logger.error(f"Cancel order error: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/stock-board/refresh', methods=['POST'])
@login_required
def api_stock_board_refresh():
    """재고 보드 즉시 갱신 (입고 채널 메시지 수정)"""
    if not _bot_online():
        return jsonify({'success': False, 'error': '봇이 오프라인입니다. 봇 접속 후 다시 시도해주세요.'}), 503
    try:
        db.set_setting('stock_board_refresh_req', '1')
        return jsonify({'success': True, 'message': '재고 보드 갱신을 요청했습니다. 20초 내에 채널에 반영됩니다.'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/notify/restock-test', methods=['POST'])
@login_required
def api_restock_test():
    """입고 알림 테스트 (DM/채널/웹훅 중 설정된 곳으로 발송)"""
    try:
        prod = (db.get_products() or [{}])[0]
        _fire_stock_notice(prod, 1)
        return jsonify({'success': True, 'message': '입고 채널로 테스트 카드를 예약했습니다.'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _daily_report_loop():
    """매일 지정 시각에 매출/주문/신규/미처리충전 요약"""
    time.sleep(120)
    while True:
        try:
            if str(db.get_setting('daily_report_enabled', '0') or '0').lower() in ('1', 'true', 'on', 'yes'):
                try:
                    hh = int(str(db.get_setting('daily_report_hour', '22') or '22'))
                except Exception:
                    hh = 22
                now = datetime.now()
                today = now.strftime('%Y-%m-%d')
                if now.hour == hh and str(db.get_setting('daily_report_last', '') or '') != today:
                    sales = cnt = newu = pend = 0
                    try:
                        conn = db.get_conn()
                        row = conn.execute("SELECT COALESCE(SUM(amount),0), COUNT(*) FROM orders "
                                           "WHERE date(created_at)=date('now','localtime') "
                                           "AND COALESCE(status,'') NOT IN ('cancel','refund')").fetchone()
                        sales, cnt = row[0], row[1]
                        newu = conn.execute("SELECT COUNT(*) FROM store_accounts "
                                            "WHERE date(created_at)=date('now','localtime')").fetchone()[0]
                        try:
                            pend = conn.execute("SELECT COUNT(*) FROM charges "
                                                "WHERE COALESCE(status,'pending')='pending'").fetchone()[0]
                        except Exception:
                            pend = 0
                        conn.close()
                    except Exception as e:
                        logger.warning(f"[REPORT] {e}")
                    _admin_alert("일일 리포트 (%s)\n매출: %sP\n주문: %s건\n신규 가입: %s명\n미처리 충전: %s건"
                                 % (today, format(int(sales), ','), int(cnt), int(newu), int(pend)),
                                 webhook_event='daily_report',
                                 extra={'sales': int(sales), 'orders': int(cnt), 'new_users': int(newu),
                                        'pending_charges': int(pend)})
                    db.set_setting('daily_report_last', today)
        except Exception as e:
            logger.warning(f"[REPORT] loop: {e}")
        time.sleep(300)


try:
    threading.Thread(target=_daily_report_loop, daemon=True).start()
    logger.info("[ALERT] 일일리포트 루프 시작")
except Exception as _e:
    logger.warning(f"[ALERT] 루프 시작 실패: {_e}")


@app.route('/api/coupons/analytics', methods=['GET'])
@login_required
def api_coupon_analytics():
    """쿠폰별 사용수 · 할인 기여도 · 만료 여부"""
    try:
        out = []
        conn = db.get_conn()
        rows = conn.execute("SELECT id, code, discount_type, discount_amount, percent, used_count, "
                            "max_uses, expires_at, active FROM coupons ORDER BY id DESC").fetchall()
        for r in rows:
            d = dict(r)
            pts = 0
            try:
                pts = conn.execute("SELECT COALESCE(SUM(ABS(amount)),0) FROM transactions "
                                   "WHERE type='coupon' AND description LIKE ?",
                                   ('%' + str(d.get('code') or '') + '%',)).fetchone()[0]
            except Exception:
                pass
            d['discount_points'] = int(pts or 0)
            out.append(d)
        conn.close()
        return jsonify({'success': True, 'coupons': out})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/roulette', methods=['GET', 'POST'])
@login_required
def api_roulette():
    """룰렛 설정 (당첨 항목·실제 확률·표시 확률·지급 포인트·조건)"""
    import json as _json
    if request.method == 'GET':
        try:
            prizes = _json.loads(db.get_setting('roulette_prizes', '') or '[]')
        except Exception:
            prizes = []
        return jsonify({'success': True,
                        'enabled': db.get_setting('roulette_enabled', '1'),
                        'min_spend': db.get_setting('roulette_min_spend', '5000'),
                        'prizes': prizes})
    data = request.get_json(silent=True) or {}
    try:
        if 'enabled' in data:
            db.set_setting('roulette_enabled', '1' if str(data.get('enabled')).lower() in ('1', 'true', 'on', 'yes') else '0')
        if 'min_spend' in data:
            db.set_setting('roulette_min_spend', str(max(0, int(data.get('min_spend') or 0))))
        if 'prizes' in data:
            prizes = data.get('prizes') or []
            if not isinstance(prizes, list):
                raise ValueError('prizes는 배열이어야 합니다.')
            clean = []
            for p in prizes:
                clean.append({
                    'label': str(p.get('label') or '꽝')[:24],
                    'points': max(0, int(p.get('points') or 0)),
                    'chance': max(0.0, float(p.get('chance') or 0)),
                    'shown': max(0.0, float(p.get('shown') if p.get('shown') is not None else p.get('chance') or 0)),
                })
            if len(clean) < 2:
                raise ValueError('항목은 2개 이상 필요합니다.')
            db.set_setting('roulette_prizes', _json.dumps(clean, ensure_ascii=False))
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400


# ============ DB 다운로드 / 업로드 (봇 없이) ============
@app.route('/api/db/download')
@login_required
def api_db_download():
    """현재 DB 파일 다운로드"""
    import gzip as _gz
    from datetime import datetime as _dt
    try:
        raw = open(db.DB_PATH, 'rb').read()
        name = 'apex-db-%s.db.gz' % _dt.utcnow().strftime('%Y%m%d-%H%M%S')
        buf = io.BytesIO(_gz.compress(raw, 6))
        resp = send_file(buf, mimetype='application/gzip', as_attachment=True, download_name=name)
        return resp
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/db/upload', methods=['POST'])
@login_required
def api_db_upload():
    """DB 파일(.db / .db.gz) 업로드 → 검증 후 즉시 적용"""
    import gzip as _gz
    import shutil as _sh
    import sqlite3 as _sq
    import tempfile as _tf
    from datetime import datetime as _dt

    f = request.files.get('dbfile')
    if not f or not f.filename:
        return jsonify({'success': False, 'error': 'DB 파일을 선택해 주세요.'}), 400
    data = f.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        return jsonify({'success': False, 'error': '64MB 이하만 업로드할 수 있습니다.'}), 400
    if data[:2] == b'\x1f\x8b':
        try:
            data = _gz.decompress(data)
        except Exception as e:
            return jsonify({'success': False, 'error': 'gz 해제 실패: %s' % e}), 400
    if data[:16] != b'SQLite format 3\x00':
        return jsonify({'success': False, 'error': 'SQLite DB 파일이 아닙니다.'}), 400

    tmp = _tf.NamedTemporaryFile(delete=False, suffix='.db')
    tmp.write(data)
    tmp.close()
    try:
        chk = _sq.connect(tmp.name)
        res = chk.execute('PRAGMA integrity_check').fetchone()[0]
        chk.close()
        if str(res).lower() != 'ok':
            return jsonify({'success': False, 'error': 'DB 손상 검사 실패: %s' % res}), 400
    except Exception as e:
        return jsonify({'success': False, 'error': 'DB 열기 실패: %s' % e}), 400

    try:
        os.makedirs(os.path.join(os.path.dirname(db.DB_PATH), 'backups'), exist_ok=True)
        stamp = _dt.utcnow().strftime('%Y%m%d-%H%M%S')
        bak = os.path.join(os.path.dirname(db.DB_PATH), 'backups', 'before-upload-%s.db' % stamp)
        _sh.copy2(db.DB_PATH, bak)
        _sh.copy2(tmp.name, db.DB_PATH)
        try:
            db.init_db()
        except Exception as e:
            logger.warning(f"[DB-UPLOAD] init_db: {e}")
        conn = db.get_conn()
        try:
            orders = conn.execute('SELECT COUNT(*) FROM orders').fetchone()[0]
            users = conn.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        except Exception:
            orders, users = -1, -1
        conn.close()
        logger.info(f"[DB-UPLOAD] 적용 완료 · 주문 {orders} · 유저 {users} · 백업 {os.path.basename(bak)}")
        return jsonify({'success': True, 'orders': int(orders), 'users': int(users),
                        'backup': os.path.basename(bak),
                        'message': 'DB 적용 완료 (주문 %s · 유저 %s)' % (orders, users)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass


# ============ 전체 할인 / 전체 푸시 / 3분 리포트 ============
def _push_to_users(uids, title, body, url=None):
    """지정 유저들의 웹푸시 구독으로 발송 (실패 사유 기록 + 만료 구독 자동 삭제)"""
    import json as _json
    diag = {'sent': 0, 'failed': 0, 'subs': 0, 'errors': [], 'vapid': False}
    try:
        import store_page as _sp
        pub, priv = _sp._ensure_vapid()
        diag['vapid'] = bool(pub and priv)
        if not diag['vapid']:
            diag['errors'].append('VAPID 키 없음')
            db.set_setting('push_last_error', 'VAPID 키 없음')
            return 0
        from pywebpush import webpush
        uids = [str(u) for u in uids if str(u).strip()]
        if not uids:
            return 0
        conn = db.get_conn()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS push_subs ("
                         "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, endpoint TEXT UNIQUE, "
                         "data TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            conn.commit()
        except Exception:
            pass
        qs = ", ".join("?" * len(uids))
        subs = conn.execute("SELECT id, endpoint, data FROM push_subs WHERE user_id IN (%s)" % qs,
                            tuple(uids)).fetchall()
        conn.close()
        diag['subs'] = len(subs)
        if not subs:
            db.set_setting('push_last_error', '구독 없음 (알림 허용 필요)')
            return 0
        base = (db.get_setting('dashboard_url', '') or 'https://apex-cookie.shop').rstrip('/')
        payload = _json.dumps({'title': title, 'body': body, 'url': url or (base + '/store/')},
                              ensure_ascii=False)
        dead = []
        for sub in subs:
            try:
                webpush(subscription_info=_json.loads(sub['data']), data=payload,
                        vapid_private_key=priv,
                        vapid_claims={'sub': 'mailto:admin@apex-cookie.shop'},
                        ttl=86400, headers={'Urgency': 'high'}, timeout=15)
                diag['sent'] += 1
            except Exception as e:
                diag['failed'] += 1
                code = getattr(getattr(e, 'response', None), 'status_code', 0) or 0
                msg = '%s%s' % (('HTTP %s: ' % code) if code else '', str(e)[:160])
                if len(diag['errors']) < 5:
                    diag['errors'].append(msg)
                if code in (401, 403, 404, 410):
                    dead.append(sub['endpoint'])
                logger.warning(f"[PUSH] 실패 code={code} {str(e)[:160]}")
        if dead:
            try:
                conn = db.get_conn()
                for ep in dead:
                    conn.execute("DELETE FROM push_subs WHERE endpoint=?", (ep,))
                conn.commit()
                conn.close()
                logger.info(f"[PUSH] 만료 구독 {len(dead)}개 삭제")
            except Exception as e:
                logger.warning(f"[PUSH] 구독 정리 실패: {e}")
        db.set_setting('push_last_run', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()))
        db.set_setting('push_last_result', _json.dumps(
            {'sent': diag['sent'], 'failed': diag['failed'], 'subs': diag['subs']}, ensure_ascii=False))
        db.set_setting('push_last_error', ' / '.join(diag['errors']) if diag['errors'] else '')
        return diag['sent']
    except Exception as e:
        logger.warning(f"[PUSH] {e}")
        try:
            db.set_setting('push_last_error', str(e)[:200])
        except Exception:
            pass
        return 0


def _push_diag():
    """푸시 상태 진단 (관리자/콘솔 공용)"""
    out = {}
    try:
        import store_page as _sp
        pub, priv = _sp._ensure_vapid()
        out['vapid'] = bool(pub and priv)
        out['vapid_pub'] = (pub or '')[:16] + '...' if pub else ''
        conn = db.get_conn()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS push_subs ("
                         "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, endpoint TEXT UNIQUE, "
                         "data TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            conn.commit()
        except Exception:
            pass
        try:
            out['subs_total'] = conn.execute("SELECT COUNT(*) FROM push_subs").fetchone()[0]
        except Exception:
            out['subs_total'] = 0
        try:
            admin_uids = _admin_uids()
            qs = ", ".join("?" * len(admin_uids))
            out['admin_subs'] = conn.execute(
                "SELECT COUNT(*) FROM push_subs WHERE user_id IN (%s)" % qs,
                tuple(admin_uids)).fetchone()[0]
        except Exception:
            out['admin_subs'] = 0
        conn.close()
        out['admin_uids'] = admin_uids
        out['last_run'] = db.get_setting('push_last_run', '') or '-'
        out['last_result'] = db.get_setting('push_last_result', '') or '-'
        out['last_error'] = db.get_setting('push_last_error', '') or '-'
    except Exception as e:
        out['error'] = str(e)[:160]
    return out


@app.route('/api/push/diag')
@login_required
def api_push_diag():
    return jsonify(_push_diag())


@app.route('/api/push/test', methods=['POST'])
@login_required
def api_push_test():
    data = request.get_json(silent=True) or {}
    title = str(data.get('title') or '테스트 알림')[:60]
    body = str(data.get('body') or '알림이 정상 동작합니다.')[:200]
    sent = _push_to_users(_admin_uids(), title, body)
    d = _push_diag()
    if sent:
        msg = '관리자 푸시 %d건 발송 성공' % sent
        ok = True
    else:
        ok = False
        msg = '발송 0건 · ' + (d.get('last_error') or '구독이 없습니다. 아래 [내 알림 구독]을 먼저 눌러주세요.')
    return jsonify({'success': ok, 'message': msg, 'diag': d})


def _admin_uids():
    """관리자(kongqn0423) 스토어 계정 user_id 후보"""
    out = []
    try:
        uname = str(db.get_setting('admin_username', 'kongqn0423') or 'kongqn0423')
        conn = db.get_conn()
        row = conn.execute("SELECT discord_id, verified FROM store_accounts WHERE lower(username)=lower(?)",
                           (uname,)).fetchone()
        conn.close()
        if row:
            did = str(row['discord_id'] or '')
            if did.isdigit() and int(row['verified'] or 0) == 1:
                out.append(did)
        out.append('web:%s' % uname.lower())
    except Exception:
        pass
    return out


@app.route('/api/discount-all', methods=['POST'])
@login_required
def api_discount_all():
    """전체 상품 일괄 할인 (%)"""
    data = request.get_json(silent=True) or {}
    try:
        pct = int(data.get('percent') or 0)
    except Exception:
        pct = 0
    if pct < 0 or pct > 90:
        return jsonify({'success': False, 'error': '0~90 사이로 입력해 주세요.'}), 400
    try:
        conn = db.get_conn()
        conn.execute("UPDATE products SET discount=?", (pct,))
        conn.commit()
        n = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        conn.close()
        _admin_alert("전체 상품 할인 %d%% 적용 (%d개)" % (pct, n), webhook_event='discount_all')
        return jsonify({'success': True, 'count': int(n),
                        'message': '%d개 상품에 %d%% 할인 적용' % (n, pct)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/push-all', methods=['POST'])
@login_required
def api_push_all():
    """전체 유저에게 푸시 알림 발송"""
    data = request.get_json(silent=True) or {}
    title = str(data.get('title') or 'Apex로블쿠키')[:60]
    body = str(data.get('body') or '').strip()
    if not body:
        return jsonify({'success': False, 'error': '내용을 입력해 주세요.'}), 400
    try:
        conn = db.get_conn()
        uids = [r[0] for r in conn.execute("SELECT DISTINCT user_id FROM push_subs").fetchall()]
        conn.close()
        sent = _push_to_users(uids, title, body)
        return jsonify({'success': True, 'sent': sent,
                        'message': '푸시 %d명 발송 (구독자 %d명)' % (sent, len(uids))})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


def _cookie_check_loop():
    """3분마다 실제 로블록스 쿠키 유효성 검사 → 유효/무효 갱신 (검사시각 기준 판정 금지)"""
    import json as _json
    import roblox_cookie as cookie_util
    time.sleep(45)
    while True:
        try:
            enabled = str(db.get_setting('cookie_autocheck_web', '1') or '1').lower() in ('1', 'true', 'on', 'yes')
            if enabled:
                try:
                    batch = int(str(db.get_setting('cookie_check_batch', '60') or 60))
                except Exception:
                    batch = 60
                batch = max(1, min(batch, 200))
                items = db.get_unused_file_keys(limit=batch)
                stat = {'total': len(items), 'valid': 0, 'invalid': 0, 'unknown': 0, 'bad': []}
                for it in items:
                    raw = it.get('file_data')
                    try:
                        text = bytes(raw).decode('utf-8', 'ignore') if raw else ''
                    except Exception:
                        text = ''
                    cookie_value = cookie_util.extract_cookie(text)
                    if not cookie_value:
                        db.set_key_cookie_status(it['id'], None, error='쿠키 없음', not_cookie=True)
                        stat['unknown'] += 1
                        continue
                    try:
                        res = cookie_util.check_cookie(cookie_value)
                    except Exception as e:
                        res = {'valid': None, 'error': str(e)[:120]}
                    valid = res.get('valid')
                    db.set_key_cookie_status(
                        it['id'], valid,
                        username=res.get('username', ''), user_id=res.get('user_id', ''),
                        error=res.get('error', ''), touch_time=(valid is not None))
                    if valid is True:
                        stat['valid'] += 1
                    elif valid is False:
                        stat['invalid'] += 1
                        if not it.get('invalid'):
                            stat['bad'].append({'id': it['id'], 'product_id': it.get('product_id')})
                    else:
                        stat['unknown'] += 1
                    time.sleep(0.7)

                db.set_setting('cookie_last_check_at', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()))
                db.set_setting('cookie_last_summary', _json.dumps(

                    {'valid': stat['valid'], 'invalid': stat['invalid'],
                     'unknown': stat['unknown'], 'checked': stat['total']}, ensure_ascii=False))
                try:
                    _lb = str(db.get_setting('stock_board_at', '') or '')
                    if (not _lb) or (time.time() - _ts_utc(_lb) >= 1800):
                        _stock_board_sync()
                except Exception as _bex:
                    logger.warning('[STOCK-BOARD] loop %s' % _bex)
                logger.info("[쿠키검사] 검사 %d · 유효 %d · 무효 %d · 판단불가 %d"
                            % (stat['total'], stat['valid'], stat['invalid'], stat['unknown']))
                if stat['bad']:
                    conn = db.get_conn()
                    try:
                        names = []
                        for b in stat['bad'][:8]:
                            r = conn.execute("SELECT name FROM products WHERE id=?", (b['product_id'],)).fetchone()
                            names.append((r['name'] if r else '상품'))
                    finally:
                        conn.close()
                    try:
                        _push_to_users(_admin_uids(), '무효 쿠키 감지',
                                      '무효 %d개 → 판매 제외: %s' % (len(stat['bad']), ', '.join(names)))
                    except Exception:
                        pass
                    try:
                        _dc_notify('invalid', embed={
                            'author': {'name': 'Apex로블쿠키', 'icon_url': _store_icon_url()},
                            'title': '⚠️ 무효 쿠키 %d개 감지' % len(stat['bad']),
                            'description': '판매 대상에서 자동 제외되었습니다.\n\n' +
                                           '\n'.join('› ' + n for n in names),
                            'color': 0xE05A5A,
                            'footer': {'text': 'Apex로블쿠키 · 자동 검사'},
                            'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                        }, fallback='admin_stock_alert_channel')
                        _stock_board_sync()  # invalid board
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"[쿠키검사] loop: {e}")
        try:
            mins = float(str(db.get_setting('cookie_check_minutes', '3') or 3))
        except Exception:
            mins = 3.0
        time.sleep(max(60.0, min(mins, 1440.0) * 60))


# 잘못 무효 처리된 재고 1회 복구 (검사시각 기준 오판 복구)
try:
    if str(db.get_setting('cookie_repair_v1', '0')) != '1':
        _n = db.repair_wrongly_invalidated()
        db.set_setting('cookie_repair_v1', '1')
        logger.info(f"[쿠키검사] 잘못 무효 처리된 재고 {_n}개 복구")
except Exception as _e:
    logger.warning(f"[쿠키검사] 복구 실패: {_e}")


try:
    threading.Thread(target=_cookie_check_loop, daemon=True, name='cookie-check').start()
    logger.info("[COOKIE-CHECK] 3분 쿠키 유효성 검사 루프 시작")
except Exception as _e:
    logger.warning(f"[COOKIE-CHECK] 시작 실패: {_e}")


# ============ 디스코드 REST 알림 (봇 게이트웨이 불필요) ============
DC_KINDS = {
    'stock':    ('stock_channel_id', '실시간 재고'),
    'restock':  ('admin_stock_alert_channel', '입고 알림'),
    'stockreq': ('stock_request_channel_id', '재고 요청'),
    'invalid':  ('invalid_cookie_channel_id', '무효 쿠키'),
    'purchase': ('purchase_log_channel_id', '구매 로그'),
    'deposit':  ('deposit_log_channel_id', '충전 로그'),
}


def _dc_channel(kind, fallback=''):
    key = DC_KINDS.get(kind, (None, ''))[0]
    if not key:
        return ''
    try:
        cid = str(db.get_setting(key, '') or '').strip()
        if not cid.isdigit() and fallback:
            cid = str(db.get_setting(fallback, '') or '').strip()
        return cid if cid.isdigit() else ''
    except Exception:
        return ''


def _dc_notify(kind, embed=None, content=None, fallback=''):
    """kind 채널로 REST 메시지 전송 → bool"""
    cid = _dc_channel(kind, fallback)
    if not cid:
        return False
    try:
        import store_page as _sp
        return bool(_sp._discord_post(cid, embed=embed, content=content))
    except Exception as e:
        logger.warning(f"[DC-NOTIFY] {kind}: {e}")
        return False


@app.route('/api/channels', methods=['GET', 'POST'])
@login_required
def api_channels():
    if request.method == 'GET':
        return jsonify({k: {'label': v[1], 'channel': _dc_channel(k)} for k, v in DC_KINDS.items()})
    data = request.get_json(silent=True) or {}
    saved = {}
    for kind, val in (data or {}).items():
        if kind not in DC_KINDS:
            continue
        key = DC_KINDS[kind][0]
        cid = str(val or '').strip()
        if cid and not cid.isdigit():
            return jsonify({'success': False, 'error': '%s: 채널 ID는 숫자만 가능합니다' % kind})
        db.set_setting(key, cid)
        saved[kind] = cid
    return jsonify({'success': True, 'saved': saved, 'message': '채널 설정 저장 완료'})


@app.route('/api/channels/test', methods=['POST'])
@login_required
def api_channels_test():
    data = request.get_json(silent=True) or {}
    kind = str(data.get('kind') or '').strip()
    if kind not in DC_KINDS:
        return jsonify({'success': False, 'error': '알 수 없는 종류'})
    emb = {
        'author': {'name': 'Apex로블쿠키', 'icon_url': _store_icon_url()},
        'title': '%s 알림 테스트' % DC_KINDS[kind][1],
        'description': '이 채널로 알림이 정상 발송됩니다.',
        'color': 0x3AD6A5,
        'footer': {'text': 'Apex로블쿠키 · 알림 테스트'},
    }
    ok = _dc_notify(kind, embed=emb, fallback='stock_channel_id' if kind == 'restock' else '')
    return jsonify({'success': ok, 'message': '발송 완료' if ok else '실패 (채널 ID/토큰/권한 확인)'})


def _stock_board_text():
    lines, kinds, total = [], 0, 0
    conn = db.get_conn()
    rows = conn.execute("SELECT id, name, price, category FROM products ORDER BY id").fetchall()
    for p in rows:
        try:
            n = db.count_sellable_keys(p['id'])
        except Exception:
            n = 0
        if n > 0:
            kinds += 1
            total += n
            cat = ('[%s] ' % p['category']) if p['category'] else ''
            lines.append('› %s%s · %s원 · 재고 **%d개**' % (cat, p['name'], format(int(p['price'] or 0), ','), n))
    conn.close()
    head = '지금 구매 가능한 상품 **%d종** · 총 재고 **%d개**' % (kinds, total)
    return head + ('\n' + '\n'.join(lines[:20]) if lines else '\n\n현재 판매 가능한 재고가 없습니다.'), kinds, total


def _ts_utc(txt):
    import datetime as _dt
    try:
        return _dt.datetime.strptime(str(txt)[:19], '%Y-%m-%d %H:%M:%S').replace(tzinfo=_dt.timezone.utc).timestamp()
    except Exception:
        return 0.0


def _stock_board_items():
    items = []
    conn = db.get_conn()
    rows = conn.execute("SELECT id, name, price, category FROM products ORDER BY id").fetchall()
    for p in rows:
        try:
            n = int(db.count_sellable_keys(p['id']))
        except Exception:
            n = 0
        if n > 0:
            items.append({'name': p['name'], 'price': p['price'], 'stock': n,
                          'category': p['category'] or ''})
    total_products = len(rows)
    conn.close()
    return items, total_products


def _stock_board_sync():
    """재고 보드: 이전 메시지 삭제 후 이미지 카드 + 텍스트 1개 게시 (REST)"""
    import json as _json
    import requests as _rq
    cid = _dc_channel('stock')
    if not cid:
        return False
    token = ''
    for k in ('DISCORD_TOKEN', 'DISCORD_BOT_TOKEN', 'BOT_TOKEN'):
        token = (os.getenv(k) or '').strip()
        if token:
            break
    if not token:
        return False
    items, total_products = _stock_board_items()
    body, kinds, total = _stock_board_text()

    # 이미지 카드 (봇과 동일 렌더러)
    png = None
    try:
        import card_render as cards
        if getattr(cards, 'available', lambda: False)():
            spec = cards.stock_board_spec('Apex로블쿠키', items, total_products)
            png = cards.render_card(spec)
    except Exception as e:
        logger.warning('[STOCK-BOARD] render: %s' % e)

    payload = {
        'embeds': [{
            'author': {'name': 'Apex로블쿠키 · 실시간 재고', 'icon_url': _store_icon_url()},
            'title': '재고 현황',
            'description': body[:3900],
            'color': 0x3AD6A5,
            'footer': {'text': '30분마다 자동 갱신'},
            'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        }]
    }
    if png:
        payload['embeds'][0]['image'] = {'url': 'attachment://stock_board.png'}
        payload['attachments'] = [{'id': 0, 'filename': 'stock_board.png'}]

    hdr = {'Authorization': 'Bot ' + token}
    base = 'https://discord.com/api/v10/channels/%s/messages' % cid
    mid = ''
    try:
        mid = str(db.get_setting('stock_board_msg_id', '') or '').strip()
    except Exception:
        mid = ''
    try:
        if mid.isdigit() and png:
            r = _rq.patch('%s/%s' % (base, mid), headers=hdr,
                          data={'payload_json': _json.dumps(payload, ensure_ascii=False)},
                          files={'files[0]': ('stock_board.png', png, 'image/png')}, timeout=25)
            if r.status_code in (200, 201):
                db.set_setting('stock_board_at', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()))
                return True
        if mid.isdigit() and not png:
            r = _rq.patch('%s/%s' % (base, mid), headers={**hdr, 'Content-Type': 'application/json'},
                          data=_json.dumps(payload, ensure_ascii=False).encode('utf-8'), timeout=20)
            if r.status_code in (200, 201):
                db.set_setting('stock_board_at', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()))
                return True
        if png:
            r = _rq.post(base, headers=hdr,
                         data={'payload_json': _json.dumps(payload, ensure_ascii=False)},
                         files={'files[0]': ('stock_board.png', png, 'image/png')}, timeout=25)
        else:
            r = _rq.post(base, headers={**hdr, 'Content-Type': 'application/json'},
                         data=_json.dumps(payload, ensure_ascii=False).encode('utf-8'), timeout=20)
        if r.status_code in (200, 201):
            db.set_setting('stock_board_msg_id', str(r.json().get('id') or ''))
            db.set_setting('stock_board_at', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()))
            return True
        logger.warning('[STOCK-BOARD] %s %s' % (r.status_code, r.text[:100]))
    except Exception as e:
        logger.warning('[STOCK-BOARD] %s' % e)
    return False


@app.route('/api/stock-board/sync', methods=['POST'])
@login_required
def api_stock_board_sync():
    ok = _stock_board_sync()
    return jsonify({'success': ok, 'message': '재고 보드 갱신 완료' if ok else '실패 (stock 채널/토큰 확인)'})


# ============ 사이트 텍스트 공지 ============
def _site_notice_ensure():
    conn = db.get_conn()
    conn.execute("CREATE TABLE IF NOT EXISTS site_notices ("
                 "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, body TEXT, url TEXT, "
                 "active INTEGER DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    return conn


@app.route('/api/notice/list')
@login_required
def api_site_notice_list():
    conn = _site_notice_ensure()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, title, body, url, active, created_at FROM site_notices ORDER BY id DESC LIMIT 30")]
        return jsonify({'notices': rows})
    finally:
        conn.close()


@app.route('/api/notice/create', methods=['POST'])
@login_required
def api_site_notice_create():
    data = request.get_json(silent=True) or {}
    title = str(data.get('title') or '').strip()[:90]
    body = str(data.get('body') or '').strip()[:800]
    if not title:
        return jsonify({'success': False, 'error': '제목을 입력해 주세요.'})
    conn = _site_notice_ensure()
    try:
        cur = conn.execute("INSERT INTO site_notices (title, body, url) VALUES (?,?,?)",
                           (title, body, str(data.get('url') or '').strip()[:300]))
        conn.commit()
        return jsonify({'success': True, 'id': cur.lastrowid, 'message': '공지 등록 완료'})
    finally:
        conn.close()


@app.route('/api/notice/<int:nid>', methods=['DELETE'])
@login_required
def api_site_notice_delete(nid):
    conn = _site_notice_ensure()
    try:
        conn.execute("DELETE FROM site_notices WHERE id=?", (nid,))
        conn.commit()
        return jsonify({'success': True, 'message': '삭제 완료'})
    finally:
        conn.close()


# ============ 사이트 팝업 공지 ============
def _popup_ensure():
    conn = db.get_conn()
    conn.execute("CREATE TABLE IF NOT EXISTS site_popups ("
                 "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, body TEXT, url TEXT, "
                 "image BLOB, image_mime TEXT, active INTEGER DEFAULT 1, "
                 "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    return conn


@app.route('/api/popup', methods=['POST'])
@login_required
def api_popup_create():
    title = (request.form.get('title') or '').strip()[:80]
    body = (request.form.get('body') or '').strip()[:600]
    url = (request.form.get('url') or '').strip()[:300]
    if not title and not body and not request.files.get('image'):
        return jsonify({'success': False, 'error': '내용이나 이미지를 넣어주세요.'})
    img, mime = None, None
    f = request.files.get('image')
    if f and f.filename:
        data = f.read(3 * 1024 * 1024 + 1)
        if len(data) > 3 * 1024 * 1024:
            return jsonify({'success': False, 'error': '이미지는 3MB 이하만 가능합니다.'})
        img, mime = data, (f.mimetype or 'image/png')
    conn = _popup_ensure()
    try:
        conn.execute("UPDATE site_popups SET active=0")
        cur = conn.execute("INSERT INTO site_popups (title, body, url, image, image_mime) VALUES (?,?,?,?,?)",
                           (title, body, url, img, mime))
        conn.commit()
        return jsonify({'success': True, 'id': cur.lastrowid, 'message': '팝업 등록 완료 (사이트 접속 시 표시)'})
    finally:
        conn.close()


@app.route('/api/popup/list')
@login_required
def api_popup_list():
    conn = _popup_ensure()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, title, body, url, active, created_at, (image IS NOT NULL) AS has_img "
            "FROM site_popups ORDER BY id DESC LIMIT 20")]
        return jsonify({'popups': rows})
    finally:
        conn.close()


@app.route('/api/popup/<int:pid>', methods=['DELETE'])
@login_required
def api_popup_delete(pid):
    conn = _popup_ensure()
    try:
        conn.execute("DELETE FROM site_popups WHERE id=?", (pid,))
        conn.commit()
        return jsonify({'success': True, 'message': '삭제 완료'})
    finally:
        conn.close()


@app.route('/store/popup')
def store_popup_get():
    conn = _popup_ensure()
    try:
        r = conn.execute("SELECT id, title, body, url, (image IS NOT NULL) AS has_img, created_at "
                         "FROM site_popups WHERE IFNULL(active,1)=1 ORDER BY id DESC LIMIT 1").fetchone()
        return jsonify({'popup': dict(r) if r else None})
    finally:
        conn.close()


@app.route('/store/popup/image/<int:pid>')
def store_popup_image(pid):
    conn = _popup_ensure()
    try:
        r = conn.execute("SELECT image, image_mime FROM site_popups WHERE id=?", (pid,)).fetchone()
    finally:
        conn.close()
    if not r or not r['image']:
        abort(404)
    import io as _io
    return send_file(_io.BytesIO(r['image']), mimetype=r['image_mime'] or 'image/png', max_age=300)


# ============ 디스코드 공지(발송 전용) ============
ANNOUNCE_PRESETS = {
    'buy':           ('🍪 쿠키 바로 구매하기 🍪', '/store/', ''),
    'logs':          ('이제부터 모든 구매로그는', '/store/logs', '이제 봇이용 중단합니다 -> 모든구매는 사이트에서'),
    'reviews':       ('이제부터 모든 후기는', '/store/reviews', '이제 봇이용 중단합니다 -> 모든구매는 사이트에서'),
    'restore':       ('사이트 복구 완료', '/store/', '이제 봇이용 중단합니다 -> 모든구매는 사이트에서'),
    'stock_notice':  ('입고알림 사이트에서 원하는 상품 신청하실수 있습니다', '/store/', '이제 봇이용 중단합니다 -> 모든구매는 사이트에서'),
    'stock_request': ('재고요청하기', '/store/stock', '이제 봇이용 중단합니다 -> 모든구매는 사이트에서'),
    'guide':         ('쿠키사용법', '/guide', ''),
}


def _ann_channel_key(preset):
    return 'announce_ch_%s' % preset


def _ann_saved_channel(preset):
    try:
        return str(db.get_setting(_ann_channel_key(preset), '') or '').strip()
    except Exception:
        return ''


def _ann_send_one(preset, channel=None):
    """프리셋 1건 발송 → (ok, message)"""
    if preset not in ANNOUNCE_PRESETS:
        return False, '알 수 없는 프리셋'
    title, path, note = ANNOUNCE_PRESETS[preset]
    base = (db.get_setting('dashboard_url', '') or 'https://apex-cookie.shop').rstrip('/')
    url = base + path
    cid = str(channel or _ann_saved_channel(preset) or '').strip()
    if not cid.isdigit():
        return False, '채널 ID 없음'
    try:
        import store_page as _sp
        big = (preset == 'buy')
        content = ('# %s\n\n' % title) if big else None
        ok = _sp._discord_post(cid, embed=_announce_embed(title, url, note, preset, big_head=big),
                               content=content, components=_announce_components(url))
    except Exception as e:
        return False, str(e)[:120]
    if ok:
        try:
            db.set_setting(_ann_channel_key(preset), cid)
        except Exception:
            pass
        return True, '발송 완료'
    return False, '발송 실패 (토큰/권한)'


ANNOUNCE_DETAIL = {
    'buy': {
        'lead': '로블록스 쿠키를 사이트에서 바로 구매하세요.',
        'points': ['구매 즉시 **자동 배송**', '**24시간** 운영 · 대기 없음',
                   'PIN으로 안전하게 쿠키 열람', '포인트 충전 후 바로 결제'],
        'note': '',
    },
    'logs': {
        'lead': '구매 내역을 사이트에서 한 번에 확인할 수 있습니다.',
        'points': ['구매한 상품 · 결제 금액 확인', '배송 링크 · **PIN** 재확인',
                   '최근 10건 타임라인으로 표시', '본인 계정 내역만 조회 가능'],
        'note': '이제 봇이용 중단합니다 -> 모든구매는 사이트에서',
    },
    'reviews': {
        'lead': '후기는 이제 사이트에서 작성합니다.',
        'points': ['구매한 상품당 **1개** 작성 가능', '작성 시 **포인트 적립**',
                   '별점 · 사진 후기 지원', '다른 구매자에게 도움이 됩니다'],
        'note': '이제 봇이용 중단합니다 -> 모든구매는 사이트에서',
    },
    'restore': {
        'lead': '사이트가 정상 복구되었습니다.',
        'points': ['**주문 · 포인트 · 쿠키 재고** 모두 정상', '기존 계정 그대로 이용 가능',
                   '구매 · 충전 · 문의 전 기능 사용 가능', '문제가 있으면 문의 남겨주세요'],
        'note': '이제 봇이용 중단합니다 -> 모든구매는 사이트에서',
    },
    'stock_notice': {
        'lead': '원하는 상품이 품절이면 사이트에서 **입고 알림**을 신청하세요.',
        'points': ['상품 상세의 **🔔 종 아이콘** 클릭', '알림 허용 후 재입고 시 **푸시 발송**',
                   'PC · 안드로이드 · 아이폰(홈 화면 추가) 지원', '신청은 상품별로 관리됩니다'],
        'note': '이제 봇이용 중단합니다 -> 모든구매는 사이트에서',
    },
    'stock_request': {
        'lead': '찾는 쿠키가 없으면 사이트에서 **재고 요청**을 남겨주세요.',
        'points': ['상품명 · 수량 · 희망 가격 작성', '요청 즉시 **관리자 알림**',
                   '입고되면 알림으로 안내', '요청 내역은 사이트에서 확인'],
        'note': '이제 봇이용 중단합니다 -> 모든구매는 사이트에서',
    },
    'guide': {
        'lead': '쿠키 적용 방법을 순서대로 확인하세요.',
        'points': ['쿠키 파일 다운로드 → 브라우저 확장 설치', '**EditThisCookie** 등으로 쿠키 적용',
                   '적용 후 로블록스 새로고침', '계정 정보는 절대 공유하지 마세요'],
        'note': '',
    },
}


def _announce_embed(title, url, note='', preset='', big_head=False):
    """프리셋별 고급 임베드 (필드 그리드 + CTA 링크 버튼)"""
    detail = ANNOUNCE_DETAIL.get(preset) or {}
    lead = detail.get('lead') or ''
    pts = detail.get('points') or []
    tail = note or detail.get('note') or ''

    fields = []
    icon = {'자동 배송': '⚡', '배송': '⚡', 'PIN': '🔐', '포인트': '💰',
            '24시간': '🌙', '재고': '📦', '알림': '🔔', '후기': '⭐'}
    for p in pts:
        clean = p.replace('**', '').strip()
        if not clean:
            continue
        head = clean.split('·')[0].strip() if '·' in clean else clean[:10]
        emoji = '▸'
        for k, v in icon.items():
            if k in clean:
                emoji = v
                break
        fields.append({'name': '%s %s' % (emoji, head), 'value': clean, 'inline': True})

    desc = []
    if lead:
        desc.append(lead)
    desc.append('[**지금 바로 구매하기 →**](%s)' % url)

    emb = {
        'author': {'name': 'APEX · 로블쿠키', 'icon_url': _store_icon_url()},
        'url': url,
        'description': '\n'.join(desc)[:1500],
        'color': 0x3AD6A5,
        'thumbnail': {'url': _store_icon_url()},
        'fields': fields[:6],
        'footer': {'text': 'Apex로블쿠키 · 24/7 자동배송', 'icon_url': _store_icon_url()},
        'timestamp': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
    }
    if not big_head:
        emb['title'] = title
    return emb


def _announce_components(url):
    return [{'type': 1, 'components': [
        {'type': 2, 'style': 5, 'label': '🛒 사이트 열기', 'url': url},
        {'type': 2, 'style': 5, 'label': '📖 사용법', 'url': url.rsplit('/', 1)[0] + '/guide'},
    ]}]

def _store_icon_url():
    base = (db.get_setting('dashboard_url', '') or 'https://apex-cookie.shop').rstrip('/')
    return base + '/app-icon.png?s=192'


@app.route('/api/announce', methods=['POST'])
@login_required
def api_announce():
    """프리셋 1건 발송 (채널은 프리셋별로 저장)"""
    data = request.get_json(silent=True) or {}
    preset = str(data.get('preset') or '').strip()
    channel = str(data.get('channel_id') or '').strip()
    ok, msg = _ann_send_one(preset, channel)
    return jsonify({'success': ok, 'message': msg, 'channel': _ann_saved_channel(preset)})


@app.route('/api/announce/all', methods=['POST'])
@login_required
def api_announce_all():
    """저장된 채널로 전체 프리셋 일괄 발송"""
    data = request.get_json(silent=True) or {}
    mapping = data.get('channels') or {}
    results = []
    for preset in ANNOUNCE_PRESETS:
        cid = str(mapping.get(preset) or '').strip() or None
        ok, msg = _ann_send_one(preset, cid)
        results.append({'preset': preset, 'ok': ok, 'message': msg, 'channel': _ann_saved_channel(preset)})
    sent = sum(1 for r in results if r['ok'])
    return jsonify({'success': sent > 0, 'sent': sent, 'total': len(results),
                    'message': '%d/%d 발송 완료' % (sent, len(results)), 'results': results})


@app.route('/api/announce/presets')
@login_required
def api_announce_presets():
    return jsonify({'presets': [{'key': k, 'title': v[0], 'path': v[1], 'note': v[2],
                                 'channel': _ann_saved_channel(k)} for k, v in ANNOUNCE_PRESETS.items()],
                    'channel': db.get_setting('announce_channel_id', '')})


# ============ 관리자 명령 콘솔 ============
@app.route('/api/admin/command', methods=['POST'])
@login_required
def api_admin_command():
    """/포인트 /차감 /밴 /해제 /공지 /할인 /상태 /만료정리"""
    data = request.get_json(silent=True) or {}
    raw = str(data.get('cmd') or '').strip()
    if not raw:
        return jsonify({'success': False, 'error': '명령을 입력해 주세요.'})
    parts = raw.split()
    cmd = parts[0].lstrip('/')
    args = parts[1:]
    conn = db.get_conn()
    try:
        def _user(name):
            return conn.execute("SELECT username, discord_id, verified FROM store_accounts "
                                "WHERE lower(username)=lower(?)", (name,)).fetchone()

        def _uid(row):
            did = str(row['discord_id'] or '')
            if did.isdigit() and int(row['verified'] or 0) == 1:
                return did
            return 'web:%s' % str(row['username']).lower()

        if cmd in ('포인트', '지급', '차감'):
            if len(args) < 2:
                return jsonify({'success': False, 'error': '사용법: /%s <유저명> <금액>' % cmd})
            row = _user(args[0])
            if not row:
                return jsonify({'success': False, 'error': '유저를 찾을 수 없습니다.'})
            try:
                amt = abs(int(args[1].replace(',', '')))
            except Exception:
                return jsonify({'success': False, 'error': '금액이 올바르지 않습니다.'})
            uid = _uid(row)
            if cmd == '차감':
                if not db.deduct_balance(uid, amt, 'admin_remove', '관리자 차감'):
                    return jsonify({'success': False, 'error': '잔액 부족'})
                _push_to_users([uid], '포인트 차감', '%sP가 차감되었습니다.' % format(amt, ','))
                return jsonify({'success': True, 'message': '%s 님 %sP 차감' % (row['username'], format(amt, ','))})
            db.add_balance(uid, row['username'], amt, 'admin_add', '관리자 지급')
            _push_to_users([uid], '포인트 지급 완료', '%sP가 지급되었습니다.' % format(amt, ','))
            return jsonify({'success': True, 'message': '%s 님 %sP 지급' % (row['username'], format(amt, ','))})

        if cmd in ('밴', '해제'):
            if not args:
                return jsonify({'success': False, 'error': '사용법: /%s <유저명> [일수] [사유]' % cmd})
            row = _user(args[0])
            if not row:
                return jsonify({'success': False, 'error': '유저를 찾을 수 없습니다.'})
            for col, ddl in (("banned", "INTEGER DEFAULT 0"), ("ban_reason", "TEXT DEFAULT ''")):
                try:
                    conn.execute("ALTER TABLE store_accounts ADD COLUMN %s %s" % (col, ddl))
                except Exception:
                    pass
            if cmd == '해제':
                conn.execute("UPDATE store_accounts SET banned=0, ban_reason='' WHERE username=?", (row['username'],))
                conn.commit()
                return jsonify({'success': True, 'message': '%s 님 차단 해제' % row['username']})
            days, reason = 0, '관리자 차단'
            if len(args) >= 2:
                try:
                    days = int(args[1]); reason = ' '.join(args[2:]) or reason
                except Exception:
                    reason = ' '.join(args[1:]) or reason
            conn.execute("UPDATE store_accounts SET banned=1, ban_reason=? WHERE username=?",
                         (reason + (' (%d일)' % days if days else ' (영구)'), row['username']))
            conn.commit()
            return jsonify({'success': True, 'message': '%s 님 차단 완료' % row['username']})

        if cmd in ('명령어', '도움말', 'help', '?'):
            return jsonify({'success': True, 'message':
                            '/포인트 유저 1000 · /차감 유저 500 · /밴 유저 7 사유 · /해제 유저 · '
                            '/공지 내용 · /할인 15 · /티켓 · /티켓삭제 번호 · /상태 · /쿠키검사 · /푸시 · /푸시테스트'})

        if cmd in ('푸시', '푸시상태'):
            d = _push_diag()
            return jsonify({'success': True, 'message':
                            'VAPID %s · 전체구독 %s · 관리자구독 %s · 마지막 %s · 오류: %s'
                            % ('OK' if d.get('vapid') else '없음', d.get('subs_total'),
                               d.get('admin_subs'), d.get('last_run'), (d.get('last_error') or '-')[:60])})

        if cmd in ('푸시테스트', '푸시발송'):
            body = ' '.join(args).strip() or '알림이 정상 동작합니다.'
            sent = _push_to_users(_admin_uids(), '관리자 테스트 알림', body)
            d = _push_diag()
            if sent:
                return jsonify({'success': True, 'message': '푸시 %d건 발송 성공' % sent})
            return jsonify({'success': False, 'error': '발송 0건 · ' + (d.get('last_error') or '구독 없음')})

        if cmd in ('티켓', '문의'):
            rows = conn.execute(
                "SELECT t.id, t.username, t.subject, t.status, "
                "(SELECT m.body FROM support_messages m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1) AS p "
                "FROM support_tickets t ORDER BY (t.status='open') DESC, t.id DESC LIMIT 8").fetchall()
            if not rows:
                return jsonify({'success': True, 'message': '문의 없음'})
            out = ' | '.join('#%s %s %s' % (r['id'], ('[진행]' if r['status'] == 'open' else '[종료]'), r['username'])
                             for r in rows)
            return jsonify({'success': True, 'message': out + '  → /store/support'})

        if cmd in ('티켓삭제', '문의삭제'):
            if not args:
                return jsonify({'success': False, 'error': '사용법: /티켓삭제 <번호>'})
            try:
                tid = int(args[0].lstrip('#'))
            except Exception:
                return jsonify({'success': False, 'error': '번호가 올바르지 않습니다.'})
            conn.execute("DELETE FROM support_messages WHERE ticket_id=?", (tid,))
            conn.execute("DELETE FROM support_tickets WHERE id=?", (tid,))
            conn.commit()
            return jsonify({'success': True, 'message': '#%d 문의 삭제 완료' % tid})

        if cmd == '공지':
            body = ' '.join(args).strip()
            if not body:
                return jsonify({'success': False, 'error': '사용법: /공지 <내용>'})
            uids = [r[0] for r in conn.execute("SELECT DISTINCT user_id FROM push_subs").fetchall()]
            return jsonify({'success': True, 'message': '공지 푸시 %d명 발송' % _push_to_users(uids, 'Apex로블쿠키 공지', body)})

        if cmd == '할인':
            try:
                pct = max(0, min(90, int(args[0])))
            except Exception:
                return jsonify({'success': False, 'error': '사용법: /할인 <퍼센트>'})
            conn.execute("UPDATE products SET discount=?", (pct,))
            conn.commit()
            return jsonify({'success': True, 'message': '전체 상품 %d%% 할인 적용' % pct})

        if cmd == '상태':
            o = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM orders").fetchone()
            u = conn.execute("SELECT COUNT(*) FROM store_accounts").fetchone()[0]
            k = conn.execute("SELECT COUNT(*) FROM keys WHERE used=0 AND IFNULL(invalid,0)=0").fetchone()[0]
            return jsonify({'success': True, 'message': '주문 %s건 · 매출 %sP · 유저 %s명 · 재고 %s개'
                                                       % (o[0], format(int(o[1] or 0), ','), u, k)})

        if cmd in ('쿠키검사', '만료정리', '재검사'):
            import roblox_cookie as cookie_util
            try:
                limit = int(args[0]) if args else 20
            except Exception:
                limit = 20
            items = db.get_unused_file_keys(limit=max(1, min(limit, 100)))
            v = bad = unk = 0
            for it in items:
                raw = it.get('file_data')
                try:
                    text = bytes(raw).decode('utf-8', 'ignore') if raw else ''
                except Exception:
                    text = ''
                cv = cookie_util.extract_cookie(text)
                if not cv:
                    db.set_key_cookie_status(it['id'], None, error='쿠키 없음', not_cookie=True)
                    unk += 1
                    continue
                try:
                    res = cookie_util.check_cookie(cv)
                except Exception as e:
                    res = {'valid': None, 'error': str(e)[:100]}
                valid = res.get('valid')
                db.set_key_cookie_status(it['id'], valid, username=res.get('username', ''),
                                         user_id=res.get('user_id', ''), error=res.get('error', ''),
                                         touch_time=(valid is not None))
                if valid is True:
                    v += 1
                elif valid is False:
                    bad += 1
                else:
                    unk += 1
                time.sleep(0.4)
            db.set_setting('cookie_last_check_at', time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()))
            return jsonify({'success': True,
                            'message': '검사 %d개 · 유효 %d · 무효 %d · 판단불가 %d'
                                       % (len(items), v, bad, unk)})

        if cmd == '유저':
            if not args:
                return jsonify({'success': False, 'error': '사용법: /유저 <닉네임>'})
            row = _user(args[0])
            if not row:
                return jsonify({'success': False, 'error': '유저를 찾을 수 없습니다.'})
            uid = _uid(row)
            bal = int(db.get_balance(uid) or 0)
            o = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM orders WHERE user_id=?",
                             (uid,)).fetchone()
            try:
                banned = conn.execute("SELECT IFNULL(banned,0) FROM store_accounts WHERE username=?",
                                      (row['username'],)).fetchone()[0]
            except Exception:
                banned = 0
            return jsonify({'success': True,
                            'message': '%s · 잔액 %sP · 주문 %s건 · 누적 %sP · %s'
                                       % (row['username'], format(bal, ','), o[0],
                                          format(int(o[1] or 0), ','), '차단' if banned else '정상')})

        if cmd == '주문':
            try:
                n = max(1, min(20, int(args[0]))) if args else 5
            except Exception:
                n = 5
            rows = conn.execute("SELECT product_name, amount, username, created_at FROM orders "
                                "ORDER BY id DESC LIMIT ?", (n,)).fetchall()
            if not rows:
                return jsonify({'success': True, 'message': '주문 없음'})
            msg = ' | '.join('%s %sP(%s)' % (r['product_name'], format(int(r['amount'] or 0), ','),
                                             r['username']) for r in rows)
            return jsonify({'success': True, 'message': '최근 %d건 · %s' % (len(rows), msg[:900])})

        if cmd == '재고':
            rows = conn.execute("SELECT p.name, COUNT(k.id) AS n FROM products p "
                                "LEFT JOIN keys k ON k.product_id=p.id AND k.used=0 "
                                "AND IFNULL(k.invalid,0)=0 GROUP BY p.id ORDER BY n DESC").fetchall()
            msg = ' | '.join('%s %d개' % (r['name'], r['n']) for r in rows) or '재고 없음'
            return jsonify({'success': True, 'message': msg[:900]})

        if cmd == '쿠폰':
            if len(args) < 2:
                return jsonify({'success': False, 'error': '사용법: /쿠폰 <코드> <금액> [최대사용]'})
            code = args[0].upper()[:24]
            try:
                amt = int(args[1].replace(',', ''))
                mx = int(args[2]) if len(args) > 2 else 0
            except Exception:
                return jsonify({'success': False, 'error': '금액 형식 오류'})
            try:
                conn.execute("INSERT INTO coupons (code, discount_amount, max_uses, used_count, active) "
                             "VALUES (?,?,?,0,1)", (code, amt, mx))
                conn.commit()
            except Exception as e:
                return jsonify({'success': False, 'error': '쿠폰 생성 실패: %s' % e})
            return jsonify({'success': True, 'message': '쿠폰 %s 생성 · %sP 할인' % (code, format(amt, ','))})

        if cmd in ('메시지', '쪽지'):
            if len(args) < 2:
                return jsonify({'success': False, 'error': '사용법: /메시지 <닉네임> <내용>'})
            row = _user(args[0])
            if not row:
                return jsonify({'success': False, 'error': '유저를 찾을 수 없습니다.'})
            body = ' '.join(args[1:])
            _push_to_users([_uid(row)], '관리자 메시지', body)
            return jsonify({'success': True, 'message': '%s 님에게 메시지 발송' % row['username']})

        if cmd == '티켓':
            try:
                n = conn.execute("SELECT COUNT(*) FROM support_tickets WHERE status='open'").fetchone()[0]
            except Exception:
                n = 0
            return jsonify({'success': True, 'message': '열린 문의 %s건 (/store/support)' % n})

        if cmd in ('도움말', 'help', '?'):
            return jsonify({'success': True,
                            'message': '포인트·차감·유저·주문·재고·쿠폰·메시지·티켓·밴·해제·공지·할인·상태·만료정리'})

        return jsonify({'success': False,
                        'error': '알 수 없는 명령: /%s (/도움말)' % cmd})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})
    finally:
        conn.close()


# ============ 쿠폰 관리 ============
@app.route('/api/coupons', methods=['GET'])
@login_required
def api_coupons():
    return jsonify({'success': True, 'coupons': db.coupon_list()})


@app.route('/api/coupons', methods=['POST'])
@login_required
def api_coupon_create():
    d = request.json or {}
    code = (d.get('code') or '').strip().upper()
    if not code or len(code) > 32:
        return jsonify({'success': False, 'error': '쿠폰 코드를 입력해 주세요.'}), 400
    try:
        db.coupon_create(
            code,
            discount_amount=int(d.get('discount_amount') or 0),
            discount_type=(d.get('discount_type') or 'amount'),
            percent=int(d.get('percent') or 0),
            max_uses=int(d.get('max_uses') or 0),
            expires_at=(d.get('expires_at') or ''),
            min_amount=int(d.get('min_amount') or 0),
            per_user=int(d.get('per_user') or 1))
        return jsonify({'success': True, 'code': code})
    except Exception as e:
        msg = '이미 존재하는 코드입니다.' if 'UNIQUE' in str(e).upper() else str(e)
        return jsonify({'success': False, 'error': msg}), 400


@app.route('/api/coupons/<int:cid>', methods=['DELETE'])
@login_required
def api_coupon_delete(cid):
    db.coupon_delete(cid)
    return jsonify({'success': True})


@app.route('/api/coupons/<int:cid>/toggle', methods=['POST'])
@login_required
def api_coupon_toggle(cid):
    db.coupon_toggle(cid)
    return jsonify({'success': True})


# ============ 유저 차단/조회 ============
@app.route('/api/users/<uid>/stats', methods=['GET'])
@login_required
def api_user_stats(uid):
    try:
        conn = db.get_conn()
        u = conn.execute("SELECT * FROM users WHERE user_id=?", (str(uid),)).fetchone()
        if not u:
            conn.close()
            return jsonify({'success': False, 'error': '유저를 찾을 수 없습니다.'}), 404
        u = dict(u)
        orders = conn.execute("SELECT COUNT(*) FROM orders WHERE user_id=?", (str(uid),)).fetchone()[0]
        spent = conn.execute("SELECT COALESCE(SUM(amount),0) FROM orders WHERE user_id=? "
                             "AND status IN ('completed','confirmed')", (str(uid),)).fetchone()[0]
        last = conn.execute("SELECT MAX(created_at) FROM orders WHERE user_id=?", (str(uid),)).fetchone()[0]
        conn.close()
        return jsonify({'success': True, 'user': u, 'orders': int(orders or 0),
                        'spent': int(spent or 0), 'last_order': last or ''})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# --- Settings ---
@app.route('/api/db/backup', methods=['POST'])
@login_required
def api_db_backup():
    """DB 수동 백업 (디스코드 백업 채널로 업로드) — 원할 때만 실행"""
    try:
        import db_persistence
        if not db_persistence.enabled():
            return jsonify({'success': False, 'error': 'DISCORD_TOKEN 또는 DB_BACKUP_CHANNEL_ID가 설정되지 않았습니다.'}), 400
        ok = db_persistence.backup_once(db.DB_PATH)
        if ok:
            return jsonify({'success': True, 'message': '백업 완료', 'channel': db_persistence._channel_id()})
        return jsonify({'success': False, 'error': '업로드 실패 (로그 확인: [DB-BACKUP])'}), 500
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/db/restore', methods=['POST'])
@login_required
def api_db_restore():
    """DB 수동 복원 (백업 채널의 최신 파일로 교체) — 주의: 현재 데이터 덮어씀"""
    try:
        import db_persistence
        if not db_persistence.enabled():
            return jsonify({'success': False, 'error': '백업 설정이 없습니다.'}), 400
        # 현재 DB 를 백업한 뒤 최신 백업으로 강제 복원
        db_persistence.backup_once(db.DB_PATH, force=True, reason='before-restore')
        ok = db_persistence.restore(db.DB_PATH, force=True)
        db.init_db()
        desc = db_persistence.describe(db.DB_PATH)
        return jsonify({
            'success': bool(ok),
            'message': ('복원 완료 · 주문 %d · 유저 %d' % (desc['orders'], desc['users']))
                       if ok else '복원할 백업이 없습니다.',
            'local': desc,
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/bg')
def serve_bg():
    """관리자 업로드 배경 이미지 (DB 저장 → 재배포에도 유지)"""
    try:
        asset = db.get_asset('bg')
        if not asset:
            abort(404)
        resp = send_file(io.BytesIO(asset['data']), mimetype=asset['mime'] or 'image/png',
                         max_age=3600)
        resp.headers['Cache-Control'] = 'public, max-age=3600'
        return resp
    except Exception:
        abort(404)


@app.route('/pimg/<int:pid>')
def serve_product_image(pid):
    """관리자가 업로드한 상품 이미지 (없으면 404 → 정적 파일로 폴백)"""
    try:
        asset = db.get_asset('prod_%d' % int(pid))
        if not asset:
            abort(404)
        resp = send_file(io.BytesIO(asset['data']), mimetype=asset['mime'] or 'image/png', max_age=3600)
        resp.headers['Cache-Control'] = 'public, max-age=3600'
        return resp
    except Exception:
        abort(404)


FONT_EXT = {'.ttf': 'font/ttf', '.otf': 'font/otf', '.woff': 'font/woff', '.woff2': 'font/woff2'}


def _font_list():
    try:
        raw = db.get_setting('custom_fonts', '') or ''
        import json as _json
        data = _json.loads(raw) if raw.strip().startswith('[') else []
        return [f for f in data if isinstance(f, dict) and f.get('slug')]
    except Exception:
        return []


def _font_save(lst):
    import json as _json
    db.set_setting('custom_fonts', _json.dumps(lst, ensure_ascii=False))


@app.route('/font/<slug>')
def serve_font(slug):
    import re as _re
    if not _re.match(r'^[a-z0-9_-]{1,40}$', slug or ''):
        abort(404)
    asset = db.get_asset('font_' + slug)
    if not asset:
        abort(404)
    resp = send_file(io.BytesIO(asset['data']), mimetype=asset['mime'] or 'font/ttf', max_age=86400)
    resp.headers['Cache-Control'] = 'public, max-age=86400'
    return resp


@app.route('/api/fonts', methods=['GET'])
@login_required
def api_font_list():
    return jsonify({'success': True, 'fonts': _font_list()})


@app.route('/api/fonts', methods=['POST'])
@login_required
def api_font_upload():
    import re as _re
    f = request.files.get('font')
    if not f or not f.filename:
        return jsonify({'success': False, 'error': '폰트 파일을 선택해 주세요.'}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in FONT_EXT:
        return jsonify({'success': False, 'error': 'ttf / otf / woff / woff2 만 지원합니다.'}), 400
    data = f.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        return jsonify({'success': False, 'error': '5MB 이하만 업로드할 수 있습니다.'}), 400
    name = (request.form.get('name') or os.path.splitext(f.filename)[0]).strip()[:40]
    slug = _re.sub(r'[^a-z0-9]+', '-', name.lower()) or 'font'
    slug = (slug[:28] + '-' + uuid.uuid4().hex[:4]).strip('-')
    try:
        db.set_asset('font_' + slug, data, FONT_EXT[ext])
        lst = _font_list()
        lst = [x for x in lst if x.get('slug') != slug]
        lst.append({'slug': slug, 'name': name or slug, 'family': 'apexfont_' + slug})
        _font_save(lst)
        return jsonify({'success': True, 'slug': slug, 'name': name})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/fonts/<slug>', methods=['DELETE'])
@login_required
def api_font_delete(slug):
    try:
        db.delete_asset('font_' + slug)
        _font_save([x for x in _font_list() if x.get('slug') != slug])
        if str(db.get_setting('thumb_font', '') or '') == 'custom:' + slug:
            db.set_setting('thumb_font', 'levelup')
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/product-image/<int:pid>', methods=['POST'])
@login_required
def api_product_image_upload(pid):
    """상품 이미지 업로드 (jpg/png/webp · 6MB)"""
    f = request.files.get('image')
    if not f or not f.filename:
        return jsonify({'success': False, 'error': '이미지 파일을 선택해 주세요.'}), 400
    data = f.read(6 * 1024 * 1024 + 1)
    if len(data) > 6 * 1024 * 1024:
        return jsonify({'success': False, 'error': '6MB 이하만 업로드할 수 있습니다.'}), 400
    head = data[:12]
    if head[:4] == b'\x89PNG':
        mime = 'image/png'
    elif head[:2] == b'\xff\xd8':
        mime = 'image/jpeg'
    elif head[:4] == b'RIFF' and data[8:12] == b'WEBP':
        mime = 'image/webp'
    else:
        return jsonify({'success': False, 'error': 'jpg/png/webp 파일만 지원합니다.'}), 400
    try:
        db.set_asset('prod_%d' % int(pid), data, mime)
        return jsonify({'success': True, 'mime': mime, 'size': len(data)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/product-image/<int:pid>', methods=['DELETE'])
@login_required
def api_product_image_reset(pid):
    """상품 이미지 초기화 (정적 이미지로 복귀)"""
    try:
        db.delete_asset('prod_%d' % int(pid))
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/bg', methods=['POST'])
@login_required
def api_bg_upload():
    """배경 이미지 업로드 (jpg/png/webp · 최대 6MB)"""
    f = request.files.get('image')
    if not f or not f.filename:
        return jsonify({'success': False, 'error': '이미지 파일을 선택해 주세요.'}), 400
    data = f.read(6 * 1024 * 1024 + 1)
    if len(data) > 6 * 1024 * 1024:
        return jsonify({'success': False, 'error': '6MB 이하 이미지만 업로드할 수 있습니다.'}), 400
    head = data[:12]
    if head[:4] == b'\x89PNG':
        mime = 'image/png'
    elif head[:2] == b'\xff\xd8':
        mime = 'image/jpeg'
    elif head[:4] == b'RIFF' and data[8:12] == b'WEBP':
        mime = 'image/webp'
    else:
        return jsonify({'success': False, 'error': 'jpg/png/webp 파일만 지원합니다.'}), 400
    try:
        db.set_asset('bg', data, mime)
        db.set_setting('bg_mode', 'custom')
        return jsonify({'success': True, 'mime': mime, 'size': len(data)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/bg', methods=['DELETE'])
@login_required
def api_bg_reset():
    """배경 이미지 초기화 (기본 배경으로 복귀)"""
    try:
        db.delete_asset('bg')
        db.set_setting('bg_mode', 'default')
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/db/status', methods=['GET'])
@login_required
def api_db_status():
    """DB 자동 백업/복원 상태 조회"""
    try:
        import db_persistence
        return jsonify({'success': True, **db_persistence.status(db.DB_PATH)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/settings', methods=['GET'])
@login_required
def api_get_settings():
    return jsonify(db.get_all_settings())

@app.route('/api/settings', methods=['POST'])
@login_required
def api_update_settings():
    data = request.json
    vending_keys = ('vending_title', 'vending_desc', 'vending_footer',
                    'vending_footer_channel_id', 'vending_color',
                    'vending_banner_url', 'use_categories')
    needs_refresh = False
    for key, value in data.items():
        db.set_setting(key, value)
        if key in vending_keys:
            needs_refresh = True

    # 자판기 관련 설정이 바뀌면 즉시 패널 갱신
    if needs_refresh and bot.is_ready():
        try:
            asyncio.run_coroutine_threadsafe(bot.refresh_vending_machines(force_edit=True), _bot_loop())
        except Exception as e:
            logger.error(f"Settings refresh error: {e}")

    return jsonify({'success': True})

# --- Admins ---
@app.route('/api/admins', methods=['GET'])
@login_required
def api_get_admins():
    return jsonify(db.get_admins())

@app.route('/api/admins', methods=['POST'])
@login_required
def api_add_admin():
    data = request.json
    user_id = data.get('user_id', '').strip()
    username = data.get('username', '').strip()
    if not user_id:
        return jsonify({'error': '유저 ID를 입력해주세요.'}), 400
    db.add_admin(user_id, username or user_id)
    return jsonify({'success': True})

@app.route('/api/admins/<user_id>', methods=['DELETE'])
@login_required
def api_remove_admin(user_id):
    db.remove_admin(user_id)
    return jsonify({'success': True})

# --- Users (Points) ---
@app.route('/api/users', methods=['GET'])
@login_required
def api_get_users():
    users = db.get_users()
    totals = db.get_user_purchase_totals()
    for u in users:
        u['transactions'] = db.get_user_transactions(u['user_id'], limit=5)
        u['total_purchase'] = totals.get(str(u['user_id']), 0)
        u['purchase_count'] = db.get_purchase_count(u['user_id'])
        try:
            _tier = db.get_user_tier(u['user_id']) or {}
            u['tier_name'] = _tier.get('name', '') or ''
            u['tier_rate'] = _tier.get('discount', _tier.get('discount_rate', 0)) or 0
        except Exception:
            u['tier_name'] = ''
            u['tier_rate'] = 0
    users.sort(key=lambda x: x.get('total_purchase', 0), reverse=True)
    return jsonify(users)


@app.route('/api/insights', methods=['GET'])
@login_required
def api_insights():
    """관리자 인사이트 (매출/재구매/이탈/인기/재고/시간대)"""
    try:
        return jsonify({'success': True, 'insights': db.get_insights()})
    except Exception as e:
        logger.error(f"[인사이트] 실패: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/export/<kind>', methods=['GET'])
@login_required
def api_export_csv(kind):
    """CSV 내보내기 (orders/users/charges/keys/coupons)"""
    import csv as _csv
    from datetime import datetime as _dt
    cols, rows = db.export_table(kind)
    if cols is None:
        return jsonify({'success': False, 'error': '지원하지 않는 형식'}), 400
    buf = io.StringIO()
    w = _csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([r.get(c, '') for c in cols])
    data = ('\ufeff' + buf.getvalue()).encode('utf-8')
    fname = f"apex_{kind}_{_kst_now().strftime('%Y%m%d_%H%M')}.csv"
    logger.info(f"[CSV] {kind} {len(rows)}행 내보내기")
    return send_file(io.BytesIO(data), mimetype='text/csv',
                     as_attachment=True, download_name=fname)


@app.route('/api/search', methods=['GET'])
@login_required
def api_search():
    """통합 빠른검색 (유저 / 상품 / 주문)"""
    q = (request.args.get('q') or '').strip()
    out = {'users': [], 'products': [], 'orders': []}
    if len(q) < 1:
        return jsonify(out)
    like = f"%{q}%"
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT user_id, username, balance FROM users "
                  "WHERE username LIKE ? OR user_id LIKE ? ORDER BY balance DESC LIMIT 8", (like, like))
        out['users'] = [dict(r) for r in c.fetchall()]
        c.execute("SELECT id, name, price, active FROM products WHERE name LIKE ? LIMIT 8", (like,))
        out['products'] = [dict(r) for r in c.fetchall()]
        c.execute("SELECT id, username, product_name, amount, status, created_at FROM orders "
                  "WHERE product_name LIKE ? OR username LIKE ? OR CAST(id AS TEXT) = ? "
                  "ORDER BY id DESC LIMIT 8", (like, like, q))
        out['orders'] = [dict(r) for r in c.fetchall()]
        conn.close()
    except Exception as e:
        logger.warning(f"[검색] 실패: {e}")
    return jsonify(out)


@app.route('/api/audit-log', methods=['GET'])
@login_required
def api_audit_log():
    try:
        return jsonify({'success': True, 'logs': db.get_audit_logs(int(request.args.get('limit', 100)))})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/charges/bulk', methods=['POST'])
@login_required
def api_charges_bulk():
    """충전 요청 일괄 승인/거절 {ids:[..], approve:true}"""
    try:
        data = request.get_json(silent=True) or {}
        ids = data.get('ids') or []
        approve = bool(data.get('approve', True))
        if not ids:
            return jsonify({'success': False, 'error': '선택된 요청이 없습니다.'}), 400
        actor = session.get('username') or session.get('user') or 'admin'
        ok, fail = db.approve_charge_requests(ids, approve=approve, actor=actor)
        return jsonify({'success': True, 'approved': ok, 'failed': fail,
                        'message': f"{'승인' if approve else '거절'} {ok}건 · 실패 {fail}건"})
    except Exception as e:
        logger.error(f"[충전 일괄] 실패: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/summary/today', methods=['GET'])
@login_required
def api_summary_today():
    try:
        return jsonify({'success': True, 'summary': db.get_today_summary()})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/stats/offset', methods=['POST'])
@login_required
def api_stats_offset():
    """통계 표시 보정 (관리자 화면 표기 전용 · 실제 데이터 불변)"""
    try:
        data = request.get_json(silent=True) or {}
        o = max(0, int(str(data.get('orders', 0) or 0).strip() or 0))
        u = max(0, int(str(data.get('users', 0) or 0).strip() or 0))
    except Exception:
        return jsonify({'success': False, 'error': '숫자만 입력해주세요.'}), 400
    try:
        db.set_setting('stats_offset_orders', str(o))
        db.set_setting('stats_offset_users', str(u))
        db.log_action(session.get('username', 'admin'), '통계 표시 보정',
                      f"orders+{o} users+{u}")
        return jsonify({'success': True, 'orders': o, 'users': u})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/deliveries', methods=['GET'])
@login_required
def api_deliveries():
    """발급된 전달 페이지 목록 (주소/PIN/구매자/상품/금액)"""
    try:
        q = (request.args.get('q') or '').strip()
        base = (db.get_setting('dashboard_url', '') or '').strip().rstrip('/')
        rows = db.list_deliveries(int(request.args.get('limit', 300)), q)
        for r in rows:
            r['url'] = f"{base}/p/{r.get('token')}" if base else f"/p/{r.get('token')}"
            r['created_kst'] = _kst_now().strftime('%Y-%m-%d %H:%M') if not r.get('created_at') else None
            r.pop('created_kst', None)
            try:
                from datetime import datetime as _d, timedelta as _t
                dt = _d.strptime(str(r.get('created_at'))[:19], '%Y-%m-%d %H:%M:%S')
                r['created_kst'] = (dt + _t(hours=9)).strftime('%Y-%m-%d %H:%M')
            except Exception:
                r['created_kst'] = str(r.get('created_at') or '')[:16]
        return jsonify({'success': True, 'deliveries': rows,
                        'locked': str(db.get_setting('delivery_locked', '0')) in ('1', 'true'),
                        'lock_message': db.get_setting('delivery_lock_message', ''),
                        'master_set': bool(str(db.get_setting('delivery_master_pin', '') or '').strip())})
    except Exception as e:
        logger.error(f"[전달목록] 실패: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/delivery/config', methods=['POST'])
@login_required
def api_delivery_config():
    """사이트 잠금 on/off + 잠금 안내문구"""
    try:
        data = request.get_json(silent=True) or {}
        if 'locked' in data:
            db.set_setting('delivery_locked', '1' if data.get('locked') else '0')
        if 'message' in data:
            db.set_setting('delivery_lock_message', str(data.get('message') or '')[:300])
        db.log_action(session.get('username', 'admin'), '전달 사이트 설정 변경',
                      f"locked={db.get_setting('delivery_locked')}")
        return jsonify({'success': True, 'locked': str(db.get_setting('delivery_locked', '0')),
                        'message': db.get_setting('delivery_lock_message', '')})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/delivery/master-pin', methods=['POST'])
@login_required
def api_delivery_master_pin():
    """마스터 PIN 설정/해제 (6자리)"""
    try:
        data = request.get_json(silent=True) or {}
        pin = str(data.get('pin') or '').strip()
        if pin == '':
            db.set_setting('delivery_master_pin', '')
            db.log_action(session.get('username', 'admin'), '마스터 PIN 해제', '')
            return jsonify({'success': True, 'master_set': False, 'message': '마스터 PIN을 해제했습니다.'})
        if not (pin.isdigit() and len(pin) == 6):
            return jsonify({'success': False, 'error': '6자리 숫자로 입력해주세요.'}), 400
        db.set_setting('delivery_master_pin', pin)
        db.log_action(session.get('username', 'admin'), '마스터 PIN 설정', '******')
        return jsonify({'success': True, 'master_set': True, 'message': '마스터 PIN이 설정되었습니다.'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/deliveries/delete', methods=['POST'])
@login_required
def api_delivery_delete():
    """전달 링크 회수(삭제)"""
    try:
        data = request.get_json(silent=True) or {}
        token = str(data.get('token') or '').strip()
        if not token:
            return jsonify({'success': False, 'error': 'token 누락'}), 400
        ok = db.delete_delivery(token)
        db.log_action(session.get('username', 'admin'), '전달 링크 회수', token[:12])
        return jsonify({'success': bool(ok)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/notify/charge-test', methods=['POST'])
@login_required
def api_charge_notify_test():
    """입금로그 채널로 충전 완료 카드 테스트 전송 + 진단 정보"""
    try:
        cid = (db.get_setting('deposit_log_channel_id', '') or '').strip()
        token = _discord_headers().get('Authorization', '')[4:].strip()
        diag = {
            'deposit_log_channel_id': cid,
            'token_present': bool(token),
            'token_len': len(token),
            'bot_ready': bool(bot.is_ready()),
            'bot_loop': _bot_loop() is not None,
        }
        if not cid.isdigit():
            return jsonify({'success': False, 'message': 'deposit_log_channel_id 미설정', 'diag': diag}), 400

        # 채널 접근/권한 진단 (봇 기준)
        try:
            _loop = _bot_loop()
            if _loop is not None:
                async def _probe():
                    try:
                        ch = bot.get_channel(int(cid)) or await bot.fetch_channel(int(cid))
                    except Exception as ex:
                        return {'error': str(ex)}
                    me = getattr(getattr(ch, 'guild', None), 'me', None)
                    perms = ch.permissions_for(me) if me else None
                    return {
                        'name': getattr(ch, 'name', None),
                        'type': str(getattr(ch, 'type', '')),
                        'guild': getattr(getattr(ch, 'guild', None), 'name', None),
                        'view_channel': bool(perms.view_channel) if perms else None,
                        'send_messages': bool(perms.send_messages) if perms else None,
                        'embed_links': bool(perms.embed_links) if perms else None,
                        'attach_files': bool(perms.attach_files) if perms else None,
                    }
                diag['channel'] = asyncio.run_coroutine_threadsafe(_probe(), _loop).result(timeout=15)
            else:
                diag['channel'] = {'error': 'bot loop 없음 (봇 미기동)'}
        except Exception as ex:
            diag['channel'] = {'probe_error': str(ex)}
        try:
            diag['recent_webhook_logs'] = list(_webhook_log)[:5]
        except Exception:
            pass

        png = _charge_card_png(1000, 'TEST', 0, '테스트', topup_id=0)
        diag['image_bytes'] = len(png) if png else 0
        embed = {
            'title': '충전 완료 (테스트)',
            'description': '테스트 알림입니다. 실제 결제와 무관합니다.',
            'color': brand_color('success'),
            'fields': [
                {'name': '▸ 채널', 'value': f'`{cid}`', 'inline': True},
                {'name': '▸ 이미지', 'value': f"{diag['image_bytes']:,} bytes", 'inline': True},
            ],
            'footer': {'text': 'APEX VENDING · 테스트'},
        }
        if png:
            embed['image'] = {'url': 'attachment://charge-complete.png'}
        ok = send_channel_with_file(cid, png, embed_dict=embed, filename='charge-complete.png')
        return jsonify({'success': bool(ok),
                        'message': '전송 성공' if ok else '전송 실패 (Render 로그의 [알림채널] 확인)',
                        'diag': diag})
    except Exception as e:
        logger.error(f"[알림테스트] 실패: {e}")
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/api/keys/purge', methods=['POST'])
@login_required
def api_purge_keys():
    """만료·사용·무효 쿠키 일괄 삭제"""
    try:
        total, detail = db.purge_dead_keys()
        return jsonify({'success': True,
                        'message': f"삭제 완료: 사용 {detail['used']} · 무효 {detail['invalid']} "
                                   f"(총 {total}개) · 남은 재고 {detail.get('remain', 0)}개",
                        'detail': detail})
    except Exception as e:
        logger.error(f"[PURGE] 실패: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/users/<user_id>/points', methods=['POST'])
@login_required
def api_give_points(user_id):
    data = request.json
    amount = data.get('amount', 0)
    username = data.get('username', '')
    if amount <= 0:
        return jsonify({'error': '금액을 확인해주세요.'}), 400
    new_balance = db.add_balance(user_id, username, amount, 'admin_add', '대시보드에서 포인트 지급')
    return jsonify({'success': True, 'balance': new_balance})

@app.route('/api/users/<user_id>/points/deduct', methods=['POST'])
@login_required
def api_deduct_points(user_id):
    data = request.json
    amount = data.get('amount', 0)
    if amount <= 0:
        return jsonify({'error': '금액을 확인해주세요.'}), 400
    success = db.deduct_balance(user_id, amount, 'admin_remove', '대시보드에서 포인트 차감')
    if not success:
        return jsonify({'error': '잔액 부족'}), 400
    new_balance = db.get_balance(user_id)
    return jsonify({'success': True, 'balance': new_balance})

# --- 세션/시크릿 키 고정 (재배포·프로세스 재시작에도 관리자 로그인 유지) ---
def _bootstrap_secret_key():
    try:
        import os as _os
        import secrets as _secrets
        from datetime import timedelta as _td
        key = (_os.getenv('SECRET_KEY') or _os.getenv('FLASK_SECRET_KEY') or '').strip()
        if not key:
            try:
                key = str(db.get_setting('web_secret_key', '') or '').strip()
            except Exception:
                key = ''
        if not key or len(key) < 24:
            key = _secrets.token_urlsafe(48)
            try:
                db.set_setting('web_secret_key', key)
            except Exception:
                pass
        app.secret_key = key
        app.config['SECRET_KEY'] = key
        app.config['PERMANENT_SESSION_LIFETIME'] = _td(days=30)
        app.config['SESSION_REFRESH_EACH_REQUEST'] = True
        app.config['SESSION_COOKIE_HTTPONLY'] = True
        app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    except Exception as _e:
        logger.warning(f"[SESSION] 시크릿 키 고정 실패: {_e}")

try:
    _bootstrap_secret_key()
except Exception:
    pass

# --- Users: 차단 / 선공개 알림 ---
def _ensure_ban_schema():
    """users 테이블에 차단 관련 컬럼 보장 (멱등)"""
    try:
        conn = db.get_conn()
        cols = [r[1] for r in conn.execute('PRAGMA table_info(users)')]
        for col, ddl in (('banned', "ALTER TABLE users ADD COLUMN banned INTEGER DEFAULT 0"),
                         ('ban_reason', "ALTER TABLE users ADD COLUMN ban_reason TEXT DEFAULT ''"),
                         ('banned_until', "ALTER TABLE users ADD COLUMN banned_until TEXT DEFAULT ''")):
            if col not in cols:
                conn.execute(ddl)
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"[BAN] 스키마 확인 실패: {e}")

def _dm_embed(user_id, embed):
    """봇 토큰으로 유저 DM 전송 (성공 여부 반환)"""
    try:
        import os
        import requests
        token = ''
        for k in ('DISCORD_TOKEN', 'DISCORD_BOT_TOKEN', 'BOT_TOKEN'):
            if (os.getenv(k) or '').strip():
                token = os.getenv(k).strip()
                break
        if not token:
            token = str(db.get_setting('discord_token', '') or '').strip()
        if not token or not str(user_id).isdigit():
            return False
        r = requests.post(f'https://discord.com/api/v10/users/{user_id}/channels',
                          headers={'Authorization': f'Bot {token}'}, timeout=15)
        if r.status_code != 200:
            return False
        cid = r.json().get('id')
        if not cid:
            return False
        r2 = requests.post(f'https://discord.com/api/v10/channels/{cid}/messages',
                           headers={'Authorization': f'Bot {token}',
                                    'Content-Type': 'application/json'},
                           json={'embeds': [embed]}, timeout=15)
        return r2.status_code in (200, 201)
    except Exception as e:
        logger.warning(f"[DM] 실패 {user_id}: {e}")
        return False

@app.route('/api/users/<user_id>/ban', methods=['POST'])
@login_required
def api_ban_user(user_id):
    """유저 차단 (days=0 → 영구)"""
    _ensure_ban_schema()
    data = request.json or {}
    reason = str(data.get('reason') or '').strip()[:200]
    try:
        days = int(data.get('days') or 0)
    except (TypeError, ValueError):
        days = 0
    until = ''
    if days > 0:
        from datetime import datetime, timedelta
        until = (datetime.utcnow() + timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    try:
        conn = db.get_conn()
        conn.execute("UPDATE users SET banned = 1, ban_reason = ?, banned_until = ? WHERE user_id = ?",
                     (reason, until, str(user_id)))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[BAN] 실패: {e}")
        return jsonify({'error': str(e)}), 500
    return jsonify({'success': True, 'banned': True, 'until': until or '영구',
                    'message': f"{user_id} 차단 완료 ({'영구' if not until else until + ' 까지'})"})

@app.route('/api/users/<user_id>/ban', methods=['DELETE'])
@login_required
def api_unban_user(user_id):
    _ensure_ban_schema()
    try:
        conn = db.get_conn()
        conn.execute("UPDATE users SET banned = 0, ban_reason = '', banned_until = '' WHERE user_id = ?",
                     (str(user_id),))
        conn.commit()
        conn.close()
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return jsonify({'success': True, 'message': f"{user_id} 차단 해제"})

@app.route('/api/banned-users', methods=['GET'])
@login_required
def api_banned_users():
    _ensure_ban_schema()
    rows = []
    try:
        conn = db.get_conn()
        for r in conn.execute("SELECT user_id, username, balance, ban_reason, banned_until "
                              "FROM users WHERE COALESCE(banned,0) = 1 ORDER BY user_id LIMIT 200"):
            rows.append({'user_id': r[0], 'username': r[1], 'balance': r[2],
                         'reason': r[3] or '', 'until': r[4] or ''})
        conn.close()
    except Exception as e:
        logger.warning(f"[BAN] 목록 조회 실패: {e}")
    return jsonify({'users': rows, 'count': len(rows)})

@app.route('/api/notify/early-access', methods=['POST'])
@login_required
def api_notify_early_access():
    """신상품 선공개 알림 — 지정 등급 이상 유저에게 DM 발송"""
    _ensure_ban_schema()
    data = request.json or {}
    try:
        pid = int(data.get('product_id') or 0)
    except (TypeError, ValueError):
        return jsonify({'error': '상품 ID가 필요합니다.'}), 400
    try:
        min_tier = int(data.get('min_tier') or 4)
    except (TypeError, ValueError):
        min_tier = 4
    min_tier = max(1, min(5, min_tier))
    conn = db.get_conn()
    row = conn.execute("SELECT id, name, price FROM products WHERE id = ?", (pid,)).fetchone()
    if not row:
        conn.close()
        return jsonify({'error': '상품을 찾을 수 없습니다.'}), 404
    name, price = row[1], int(row[2] or 0)
    threshold, tier_name = 0, f'{min_tier}단계'
    for t in db.get_tier_config():
        if t['tier'] == min_tier:
            threshold = int(t['amount'])
            tier_name = t['name']
    targets = []
    try:
        for r in conn.execute("SELECT user_id FROM users WHERE COALESCE(banned,0) = 0"):
            uid = str(r[0])
            try:
                if threshold > 0 and int(db.get_purchase_total(uid)) >= threshold:
                    targets.append(uid)
            except Exception:
                continue
    except Exception as e:
        logger.warning(f"[EARLY] 대상 조회 실패: {e}")
    conn.close()
    targets = targets[:60]
    sent = 0
    for uid in targets:
        if _dm_embed(uid, {
            'title': '✨ 신상품 선공개',
            'description': f"**{name}**\n가격: `{price:,}P`\n\n{tier_name} 등급 회원님께 먼저 공개합니다.",
            'color': 0x8B5CF6,
            'footer': {'text': 'APEX 로블쿠키 · 선공개 알림'},
        }):
            sent += 1
        import time
        time.sleep(0.35)
    try:
        db.log_action('early_access', {'product': name, 'min_tier': min_tier,
                                       'targets': len(targets), 'sent': sent})
    except Exception:
        pass
    return jsonify({'success': True, 'targets': len(targets), 'sent': sent,
                    'message': f"선공개 알림 발송: {sent}/{len(targets)}명"})

# --- 세션 유지 (새로고침/재방문 시 로그아웃 방지) ---
@app.before_request
def _keep_session_alive():
    try:
        for k in ('store_uid', 'admin_logged_in', 'admin_authed', 'logged_in', 'discord_id'):
            if session.get(k):
                session.permanent = True
                break
    except Exception:
        pass

# --- 관리자 후기 작성 (구매로그 미기록) ---
@app.route('/api/reviews/create', methods=['POST'])
@login_required
def api_create_review():
    data = request.json or {}
    try:
        rating = int(data.get('rating') or 5)
    except (TypeError, ValueError):
        rating = 5
    rating = max(1, min(5, rating))
    username = str(data.get('username') or '구매자').strip()[:24] or '구매자'
    product = str(data.get('product') or '').strip()[:60]
    content = str(data.get('content') or '').strip()
    if len(content) < 5:
        return jsonify({'error': '후기 내용을 5자 이상 입력하세요.'}), 400
    try:
        conn = db.get_conn()
        conn.execute("""CREATE TABLE IF NOT EXISTS store_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT DEFAULT '',
            username TEXT DEFAULT '',
            product_name TEXT DEFAULT '',
            rating INTEGER DEFAULT 5,
            content TEXT DEFAULT '',
            image BLOB,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        cols = [r[1] for r in conn.execute('PRAGMA table_info(store_reviews)')]
        fields = ['username', 'product_name', 'rating', 'content']
        vals = [username, product, rating, content]
        if 'user_id' in cols:
            fields.append('user_id')
            vals.append(str(data.get('user_id') or 'admin'))
        if 'is_hidden' in cols:
            fields.append('is_hidden')
            vals.append(0)
        conn.execute("INSERT INTO store_reviews (" + ','.join(fields) + ") VALUES ("
                     + ','.join(['?'] * len(fields)) + ")", vals)
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"[REVIEW] 작성 실패: {e}")
        return jsonify({'error': str(e)}), 500
    return jsonify({'success': True, 'message': f"후기 등록 완료 · {username} / ★{rating}"})

# --- Coupons (쿠폰/할인 이벤트) ---
@app.route('/api/coupons', methods=['GET'])
@login_required
def api_get_coupons():
    return jsonify(db.get_coupons())

@app.route('/api/coupons', methods=['POST'])
@login_required
def api_create_coupon():
    data = request.json
    code = data.get('code', '').strip()
    discount_amount = data.get('discount_amount', 0)
    max_uses = data.get('max_uses', 0)
    if not code:
        return jsonify({'error': '쿠폰 코드를 입력해주세요.'}), 400
    try:
        discount_amount = int(discount_amount)
        max_uses = int(max_uses)
    except (TypeError, ValueError):
        return jsonify({'error': '할인 금액과 사용 횟수는 숫자로 입력해주세요.'}), 400
    if discount_amount <= 0:
        return jsonify({'error': '할인 금액은 0보다 커야 합니다.'}), 400
    if max_uses < 0:
        return jsonify({'error': '최대 사용 횟수는 0 이상이어야 합니다.'}), 400
    cid = db.create_coupon(code, discount_amount, max_uses)
    if cid == -1:
        return jsonify({'error': '이미 존재하는 쿠폰 코드입니다.'}), 400
    return jsonify({'success': True, 'id': cid})

@app.route('/api/coupons/<int:cid>', methods=['DELETE'])
@login_required
def api_delete_coupon(cid):
    db.delete_coupon(cid)
    return jsonify({'success': True})

@app.route('/api/coupons/<int:cid>/toggle', methods=['POST'])
@login_required
def api_toggle_coupon(cid):
    db.toggle_coupon(cid)
    coupon = db.get_coupon(cid)
    return jsonify({'success': True, 'active': coupon['active'] if coupon else 0})

# ============ 입금 웹훅 (Pushbullet 없이 폰 앱이 은행 알림을 직접 전송) ============

# ---- 웹훅 진단 로그 (대시보드 표시용 최근 50건 링버퍼) ----
import collections
_webhook_log_lock = threading.Lock()
_webhook_log = collections.deque(maxlen=50)

# 디코 입금 로그 채널로 미러링할 레벨 (recv 포함 → 어떤 알림이 왔는지 채널에서 바로 확인 가능)
_DISCORD_MIRROR_LEVELS = {'recv', 'deposit', 'match', 'warn', 'error'}
# 지연 초기화: 모듈 import 시점에 bot 을 불러오지 않도록 dict 를 나중에 채운다
_DISCORD_MIRROR_META = {}

def _mirror_meta():
    if not _DISCORD_MIRROR_META:
        _DISCORD_MIRROR_META.update({
            'recv': ('입금 알림 수신', brand_color('info')),
            'deposit': ('입금 감지', brand_color('info')),
            'match': ('자동 충전 성공', brand_color('success')),
            'warn': ('입금 처리 주의', brand_color('warn')),
            'error': ('입금 처리 오류', brand_color('error')),
        })
    return _DISCORD_MIRROR_META

def _record_webhook_log(level, message):
    """웹훅 수신/파싱/매칭 결과를 링버퍼에 기록 (대시보드 진단용)

    중요 레벨은 설정된 디코 입금 로그 채널('deposit_log_channel_id')로도 자동 미러링된다.
    봇이 아직 준비되지 않았으면 이유를 남겨 원인 추적이 가능하게 한다.
    """
    try:
        with _webhook_log_lock:
            _webhook_log.appendleft({
                'time': _kst_now().strftime('%m-%d %H:%M:%S'),
                'level': str(level),
                'message': str(message)[:300],
            })
    except Exception:
        pass

    # 디코 입금 로그 채널 미러링
    try:
        if level not in _DISCORD_MIRROR_LEVELS:
            return
        channel_id = (db.get_setting('deposit_log_channel_id', '') or '').strip()
        if not channel_id:
            logger.warning("[입금로그] deposit_log_channel_id 미설정 → 대시보드 설정에서 '입금 로그 채널 ID'를 저장하세요.")
            return
        if not bot.is_ready():
            logger.warning(f"[입금로그] 봇 미접속 상태라 전송 보류: {str(message)[:80]}")
            return
        title, color = _mirror_meta().get(level, ('입금 로그', brand_color('info')))
        _cid = (db.get_setting('deposit_log_channel_id', '') or '').strip()
        if _cid.isdigit():
            _e = {
                'title': title,
                'description': str(message)[:1000],
                'color': color,
                'timestamp': datetime.utcnow().isoformat() + 'Z',
                'footer': {'text': 'APEX VENDING · 입금 로그'},
            }
            _ok = send_channel_with_file(_cid, None, embed_dict=_e)
            logger.info(f"[입금로그] 미러링({_cid}) sent={_ok}")
        else:
            logger.warning("[입금로그] deposit_log_channel_id 미설정")
    except Exception as e:
        logger.warning(f"[입금로그] 채널 전송 실패: {e}")

# 충전 요청 유효 시간 기본값 (분) - 설정키: charge_expire_minutes
DEFAULT_CHARGE_EXPIRE_MINUTES = 30

# Tasker 변수 패턴 (이 형식이 그대로 오면 변수 치환이 안 된 것)
_TASKER_VAR_RE = re.compile(r'%[A-Za-z0-9_]+')

def _detect_unresolved_tasker_vars(title, body):
    """'%ntitle', '%ntext', '%evtprm1'처럼 Tasker 변수가 치환되지 않고 그대로 도착했는지 감지"""
    found = []
    for part in (title, body):
        if not part:
            continue
        for m in _TASKER_VAR_RE.finditer(part):
            v = m.group(0)
            if v not in found:
                found.append(v)
    return found

def _get_charge_expire_minutes():
    """충전 요청 유효 시간(분) 조회. 대시보드 설정에서 변경 가능 (1~1440분)"""
    try:
        val = int(str(db.get_setting('charge_expire_minutes', '')).strip() or DEFAULT_CHARGE_EXPIRE_MINUTES)
    except (TypeError, ValueError):
        val = DEFAULT_CHARGE_EXPIRE_MINUTES
    return max(1, min(val, 1440))

DEPOSIT_WEBHOOK_SETTING_KEY = 'deposit_webhook_key'

def _get_or_create_webhook_key():
    """입금 웹훅 인증 키 조회.

    우선순위: 환경변수(DEPOSIT_WEBHOOK_KEY) > DB 저장값 > 자동 생성.
    환경변수를 지정하면 DB 값과 무관하게 항상 그 키를 사용한다.
    """
    env_key = os.environ.get('DEPOSIT_WEBHOOK_KEY', '').strip()
    if env_key:
        # 환경변수가 있으면 그 값과 DB를 동기화 (Render 재배포 후에도 안전)
        if db.get_setting(DEPOSIT_WEBHOOK_SETTING_KEY, '') != env_key:
            db.set_setting(DEPOSIT_WEBHOOK_SETTING_KEY, env_key)
        return env_key

    saved = db.get_setting(DEPOSIT_WEBHOOK_SETTING_KEY, '')
    if saved:
        return saved

    new_key = secrets.token_hex(16)
    db.set_setting(DEPOSIT_WEBHOOK_SETTING_KEY, new_key)
    logger.info(f"[WEBHOOK] 입금 웹훅 인증 키 자동 생성됨: {new_key}")
    return new_key

@app.route('/api/deposit-webhook', methods=['GET', 'POST'])
def api_deposit_webhook():
    """폰의 Tasker/MacroDroid가 토스 은행 알림을 직접 POST하는 엔드포인트.

    Body(JSON): {"title": "...", "body": "...", "package": "..."}
    인증: ?key=... 또는 헤더 X-Webhook-Key (대시보드 설정의 웹훅 URL과 일치해야 함)
    처리는 toss_deposit.py (토스 전용 파서) → handle_deposit (자동 충전 매칭) 순서.
    """
    if request.method == 'GET':
        # 폰 앱에서 연결 테스트용
        key = request.args.get('key') or request.headers.get('X-Webhook-Key', '')
        if key != _get_or_create_webhook_key():
            return jsonify({'success': False, 'error': 'invalid key'}), 403
        return jsonify({'success': True, 'message': '입금 웹훅 연결 정상! 이 URL과 키를 MacroDroid에 설정하세요.'})

    key = request.args.get('key') or request.headers.get('X-Webhook-Key', '')
    if key != _get_or_create_webhook_key():
        logger.warning(f"[WEBHOOK] 인증 실패한 입금 웹훅 호출 차단 (IP: {request.remote_addr})")
        _record_webhook_log('error', "인증 실패(키 불일치)! Tasker/MacroDroid에 저장된 URL이 오래되었습니다. 대시보드 설정의 웹훅 URL을 다시 복사해 넣으세요.")
        return jsonify({'success': False, 'error': 'invalid key'}), 403

    # JSON(form/query도 허용) 파싱 (Content-Type 헤더 없이 보내도 강제로 JSON 파싱 - Tasker 설정 단순화)
    data = request.get_json(silent=True, force=True) or {}
    title = str(data.get('title') or data.get('titleText')
                or request.form.get('title') or request.args.get('title') or '')
    body = str(data.get('body') or data.get('text') or data.get('message') or data.get('content')
               or request.form.get('body') or request.form.get('text') or request.form.get('message')
               or request.args.get('body') or request.args.get('text') or request.args.get('message') or '')
    package = str(data.get('package') or data.get('package_name') or data.get('app') or data.get('pkg')
                  or request.form.get('package') or request.args.get('package') or '')

    # JSON이 아니라 raw 텍스트로 보내는 경우도 허용
    if not body and not title:
        body = request.get_data(as_text=True) or ''
    if not body and not title:
        return jsonify({'success': False, 'error': 'empty notification'}), 400

    logger.info(f"[WEBHOOK] 폰 알림 수신: pkg={package}, title={title[:60]}, body={body[:80]}")
    _record_webhook_log('recv', f"수신: pkg={package or '없음'} | {title[:40]} | {body[:70]}")

    # Tasker 변수가 치환되지 않고 그대로 도착한 경우 → 즉시 안내 (가장 흔한 원인)
    unresolved = _detect_unresolved_tasker_vars(title, body)
    if unresolved:
        msg = ("Tasker 변수가 그대로 전송됨: " + ", ".join(unresolved) +
               " → 알림 내용이 아니라 변수 이름만 도착했습니다. "
               "Tasker의 Notification 프로필 진입 변수는 %evtprm1(제목)/%evtprm2(내용)/%evtprm3(앱)을 사용하세요 (%ntitle/%ntext는 쓰지 마세요).")
        _record_webhook_log('error', msg)
        logger.warning(msg)
        return jsonify({'success': False, 'error': 'tasker_var_not_substituted',
                        'vars': unresolved, 'message': msg}), 200

    try:
        handled, depositor, amount = toss_monitor.process(title, body)
    except Exception as e:
        logger.error(f"[WEBHOOK] 입금 처리 오류: {e}")
        _record_webhook_log('error', f"처리 중 오류: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500
    if handled:
        return jsonify({'success': True, 'deposit_detected': True,
                        'depositor': depositor, 'amount': amount})
    _record_webhook_log('warn', "알림을 받았지만 입금으로 인식하지 못했습니다. (대시보드 '입금 로그' 탭의 웹훅 테스트로 확인)")
    return jsonify({'success': True, 'deposit_detected': False})


@app.route('/api/deposit-webhook/test', methods=['POST'])
@login_required
def api_test_deposit_webhook():
    """웹훅 파서 + 대기 충전요청 매칭 시뮬레이션 (포인트 지급 없음 - 진단 전용)"""
    data = request.get_json(silent=True, force=True) or {}
    title = str(data.get('title') or '').strip()
    body = str(data.get('body') or '').strip()
    package = str(data.get('package') or '').strip()
    if not title and not body:
        return jsonify({'success': False, 'message': '제목 또는 내용을 입력해주세요.'}), 400

    # 테스트 입력에 Tasker 변수가 그대로 오면 안내
    unresolved = _detect_unresolved_tasker_vars(title, body)
    if unresolved:
        return jsonify({'success': False, 'message': (
            "입력값에 Tasker 변수(" + ", ".join(unresolved) +
            ")가 그대로 있습니다. 실제 토스 알림 문구를 입력해주세요. "
            "(변수 문제가 아니라 '알림 내용'으로 테스트해야 합니다)"
        )}), 200

    try:
        parsed = toss_monitor.test_parse(title, body)
    except Exception as e:
        return jsonify({'success': False, 'message': f'파싱 중 오류: {e}'}), 500

    expire_minutes = _get_charge_expire_minutes()
    result = {
        'parsed': parsed,
        'expire_minutes': expire_minutes,
        'pending_count': 0,
        'matched': None,
        'match_hint': '',
    }

    # 만료되지 않은 대기 요청만 대상
    from datetime import timedelta as _td
    now = datetime.utcnow()
    active = []
    for charge in db.get_pending_charge_requests():
        try:
            created_at = datetime.strptime(charge['created_at'], '%Y-%m-%d %H:%M:%S')
            if now - created_at > _td(minutes=expire_minutes):
                continue
        except Exception:
            pass
        active.append(charge)
    result['pending_count'] = len(active)

    if parsed.get('parsed_ok'):
        amount = parsed['amount']
        depositor = (parsed.get('depositor') or '').lower().strip()
        text_lower = parsed.get('text', '').lower()
        for charge in active:
            if charge['amount'] != amount:
                continue
            req_name = charge['depositor_name'].lower().strip()
            req_clean = re.sub(r'[\d,]+원?', '', req_name)
            req_clean = re.sub(r'입금|충전|계좌|이체|송금', '', req_clean).strip()
            if (depositor and depositor == req_name) or req_name in text_lower or (req_clean and req_clean in text_lower):
                result['matched'] = {
                    'request_id': charge['id'],
                    'username': charge['username'],
                    'depositor_name': charge['depositor_name'],
                    'amount': charge['amount'],
                }
                break
        if result['matched']:
            result['match_hint'] = f"실제 입금이라면 요청 #{result['matched']['request_id']}({result['matched']['username']})에 자동 충전됩니다."
        elif not active:
            result['match_hint'] = "유효한 대기 충전 요청이 없습니다. 유저가 먼저 '충전 신청'을 해야 자동 충전이 됩니다."
        else:
            result['match_hint'] = "금액+입금자명이 둘 다 일치하는 대기 요청이 없습니다. 충전 신청 금액과 입금자명이 알림과 정확히 같아야 합니다."
    else:
        result['match_hint'] = "알림에서 금액/입금자명을 추출하지 못했습니다. 알림 텍스트에 금액(원)과 입금자명이 포함되어야 합니다."

    return jsonify({'success': True, **result})


@app.route('/api/deposit-webhook/logs', methods=['GET'])
@login_required
def api_deposit_webhook_logs():
    """최근 웹훅 수신/처리 로그 (고장 진단용)"""
    with _webhook_log_lock:
        logs = list(_webhook_log)
    return jsonify({'success': True, 'logs': logs})


@app.route('/api/deposit-webhook/logs/clear', methods=['POST'])
@login_required
def api_clear_deposit_webhook_logs():
    """웹훅 수신 로그 전체 삭제"""
    with _webhook_log_lock:
        _webhook_log.clear()
    logger.info("[WEBHOOK] 관리자가 웹훅 로그 전체 삭제 실행")
    return jsonify({'success': True, 'message': '로그가 삭제되었습니다.'})


# --- Stats ---
# --- 재고 요청 / 티어 운영 설정 (대시보드) ---
@app.route('/api/stock-requests', methods=['GET'])
@login_required
def api_stock_requests():
    status = (request.args.get('status') or '').strip() or None
    return jsonify({
        'requests': db.get_stock_requests(status=status, limit=100),
        'open_count': db.count_open_stock_requests(),
    })


@app.route('/api/stock-requests/<int:rid>/done', methods=['POST'])
@login_required
def api_stock_request_done(rid):
    db.mark_stock_request_done(rid, handled_by='dashboard')
    return jsonify({'ok': True})


@app.route('/dashboard/stock-requests/<int:rid>/done', methods=['POST'])
@login_required
def dashboard_stock_request_done(rid):
    db.mark_stock_request_done(rid, handled_by='dashboard')
    return redirect(url_for('dashboard'))


@app.route('/dashboard/tiers', methods=['POST'])
@login_required
def dashboard_tiers():
    """누적구매 티어 + 입고알림/재고요청/충전로그 설정 저장"""
    db.set_setting('tier_enabled', 'true' if request.form.get('tier_enabled') else 'false')
    for i in range(1, 6):
        for key in ('name', 'amount', 'discount', 'role_id'):
            db.set_setting(f'tier{i}_{key}', (request.form.get(f'tier{i}_{key}') or '').strip())

    for key in ('stock_ping_role_id', 'stock_request_channel_id', 'partner_role_id',
                'partner_category_id', 'stock_notice_channel_id',
                'join_role_id', 'review_reward_points'):
        if key in request.form:
            db.set_setting(key, (request.form.get(key) or '').strip())

    db.set_setting('stock_notice_mention_role',
                   'true' if request.form.get('stock_notice_mention_role') else 'false')
    db.set_setting('charge_log_enabled',
                   'true' if request.form.get('charge_log_enabled') else 'false')
    return redirect(url_for('dashboard'))


@app.route('/dashboard/partner-hide/add', methods=['POST'])
@login_required
def dashboard_partner_hide_add():
    """파트너 숨김 채널 추가"""
    cid = (request.form.get('channel_id') or '').strip()
    if not cid.isdigit():
        return redirect(url_for('dashboard'))
    raw = str(db.get_setting('partner_hide_channel_ids', '') or '')
    ids = [t for t in raw.replace('\n', ' ').replace(',', ' ').replace(';', ' ').split() if t.isdigit()]
    if cid not in ids:
        ids.append(cid)
        db.set_setting('partner_hide_channel_ids', ' '.join(ids))
    return redirect(url_for('dashboard'))


@app.route('/dashboard/partner-hide/remove', methods=['POST'])
@login_required
def dashboard_partner_hide_remove():
    """파트너 숨김 채널 제거"""
    cid = (request.form.get('channel_id') or '').strip()
    raw = str(db.get_setting('partner_hide_channel_ids', '') or '')
    ids = [t for t in raw.replace('\n', ' ').replace(',', ' ').replace(';', ' ').split()
           if t.isdigit() and t != cid]
    db.set_setting('partner_hide_channel_ids', ' '.join(ids))
    return redirect(url_for('dashboard'))


@app.route('/dashboard/partner-hide/apply', methods=['POST'])
@login_required
def dashboard_partner_hide_apply():
    """파트너 채널 권한 즉시 재적용 (봇이 온라인이면)"""
    try:
        if _bot_online() and bot.is_ready():
            loop = _bot_loop()
            for guild in bot.guilds:
                asyncio.run_coroutine_threadsafe(bot.ensure_partner_roles(guild), loop)
    except Exception as e:
        logger.warning(f"[PARTNER] 대시보드 재적용 실패: {e}")
    return redirect(url_for('dashboard'))


@app.route('/api/stock-notice/test', methods=['POST'])
@login_required
def api_stock_notice_test():
    """입고 알림 테스트 발송"""
    if not (_bot_online() and bot.is_ready()):
        return jsonify({'success': False, 'error': '봇이 오프라인입니다.'}), 503
    try:
        prod = {'id': 0, 'name': '테스트쿠키', 'price': 1000,
                'category': '테스트', 'description': '입고 알림 테스트'}
        fut = asyncio.run_coroutine_threadsafe(
            bot.send_stock_notice(prod, 1, extra_note='대시보드 테스트 발송'), _bot_loop())
        fut.result(timeout=25)
        return jsonify({'success': True, 'message': '테스트 알림을 발송했습니다. 채널을 확인하세요.'})
    except Exception as e:
        logger.error(f"[입고알림] 테스트 실패: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/stats', methods=['GET'])
@login_required
def api_get_stats():
    stats = db.get_order_stats()
    stats['total_revenue'] = db.get_total_revenue()
    stats['total_products'] = len(db.get_products())
    stats['total_keys'] = len(db.get_keys(used=0))
    return jsonify(stats)

# ============ STARTUP ============
def start_bot():
    """Start the Discord bot (429/IP 차단 시 자동 백오프 후 재시도)"""
    token = os.environ.get('DISCORD_TOKEN', db.get_setting('discord_token', ''))
    if not token:
        logger.warning("Discord token not set. Bot will not start.")
        return
    try:
        if str(db.get_setting('bot_enabled', '0') or '0').strip().lower() not in ('1', 'true', 'on', 'yes'):
            logger.info("[봇] bot_enabled=0 → 디스코드 봇 완전 정지 (사이트 전용 모드)")
            return
    except Exception:
        return

    def _probe(wait_max=900):
        """로그인 전 게이트웨이 확인 — 429면 붙잡지 않고 대기"""
        try:
            r = requests.get('https://discord.com/api/v10/gateway/bot',
                             headers={'Authorization': f'Bot {token}'}, timeout=15)
            if r.status_code == 401:
                logger.error("[봇] 토큰이 유효하지 않습니다 (401). DISCORD_TOKEN 확인 필요")
                return False, 0
            if r.status_code == 429:
                try:
                    wait = float((r.json() or {}).get('retry_after', 60) or 60)
                except Exception:
                    wait = 60.0
                wait = min(max(wait, 15.0), wait_max)
                logger.warning(f"[봇] 로그인 전 429(레이트리밋/IP 차단) → {wait:.0f}초 후 재시도")
                return False, wait
            if r.status_code == 200:
                return True, 0
            logger.warning(f"[봇] 게이트웨이 확인 HTTP {r.status_code} → 60초 후 재시도")
            return False, 60.0
        except Exception as e:
            logger.warning(f"[봇] 게이트웨이 확인 실패({e}) → 60초 후 재시도")
            return False, 60.0

    def _start_when_ready():
        time.sleep(5)
        for attempt in range(40):
            ok, wait = _probe()
            if ok:
                try:
                    bot.run_bot(token)
                    logger.info(f"Bot thread started (시도 {attempt + 1})")
                except Exception as e:
                    logger.error(f"[봇] 시작 실패: {e}")
                return
            time.sleep(wait)

    threading.Thread(target=_start_when_ready, daemon=True, name='bot-login').start()

def start_ping_keeper():
    """Start 24h ping keeper"""
    thread = threading.Thread(target=ping_keeper, daemon=True)
    thread.start()
    logger.info(f"Ping keeper 시작됨 (5분 간격 | 핑 URL: {_get_ping_url() or '미설정'})")

# ============ STARTUP (runs on import for gunicorn) ============
# Flask(웹)가 먼저 뜨고, 무거운 봇 초기화는 몇 초 뒤 백그라운드에서 시작한다.
# → Render 포트 스캔(60초) 안에 HTTP 응답이 가능해진다.
def _delayed_startup(delay: float = 3.0):
    try:
        time.sleep(delay)
        # DB 자동 백업 시작 (디스코드 채널 저장 → 재배포해도 데이터 유지)
        try:
            import db_persistence
            db_persistence.start_backup_loop(db.DB_PATH)
            # 복원이 실패/보류 상태면 60초 간격으로 최대 30분 재시도
            db_persistence.start_restore_retry_loop(db.DB_PATH, on_restored=db.init_db)

            # 충전 요청 만료 스윕 (5분 지난 pending → expired)
            def _expire_loop():
                while True:
                    try:
                        db.expire_stale_charge_requests()
                    except Exception:
                        pass
                    time.sleep(60)
            threading.Thread(target=_expire_loop, daemon=True, name='charge-expire').start()

            # 배송 후 후기 요청 DM (관리자 설정으로 ON/OFF)
            try:
                import store_page as _store_mod
                _store_mod.start_review_request_loop()
            except Exception as _e:
                logger.warning(f"[REVIEW-REQ] 시작 실패: {_e}")
            if db_persistence.enabled():
                st = db_persistence.status(db.DB_PATH)
                logger.info(f"[DB-BACKUP] 자동 백업 시작 (채널 {st['channel']}, "
                            f"{st['interval']}초 주기, 보관 {st['keep']}개)")
                # 부팅 직후 1회 백업 → 채널 최신본을 항상 현재 상태로 유지
                if db_persistence.backup_once(db.DB_PATH, force=False, reason='startup'):
                    logger.info("[DB-BACKUP] 시작 백업 완료")
            else:
                logger.info(f"[DB-BACKUP] 역할={db_persistence.role()} → "
                            f"이 인스턴스는 백업/복원에 참여하지 않습니다 "
                            f"(로컬 테스트 시 정상)")
        except Exception as _e:
            logger.warning(f"[DB-BACKUP] 백업 시작 실패: {_e}")
        start_bot()
        start_ping_keeper()
    except Exception as e:
        logger.error(f"[STARTUP] 지연 초기화 오류: {e}")

threading.Thread(target=_delayed_startup, daemon=True, name='apex-startup').start()
logger.info("[STARTUP] 웹 서버 준비 완료 (봇은 백그라운드에서 시작)")

# ============ MAIN ============
if __name__ == '__main__':
    # 로컬 실행용 (Render는 gunicorn으로 실행하는 것을 권장)
    # Render 에서는 PORT 가 주입되지만, 수동 실행/환경 누락 시에도 10000 으로 바인딩한다.
    _default_port = 10000 if os.environ.get('RENDER') else 5000
    port = int(os.environ.get('PORT') or _default_port)
    _stop_early_listener()
    logger.info(f"[START] Flask listening on 0.0.0.0:{port}")
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)


# ============ 앱 아이콘 (PWA / 파비콘) ============
_ICON_CACHE = {}


@app.route('/sw.js')
def service_worker_root():
    """서비스워커를 사이트 루트 스코프로 제공 (PWA 푸시 필수)"""
    resp = app.send_static_file('sw.js')
    resp.headers['Service-Worker-Allowed'] = '/'
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Content-Type'] = 'application/javascript; charset=utf-8'
    return resp


@app.route('/app-icon.png')
def serve_app_icon():
    """앱 아이콘 (관리자 업로드 → DB 저장, 없으면 기본 이미지)"""
    try:
        asset = db.get_asset('pwa_icon')
        if asset and asset.get('data'):
            raw = asset['data']
            try:
                size = int(request.args.get('s') or 0)
            except Exception:
                size = 0
            if size <= 0:
                size = 192
            if size in (192, 512):
                key = (asset.get('updated_at') or '', size)
                cached = _ICON_CACHE.get(key)
                if cached:
                    raw = cached
                else:
                    try:
                        from PIL import Image as _Img
                        img = _Img.open(io.BytesIO(raw)).convert('RGBA')
                        w, h = img.size
                        side = min(w, h)
                        img = img.crop(((w - side) // 2, (h - side) // 2,
                                        (w + side) // 2, (h + side) // 2)).resize((size, size), _Img.LANCZOS)
                        buf = io.BytesIO()
                        img.save(buf, format='PNG')
                        raw = buf.getvalue()
                        _ICON_CACHE.clear()
                        _ICON_CACHE[key] = raw
                    except Exception:
                        pass
            resp = send_file(io.BytesIO(raw), mimetype='image/png', max_age=3600)
            resp.headers['Cache-Control'] = 'public, max-age=3600'
            return resp
    except Exception:
        pass
    try:
        return send_file(os.path.join(app.static_folder, 'products', 'default.png'),
                         mimetype='image/png', max_age=3600)
    except Exception:
        return jsonify({'success': False}), 404


@app.route('/api/pwa-icon', methods=['POST'])
@login_required
def api_pwa_icon_upload():
    """앱 아이콘 업로드 (png/jpg/webp · 최대 6MB)"""
    f = request.files.get('image')
    if not f or not f.filename:
        return jsonify({'success': False, 'error': '이미지 파일을 선택해 주세요.'}), 400
    data = f.read(6 * 1024 * 1024 + 1)
    if len(data) > 6 * 1024 * 1024:
        return jsonify({'success': False, 'error': '6MB 이하 이미지만 업로드할 수 있습니다.'}), 400
    head = data[:12]
    if head[:4] == b'\x89PNG':
        mime = 'image/png'
    elif head[:2] == b'\xff\xd8':
        mime = 'image/jpeg'
    elif head[:4] == b'RIFF' and data[8:12] == b'WEBP':
        mime = 'image/webp'
    else:
        return jsonify({'success': False, 'error': 'jpg/png/webp 파일만 지원합니다.'}), 400
    try:
        db.set_asset('pwa_icon', data, mime)
        _ICON_CACHE.clear()
        return jsonify({'success': True, 'mime': mime, 'size': len(data)})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/pwa-icon', methods=['DELETE'])
@login_required
def api_pwa_icon_reset():
    try:
        db.delete_asset('pwa_icon')
        _ICON_CACHE.clear()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/favicon.ico')
def favicon_ico():
    """브라우저 기본 파비콘 요청 대응 (앱 아이콘 재사용)"""
    return serve_app_icon()
