"""Apex Vending — 고객용 웹 스토어 (Google 로그인 · 충전 · 자동구매 · 후기)
- 봇/DB와 동일한 database.py 를 사용해 재고/포인트/주문을 공유한다.
- 관리자 대시보드와 완전히 분리된 공개 영역 (/store)
"""
import os
import io
import time
import json
import secrets
import logging
from urllib.parse import urlencode
from functools import wraps
from datetime import datetime, timedelta

import requests
from flask import (Blueprint, render_template_string, request, session, redirect,
                   url_for, jsonify, abort, send_file)

import database as db

logger = logging.getLogger('store')

BP = Blueprint('store', __name__, url_prefix='/store')

# ============ 충전 전용 페이지 (5분 유효) ============
CHARGE_TTL_MINUTES = 5                     # 신청 후 5분 내 입금
BANK_DEFAULT = {
    'name': '토스뱅크',
    'account': '1001-5289-9617',
    'holder': 'ㄱㅇㅈ',
}

_CHARGE_TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     'templates', 'charge.html')
try:
    with open(_CHARGE_TEMPLATE_PATH, encoding='utf-8') as _cf:
        CHARGE_TEMPLATE = _cf.read()
except Exception:
    CHARGE_TEMPLATE = ('<!doctype html><meta charset="utf-8">'
                       '<body style="background:#0a0d14;color:#fff;font-family:sans-serif">'
                       '<h1>충전 페이지를 불러오지 못했습니다.</h1></body>')


def _unit_price(product, tier_rate=0):
    """상품 할인(%%) → 등급 할인 순서로 적용한 1개 가격"""
    try:
        unit = int(product.get("price") or 0)
    except Exception:
        unit = 0
    try:
        disc = max(0, min(95, int(product.get("discount") or 0)))
    except Exception:
        disc = 0
    if disc:
        unit = max(0, round(unit * (100 - disc) / 100))
    try:
        if tier_rate:
            unit = max(0, round(unit * (100 - int(tier_rate)) / 100))
    except Exception:
        pass
    return unit


def _product_img_url(pid):
    """상품 이미지 URL — 관리자 업로드(DB) 우선, 없으면 정적 파일"""
    try:
        asset = db.get_asset('prod_%d' % int(pid))
        if asset:
            stamp = ''.join(ch for ch in str(asset.get('updated_at') or '') if ch.isdigit())
            return '/pimg/%d?v=%s' % (int(pid), stamp or '1')
    except Exception:
        pass
    return '/pimg/%d' % int(pid)


def _custom_fonts():
    """관리자가 업로드한 폰트 목록 (썸네일 글씨에서 선택 가능)"""
    try:
        import json as _json
        raw = db.get_setting('custom_fonts', '') or ''
        data = _json.loads(raw) if raw.strip().startswith('[') else []
        return [{'slug': f['slug'], 'name': f.get('name') or f['slug'],
                 'family': f.get('family') or ('apexfont_' + f['slug'])}
                for f in data if isinstance(f, dict) and f.get('slug')]
    except Exception:
        return []


def _thumb_style():
    """썸네일 글씨(폰트/크기/색/외곽선/표시) 설정"""
    def _g(k, d):
        try:
            return str(db.get_setting(k, '') or d).strip()
        except Exception:
            return d
    return {
        'thumb_font': _g('thumb_font', 'levelup'),
        'thumb_size': _g('thumb_size', '24'),
        'thumb_color': _g('thumb_color', '#ffffff'),
        'thumb_stroke': _g('thumb_stroke', '2'),
        'thumb_show': _g('thumb_show', '1'),
    }


def _bg_ctx():
    """배경 이미지/투명도/블러 (관리자 패널에서 변경)"""
    url, opacity, blur = '/static/products/default.png', 90, 0
    try:
        mode = str(db.get_setting('bg_mode', 'default') or 'default').strip().lower()
        try:
            opacity = max(0, min(100, int(float(db.get_setting('bg_opacity', '90') or 90))))
        except Exception:
            opacity = 90
        try:
            blur = max(0, min(20, int(float(db.get_setting('bg_blur', '0') or 0))))
        except Exception:
            blur = 0
        if mode == 'none':
            url = ''
        elif mode == 'custom':
            asset = db.get_asset('bg')
            if asset:
                stamp = ''.join(ch for ch in str(asset.get('updated_at') or '') if ch.isdigit())
                url = '/bg?v=' + (stamp or '1')
    except Exception:
        pass
    has_bg = bool(url) and ('/bg?v=' in url)
    return {'bg_url': url, 'bg_opacity': opacity, 'bg_blur': blur, 'has_bg': has_bg}


def _xmas_active():
    """크리스마스 모드 판정 — 12/26 이후 자동 해제 (xmas_force=1 이면 유지)"""
    try:
        val = str(db.get_setting('xmas_mode', '0') or '0').strip().lower()
        force = str(db.get_setting('xmas_force', '0') or '0').strip().lower()
    except Exception:
        return False
    if val not in ('1', 'true', 'on', 'yes', 'auto'):
        return False
    if force in ('1', 'true', 'on', 'yes'):
        return True
    try:
        import datetime as _dt
        now = _dt.datetime.utcnow() + _dt.timedelta(hours=9)   # KST
        if val == 'auto':
            return now.month == 12 and now.day <= 25
        if now.month == 12 and now.day >= 26:
            return False          # 자동 해제
    except Exception:
        pass
    return True


@BP.app_context_processor
def _inject_theme():
    """모든 스토어 페이지에 크리스마스 모드 주입 (관리자 패널에서 토글)"""
    ctx = {'xmas': _xmas_active()}
    ctx.update(_bg_ctx())
    ctx.update(_thumb_style())
    ctx['custom_fonts'] = _custom_fonts()
    return ctx


def _bank_info():
    """입금 계좌: 관리자 설정값 우선, 없으면 기본값(토스뱅크) — 설정 없이도 동작"""
    def _g(key, default):
        try:
            return str(db.get_setting(key, '') or '').strip() or default
        except Exception:
            return default
    return {
        'name': _g('bank_name', BANK_DEFAULT['name']),
        'account': _g('bank_account', BANK_DEFAULT['account']),
        'holder': _g('bank_holder', BANK_DEFAULT['holder']),
    }


def _seconds_left(req):
    """만료까지 남은 초 (expires_at 없으면 created_at + TTL 기준)"""
    from datetime import datetime as _dt, timedelta as _td
    now = _dt.utcnow()
    raw = str((req or {}).get('expires_at') or '').strip()
    try:
        if raw:
            exp = _dt.strptime(raw[:19], '%Y-%m-%d %H:%M:%S')
        else:
            created = _dt.strptime(str(req.get('created_at'))[:19], '%Y-%m-%d %H:%M:%S')
            exp = created + _td(minutes=CHARGE_TTL_MINUTES)
        return int((exp - now).total_seconds())
    except Exception:
        return 0

# ============ 설정 ============
GOOGLE_AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
GOOGLE_TOKEN_URL = 'https://oauth2.googleapis.com/token'
GOOGLE_USERINFO = 'https://www.googleapis.com/oauth2/v3/userinfo'


def _base_url():
    env = (os.getenv('STORE_BASE_URL') or '').strip().rstrip('/')
    if env:
        return env
    return (db.get_setting('dashboard_url', '') or os.getenv('RENDER_EXTERNAL_URL', '')
            or '').strip().rstrip('/')


def _redirect_uri():
    return _base_url() + '/store/auth/google/callback'


def _kst():
    return datetime.utcnow() + timedelta(hours=9)


def _fmt(n):
    try:
        return f"{int(n or 0):,}"
    except Exception:
        return "0"


# ============ 보안 유틸 ============
_hits = {}


def _rate(key, limit=30, window=60):
    """간단 레이트리밋 (프로세스 메모리)"""
    now = time.time()
    arr = [t for t in _hits.get(key, []) if now - t < window]
    if len(arr) >= limit:
        _hits[key] = arr
        return False
    arr.append(now)
    _hits[key] = arr
    return True


def _ip():
    return (request.headers.get('X-Forwarded-For', request.remote_addr) or '').split(',')[0].strip()


def _csrf():
    tok = session.get('store_csrf')
    if not tok:
        tok = secrets.token_urlsafe(24)
        session['store_csrf'] = tok
    return tok


def _check_csrf():
    tok = (request.form.get('csrf') or request.headers.get('X-CSRF') or '').strip()
    return bool(tok) and tok == session.get('store_csrf')


def _uid():
    return session.get('store_uid')


def _ban_state(uid):
    """차단 상태 확인 → None(정상) 또는 {'reason','until'}"""
    try:
        conn = db.get_conn()
        r = conn.execute("SELECT COALESCE(banned,0) AS b, ban_reason, banned_until "
                         "FROM users WHERE user_id = ?", (str(uid),)).fetchone()
        conn.close()
        if not r:
            return None
        if not int(r['b'] or 0):
            return None
        until = str(r['banned_until'] or '').strip()
        if until:
            try:
                if datetime.strptime(until[:19], '%Y-%m-%d %H:%M:%S') < datetime.utcnow():
                    return None          # 기간 만료 → 자동 해제 취급
            except Exception:
                pass
        return {'reason': str(r['ban_reason'] or '').strip(), 'until': until}
    except Exception:
        return None


BAN_HTML = """<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>이용 제한</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#05070c;color:#eef3f9;
font-family:'IBM Plex Sans KR',system-ui,sans-serif;padding:20px}
.box{max-width:420px;width:100%;border:1px solid rgba(239,68,68,.35);border-radius:18px;padding:26px;
background:linear-gradient(180deg,rgba(28,16,20,.95),rgba(12,10,14,.96));text-align:center}
h1{margin:0 0 8px;font-size:19px}p{color:#8b98ac;font-size:13px;line-height:1.7;margin:6px 0}
b{color:#ffbcbc}a{color:#3ad6a5;text-decoration:none;font-weight:800;font-size:13px}</style></head>
<body><div class="box"><h1>🚫 이용이 제한된 계정입니다</h1>
<p>사유: <b>__REASON__</b></p><p>해제: <b>__UNTIL__</b></p>
<p>문의는 디스코드 채널로 부탁드립니다.</p>
<p style="margin-top:16px"><a href="/store/logout">로그아웃</a></p></div></body></html>"""


def login_required(fn):
    @wraps(fn)
    def _w(*a, **kw):
        if not _uid():
            if request.path.startswith('/store/api'):
                return jsonify({'ok': False, 'error': 'login_required'}), 401
            return redirect(url_for('store.page_login'))
        ban = _ban_state(_uid())
        if ban:
            if request.path.startswith('/store/api'):
                return jsonify({'ok': False, 'error': 'banned', 'reason': ban['reason'],
                                'until': ban['until']}), 403
            return (BAN_HTML.replace('__REASON__', ban['reason'] or '운영 정책 위반')
                            .replace('__UNTIL__', ban['until'] or '영구')), 403
        return fn(*a, **kw)
    return _w



def _is_admin_session():
    """관리자 패널과 동일 계정에서만 관리자 기능 노출"""
    try:
        if not session.get('admin_logged_in'):
            return False
        need = str(db.get_setting('admin_username', 'kongqn0423') or 'kongqn0423').strip().lower()
        return str(session.get('admin_user') or '').strip().lower() == need
    except Exception:
        return False


def _discord_link_off():
    """사이트 디스코드 연동 사용 여부 (기본 OFF)"""
    try:
        return str(db.get_setting('discord_link_enabled', '0') or '0').strip().lower() not in ('1', 'true', 'on', 'yes')
    except Exception:
        return True



def _admin_push(title, body):
    """관리자 계정 앱푸시 (구매·후기 알림)"""
    try:
        import main as _m
        _m._push_to_users(_m._admin_uids(), title, body)
    except Exception as e:
        logger.warning(f"[ADMIN-PUSH] {e}")


def _strptime_utc(raw):
    """'YYYY-MM-DD HH:MM:SS' (UTC) → epoch seconds"""
    from datetime import datetime as _d, timezone as _tz, timedelta as _td
    txt = str(raw)[:19]
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
        try:
            return _d.strptime(txt, fmt).replace(tzinfo=_tz.utc).timestamp()
        except Exception:
            continue
    try:
        return _d.fromisoformat(txt).replace(tzinfo=_tz.utc).timestamp()
    except Exception:
        return 0


