"""APEX 랜딩(홍보) 페이지 — 루트('/') 접속 시 404 대신 브랜드 홍보 화면

- '/'(루트) → 스토어/디스코드 홍보 랜딩
- 디스코드 초대 링크: 설정(discord_invite_url) 또는 아래 DISCORD_INVITE 상수
  (링크가 없으면 스토어로 연결)
"""
import os

import database as db

# 디스코드 서버 초대 링크 (여기에 붙여넣으면 랜딩/충전 완료 화면 버튼이 활성화됩니다)
DISCORD_INVITE = 'https://discord.gg/yJzXhMAETU'

_TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              'templates', 'landing.html')
try:
    with open(_TEMPLATE_PATH, encoding='utf-8') as _f:
        TEMPLATE = _f.read()
except Exception:
    TEMPLATE = ('<!doctype html><meta charset="utf-8"><body style="background:#070a10;'
                'color:#fff;font-family:sans-serif"><h1>APEX</h1>'
                '<a href="/store">스토어 입장</a></body>')


def _invite():
    try:
        url = str(db.get_setting('discord_invite_url', '') or '').strip()
    except Exception:
        url = ''
    return url or DISCORD_INVITE


def build_context():
    """랜딩에 필요한 실제 데이터 (상품/통계/후기/최근구매)"""
    stats = {'stock': 0, 'users': 0, 'sold': 0, 'reviews': 0}
    products, reviews, live = [], [], []
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) AS n FROM keys WHERE IFNULL(used,0)=0 AND IFNULL(invalid,0)=0")
        stats['stock'] = int(c.fetchone()['n'] or 0)
        c.execute("SELECT COUNT(*) AS n FROM users")
        stats['users'] = int(c.fetchone()['n'] or 0)
        c.execute("SELECT COUNT(*) AS n FROM orders WHERE status IN ('completed','confirmed')")
        stats['sold'] = int(c.fetchone()['n'] or 0)
        c.execute("SELECT COUNT(*) AS n FROM store_reviews")
        stats['reviews'] = int(c.fetchone()['n'] or 0)
        c.execute("SELECT username, product_name FROM orders WHERE status IN "
                  "('completed','confirmed') ORDER BY id DESC LIMIT 12")
        for r in c.fetchall():
            name = str(r['username'] or 'user')
            live.append({
                'name': (name[:2] + '***') if len(name) > 2 else name[:1] + '**',
                'product': str(r['product_name'] or ''),
            })
        conn.close()
    except Exception:
        pass
    try:
        for p in (db.get_products(active_only=True) or []):
            try:
                p['available'] = db.count_sellable_keys(p['id'])
            except Exception:
                p['available'] = 0
            products.append(p)
        products = [p for p in products if p.get('available', 0) > 0][:6]
    except Exception:
        products = []
    try:
        conn = db.get_conn()
        c = conn.cursor()
        c.execute("SELECT username, product_name, rating, content FROM store_reviews "
                  "ORDER BY id DESC LIMIT 3")
        reviews = [dict(r) for r in c.fetchall()]
        conn.close()
    except Exception:
        reviews = []
    return {
        'stats': stats, 'products': products, 'reviews': reviews, 'live': live,
        'invite': _invite(),
        'site': _site(),
        'total_sales': _total_sales(stats),
        'total_users': _total_users(stats),
        'users_known': _num_setting('stats_base_users', 0) > 0,
        'since_year': _since_year(),
        'xmas': _xmas_on(),
        **_bg_ctx(),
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


def _xmas_on():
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
        now = _dt.datetime.utcnow() + _dt.timedelta(hours=9)
        if val == 'auto':
            return now.month == 12 and now.day <= 25
        if now.month == 12 and now.day >= 26:
            return False
    except Exception:
        pass
    return True


def _num_setting(key, default=0):
    try:
        return max(0, int(float(str(db.get_setting(key, '') or default))))
    except Exception:
        return default


def _total_sales(stats):
    """과거 누적 실적(설정) + 현재 DB 판매 건수"""
    return _num_setting('stats_base_sales', 0) + int(stats.get('sold') or 0)


def _total_users(stats):
    """과거 누적 고객(설정, 없으면 0) + 현재 DB 가입자"""
    return _num_setting('stats_base_users', 0) + int(stats.get('users') or 0)


def _since_year():
    try:
        return str(db.get_setting('store_since_year', '') or '2022')[:4]
    except Exception:
        return '2022'


def _site():
    env = (os.getenv('STORE_BASE_URL') or '').strip().rstrip('/')
    if env:
        return env
    try:
        return (str(db.get_setting('dashboard_url', '') or '')
                or os.getenv('RENDER_EXTERNAL_URL', '') or '').strip().rstrip('/')
    except Exception:
        return ''


def render():
    from flask import render_template_string
    return render_template_string(TEMPLATE, **build_context())