def _site_notices():
    try:
        conn = db.get_conn()
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS site_notices ("
                         "id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, body TEXT, url TEXT, "
                         "active INTEGER DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            conn.commit()
        except Exception:
            pass
        rows = [dict(r) for r in conn.execute(
            "SELECT id, title, body, url, created_at FROM site_notices WHERE IFNULL(active,1)=1 "
            "ORDER BY id DESC LIMIT 2")]
        conn.close()
        return rows
    except Exception:
        return []


def _me():
    uid = _uid()
    if not uid:
        return None
    name = session.get('store_name') or 'user'
    try:
        return db.get_or_create_user(str(uid), str(name))
    except Exception:
        return {'user_id': str(uid), 'username': name, 'balance': 0}


# ============ Discord 알림 (봇 미개입 · REST 직접) ============
def _discord_post(channel_id, embed=None, content=None, components=None):
    token = ''
    for k in ('DISCORD_TOKEN', 'DISCORD_BOT_TOKEN', 'BOT_TOKEN'):
        if (os.getenv(k) or '').strip():
            token = os.getenv(k).strip()
            break
    if not token:
        try:
            token = str(db.get_setting('discord_token', '') or '').strip()
        except Exception:
            token = ''
    cid = str(channel_id or '').strip()
    if not token or not cid.isdigit():
        return False
    try:
        payload = {'content': content or ''}
        if embed:
            e = dict(embed)
            try:
                e['color'] = int(e.get('color'))
            except Exception:
                e.pop('color', None)
            payload['embeds'] = [e]
        r = requests.post(f'https://discord.com/api/v10/channels/{cid}/messages',
                          headers={'Authorization': f'Bot {token}', 'Content-Type': 'application/json'},
                          json=payload, timeout=15)
        return r.status_code in (200, 201)
    except Exception as ex:
        logger.warning(f"[store] discord post fail: {ex}")
        return False


def _purchase_card_png(user_name, product, amount, qty, order_id, uid,
                       category="", description="", discount=0, tier_name="", rate=0):
    """웹 구매 카드 PNG (봇과 같은 디자인 · '웹 구매' 표기)"""
    try:
        import card_render as _cards
        spec = _cards.purchase_spec(
            brand="APEX VENDING", product=product, category=category or "기타",
            amount=amount, buyer=user_name, quantity=qty, discount=discount,
            order_id=order_id, user_id=str(uid or ""), description=description,
            tier_name=tier_name, discount_rate=rate, channel="웹 구매")
        return _cards.render_card(spec)
    except Exception as ex:
        logger.warning(f"[store] purchase card: {ex}")
        return None


def _discord_post_file(channel_id, png, embed, filename="receipt.png", content=None):
    token = (os.getenv("DISCORD_TOKEN") or "").strip()
    if not token:
        try:
            token = str(db.get_setting("discord_token", "") or "").strip()
        except Exception:
            token = ""
    cid = str(channel_id or "").strip()
    if not token or not cid.isdigit() or not png:
        return False
    try:
        payload = {"embeds": [dict(embed)]}
        if content:
            payload["content"] = str(content)[:1900]
            payload["allowed_mentions"] = {"parse": ["roles"]}
        r = requests.post(
            f"https://discord.com/api/v10/channels/{cid}/messages",
            headers={"Authorization": f"Bot {token}"},
            data={"payload_json": json.dumps(payload)},
            files={"files[0]": (filename, png, "image/png")}, timeout=25)
        return r.status_code in (200, 201)
    except Exception as ex:
        logger.warning(f"[store] discord file post: {ex}")
        return False


def _notify_purchase(order_id, user_name, product, amount, qty=1, uid="", pid=None):
    """구매 완료 알림 — 봇과 동일한 이미지 카드(웹 구매)"""
    cid = str(db.get_setting("purchase_log_channel_id", "") or "").strip()
    if not cid.isdigit():
        return
    category, desc, tier_name, rate, disc = "", "", "", 0, 0
    try:
        row = db.get_product(pid) if pid else None
        if row:
            category = str(row.get("category") or "")
            desc = str(row.get("description") or "")
            orig = int(row.get("price") or 0) * int(qty or 1)
            disc = max(0, orig - int(amount or 0))
    except Exception:
        pass
    try:
        t = db.get_user_tier(str(uid)) if uid else None
        if t:
            tier_name = str(t.get("name") or "")
            rate = int(t.get("discount") or 0)
    except Exception:
        pass
    png = _purchase_card_png(user_name, product, amount, qty, order_id, uid,
                             category=category, description=desc,
                             discount=disc, tier_name=tier_name, rate=rate)
    if png:
        _discord_post_file(cid, png, {
            "color": 0x3AD6A5,
            "author": {"name": "APEX VENDING · 웹 구매"},
            "image": {"url": "attachment://receipt.png"},
        })
        return
    _discord_post(cid, embed={
        "title": "웹 구매 완료",
        "description": f"**{user_name}** 님이 웹 스토어에서 구매했습니다.",
        "color": 0x3AD6A5,
        "fields": [
            {"name": "▸ 주문", "value": f"#{order_id}", "inline": True},
            {"name": "▸ 상품", "value": str(product), "inline": True},
            {"name": "▸ 수량", "value": f"{qty}개", "inline": True},
            {"name": "▸ 결제", "value": f"{_fmt(int(amount or 0))}P", "inline": True},
            {"name": "▸ 경로", "value": "웹 구매", "inline": True},
        ],
        "footer": {"text": "APEX VENDING · WEB"},
    })


def _dm(user_id, embed=None, content=None):
    token = (os.getenv('DISCORD_TOKEN') or '').strip() or str(db.get_setting('discord_token', '') or '').strip()
    if not token:
        return False
    try:
        h = {'Authorization': f'Bot {token}', 'Content-Type': 'application/json'}
        r = requests.post('https://discord.com/api/v10/users/@me/channels',
                          headers=h, json={'recipient_id': str(user_id)}, timeout=15)
        if r.status_code not in (200, 201):
            return False
        cid = r.json().get('id')
        payload = {'content': content or ''}
        if embed:
            e = dict(embed)
            try:
                e['color'] = int(e.get('color'))
            except Exception:
                e.pop('color', None)
            payload['embeds'] = [e]
        rr = requests.post(f'https://discord.com/api/v10/channels/{cid}/messages',
                           headers=h, json=payload, timeout=15)
        return rr.status_code in (200, 201)
    except Exception:
        return False


# ============ 인증 ============
@BP.route('/auth/google')
def auth_google():
    cid = (os.getenv('GOOGLE_CLIENT_ID') or '').strip()
    if not cid:
        return redirect(url_for('store.page_login', err='google_setup'))
    if not _rate('auth:' + _ip(), 20, 60):
        abort(429)
    state = secrets.token_urlsafe(18)
    session['store_state'] = state
    q = {'client_id': cid, 'redirect_uri': _redirect_uri(), 'response_type': 'code',
         'scope': 'openid email profile', 'state': state, 'prompt': 'select_account'}
    return redirect(GOOGLE_AUTH_URL + '?' + urlencode(q))


@BP.route('/auth/google/callback')
def auth_callback():
    code, state = request.args.get('code'), request.args.get('state')
    if not code or not state or state != session.get('store_state'):
        return redirect(url_for('store.page_login', err='state'))
    cid = (os.getenv('GOOGLE_CLIENT_ID') or '').strip()
    cs = (os.getenv('GOOGLE_CLIENT_SECRET') or '').strip()
    try:
        tok = requests.post(GOOGLE_TOKEN_URL, data={
            'code': code, 'client_id': cid, 'client_secret': cs,
            'redirect_uri': _redirect_uri(), 'grant_type': 'authorization_code'}, timeout=15).json()
        at = tok.get('access_token')
        if not at:
            return redirect(url_for('store.page_login', err='token'))
        info = requests.get(GOOGLE_USERINFO, headers={'Authorization': f'Bearer {at}'}, timeout=15).json()
    except Exception as ex:
        logger.warning(f"[store] google auth fail: {ex}")
        return redirect(url_for('store.page_login', err='oauth'))
    sub = str(info.get('sub') or '')
    if not sub:
        return redirect(url_for('store.page_login', err='no_sub'))
    name = str(info.get('name') or info.get('email') or 'user')[:40]
    session.clear()
    session['store_uid'] = sub
    session['store_name'] = name
    session['store_email'] = info.get('email')
    session['store_pic'] = info.get('picture')
    session.permanent = True
    try:
        db.get_or_create_user(sub, name)
    except Exception:
        pass
    return redirect(url_for('store.index'))


@BP.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('store.index'))


# ============ 페이지 ============
@BP.route('/')
def index():
    me = _me()
    rate = 0
    if me:
        try:
            rate = int(db.get_tier_discount(me['user_id']) or 0)
        except Exception:
            rate = 0
    products = []
    try:
        for p in db.get_products(active_only=True):
            try:
                stock = db.count_sellable_keys(p['id'])
            except Exception:
                stock = 0
            products.append({'id': p['id'], 'name': p['name'], 'price': int(p['price'] or 0),
                             'category': p.get('category') or '기타',
                             'desc': (p.get('description') or '')[:90], 'stock': stock,
                             'discount': int(p.get('discount') or 0),
                             'hot': int(p.get('hot') or 0),
                             'unit': _unit_price(p, rate),
                             'img_url': _product_img_url(p['id'])})
    except Exception as ex:
        logger.warning(f"[store] products fail: {ex}")
    # 기본 정렬: 재고 많은 순 (품절은 뒤로)
    products.sort(key=lambda x: (-int(x.get('stock') or 0), int(x.get('price') or 0)))
    cats = sorted({p['category'] for p in products})

    # ── HOT(이번 주 판매 TOP3) / LIVE / 통계 ──
    hot_ids, live, stats = [], [], {'sold': 0, 'stock': 0, 'last': '-'}
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT product_id, COUNT(*) AS n FROM orders "
                  "WHERE status IN ('completed','confirmed') "
                  "AND date(created_at,'+9 hours') >= date('now','+9 hours','-6 day') "
                  "GROUP BY product_id ORDER BY n DESC LIMIT 3")
        hot_ids = [int(r['product_id']) for r in c.fetchall()]
        # 관리자 수동 HOT 지정 우선 (products.hot=1) → 자동 TOP3 로 채움
        try:
            c.execute("SELECT id FROM products WHERE COALESCE(hot,0) = 1 ORDER BY id ASC")
            manual_hot = [int(r['id']) for r in c.fetchall()]
            hot_ids = (manual_hot + [x for x in hot_ids if x not in manual_hot])[:6]
        except Exception:
            pass
        c.execute("SELECT COALESCE(COUNT(*),0) AS n FROM orders WHERE status IN ('completed','confirmed')")
        stats['sold'] = int(c.fetchone()['n'] or 0)
        c.execute("SELECT username, product_name, created_at FROM orders "
                  "WHERE status IN ('completed','confirmed') ORDER BY id DESC LIMIT 30")
        now_utc = datetime.utcnow()
        for r in c.fetchall():
            name = str(r['username'] or 'user')
            name = (name[:2] + '***') if len(name) > 2 else name[:1] + '**'
            ago = ''
            try:
                dt = datetime.strptime(str(r['created_at'])[:19], '%Y-%m-%d %H:%M:%S')
                mins = int((now_utc - dt).total_seconds() // 60)
                if mins < 1:
                    ago = '방금'
                elif mins < 60:
                    ago = f'{mins}분'
                elif mins < 1440:
                    ago = f'{mins // 60}시간'
                else:
                    ago = f'{mins // 1440}일'
            except Exception:
                ago = ''
            live.append({'name': name, 'product': r['product_name'], 'ago': ago})
        c.execute("SELECT COALESCE(SUM(1),0) AS n FROM keys WHERE IFNULL(used,0)=0 AND IFNULL(invalid,0)=0")
        stats['stock'] = int(c.fetchone()['n'] or 0)
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] stats fail: {ex}")
    # 최근 입고 시간: 설정값 → 없으면 DB의 마지막 재고 등록시각
    _last = (db.get_setting('last_restock_at', '') or '').strip()[:16]
    if not _last:
        try:
            conn = db.get_conn()
            c = conn.cursor()
            c.execute("SELECT MAX(created_at) AS m FROM keys")
            r = c.fetchone()
            conn.close()
            m = r['m'] if r else None
            if m:
                from datetime import datetime as _dt, timedelta as _td
                _last = (_dt.strptime(str(m)[:19], '%Y-%m-%d %H:%M:%S') + _td(hours=9)).strftime('%Y-%m-%d %H:%M')
        except Exception:
            pass
    stats['last'] = _last or '-'

    # 장바구니 요약 (플로팅 바 / 배지용)
    cart = dict(session.get('cart') or {})
    cart_count, cart_sum = 0, 0
    if cart:
        _pmap = {int(p['id']): p for p in products}
        for _pid, _q in cart.items():
            try:
                _p = _pmap.get(int(_pid))
                if not _p:
                    continue
                _unit = int(_p['price'] or 0)
                if rate:
                    _unit = max(0, round(_unit * (100 - rate) / 100))
                cart_count += int(_q)
                cart_sum += _unit * int(_q)
            except Exception:
                continue

    # 쿠키 검사 현황 (실제 유효성 기준)
    try:
        cstats = db.count_cookie_status()
    except Exception:
        cstats = {'total': 0, 'valid': 0, 'invalid': 0, 'unchecked': 0, 'sellable': 0}
    try:
        ck_min = float(str(db.get_setting('cookie_check_minutes', '3') or 3))
    except Exception:
        ck_min = 3.0
    ck_interval = int(max(60, min(ck_min, 1440.0) * 60))
    ck_last_ts = 0
    try:
        _raw = str(db.get_setting('cookie_last_check_at', '') or '').strip()
        if _raw:
            ck_last_ts = int(_strptime_utc(_raw))
    except Exception:
        ck_last_ts = 0

    return render_template_string(
        TEMPLATE, page='home', me=me, products=products, cats=cats, rate=rate, fmt=_fmt,
        csrf=_csrf(), err=request.args.get('err'), ok=request.args.get('ok'),
        base=_base_url(), reviews=[], orders=[], deliveries=[], charges=[],
        hot_ids=hot_ids, live=live, stats=stats, notices=_site_notices(),
        cstats=cstats, ck_interval=ck_interval, ck_last_ts=ck_last_ts,
        cart_count=cart_count, cart_sum=cart_sum,
        kst=_kst().strftime('%Y.%m.%d %H:%M'))


@BP.route('/login')
def page_login():
    return render_template_string(
        TEMPLATE, page='login', me=None, products=[], cats=[], rate=0, fmt=_fmt,
        csrf=_csrf(), err=request.args.get('err'), ok=None, base=_base_url(),
        reviews=[], orders=[], deliveries=[], charges=[],
        kst=_kst().strftime('%Y.%m.%d %H:%M'))


@BP.route('/me')
@login_required
def me_page():
    me = _me()
    orders, deliveries, charges = [], [], []
    try:
        orders = db.get_orders(user_id=str(_uid()), limit=10) or []
    except Exception:
        pass
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT token, pin, product_name, amount, created_at FROM deliveries "
                  "WHERE user_id=? ORDER BY id DESC LIMIT 10", (str(_uid()),))
        deliveries = [dict(r) for r in c.fetchall()]
        c.execute("SELECT id, amount, depositor_name, status, created_at FROM charge_requests "
                  "WHERE user_id=? ORDER BY id DESC LIMIT 10", (str(_uid()),))
        charges = [dict(r) for r in c.fetchall()]
        conn.close()
    except Exception:
        pass
    # 등급 정보 (내 등급 + 등급별 할인표)
    tier, tiers, next_tier = None, [], None
    try:
        tier = db.get_user_tier(_uid())
    except Exception:
        tier = None
    try:
        tiers = db.get_tier_config() or []
    except Exception:
        tiers = []
    try:
        next_tier = db.get_next_tier(_uid()) if hasattr(db, 'get_next_tier') else None
    except Exception:
        next_tier = None
    total_spent, pct = 0, 0
    try:
        total_spent = int(db.get_purchase_total(str(_uid())) or 0)
    except Exception:
        total_spent = 0
    if next_tier:
        base = int((tier or {}).get('amount') or 0)
        goal = int(next_tier.get('amount') or 0)
        pct = 0 if goal <= base else max(0, min(100, int((total_spent - base) * 100 / (goal - base))))
    elif tier:
        pct = 100
    return render_template_string(
        TEMPLATE, page='me', me=me, products=[], cats=[], rate=0, orders=orders,
        deliveries=deliveries, charges=charges, fmt=_fmt, csrf=_csrf(), base=_base_url(),
        err=request.args.get('err'), ok=request.args.get('ok'), reviews=[],
        tier=tier, tiers=tiers, next_tier=next_tier, total_spent=total_spent, pct=pct,
        kst=_kst().strftime('%Y.%m.%d %H:%M'))

# ============ 등급 안내 ============
@BP.route('/tiers')
def tiers_page():
    me = _me()
    tiers, my_tier, my_next, total, enabled = [], None, None, 0, False
    try:
        tiers = db.get_tier_config() or []
        enabled = str(db.get_setting('tier_enabled', 'false') or '').strip().lower() == 'true'
        if me:
            uid = str(me.get('user_id'))
            total = int(db.get_purchase_total(uid) or 0)
            my_tier = db.get_user_tier(uid)
            my_next = db.get_next_tier(uid)
    except Exception as ex:
        logger.warning(f"[store] tiers load fail: {ex}")
    # 진행률 계산 (현재 등급 기준선 → 다음 등급)
    pct = 0
    if my_next:
        base = int((my_tier or {}).get('amount') or 0)
        goal = int(my_next.get('amount') or 0)
        pct = 0 if goal <= base else max(0, min(100, int((total - base) * 100 / (goal - base))))
    elif my_tier:
        pct = 100
    return render_template_string(
        TEMPLATE, page='tiers', me=me, products=[], cats=[], rate=0, reviews=[],
        tiers=tiers, my_tier=my_tier, my_next=my_next, total=total,
        pct=pct, tier_enabled=enabled,
        fmt=_fmt, csrf=_csrf(), base=_base_url(), err=None, ok=None,
        orders=[], deliveries=[], charges=[], kst=_kst().strftime('%Y.%m.%d %H:%M'))


# ============ 재고 요청 (봇 stock_requests 테이블 호환) ============
@BP.route('/stock')
def stock_page():
    me = _me()
    if me:
        _ban = _ban_state(me.get('user_id'))
        if _ban:
            return (BAN_HTML.replace('__REASON__', _ban['reason'] or '운영 정책 위반')
                            .replace('__UNTIL__', _ban['until'] or '영구')), 403
    prods, mine = [], []
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT id, name, price, COALESCE(stock,0) AS stock FROM products "
                  "ORDER BY COALESCE(stock,0) ASC, price ASC")
        prods = [dict(r) for r in c.fetchall()]
        if me:
            c.execute("SELECT id, content, product_hint, status, created_at, handled_at "
                      "FROM stock_requests WHERE user_id = ? ORDER BY id DESC LIMIT 20",
                      (str(me.get('user_id')),))
            mine = [dict(r) for r in c.fetchall()]
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] stock page load fail: {ex}")
    has_open = any(str(r.get('status')) == 'open' for r in mine)
    return render_template_string(
        TEMPLATE, page='stock', me=me, products=prods, cats=[], rate=0, reviews=[],
        my_requests=mine, has_open=has_open,
        fmt=_fmt, csrf=_csrf(), base=_base_url(),
        err=request.args.get('err'), ok=request.args.get('ok'),
        orders=[], deliveries=[], charges=[], kst=_kst().strftime('%Y.%m.%d %H:%M'))


@BP.route('/stock', methods=['POST'])
@login_required
def do_stock_request():
    if not _check_csrf():
        return redirect('/store/stock?err=csrf')
    if not _rate('stock:' + _ip(), 6, 300):
        return redirect('/store/stock?err=rate')
    me = _me()
    uid = str((me or {}).get('user_id') or _uid())
    uname = str((me or {}).get('username') or 'user')
    note = (request.form.get('note') or '').strip()[:120]
    try:
        pid = int(request.form.get('product_id') or 0)
        qty = max(1, min(10, int(request.form.get('qty') or 1)))
    except Exception:
        return redirect('/store/stock?err=bad')
    name, price = '', 0
    try:
        conn = db.get_conn()
        c = conn.cursor()
        open_n = 0
        c.execute("SELECT COUNT(*) AS n FROM stock_requests WHERE user_id = ? AND status = 'open'", (uid,))
        open_n = int(c.fetchone()['n'] or 0)
        if open_n >= 1:
            conn.close()
            return redirect('/store/stock?err=one')
        c.execute("SELECT name, price FROM products WHERE id = ?", (pid,))
        row = c.fetchone()
        if not row:
            conn.close()
            return redirect('/store/stock?err=bad')
        name = str(row['name'])
        price = int(row['price'] or 0)
        need = price * qty
        bal = int((me or {}).get('balance') or 0)
        if need > bal:
            conn.close()
            return redirect('/store/stock?err=point')
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] stock check fail: {ex}")
        return redirect('/store/stock?err=bad')
    content = f"[웹] {name} x{qty}" + (f" · {note}" if note else "")
    rid = None
    try:
        rid = db.create_stock_request(uid, uname, content, product_hint=name)
    except Exception as ex:
        logger.warning(f"[store] stock insert fail: {ex}")
        return redirect('/store/stock?err=db')
    # 관리자 채널 알림 (봇 미개입 · REST)
    try:
        cid = ''
        for k in ('admin_channel_id', 'stock_request_channel_id'):
            try:
                cid = str(db.get_setting(k, '') or '').strip()
            except Exception:
                cid = ''
            if cid.isdigit():
                break
        if cid.isdigit():
            _discord_post(cid, embed={
                'title': '📦 재고 요청 (웹)',
                'description': f"**{name}** × {qty}\n요청자: `{uname}` (`{uid}`)",
                'color': 0x3ad6a5,
                'footer': {'text': f"request #{rid}"},
            })
    except Exception:
        pass
    return redirect('/store/stock?ok=1')


@BP.route('/stock/cancel', methods=['POST'])
@login_required
def do_stock_cancel():
    if not _check_csrf():
        return redirect('/store/stock?err=csrf')
    me = _me()
    uid = str((me or {}).get('user_id') or _uid())
    try:
        rid = int(request.form.get('id') or 0)
    except Exception:
        return redirect('/store/stock?err=bad')
    try:
        conn = db.get_conn()
        conn.execute("UPDATE stock_requests SET status = 'cancelled', handled_at = CURRENT_TIMESTAMP "
                     "WHERE id = ? AND user_id = ? AND status = 'open'", (rid, uid))
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] stock cancel fail: {ex}")
        return redirect('/store/stock?err=db')
    return redirect('/store/stock?ok=cancel')


@BP.route('/reviews')
def reviews_page():
    rows, prods = [], []
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT id, username, product_name, rating, content, created_at, "
                  "(image IS NOT NULL) AS has_img FROM store_reviews ORDER BY id DESC LIMIT 500")
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
    except Exception:
        rows = []
    try:
        prods = db.get_products() or []
    except Exception:
        prods = []
    return render_template_string(
        TEMPLATE, page='reviews', me=_me(), products=prods, cats=[], rate=0, reviews=rows,
        is_admin=_is_admin_session(),
        fmt=_fmt, csrf=_csrf(), base=_base_url(),
        err=request.args.get('err'), ok=request.args.get('ok'),
        orders=[], deliveries=[], charges=[], kst=_kst().strftime('%Y.%m.%d %H:%M'))


# ============ 충전 신청 (5분 유효 · 1인 1건 · 동일 입금자명 1건) ============
@BP.route('/charge', methods=['POST'])
@login_required
def do_charge():
    if not _check_csrf():
        abort(400)
    if not _rate('charge:' + _ip(), 10, 60):
        abort(429)
    try:
        amount = int(str(request.form.get('amount') or 0).replace(',', ''))
    except Exception:
        amount = 0
    depositor = (request.form.get('depositor') or '').strip()[:20] or (session.get('store_name') or 'user')[:20]
    if amount < 1000 or amount > 500000:
        return redirect(url_for('store.me_page', err='amount'))

    # 만료된 요청 정리 (5분 경과 → expired)
    try:
        db.expire_stale_charge_requests()
    except Exception:
        pass

    # 1인 1건: 대기 중인 요청이 있으면 새로 만들지 않음
    try:
        pending = db.get_pending_charge_requests_by_user(str(_uid())) or []
    except Exception:
        pending = []
    if pending:
        return redirect(url_for('store.charge_page', rid=int(pending[0]['id'])))

    # 동일 입금자명 1건: 같은 이름의 대기 요청이 있으면 거부
    try:
        dup = db.get_pending_by_depositor(depositor)
    except Exception:
        dup = None
    if dup:
        return redirect(url_for('store.me_page', err='dupname'))

    try:
        rid = db.create_charge_request(str(_uid()), session.get('store_name') or 'user',
                                       depositor, amount, ttl_minutes=CHARGE_TTL_MINUTES)
        logger.info(f"[store] charge #{rid} {amount:,}원 / {depositor} (5분)")
    except Exception as ex:
        logger.warning(f"[store] charge fail: {ex}")
        return redirect(url_for('store.me_page', err='charge'))
    # 신청 직후 → 계좌·타이머가 있는 전용 페이지로 이동
    return redirect(url_for('store.charge_page', rid=rid))


def _load_charge(rid):
    """본인 충전 요청만 로드 (없거나 남의 것이면 None)"""
    try:
        db.expire_stale_charge_requests()
    except Exception:
        pass
    req = None
    try:
        req = db.get_charge_request(int(rid))
    except Exception:
        req = None
    if not req or str(req.get('user_id')) != str(_uid()):
        return None
    return req


@BP.route('/charge/<int:rid>')
@login_required
def charge_page(rid):
    req = _load_charge(rid)
    if not req:
        abort(404)
    left = _seconds_left(req)
    status = str(req.get('status') or 'pending')
    if status == 'pending' and left <= 0:
        try:
            db.expire_stale_charge_requests()
        except Exception:
            pass
        req = db.get_charge_request(int(rid)) or req
        status = str(req.get('status') or 'expired')
    balance = 0
    try:
        balance = int(db.get_balance(str(_uid())) or 0)
    except Exception:
        balance = 0
    return render_template_string(
        CHARGE_TEMPLATE,
        req=req, bank=_bank_info(), left=max(0, left), status=status,
        balance=balance, ttl=CHARGE_TTL_MINUTES,
        amount_fmt=_fmt(int(req.get('amount') or 0)),
        base=_base_url(), me=_me())


@BP.route('/api/charge/<int:rid>')
@login_required
def api_charge_one(rid):
    req = _load_charge(rid)
    if not req:
        return jsonify({'ok': False, 'error': 'not_found'}), 404
    left = max(0, _seconds_left(req))
    status = str(req.get('status') or 'pending')
    balance = 0
    try:
        balance = int(db.get_balance(str(_uid())) or 0)
    except Exception:
        balance = 0
    return jsonify({'ok': True, 'status': status, 'seconds_left': left,
                    'balance': balance, 'amount': int(req.get('amount') or 0)})


@BP.route('/api/charges')
@login_required
def api_charges():
    rows, bal = [], 0
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT id, amount, status, created_at FROM charge_requests "
                  "WHERE user_id=? ORDER BY id DESC LIMIT 5", (str(_uid()),))
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
    except Exception:
        pass
    try:
        bal = int(db.get_balance(str(_uid())) or 0)
    except Exception:
        pass
    return jsonify({'ok': True, 'balance': bal, 'charges': rows})


# ============ 구매 (자동 배송) ============
@BP.route('/buy/<int:pid>', methods=['POST'])
@login_required
def do_buy(pid):
    if not _check_csrf():
        abort(400)
    if not _rate('buy:' + _ip(), 20, 60):
        abort(429)
    uid, name = str(_uid()), session.get('store_name') or 'user'
    try:
        qty = max(1, min(5, int(request.form.get('qty') or 1)))
    except Exception:
        qty = 1

    product = None
    for p in db.get_products(active_only=True):
        if int(p['id']) == pid:
            product = p
            break
    if not product:
        return redirect(url_for('store.index', err='noprod'))
    try:
        stock = db.count_sellable_keys(pid)
    except Exception:
        stock = 0
    if stock < qty:
        return redirect(url_for('store.index', err='stock'))

    try:
        rate = int(db.get_tier_discount(uid) or 0)
    except Exception:
        rate = 0
    unit = _unit_price(product, rate)
    total = unit * qty
    try:
        balance = int(db.get_balance(uid) or 0)
    except Exception:
        balance = 0
    if balance < total:
        return redirect(url_for('store.index', err='point'))

    try:
        if total > 0 and not db.deduct_balance(uid, total, trans_type='purchase',
                                               description=f"웹 구매 {product['name']} x{qty}"):
            return redirect(url_for('store.index', err='point'))
        order_id = db.create_order(uid, name, pid, product['name'], total, source='web')
    except Exception as ex:
        logger.warning(f"[store] order fail: {ex}")
        return redirect(url_for('store.index', err='order'))

    keys = []
    for _ in range(qty):
        try:
            k = db.get_available_key(pid)
        except Exception:
            k = None
        if not k:
            break
        try:
            conn = db.get_conn()
            c = conn.cursor()
            c.execute('UPDATE keys SET used=1, order_id=? WHERE id=?', (order_id, k['id']))
            conn.commit()
            conn.close()
        except Exception:
            pass
        keys.append(k)

    if not keys:
        try:
            db.add_balance(uid, name, total, trans_type='refund', description='재고 소진 환불')
            db.update_order_status(order_id, 'cancelled')
        except Exception:
            pass
        return redirect(url_for('store.index', err='stock'))
    if len(keys) < qty:
        try:
            refund = int(total * (qty - len(keys)) / qty)
            if refund > 0:
                db.add_balance(uid, name, refund, trans_type='refund',
                               description=f'부분 환불 ({len(keys)}/{qty})')
        except Exception:
            pass

    try:
        db.update_order_status(order_id, 'completed', key_id=keys[0]['id'])
    except Exception:
        pass

    links = []
    for k in keys:
        content, fname, fdata = '', '', None
        try:
            if (k.get('file_size') or 0) > 0:
                got = db.get_key_file(k['id'])
                if got:
                    fname, fdata = got
                    content = fdata.decode('utf-8', errors='ignore')
            else:
                content = (k.get('key_value') or '').strip()
        except Exception:
            content = (k.get('key_value') or '').strip()
        try:
            token, pin = db.create_delivery(order_id, uid, product['name'], content=content,
                                            file_name=fname, file_data=fdata, amount=total)
            links.append({'url': f"/p/{token}", 'pin': pin})
        except Exception as ex:
            logger.warning(f"[store] delivery fail: {ex}")

    _notify_purchase(order_id, name, product['name'], total, len(keys), uid=str(uid), pid=pid)

    try:

        import main as _m2

        _m2._stock_board_sync()  # board_after_purchase

    except Exception:

        pass
    try:
        session['store_deliveries'] = (links + (session.get('store_deliveries') or []))[:10]
    except Exception:
        pass
    try:
        _dm(uid, embed={
            'title': '구매 완료 · 웹 스토어',
            'description': f"**{product['name']}** × {len(keys)}개 자동 배송되었습니다.",
            'color': 0x3AD6A5,
            'fields': [{'name': f'쿠키 {i+1}',
                        'value': f"[전달 페이지 열기]({_base_url()}{l['url']}) · PIN `{l['pin']}`",
                        'inline': False} for i, l in enumerate(links)][:5],
            'footer': {'text': 'APEX VENDING · WEB'},
        })
    except Exception:
        pass
    try:
        _admin_push('구매 발생', '상품 #%s · %s개' % (pid, locals().get('qty', 1)))
    except Exception:
        pass
    return redirect(url_for('store.me_page', ok='buy'))


# ============ 자체 계정 (ID / 비밀번호) ============
def _ensure_accounts():
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("""CREATE TABLE IF NOT EXISTS store_accounts (
            username TEXT PRIMARY KEY COLLATE NOCASE,
            pw_hash TEXT NOT NULL, salt TEXT NOT NULL,
            discord_id TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_login TEXT)""")
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] accounts schema: {ex}")


try:
    _ensure_accounts()
except Exception:
    pass

import hashlib
import hmac


def _pw_hash(pw, salt_hex):
    return hashlib.pbkdf2_hmac('sha256', str(pw).encode('utf-8'),
                               bytes.fromhex(salt_hex), 200000).hex()


def _login_success(username, discord_id):
    session.clear()
    session.permanent = True
    session['store_uid'] = str(discord_id) if (discord_id or '').isdigit() else f"web:{username.lower()}"
    session['store_name'] = username
    try:
        db.get_or_create_user(session['store_uid'], username)
    except Exception:
        pass
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("UPDATE store_accounts SET last_login=datetime('now') WHERE username=?", (username,))
        conn.commit()
        conn.close()
    except Exception:
        pass


@BP.route('/signup', methods=['POST'])
def do_signup():
    if not _check_csrf():
        abort(400)
    if not _rate('signup:' + _ip(), 5, 600):
        return redirect(url_for('store.page_login', err='slow'))
    try:
        _ip_limit = int(float(db.get_setting('signup_ip_limit', '2') or 2))
    except Exception:
        _ip_limit = 2
    if _ip_limit > 0 and db.ip_signup_count(_ip()) >= _ip_limit:
        return redirect(url_for('store.page_login', err='ip'))
    u = (request.form.get('username') or '').strip()
    pw = (request.form.get('password') or '')
    pw2 = (request.form.get('password2') or '')
    did = ''  # 가입 단계에서는 디스코드 연동 불가 (DM 인증 후에만)
    if not (3 <= len(u) <= 20) or not u.replace('_', '').replace('-', '').isalnum():
        return redirect(url_for('store.page_login', err='id'))
    if len(pw) < 8 or pw != pw2:
        return redirect(url_for('store.page_login', err='pw'))
    if did and not did.isdigit():
        return redirect(url_for('store.page_login', err='disid'))
    salt = secrets.token_hex(16)
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT 1 FROM store_accounts WHERE username=?", (u,))
        if c.fetchone():
            conn.close()
            return redirect(url_for('store.page_login', err='exists'))
        c.execute("INSERT INTO store_accounts (username, pw_hash, salt, discord_id) VALUES (?,?,?,?)",
                  (u, _pw_hash(pw, salt), salt, did or None))
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] signup: {ex}")
        return redirect(url_for('store.page_login', err='save'))
    try:
        db.record_signup_ip(u, _ip())
    except Exception:
        pass
    _login_success(u, did)
    return redirect(url_for('store.index', ok='signup'))


@BP.route('/login', methods=['POST'])
def do_login():
    if not _check_csrf():
        abort(400)
    u = (request.form.get('username') or '').strip()
    pw = (request.form.get('password') or '')
    key = f'login:{_ip()}:{u.lower()}'
    if not _rate(key, 6, 300):
        return redirect(url_for('store.page_login', err='lock'))
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT username, pw_hash, salt, discord_id, IFNULL(verified,0) AS ver "
                  "FROM store_accounts WHERE username=?", (u,))
        row = c.fetchone()
        conn.close()
    except Exception:
        row = None
    if not row or not hmac.compare_digest(_pw_hash(pw, row['salt']), row['pw_hash']):
        return redirect(url_for('store.page_login', err='bad'))
    _login_success(row['username'], row['discord_id'] if row['ver'] else '')
    return redirect(url_for('store.index', ok='login'))


@BP.route('/account/password', methods=['POST'])
@login_required
def change_pw():
    if not _check_csrf():
        abort(400)
    if not _rate('chpw:' + _ip(), 5, 600):
        return redirect(url_for('store.me_page', err='slow'))
    cur = request.form.get('current') or ''
    new = request.form.get('new') or ''
    new2 = request.form.get('new2') or ''
    u = session.get('store_name') or ''
    if len(new) < 8 or new != new2:
        return redirect(url_for('store.me_page', err='pw'))
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT pw_hash, salt FROM store_accounts WHERE username=?", (u,))
        row = c.fetchone()
        if not row or not hmac.compare_digest(_pw_hash(cur, row['salt']), row['pw_hash']):
            conn.close()
            return redirect(url_for('store.me_page', err='cur'))
        salt = secrets.token_hex(16)
        c.execute("UPDATE store_accounts SET pw_hash=?, salt=? WHERE username=?",
                  (_pw_hash(new, salt), salt, u))
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] chpw: {ex}")
        return redirect(url_for('store.me_page', err='save'))
    try:
        db.log_action(u, '웹 비밀번호 변경', '')
    except Exception:
        pass
    return redirect(url_for('store.me_page', ok='pw'))


@BP.route('/account/discord', methods=['POST'])
@login_required
def change_discord():
    abort(403)  # 직접 연동 금지: 반드시 DM 인증(/account/discord/request)을 거쳐야 함
    if not _check_csrf():
        abort(400)
    if not _rate('chdc:' + _ip(), 5, 600):
        return redirect(url_for('store.me_page', err='slow'))
    did = (request.form.get('discord_id') or '').strip()
    if did and not did.isdigit():
        return redirect(url_for('store.me_page', err='disid'))
    u = session.get('store_name') or ''
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("UPDATE store_accounts SET discord_id=? WHERE username=?", (did or None, u))
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] chdiscord: {ex}")
        return redirect(url_for('store.me_page', err='save'))
    session['store_uid'] = did if did else f"web:{u.lower()}"
    try:
        db.get_or_create_user(session['store_uid'], u)
    except Exception:
        pass
    try:
        db.log_action(u, '디스코드 ID 변경', did or '해제')
    except Exception:
        pass
    return redirect(url_for('store.me_page', ok='discord'))


# ============ 디스코드 연동 (DM 인증 코드) ============
def _ensure_accounts_v2():
    for ddl in (
        "ALTER TABLE store_accounts ADD COLUMN verified INTEGER DEFAULT 0",
        "ALTER TABLE store_accounts ADD COLUMN vcode TEXT",
        "ALTER TABLE store_accounts ADD COLUMN vexp TEXT",
    ):
        try:
            conn = db.get_conn()
            c = conn.cursor()
            c.execute(ddl)
            conn.commit()
            conn.close()
        except Exception:
            pass


try:
    _ensure_accounts_v2()
except Exception:
    pass


@BP.route('/account/discord/request', methods=['POST'])
@login_required
def discord_link_request():
    if _discord_link_off():
        return redirect(url_for('store.me_page', err='discordoff'))
    """디스코드 ID 소유 확인용 인증코드를 DM으로 발송"""
    if not _check_csrf():
        abort(400)
    if not _rate('lnk:' + _ip(), 3, 600):
        return redirect(url_for('store.me_page', err='slow'))
    did = (request.form.get('discord_id') or '').strip()
    u = session.get('store_name') or ''
    if not did.isdigit() or not (17 <= len(did) <= 20):
        return redirect(url_for('store.me_page', err='disid'))
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT username FROM store_accounts WHERE discord_id=? AND username<>?",
                  (did, u))
        if c.fetchone():
            conn.close()
            return redirect(url_for('store.me_page', err='taken'))
        code = f"{secrets.randbelow(900000) + 100000}"
        for _try in range(4):
            try:
                c.execute("UPDATE store_accounts SET discord_id=?, verified=0, vcode=?, "
                          "vexp=datetime('now','+10 minutes') WHERE username=?", (did, code, u))
                conn.commit()
                break
            except Exception as _le:
                if 'locked' in str(_le).lower() and _try < 3:
                    time.sleep(0.6 * (_try + 1))
                    continue
                raise
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] link req: {ex}")
        return redirect(url_for('store.me_page', err='save'))
    ok = _dm(did, embed={
        'title': 'APEX 로블쿠키 · 디스코드 연동 인증',
        'description': f"인증코드: **`{code}`**\n-# 10분 내 입력해 주세요",
        'color': 0x3AD6A5,
        'fields': [
            {'name': '▸ 사이트 바로가기',
             'value': f"[APEX 로블쿠키 스토어]({_base_url()}/store/me)" if _base_url() else '-',
             'inline': False},
            {'name': '▸ 안내', 'value': '본인이 요청하지 않았다면 이 메시지를 무시하세요.', 'inline': False},
        ],
        'footer': {'text': 'APEX 로블쿠키 · 보안'},
    })
    if not ok:
        # DM 발송 실패 → 연동하지 않음 (타인 디스코드 ID 도용 방지)
        return redirect(url_for('store.me_page', err='dmfail'))
    return redirect(url_for('store.me_page', ok='sent'))


@BP.route('/account/discord/verify', methods=['POST'])
@login_required
def discord_link_verify():
    if _discord_link_off():
        return redirect(url_for('store.me_page', err='discordoff'))
    """DM 인증코드 확인 → 연동 확정"""
    if not _check_csrf():
        abort(400)
    if not _rate('vfy:' + _ip(), 6, 600):
        return redirect(url_for('store.me_page', err='slow'))
    code = (request.form.get('code') or '').strip()
    u = session.get('store_name') or ''
    if not code.isdigit() or len(code) != 6:
        return redirect(url_for('store.me_page', err='code'))
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT discord_id, vcode FROM store_accounts WHERE username=? "
                  "AND vcode IS NOT NULL AND vexp > datetime('now')", (u,))
        row = c.fetchone()
        if not row or not hmac.compare_digest(str(row['vcode']), code):
            conn.close()
            return redirect(url_for('store.me_page', err='code'))
        c.execute("UPDATE store_accounts SET verified=1, vcode=NULL, vexp=NULL WHERE username=?", (u,))
        conn.commit()
        conn.close()
        did = str(row['discord_id'])
    except Exception as ex:
        logger.warning(f"[store] link verify: {ex}")
        return redirect(url_for('store.me_page', err='save'))
    session['store_uid'] = did
    try:
        db.get_or_create_user(did, u)
    except Exception:
        pass
    try:
        db.log_action(u, '디스코드 연동 인증 완료', did)
    except Exception:
        pass
    return redirect(url_for('store.me_page', ok='linked'))


@BP.route('/account/discord/unlink', methods=['POST'])
@login_required
def discord_unlink():
    if not _check_csrf():
        abort(400)
    u = session.get('store_name') or ''
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("UPDATE store_accounts SET discord_id=NULL, verified=0, vcode=NULL, vexp=NULL "
                  "WHERE username=?", (u,))
        conn.commit()
        conn.close()
    except Exception:
        pass
    session['store_uid'] = f"web:{u.lower()}"
    return redirect(url_for('store.me_page', ok='unlinked'))


def _do_purchase(uid, name, pid, qty=1):
    """구매 실행(장바구니용) → (ok, links, err)"""
    qty = max(1, min(5, int(qty or 1)))
    product = None
    for p in db.get_products(active_only=True):
        if int(p['id']) == int(pid):
            product = p
            break
    if not product:
        return False, [], 'noprod'
    try:
        stock = db.count_sellable_keys(pid)
    except Exception:
        stock = 0
    if stock < qty:
        return False, [], 'stock'
    try:
        rate = int(db.get_tier_discount(uid) or 0)
    except Exception:
        rate = 0
    unit = _unit_price(product, rate)
    total = unit * qty
    try:
        if total > 0 and not db.deduct_balance(uid, total, trans_type='purchase',
                                               description=f"웹 구매 {product['name']} x{qty}"):
            return False, [], 'point'
        order_id = db.create_order(uid, name, pid, product['name'], total, source='web')
    except Exception as ex:
        logger.warning(f"[store] cart order: {ex}")
        return False, [], 'order'
    keys = []
    for _ in range(qty):
        try:
            k = db.get_available_key(pid)
        except Exception:
            k = None
        if not k:
            break
        try:
            conn = db.get_conn()
            c = conn.cursor()
            c.execute('UPDATE keys SET used=1, order_id=? WHERE id=?', (order_id, k['id']))
            conn.commit()
            conn.close()
        except Exception:
            pass
        keys.append(k)
    if not keys:
        try:
            db.add_balance(uid, name, total, trans_type='refund', description='재고 소진 환불')
            db.update_order_status(order_id, 'cancelled')
        except Exception:
            pass
        return False, [], 'stock'
    try:
        db.update_order_status(order_id, 'completed', key_id=keys[0]['id'])
    except Exception:
        pass
    links = []
    for k in keys:
        content, fname, fdata = '', '', None
        try:
            if (k.get('file_size') or 0) > 0:
                got = db.get_key_file(k['id'])
                if got:
                    fname, fdata = got
                    content = fdata.decode('utf-8', errors='ignore')
            else:
                content = (k.get('key_value') or '').strip()
        except Exception:
            content = (k.get('key_value') or '').strip()
        try:
            token, pin = db.create_delivery(order_id, uid, product['name'], content=content,
                                           file_name=fname, file_data=fdata, amount=total)
            links.append({'url': f"/p/{token}", 'pin': pin, 'name': product['name']})
        except Exception as ex:
            logger.warning(f"[store] cart delivery: {ex}")
    _notify_purchase(order_id, name, product['name'], total, len(keys), uid=str(uid), pid=pid)
    try:
        import main as _m2
        _m2._stock_board_sync()  # board_after_purchase
    except Exception:
        pass
    return True, links, ''


@BP.route('/cart/add', methods=['POST'])
@login_required
def cart_add():
    if not _check_csrf():
        abort(400)
    try:
        pid = int(request.form.get('pid') or 0)
        qty = max(1, min(5, int(request.form.get('qty') or 1)))
    except Exception:
        return redirect(url_for('store.index'))
    if pid:
        cart = dict(session.get('cart') or {})
        cart[str(pid)] = min(5, int(cart.get(str(pid), 0)) + qty)
        session['cart'] = cart
    return redirect(url_for('store.index', ok='cart'))


@BP.route('/cart', methods=['GET'])
@login_required
def cart_page():
    me = _me()
    cart = session.get('cart') or {}
    prod = {int(p['id']): p for p in db.get_products(active_only=True)}
    try:
        rate = int(db.get_tier_discount(_uid()) or 0)
    except Exception:
        rate = 0
    items, total = [], 0
    for pid, q in cart.items():
        p = prod.get(int(pid))
        if not p:
            continue
        unit = _unit_price(p, rate)
        sub = unit * int(q)
        total += sub
        items.append({'id': p['id'], 'name': p['name'], 'qty': int(q), 'unit': unit, 'sub': sub})
    try:
        bal = int(db.get_balance(_uid()) or 0)
    except Exception:
        bal = 0

    # 쿠폰 (세션에 저장된 코드 검증)
    coupon_code, coupon_disc, coupon_msg = '', 0, ''
    _code = str(session.get('coupon') or '').strip().upper()
    if _code and total > 0:
        try:
            _okc, _disc, _msg = db.coupon_check(_code, str(_uid()), total)
        except Exception:
            _okc, _disc, _msg = False, 0, ''
        if _okc:
            coupon_code, coupon_disc = _code, _disc
        else:
            coupon_msg = _msg
            session.pop('coupon', None)
    pay_total = max(0, total - coupon_disc)

    return render_template_string(
        TEMPLATE, page='cart', me=me, products=[], cats=[], rate=rate, fmt=_fmt,
        csrf=_csrf(), err=request.args.get('err'), ok=request.args.get('ok'),
        base=_base_url(), reviews=[], orders=[], deliveries=[], charges=[],
        cart_items=items, cart_total=total, balance=bal, hot_ids=[], live=[], stats={},
        coupon_code=coupon_code, coupon_disc=coupon_disc, coupon_msg=coupon_msg,
        pay_total=pay_total,
        kst=_kst().strftime('%Y.%m.%d %H:%M'))


@BP.route('/cart/remove', methods=['POST'])
@login_required
def cart_remove():
    if not _check_csrf():
        abort(400)
    cart = dict(session.get('cart') or {})
    cart.pop(str(request.form.get('pid') or ''), None)
    session['cart'] = cart
    return redirect(url_for('store.cart_page'))


@BP.route('/cart/coupon', methods=['POST'])
@login_required
def cart_coupon():
    if not _check_csrf():
        abort(400)
    code = (request.form.get('code') or '').strip().upper()[:32]
    if code:
        session['coupon'] = code
    return redirect(url_for('store.cart_page', ok='coupon'))


@BP.route('/cart/coupon/clear', methods=['POST'])
@login_required
def cart_coupon_clear():
    if not _check_csrf():
        abort(400)
    session.pop('coupon', None)
    return redirect(url_for('store.cart_page'))


@BP.route('/cart/checkout', methods=['POST'])
@login_required
def cart_checkout():
    if not _check_csrf():
        abort(400)
    if not _rate('co:' + _ip(), 10, 60):
        abort(429)
    cart = dict(session.get('cart') or {})
    if not cart:
        return redirect(url_for('store.cart_page', err='empty'))
    uid, name = str(_uid()), session.get('store_name') or 'user'
    try:
        _rate_now = int(db.get_tier_discount(uid) or 0)
    except Exception:
        _rate_now = 0
    _pmap, _plist = {}, {}
    for p in db.get_products(active_only=True):
        _pmap[int(p['id'])] = _unit_price(p, _rate_now)
        _plist[int(p['id'])] = p.get('name') or ''
    links, fails, purchased_total = [], [], 0
    for pid, q in list(cart.items()):
        ok, ls, err = _do_purchase(uid, name, int(pid), int(q))
        if ok:
            links.extend(ls)
            cart.pop(pid, None)
            try:
                purchased_total += int(_pmap.get(int(pid), 0)) * int(q)
            except Exception:
                pass
        else:
            fails.append(err)
    session['cart'] = cart
    if links:
        session['store_deliveries'] = (links + (session.get('store_deliveries') or []))[:20]

    # ── 쿠폰 적용 (실제 결제된 금액 기준으로 할인액 환급) ──
    _code = str(session.get('coupon') or '').strip().upper()
    if links and _code and purchased_total > 0:
        try:
            _okc, _disc, _msg = db.coupon_check(_code, uid, purchased_total)
            if _okc and _disc > 0:
                db.add_balance(uid, name, _disc, trans_type='coupon',
                               description='쿠폰 %s 사용 (-%dP)' % (_code, _disc))
                db.coupon_mark_used(_code)
                session.pop('coupon', None)
                logger.info('[store] coupon %s used by %s: -%dP' % (_code, uid, _disc))
        except Exception as ex:
            logger.warning('[store] coupon apply: %s' % ex)

    if not links:
        return redirect(url_for('store.cart_page', err=(fails[0] if fails else 'fail')))
    try:
        _admin_push('구매 발생', '상품 #%s · %s개' % (pid, locals().get('qty', 1)))
    except Exception:
        pass
    return redirect(url_for('store.me_page', ok='buy'))


def start_review_request_loop():
    """배송 후 N분 지난 구매에 후기 요청 DM (관리자 설정으로 ON/OFF)"""
    import threading as _th

    def _loop():
        import time as _t
        _t.sleep(90)
        while True:
            try:
                on = str(db.get_setting('review_req_enabled', '1') or '1').strip().lower()
                if on in ('1', 'true', 'on', 'yes'):
                    try:
                        mins = int(float(db.get_setting('review_req_delay_min', '45') or 45))
                    except Exception:
                        mins = 45
                    try:
                        pt = int(float(db.get_setting('review_reward_points', '50') or 50))
                    except Exception:
                        pt = 50
                    base = (_base_url() or 'https://apex-cookie.shop').rstrip('/')
                    if 'apex-cookie.shop' not in base:
                        base = 'https://apex-cookie.shop'
                    since = str(db.get_setting('review_req_since', '') or '').strip()
                    for row in db.pending_review_requests(minutes=mins, limit=10):
                        uid = str(row.get('user_id') or '').strip()
                        # 기준 시점 이전(과거 구매) 건은 발송하지 않음
                        if since and str(row.get('created_at') or '') < since:
                            db.mark_review_req_sent(row['id'])
                            continue
                        if not uid:
                            db.mark_review_req_sent(row['id'])
                            continue
                        try:
                            _dm(uid, embed={
                                'title': '후기 작성하고 %dP 받기' % pt,
                                'description': ('구매하신 **%s** 은(는) 만족하셨나요?\n'
                                                '후기를 남겨주시면 **%dP**를 즉시 지급해 드립니다.'
                                                % (row.get('product_name') or '상품', pt)),
                                'color': 0xF0C75E,
                                'fields': [
                                    {'name': '▸ 작성 혜택', 'value': '%dP 즉시 지급 (1일 2회까지)' % pt, 'inline': False},
                                    {'name': '▸ 작성하러 가기', 'value': base + '/store/reviews', 'inline': False},
                                ],
                                'footer': {'text': 'APEX 로블쿠키'},
                            })
                        except Exception as _e:
                            logger.warning('[store] review dm: %s' % _e)
                        db.mark_review_req_sent(row['id'])
            except Exception as ex:
                logger.warning('[store] review loop: %s' % ex)
            _t.sleep(300)

    t = _th.Thread(target=_loop, daemon=True, name='review-request')
    t.start()
    logger.info('[store] 후기 요청 DM 루프 시작')
    return t


# ============ 등록 ============
def register(app):
    try:
        app.config.setdefault('SESSION_COOKIE_HTTPONLY', True)
        app.config.setdefault('SESSION_COOKIE_SAMESITE', 'Lax')
        app.config.setdefault('PERMANENT_SESSION_LIFETIME', 60 * 60 * 24 * 30)
    except Exception:
        pass
    app.register_blueprint(BP)
    logger.info("[store] /store 등록 완료")


_TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates', 'store.html')
TEMPLATE = ''
try:
    with open(_TEMPLATE_PATH, encoding='utf-8') as _f:
        TEMPLATE = _f.read()
except Exception as _e:
    logger.error(f"[store] 템플릿 로드 실패: {_e}")


# ============ 리뷰 (작성 + 이미지) ============
def _ensure_review_schema():
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("""CREATE TABLE IF NOT EXISTS store_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT, username TEXT, product_id INTEGER, product_name TEXT,
            rating INTEGER, content TEXT, image BLOB, image_type TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] review schema: {ex}")


try:
    _ensure_review_schema()
except Exception:
    pass

ALLOWED_IMG = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp'}
MAX_IMG = 2 * 1024 * 1024


@BP.route('/reviews', methods=['POST'])
@login_required
def do_review():
    if not _check_csrf():
        abort(400)
    if not _rate('review:' + _ip(), 10, 300):
        return redirect(url_for('store.reviews_page', err='rate'))
    try:
        rating = max(1, min(5, int(request.form.get('rating') or 5)))
    except Exception:
        rating = 5
    content = (request.form.get('content') or '').strip()
    pid = (request.form.get('product_id') or request.form.get('pid') or '').strip()
    if len(''.join(content.split())) < 5:
        return redirect(url_for('store.reviews_page', err='short'))

    # 상품 필수 + 구매 상품당 1개 제한
    if not str(pid).isdigit():
        return redirect(url_for('store.reviews_page', err='needprod'))
    try:
        _c0 = db.get_conn()
        _dup = _c0.execute("SELECT id FROM store_reviews WHERE user_id=? AND product_id=? LIMIT 1",
                           (str(_uid()), int(pid))).fetchone()
        _c0.close()
    except Exception:
        _dup = None
    if _dup:
        return redirect(url_for('store.reviews_page', err='already'))

    image, itype, img_warn = None, None, ''
    f = request.files.get('image')
    if f and f.filename:
        mime = (f.mimetype or '').lower()
        data = f.read(MAX_IMG + 1)
        if len(data) > MAX_IMG:
            img_warn = 'imgsize'          # 내용은 저장하고 이미지만 제외
        elif len(data) < 24:
            img_warn = 'imgbad'
        else:
            head = data[:12]
            # 매직바이트로 실제 형식 판별 (mimetype 이 부정확해도 통과)
            if head[:4] == b'\x89PNG':
                itype = 'image/png'
            elif head[:2] == b'\xff\xd8':
                itype = 'image/jpeg'
            elif head[:4] == b'RIFF' and data[8:12] == b'WEBP':
                itype = 'image/webp'
            else:
                itype = None
            if itype:
                image = data
            else:
                img_warn = 'imgtype'

    pname = ''
    try:
        for p in db.get_products():
            if str(p['id']) == str(pid):
                pname = p['name']
                break
    except Exception:
        pass

    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("INSERT INTO store_reviews (user_id, username, product_id, product_name, rating, "
                  "content, image, image_type) VALUES (?,?,?,?,?,?,?,?)",
                  (str(_uid()), session.get('store_name') or 'user',
                   int(pid) if str(pid).isdigit() else None, pname, rating, content[:800], image, itype))
        conn.commit()
        conn.close()
        try:
            _admin_push('새 후기 등록', '%s · %s · %s★' % (session.get('store_name') or 'user', pname, rating))
        except Exception:
            pass
    except Exception as ex:
        logger.warning(f"[store] review save: {ex}")
        return redirect(url_for('store.reviews_page', err='review'))

    # ── 리뷰 보상 (기본 50P · 1일 2회) ──
    _reward, _note = 0, ''
    try:
        _pt = int(float(db.get_setting('review_reward_points', '50') or 50))
    except Exception:
        _pt = 50
    try:
        _lim = int(float(db.get_setting('review_reward_daily_limit', '2') or 2))
    except Exception:
        _lim = 2
    if _pt > 0:
        _today = 0
        try:
            _c1 = db.get_conn()
            _today = int(_c1.execute(
                "SELECT COUNT(*) FROM transactions WHERE user_id=? AND type='review' "
                "AND date(created_at,'+9 hours')=date('now','+9 hours')",
                (str(_uid()),)).fetchone()[0])
            _c1.close()
        except Exception:
            _today = 0
        if _lim <= 0 or _today < _lim:
            try:
                db.add_balance(str(_uid()), session.get('store_name') or 'user', _pt,
                               trans_type='review', description='후기 작성 보상')
                _reward = _pt
            except Exception as ex:
                logger.warning(f"[store] review reward: {ex}")
        else:
            _note = 'daily'

    cid = str(db.get_setting('review_channel_id', '') or '').strip()
    if cid.isdigit():
        # 봇과 동일한 이미지 카드로 게시 (웹 후기)
        _png = None
        try:
            import card_render as _cards
            _spec = _cards.review_spec(
                brand='APEX VENDING',
                user=session.get('store_name') or 'user',
                product=pname or '상품',
                category='웹 스토어',
                stars=rating,
                ticket_no='WEB-%05d' % (int(time.time()) % 100000),
                text=content[:400])
            _png = _cards.render_card(_spec)
        except Exception as _e:
            logger.warning(f"[store] review card: {_e}")
        if _png and _discord_post_file(cid, _png, {
                'color': 0xE6B64A,
                'author': {'name': 'APEX VENDING · 웹 후기'},
                'image': {'url': 'attachment://review.png'}}, filename='review.png'):
            return redirect(url_for('store.reviews_page', ok='review', pt=_reward, note=_note))
        _discord_post(cid, embed={
            'title': '새 후기 (웹)',
            'description': content[:600],
            'color': 0xE6B64A,
            'fields': [
                {'name': '▸ 상품', 'value': pname or '-', 'inline': True},
                {'name': '▸ 별점', 'value': '★' * rating, 'inline': True},
                {'name': '▸ 작성자', 'value': session.get('store_name') or 'user', 'inline': True},
            ],
            'footer': {'text': 'APEX 로블쿠키 · 후기'},
        })
    return redirect(url_for('store.reviews_page', ok=('review_img' if image else 'review'),
                            warn=(img_warn or ''), pt=_reward, note=_note))


@BP.route('/reviews/<int:rid>/delete', methods=['POST'])
def review_delete(rid):
    """관리자 후기 삭제"""
    if not _is_admin_session():
        abort(403)
    if not _check_csrf():
        abort(400)
    try:
        conn = db.get_conn()
        conn.execute("DELETE FROM store_reviews WHERE id=?", (int(rid),))
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] review delete: {ex}")
        return redirect(url_for('store.reviews_page', err='review'))
    return redirect(url_for('store.reviews_page', ok='deleted'))


@BP.route('/reviews/bulk', methods=['POST'])
def reviews_bulk():
    """관리자 일괄 등록"""
    if not _is_admin_session():
        abort(403)
    if not _check_csrf():
        abort(400)
    raw = (request.form.get('lines') or '').strip()
    if not raw:
        return redirect(url_for('store.reviews_page', err='bulkempty'))
    added = 0
    try:
        conn = db.get_conn()
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = [x.strip() for x in line.split('|')]
            rating, name, pname, content = 5, '', '', ''
            if len(parts) >= 4:
                try:
                    rating = max(1, min(5, int(parts[0])))
                except Exception:
                    rating = 5
                name, pname, content = parts[1], parts[2], '|'.join(parts[3:])
            elif len(parts) == 3:
                try:
                    rating = max(1, min(5, int(parts[0])))
                except Exception:
                    rating = 5
                name, content = parts[1], parts[2]
            else:
                name = parts[0] if parts else ''
                content = parts[1] if len(parts) > 1 else ''
            content = content.strip()[:800]
            if len(content) < 2:
                continue
            conn.execute(
                "INSERT INTO store_reviews (user_id, username, product_id, product_name, "
                "rating, content) VALUES (?,?,?,?,?,?)",
                ('admin', (name or '구매자')[:40], None, pname[:80], rating, content))
            added += 1
        conn.commit()
        conn.close()
    except Exception as ex:
        logger.warning(f"[store] review bulk: {ex}")
        return redirect(url_for('store.reviews_page', err='review'))
    return redirect(url_for('store.reviews_page', ok='bulk%d' % added))


@BP.route('/review-image/<int:rid>')
def review_image(rid):
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT image, image_type FROM store_reviews WHERE id=?", (int(rid),))
        row = c.fetchone()
        conn.close()
        if not row or not row['image']:
            abort(404)
        return send_file(io.BytesIO(bytes(row['image'])),
                         mimetype=row['image_type'] or 'image/jpeg', max_age=86400)
    except Exception:
        abort(404)


@BP.route('/logs')
def logs_page():
    """구매로그 — 스토어 레이아웃 안에서 표시 (타임라인 카드)"""
    try:
        conn = db.get_conn()
        rows = conn.execute(
            "SELECT product_name, amount, created_at, IFNULL(source,'web') AS source, "
            "       IFNULL(username,'') AS username "
            "FROM orders ORDER BY id DESC LIMIT 1000").fetchall()
        conn.close()
    except Exception as e:
        logger.warning(f"[store] logs: {e}")
        rows = []

    def _mask(name):
        name = str(name or '').strip() or '고객'
        if len(name) <= 2:
            return name[0] + '*' * max(1, len(name) - 1)
        return name[:2] + '*' * (len(name) - 2)

    cards = []
    for idx, r in enumerate(rows, 1):
        d = dict(r)
        try:
            amt = int(d.get('amount') or 0)
        except Exception:
            amt = 0
        src = '웹' if str(d.get('source') or 'web') == 'web' else '봇'
        stamp = str(d.get('created_at') or '')
        cards.append(
            '<div class="lg-item" style="animation-delay:%dms"><div class="lg-dot"></div>'
            '<div class="lg-card"><div class="lg-top">'
            '<div class="lg-name">%s</div><div class="lg-amt">%s<span>P</span></div></div>'
            '<div class="lg-meta"><span class="lg-user">%s</span><span class="lg-sep"></span>'
            '<span>%s</span><span class="lg-badge">%s</span></div></div></div>'
            % (min(idx * 8, 500), (d.get('product_name') or '상품'),
               f'{amt:,}', _mask(d.get('username')), stamp[:16], src))

    logs_html = ''.join(cards) or '<div class="lg-empty">아직 구매 내역이 없습니다.</div>'
    return render_template_string(
        TEMPLATE, page='logs', me=_me(), products=[], cats=[], rate=0, reviews=[],
        fmt=_fmt, csrf=_csrf(), base=_base_url(), err=None, ok=None,
        is_admin=_is_admin_session(), orders=[], deliveries=[], charges=[],
        logs_html=logs_html, logs_count=len(cards),
        kst=_kst().strftime('%Y.%m.%d %H:%M'))


# ============ 입고 알림 신청 / 웹푸시 ============
def _vapid_key_b64(priv_pem):
    """PEM/기존 base64 키를 py_vapid 가 읽는 base64url(DER, PKCS8) 문자열로 변환"""
    try:
        txt = str(priv_pem or '').strip()
        if not txt:
            return ''
        if 'BEGIN' not in txt:
            return txt
        from cryptography.hazmat.primitives import serialization as _ser
        import base64 as _b64
        key = _ser.load_pem_private_key(txt.encode(), password=None)
        der = key.private_bytes(_ser.Encoding.DER, _ser.PrivateFormat.PKCS8, _ser.NoEncryption())
        return _b64.urlsafe_b64encode(der).decode().rstrip('=')
    except Exception as e:
        logger.warning(f"[PUSH] key convert: {e}")
        return ''


def _ensure_vapid():
    """VAPID 키 조회 (환경변수 우선 → DB → 신규 생성)

    DB 복원/교체 시 키가 바뀌면 기존 구독이 전부 무효가 되므로,
    운영 배포에서는 VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY 환경변수 사용을 권장.
    """
    try:
        env_pub = (os.getenv('VAPID_PUBLIC_KEY') or '').strip()
        env_priv = (os.getenv('VAPID_PRIVATE_KEY') or '').strip()
        if env_pub and env_priv:
            return env_pub, (_vapid_key_b64(env_priv) or env_priv)
        pub = str(db.get_setting('vapid_public', '') or '').strip()
        priv = str(db.get_setting('vapid_private', '') or '').strip()
        if pub and priv:
            return pub, (_vapid_key_b64(priv) or priv)
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization
        import base64
        key = ec.generate_private_key(ec.SECP256R1())
        priv_pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()).decode()
        raw = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        pub_b64 = base64.urlsafe_b64encode(raw).decode().rstrip('=')
        db.set_setting('vapid_public', pub_b64)
        db.set_setting('vapid_private', priv_pem)
        return pub_b64, (_vapid_key_b64(priv_pem) or priv_pem)
    except Exception as e:
        logger.warning(f"[PUSH] vapid: {e}")
        return '', ''


@BP.route('/push/key')
def push_key():
    pub, _ = _ensure_vapid()
    return jsonify({'key': pub})


def _ps_file():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'push_subs.json')


def _ps_load():
    try:
        with open(_ps_file(), encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _ps_save(uid, endpoint, sub):
    data = _ps_load()
    data[endpoint] = {'user_id': str(uid), 'data': sub}
    try:
        os.makedirs(os.path.dirname(_ps_file()), exist_ok=True)
        with open(_ps_file(), 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        logger.warning(f'[PUSH] save json: {e}')


@BP.route('/push/subscribe', methods=['POST'])
def push_subscribe():
    me = _me()
    if not me:
        if _is_admin_session():
            me = _admin_me()
        else:
            return jsonify({'success': False, 'error': 'login'}), 401
    sub = request.get_json(silent=True) or {}
    endpoint = str(sub.get('endpoint') or '').strip()
    if not endpoint:
        return jsonify({'success': False, 'error': 'bad'}), 400
    try:
        conn = db.get_conn()
        conn.execute("CREATE TABLE IF NOT EXISTS push_subs ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, endpoint TEXT UNIQUE, "
                     "data TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("INSERT OR REPLACE INTO push_subs (user_id, endpoint, data) VALUES (?,?,?)",
                     (str(me['user_id']), endpoint, json.dumps(sub, ensure_ascii=False)))
        conn.commit()
        conn.close()
        try:
            _ps_save(str(me['user_id']), endpoint, sub)
        except Exception as _pe:
            logger.warning(f'[PUSH] mirror {_pe}')
        return jsonify({'success': True})
    except Exception as e:
        logger.warning(f"[PUSH] save: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@BP.route('/stock/subscribe', methods=['POST'])
def stock_subscribe():
    """상품 입고 알림 신청 (1회 발송)"""
    me = _me()
    if not me:
        return jsonify({'success': False, 'error': 'login'}), 401
    data = request.get_json(silent=True) or {}
    try:
        pid = int(data.get('product_id') or 0)
    except Exception:
        return jsonify({'success': False, 'error': 'bad'}), 400
    prod = db.get_product(pid)
    if not prod:
        return jsonify({'success': False, 'error': 'noprod'}), 404
    uid = str(me['user_id'])
    uname = str(me.get('username') or 'user')
    try:
        conn = db.get_conn()
        conn.execute("CREATE TABLE IF NOT EXISTS stock_requests ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, username TEXT, "
                     "product_id INTEGER, product_hint TEXT, content TEXT, status TEXT DEFAULT 'pending', "
                     "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
        try:
            conn.execute("ALTER TABLE stock_requests ADD COLUMN product_id INTEGER DEFAULT 0")
            conn.commit()
        except Exception:
            pass
        ex = conn.execute("SELECT id FROM stock_requests WHERE user_id=? AND product_id=? "
                          "AND COALESCE(status,'pending')='pending'", (uid, pid)).fetchone()
        if ex:
            conn.close()
            return jsonify({'success': True, 'already': True,
                            'message': '이미 입고 알림을 신청했습니다.'})
        conn.execute("INSERT INTO stock_requests (user_id, username, product_id, product_hint, content, status) "
                     "VALUES (?,?,?,?,?,'pending')",
                     (uid, uname, pid, prod.get('name') or '', '입고 알림 신청'))
        conn.commit()
        conn.close()
        return jsonify({'success': True, 'message': '입고 알림 신청 완료 · 입고 시 알려드립니다.'})
    except Exception as e:
        logger.warning(f"[STOCK] subscribe: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@BP.route('/stock/subscribed')
def stock_subscribed():
    """이 상품 입고 알림 신청 여부"""
    me = _me()
    if not me:
        return jsonify({'subscribed': False})
    try:
        pid = int(request.args.get('pid') or 0)
    except Exception:
        return jsonify({'subscribed': False})
    try:
        conn = db.get_conn()
        row = conn.execute(
            "SELECT id FROM stock_requests WHERE user_id=? AND product_id=? "
            "AND COALESCE(status,'pending')='pending'",
            (str(me['user_id']), pid)).fetchone()
        conn.close()
        return jsonify({'subscribed': bool(row)})
    except Exception:
        return jsonify({'subscribed': False})


@BP.route('/stock/unsubscribe', methods=['POST'])
def stock_unsubscribe():
    """입고 알림 신청 취소"""
    me = _me()
    if not me:
        return jsonify({'success': False, 'error': 'login'}), 401
    data = request.get_json(silent=True) or {}
    try:
        pid = int(data.get('product_id') or 0)
    except Exception:
        return jsonify({'success': False, 'error': 'bad'}), 400
    try:
        conn = db.get_conn()
        conn.execute("UPDATE stock_requests SET status='cancel' WHERE user_id=? AND product_id=? "
                     "AND COALESCE(status,'pending')='pending'", (str(me['user_id']), pid))
        conn.commit()
        conn.close()
        return jsonify({'success': True, 'message': '입고 알림을 껐습니다.'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ 룰렛 (일일 구매 5,000P 이상 시 1회) ============
DEFAULT_ROULETTE = [
    {"label": "+50P", "points": 50, "chance": 30, "shown": 35},
    {"label": "+100P", "points": 100, "chance": 22, "shown": 25},
    {"label": "+200P", "points": 200, "chance": 14, "shown": 18},
    {"label": "+500P", "points": 500, "chance": 8, "shown": 11},
    {"label": "+1,000P", "points": 1000, "chance": 4, "shown": 7},
    {"label": "꽝", "points": 0, "chance": 22, "shown": 4},
]


def _roulette_cfg():
    import json as _j
    raw = str(db.get_setting('roulette_prizes', '') or '').strip()
    try:
        prizes = _j.loads(raw) if raw else []
    except Exception:
        prizes = []
    if not isinstance(prizes, list) or not prizes:
        prizes = list(DEFAULT_ROULETTE)
    return prizes


def _roulette_state(uid):
    """오늘 사용액 · 스핀 여부 · 가능 여부"""
    import datetime as _dt
    spent, spun = 0, 0
    today = _dt.datetime.utcnow().strftime('%Y-%m-%d')
    try:
        conn = db.get_conn()
        try:
            spent = int(conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM orders WHERE user_id=? "
                "AND COALESCE(status,'') NOT IN ('cancel','refund') "
                "AND date(created_at,'+9 hours')=date('now','+9 hours')", (str(uid),)).fetchone()[0] or 0)
        except Exception:
            spent = 0
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS roulette_spins ("
                         "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, username TEXT, "
                         "prize_label TEXT, points INTEGER DEFAULT 0, day TEXT, "
                         "created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            conn.commit()
            spun = int(conn.execute("SELECT COUNT(*) FROM roulette_spins WHERE user_id=? AND day=?",
                                    (str(uid), today)).fetchone()[0] or 0)
        except Exception:
            spun = 0
        conn.close()
    except Exception:
        pass
    try:
        min_spend = int(str(db.get_setting('roulette_min_spend', '5000') or 5000))
    except Exception:
        min_spend = 5000
    enabled = str(db.get_setting('roulette_enabled', '1') or '1').lower() in ('1', 'true', 'on', 'yes')
    return {'spent': spent, 'min': min_spend, 'spun': spun, 'today': today,
            'enabled': enabled, 'eligible': bool(enabled and spent >= min_spend and spun == 0)}


@BP.route('/roulette')
def roulette_page():
    me = _me()
    uid = str(_uid()) if me else ''
    st = _roulette_state(uid) if me else {'spent': 0, 'min': 5000, 'spun': 0,
                                          'enabled': True, 'eligible': False}
    prizes = _roulette_cfg()
    seg = 360.0 / max(1, len(prizes))
    cols = ['#14b86a', '#0aa2e0', '#7c3aed', '#f0a300', '#e2452f', '#0f8f8a',
            '#d63384', '#2563eb']
    stops = []
    for i in range(len(prizes)):
        c = cols[i % len(cols)]
        stops.append('%s %.2fdeg %.2fdeg' % (c, i * seg, (i + 1) * seg))
    return render_template_string(
        TEMPLATE, page='roulette', me=me, products=[], cats=[], rate=0, reviews=[],
        fmt=_fmt, csrf=_csrf(), base=_base_url(), err=None, ok=None,
        is_admin=_is_admin_session(), orders=[], deliveries=[], charges=[],
        prizes=prizes, wheel_bg='conic-gradient(' + ','.join(stops) + ')',
        seg=seg, rl=st, kst=_kst().strftime('%Y.%m.%d %H:%M'))


@BP.route('/roulette/spin', methods=['POST'])
def roulette_spin():
    import random as _rnd
    import datetime as _dt
    me = _me()
    if not me:
        return jsonify({'success': False, 'error': 'login'}), 401
    uid = str(me['user_id'])
    uname = str(me.get('username') or 'user')
    st = _roulette_state(uid)
    if not st['enabled']:
        return jsonify({'success': False, 'error': 'disabled', 'message': '룰렛이 비활성화되어 있습니다.'}), 400
    if st['spun'] > 0:
        return jsonify({'success': False, 'error': 'done',
                        'message': '오늘은 이미 룰렛을 돌렸습니다. 내일 다시 도전하세요!'}), 400
    if st['spent'] < st['min']:
        return jsonify({'success': False, 'error': 'need',
                        'message': '오늘 %sP 이상 구매해야 돌릴 수 있습니다.' % format(st['min'], ',')}), 400
    prizes = _roulette_cfg()
    weights = []
    for p in prizes:
        try:
            w = float(p.get('chance') or 0)
        except Exception:
            w = 0.0
        weights.append(max(0.0, w))
    if sum(weights) <= 0:
        weights = [1.0] * len(prizes)
    idx = _rnd.choices(range(len(prizes)), weights=weights, k=1)[0]
    pick = prizes[idx]
    try:
        pts = int(pick.get('points') or 0)
    except Exception:
        pts = 0
    label = str(pick.get('label') or '꽝')
    if pts > 0:
        try:
            db.add_balance(uid, uname, pts, 'roulette', '룰렛 당첨: %s' % label)
        except Exception as e:
            logger.warning(f"[ROULETTE] 지급 실패: {e}")
    try:
        conn = db.get_conn()
        conn.execute("INSERT INTO roulette_spins (user_id, username, prize_label, points, day) "
                     "VALUES (?,?,?,?,?)", (uid, uname, label, pts, st['today']))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"[ROULETTE] 기록 실패: {e}")
    return jsonify({'success': True, 'index': idx, 'label': label, 'points': pts,
                    'message': ('%s 당첨! %sP 지급' % (label, format(pts, ','))) if pts else '아쉽게 꽝이에요'})


def _admin_me():
    """관리자 패널 로그인만 한 경우에도 티켓 화면 사용 가능"""
    name = str(db.get_setting('admin_username', 'kongqn0423') or 'kongqn0423')
    uid = 'web:' + name.strip().lower()
    try:
        return db.get_or_create_user(uid, name)
    except Exception:
        return {'user_id': uid, 'username': name, 'balance': 0}


def _is_admin_here(me=None):
    """관리자 패널 로그인 또는 스토어 계정이 admin_username(kongqn0423)이면 관리자"""
    if _is_admin_session():
        return True
    try:
        if me is None:
            me = _me()
        want = str(db.get_setting('admin_username', 'kongqn0423') or 'kongqn0423').strip().lower()
        return str((me or {}).get('username') or '').strip().lower() == want
    except Exception:
        return False


def _me_or_admin():
    me = _me()
    if me:
        return me
    if _is_admin_session():
        return _admin_me()
    return None


# ============ 문의 티켓 ============
def _tk_ensure():
    conn = db.get_conn()
    conn.execute("CREATE TABLE IF NOT EXISTS support_tickets ("
                 "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, username TEXT, "
                 "subject TEXT, status TEXT DEFAULT 'open', created_at TEXT DEFAULT CURRENT_TIMESTAMP, "
                 "updated_at TEXT DEFAULT CURRENT_TIMESTAMP, closed_at TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS support_messages ("
                 "id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER, sender TEXT, sender_name TEXT, "
                 "body TEXT, image BLOB, image_mime TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    return conn


def _push_to_user(uid, title, body):
    try:
        import main as _m
        _m._push_to_users([str(uid)], title, body)
    except Exception as e:
        logger.warning(f"[TICKET-PUSH] {e}")


@BP.route('/support')
def support_page():
    me = _me_or_admin()
    if not me:
        return redirect(url_for('store.page_login'))
    is_admin = _is_admin_here(me)
    uid = str(me['user_id'])
    conn = _tk_ensure()
    try:
        # 유저는 진행중인 문의 1개만 허용 → 있으면 그 방으로 바로 이동
        if not is_admin:
            op = conn.execute("SELECT id FROM support_tickets WHERE user_id=? AND status='open' "
                              "ORDER BY id DESC LIMIT 1", (uid,)).fetchone()
            if op:
                return redirect('/store/support/%d' % op['id'])
        where = "" if is_admin else "WHERE t.user_id=?"
        sql = ("SELECT t.*, "
               "(SELECT m.body FROM support_messages m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1) AS preview, "
               "(SELECT COUNT(*) FROM support_messages m WHERE m.ticket_id=t.id) AS msg_count "
               "FROM support_tickets t " + where + " ORDER BY (t.status='open') DESC, t.id DESC LIMIT 200")
        rows = conn.execute(sql, (() if is_admin else (uid,))).fetchall()
        tickets = [dict(r) for r in rows]
    finally:
        conn.close()
    return render_template_string(
        TEMPLATE, page='support', me=me, products=[], cats=[], rate=0, reviews=[],
        fmt=_fmt, csrf=_csrf(), base=_base_url(),
        err=request.args.get('err'), ok=request.args.get('ok'),
        is_admin=is_admin, orders=[], deliveries=[], charges=[],
        tickets=tickets, ticket=None, messages=[],
        kst=_kst().strftime('%Y.%m.%d %H:%M'))


@BP.route('/support/new', methods=['POST'])
def support_new():
    me = _me_or_admin()
    if not me:
        return redirect(url_for('store.page_login'))
    if not _check_csrf():
        return redirect('/store/support?err=csrf')
    subject = (request.form.get('subject') or '').strip()[:80]
    # 중복 open 방지
    if not _is_admin_here(me):
        _c0 = _tk_ensure()
        try:
            _op = _c0.execute("SELECT id FROM support_tickets WHERE user_id=? AND status='open' "
                              "ORDER BY id DESC LIMIT 1", (str(me['user_id']),)).fetchone()
        finally:
            _c0.close()
        if _op:
            return redirect('/store/support/%d' % _op['id'])
    body = (request.form.get('body') or '').strip()[:2000]
    if not subject or not body:
        return redirect('/store/support?err=need')
    f = request.files.get('image')
    img, mime = None, None
    if f and f.filename:
        data = f.read(2 * 1024 * 1024 + 1)
        if len(data) <= 2 * 1024 * 1024:
            img, mime = data, (f.mimetype or 'image/png')
    conn = _tk_ensure()
    try:
        cur = conn.execute("INSERT INTO support_tickets (user_id, username, subject) VALUES (?,?,?)",
                           (str(me['user_id']), me.get('username') or 'user', subject))
        tid = cur.lastrowid
        conn.execute("INSERT INTO support_messages (ticket_id, sender, sender_name, body, image, image_mime) "
                     "VALUES (?,?,?,?,?,?)",
                     (tid, 'user', me.get('username') or 'user', body, img, mime))
        conn.commit()
    finally:
        conn.close()
    _admin_push('새 문의', '#%s · %s' % (tid, subject))
    return redirect('/store/support/%d?ok=new' % tid)


@BP.route('/support/<int:tid>')
def support_thread(tid):
    me = _me_or_admin()
    if not me:
        return redirect(url_for('store.page_login'))
    is_admin = _is_admin_here(me)
    conn = _tk_ensure()
    try:
        t = conn.execute("SELECT * FROM support_tickets WHERE id=?", (tid,)).fetchone()
        if not t:
            return redirect('/store/support?err=notfound')
        if not is_admin and str(t['user_id']) != str(me['user_id']):
            return redirect('/store/support?err=denied')
        rows = conn.execute("SELECT id, sender, sender_name, body, (image IS NOT NULL) AS has_img, created_at "
                            "FROM support_messages WHERE ticket_id=? ORDER BY id ASC", (tid,)).fetchall()
        msgs = [dict(r) for r in rows]
        ticket = dict(t)
    finally:
        conn.close()
    return render_template_string(
        TEMPLATE, page='support', me=me, products=[], cats=[], rate=0, reviews=[],
        fmt=_fmt, csrf=_csrf(), base=_base_url(),
        err=request.args.get('err'), ok=request.args.get('ok'),
        is_admin=is_admin, orders=[], deliveries=[], charges=[],
        tickets=[], ticket=ticket, messages=msgs,
        kst=_kst().strftime('%Y.%m.%d %H:%M'))


@BP.route('/support/<int:tid>/reply', methods=['POST'])
def support_reply(tid):
    me = _me_or_admin()
    if not me:
        return redirect(url_for('store.page_login'))
    if not _check_csrf():
        return redirect('/store/support/%d?err=csrf' % tid)
    is_admin = _is_admin_here(me)
    body = (request.form.get('body') or '').strip()[:2000]
    if not body:
        return redirect('/store/support/%d?err=need' % tid)
    f = request.files.get('image')
    img, mime = None, None
    if f and f.filename:
        data = f.read(2 * 1024 * 1024 + 1)
        if len(data) <= 2 * 1024 * 1024:
            img, mime = data, (f.mimetype or 'image/png')
    owner = ''
    conn = _tk_ensure()
    try:
        t = conn.execute("SELECT user_id, status FROM support_tickets WHERE id=?", (tid,)).fetchone()
        if not t:
            return redirect('/store/support?err=notfound')
        if t['status'] == 'closed':
            return redirect('/store/support/%d?err=closed' % tid)
        if not is_admin and str(t['user_id']) != str(me['user_id']):
            return redirect('/store/support?err=denied')
        conn.execute("INSERT INTO support_messages (ticket_id, sender, sender_name, body, image, image_mime) "
                     "VALUES (?,?,?,?,?,?)",
                     (tid, 'admin' if is_admin else 'user',
                      '관리자' if is_admin else (me.get('username') or 'user'), body, img, mime))
        conn.execute("UPDATE support_tickets SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (tid,))
        conn.commit()
        owner = str(t['user_id'])
    finally:
        conn.close()
    if is_admin:
        _push_to_user(owner, '문의 답변 도착', '#%d · %s' % (tid, body[:60]))
    else:
        _admin_push('문의 메시지', '#%d · %s' % (tid, body[:60]))
    return redirect('/store/support/%d' % tid)


@BP.route('/support/<int:tid>/close', methods=['POST'])
def support_close(tid):
    """관리자만 종료 가능"""
    if not _is_admin_here():
        return redirect('/store/support?err=denied')
    if not _check_csrf():
        return redirect('/store/support/%d?err=csrf' % tid)
    owner = ''
    conn = _tk_ensure()
    try:
        t = conn.execute("SELECT user_id FROM support_tickets WHERE id=?", (tid,)).fetchone()
        owner = str(t['user_id']) if t else ''
        conn.execute("UPDATE support_tickets SET status='closed', closed_at=CURRENT_TIMESTAMP WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()
    if owner:
        _push_to_user(owner, '문의 종료', '#%d 문의가 종료되었습니다.' % tid)
    return redirect('/store/support/%d' % tid)


@BP.route('/support/image/<int:mid>')
def support_image(mid):
    me = _me_or_admin()
    if not me:
        abort(403)
    conn = _tk_ensure()
    try:
        row = conn.execute("SELECT m.image AS image, m.image_mime AS image_mime, t.user_id AS user_id "
                           "FROM support_messages m JOIN support_tickets t ON t.id=m.ticket_id "
                           "WHERE m.id=?", (mid,)).fetchone()
    finally:
        conn.close()
    if not row or not row['image']:
        abort(404)
    if not _is_admin_here() and str(row['user_id']) != str(me['user_id']):
        abort(403)
    return send_file(io.BytesIO(row['image']), mimetype=row['image_mime'] or 'image/png', max_age=600)


@BP.route('/support/<int:tid>/delete', methods=['POST'])
def support_delete(tid):
    """관리자만 티켓 삭제"""
    me = _me_or_admin()
    if not _is_admin_here(me):
        return redirect('/store/support?err=denied')
    if not _check_csrf():
        return redirect('/store/support/%d?err=csrf' % tid)
    conn = _tk_ensure()
    try:
        t = conn.execute("SELECT user_id FROM support_tickets WHERE id=?", (tid,)).fetchone()
        owner = str(t['user_id']) if t else ''
        conn.execute("DELETE FROM support_messages WHERE ticket_id=?", (tid,))
        conn.execute("DELETE FROM support_tickets WHERE id=?", (tid,))
        conn.commit()
    finally:
        conn.close()
    if owner:
        _push_to_user(owner, '문의 삭제', '#%d 문의가 관리자에 의해 삭제되었습니다.' % tid)
    return redirect('/store/support?ok=deleted')
