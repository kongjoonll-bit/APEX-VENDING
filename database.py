import sqlite3
import os
import re
import json
import time
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'vending.db')

# ============ DEFAULT PRODUCTS (초기화 대비 시드) ============
# Render 무료 플랜은 재배포 때 디스크가 초기화되어 data/vending.db 가 사라진다.
# 부팅 시 seed_default_products() 가 "없는 기본 상품"만 다시 만들어 준다.
# (이름, 가격, 설명)
DEFAULT_PRODUCTS = [
    ('로블랜덤쿠키', 550, '로블록스 랜덤쿠키', '랜덤쿠키'),
    ('입양쿠키', 1200, '입양하세요를 플레이한적이 있는 계정의 쿠키', '게임쿠키'),
    ('블레이드볼쿠키', 1200, '블레이드볼를 플레이한적이 있는 계정의 쿠키', '게임쿠키'),
    ('블피쿠키', 1200, '블록스피스를 플레이한적이 있는 계정의 쿠키', '게임쿠키'),
    ('브훔쿠키', 1500, '브레인로트 훔치기를 플레이한적이 있는 계정의 쿠키', '게임쿠키'),
    ('리미티드쿠키', 2000, '리미티드가 있는 계정의 쿠키', '리미티드쿠키'),
    ('랜덤로벅쿠키', 1000, '랜덤로벅스가 들어있는 계정의 쿠키', '로벅쿠키'),
    ('벌시물쿠키', 3000, '벌시뮬을 플레이한적이 있는 계정의 쿠키', '게임쿠키'),
    ('배구전설쿠키', 3000, '배구전설을 플레이한적이 있는 계정의 쿠키', '게임쿠키'),
    ('입양겜패쿠키', 3000, '입양하세요의 게임패스가 있는 계정의 쿠키', '게임패스쿠키'),
    ('머더미스테리 겜패쿠키', 3000, '머더 미스테리 게임패스가 있는 계정의 쿠키', '게임패스쿠키'),
    ('1만로벅이상사용 쿠키', 1500, '10000로벅 이상 사용한 계정의 쿠키', '로벅스사용쿠키'),
    ('3만로벅이상사용 쿠키', 4000, '30000로벅 이상 사용한 계정의 쿠키', '로벅스사용쿠키'),
    ('5만로벅이상사용 쿠키', 6000, '50000로벅 이상 사용한 계정의 쿠키 (레전드쿠키일 확률 가장높음)', '로벅스사용쿠키'),
    ('50로벅 이상 쿠키', 2500, '50로벅 이상 있는계정 쿠키', '로벅쿠키'),
    ('100로벅 이상 쿠키', 3500, '100로벅 이상 있는계정 쿠키', '로벅쿠키'),
    ('200로벅 이상 쿠키', 7000, '200로벅 이상 있는계정 쿠키', '로벅쿠키'),
    ('500로벅 이상 쿠키', 15000, '500로벅 이상 있는계정 쿠키, 아주 좋은 계정일 확률이 매우높음', '로벅쿠키'),
    ('라이벌쿠키', 3500, '라이벌에서 250로벅 이상 사용쿠키', '게임쿠키'),
    ('라이벌쿠키', 5000, '라이벌에서 1000로벅 이상 사용쿠키', '게임쿠키'),
    ('입양쿠키', 8000, '입양하세요에서 5000로벅 이상 사용쿠키', '게임쿠키'),
]

# ============ DEFAULT SETTINGS (초기화 대비 시드) ============
# DB 가 초기화되어도 채널 ID/운영 설정이 유지되도록, "없는 키"만 기본값으로 채운다.
# (대시보드에서 값을 바꾸면 그 값이 우선이며, 덮어쓰지 않는다)
DEFAULT_SETTINGS = {
    'bot_name': 'APEX VENDING',
    # ── 실적 표기 (과거 3년 누적 + 현재 DB 자동 합산) ──
    'stats_base_sales': '4700',      # DB 이전 누적 판매 건수 (창업~현재 DB 시작 전)
    'stats_base_users': '0',         # DB 이전 누적 고객 수 (필요 시 입력)
    'store_since_year': '2022',
    # ── 보안 / 쿠폰 / PWA / 후기요청 ──
    'low_stock_alert': '1',
    'low_stock_threshold': '3',
    'daily_report_enabled': '0',
    'daily_report_hour': '22',
    'discount_auto_broadcast': '0',
    'admin_stock_alert': '1',
    'admin_alert_dm_ids': '',
    'admin_stock_alert_channel': '',
    'admin_stock_alert_webhook': '',
    'signup_ip_limit': '2',            # 같은 IP 가입 허용 수 (0=무제한)
    'coupon_enabled': '1',
    'pwa_enabled': '1',
    'review_req_enabled': '1',
    'review_req_delay_min': '45',
    'review_req_since': '',      # 운영 시작 연도 (신뢰 배지용)
    'admin_username': 'kongqn0423',
    'dashboard_url': 'https://apex-cookie.shop',
    'admin_password': 'pbkdf2$200000$20cab4136be5892323bbd3a685678005$5ae573851c8454d1d862edf8b9c7963f2385ea958f660169b0c05508d65119ea',
    'admin_channel_id': '1569312425772318750',
    'purchase_log_channel_id': '1537817248457170964',
    'deposit_log_channel_id': '1538129263792754809',
    'charge_log_channel_id': '1543260455500521573',
    'stock_channel_id': '1537817166819106827',
    'stock_notice_channel_id': '1571090475761401927',   # 입고 알림 전용 채널
    'notice_channel_id': '1538705204948631652',
    'purchase_role_id': '1538126406662225981',
    'review_channel_id': '1537817307475349554',
    'ticket_category_id': '1538518399066308668',
    'use_categories': 'true',
    'card_image_enabled': 'true',
    'cookie_check_enabled': 'true',
    'cookie_check_minutes': '3',
    'cookie_max_age_minutes': '10',
    'charge_expire_minutes': '5',
    'deposit_webhook_key': '071763f7a8c9b6e37efef24be2fdb5e9',
    # ── 충전로그/입고알림 ──
    'charge_log_enabled': 'false',           # 충전로그 채널 전송 여부
    'stock_ping_role_id': '',                # 재고핑 역할
    'partner_role_id': '',                   # 파트너 알림 역할
    'partner_block_role_id': '',             # 파트너 알림 차단 역할 (자동 생성)
    'partner_category_id': '1564950954447736922',  # 파트너 전용 카테고리 (숨김 대상)
    'partner_panel_channel_id': '',          # 파트너 패널 채널 (숨김 예외)
    'stock_request_channel_id': '',          # 재고요청 채널
    'stock_notice_mention_role': 'true',     # 입고알림에 재고핑 역할 멘션
    'review_reward_points': '50',             # 후기 작성 보상 포인트 (0=지급 안 함)
    'review_reward_daily_limit': '2',        # 1인당 하루 후기 보상 횟수 (0=무제한)
    'join_role_id': '',                      # 서버 입장 시 자동 지급 역할
    # 파트너 카테고리에서 숨기지 않을 채널 (콤마 구분)
    'partner_panel_channel_ids': '1564964569628020907,1574726845860020387',
    # 파트너 알림 끄면 숨길 채널 목록 (대시보드에서 추가/삭제, 공백·콤마 구분)
    'partner_hide_channel_ids': (
        '1567475876096905318 1571433307462303916 1565703704986787901 1566332083977191605 '
        '1566384185567092837 1566776072287158362 1567918180762918992 1568016670570713139 '
        '1568034384358150145 1568426233061179493 1568564486795956346 1569286021303111691 '
        '1569339685271113819 1569700466445787241 1570731086789738556 1570741088417874083 '
        '1571308138915831958 1574689841009135759'
    ),
    # ── 누적구매 티어(5단계 · 누적 결제금액 기준) ──
    'tier_enabled': 'false',
    'tier1_name': '브론즈',  'tier1_amount': '10000',  'tier1_role_id': '', 'tier1_discount': '3',
    'tier2_name': '실버',    'tier2_amount': '30000',  'tier2_role_id': '', 'tier2_discount': '5',
    'tier3_name': '골드',    'tier3_amount': '70000',  'tier3_role_id': '', 'tier3_discount': '7',
    'tier4_name': '플래티넘', 'tier4_amount': '150000', 'tier4_role_id': '', 'tier4_discount': '10',
    'tier5_name': '다이아',  'tier5_amount': '300000', 'tier5_role_id': '', 'tier5_discount': '15',
}

def get_conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_conn()
    c = conn.cursor()
    
    # 웹 배경 이미지 저장소 (관리자 업로드 · 재배포에도 유지)
    c.execute('''CREATE TABLE IF NOT EXISTS web_assets (
        key TEXT PRIMARY KEY,
        mime TEXT,
        data BLOB,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')

    # Settings table
    c.execute('''CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    )''')
    
    # Products table
    c.execute('''CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        price INTEGER NOT NULL,
        description TEXT DEFAULT '',
        stock INTEGER DEFAULT 0,
        active INTEGER DEFAULT 1,
        category TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    
    # 주문 출처(웹/봇) 컬럼 보장
    try:
        c.execute("ALTER TABLE orders ADD COLUMN source TEXT DEFAULT 'bot'")
    except Exception:
        pass

    # Add category column if not exists (migration for existing DBs)
    try:
        c.execute('ALTER TABLE products ADD COLUMN category TEXT DEFAULT \'\'')
    except:
        pass  # column already exists

    # 쿠폰 확장 / 후기요청 / 가입 IP (마이그레이션)
    for _c in ("discount_type TEXT DEFAULT 'amount'", "percent INTEGER DEFAULT 0",
               "expires_at TEXT", "min_amount INTEGER DEFAULT 0",
               "per_user INTEGER DEFAULT 1"):
        try:
            c.execute('ALTER TABLE coupons ADD COLUMN ' + _c)
        except Exception:
            pass
    try:
        c.execute('ALTER TABLE deliveries ADD COLUMN review_req_sent INTEGER DEFAULT 0')
    except Exception:
        pass
    # 후기 요청 DM 기준 시점 (이 시각 이전 구매는 절대 발송하지 않음)
    try:
        _since = c.execute("SELECT value FROM settings WHERE key='review_req_since'").fetchone()
        if not _since or not str(_since[0] or '').strip():
            c.execute("UPDATE deliveries SET review_req_sent=1 WHERE COALESCE(review_req_sent,0)=0")
            _cut = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
            c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('review_req_since', ?)", (_cut,))
            c.connection.commit()
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE store_accounts ADD COLUMN signup_ip TEXT DEFAULT ''")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE store_accounts ADD COLUMN last_ip TEXT DEFAULT ''")
    except Exception:
        pass

    # 할인율(%) · HOT 수동 지정 (마이그레이션)
    for _pcol in ('discount INTEGER DEFAULT 0', 'hot INTEGER DEFAULT 0'):
        try:
            c.execute(f'ALTER TABLE products ADD COLUMN {_pcol}')
        except Exception:
            pass
    
    # Keys table (텍스트 키 + 파일 재고 지원)
    c.execute('''CREATE TABLE IF NOT EXISTS keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL,
        key_value TEXT NOT NULL DEFAULT '',
        used INTEGER DEFAULT 0,
        order_id INTEGER DEFAULT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        file_name TEXT DEFAULT '',
        file_data BLOB,
        file_size INTEGER DEFAULT 0,
        invalid INTEGER DEFAULT 0,
        cookie_valid INTEGER DEFAULT NULL,
        cookie_username TEXT DEFAULT '',
        cookie_user_id TEXT DEFAULT '',
        cookie_checked_at TEXT DEFAULT NULL,
        cookie_error TEXT DEFAULT '',
        FOREIGN KEY (product_id) REFERENCES products(id)
    )''')

    # 기존 DB 마이그레이션: 파일 재고 + 쿠키 검사 컬럼 보장
    for _col in ('file_name TEXT DEFAULT \'\'', 'file_data BLOB', 'file_size INTEGER DEFAULT 0',
                 'invalid INTEGER DEFAULT 0', 'cookie_valid INTEGER DEFAULT NULL',
                 'cookie_username TEXT DEFAULT \'\'', 'cookie_user_id TEXT DEFAULT \'\'',
                 'cookie_checked_at TEXT DEFAULT NULL', 'cookie_error TEXT DEFAULT \'\''):
        try:
            c.execute(f'ALTER TABLE keys ADD COLUMN {_col}')
        except Exception:
            pass  # 이미 존재
    
    # Orders table
    c.execute('''CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        username TEXT NOT NULL,
        product_id INTEGER NOT NULL,
        product_name TEXT NOT NULL,
        amount INTEGER NOT NULL,
        status TEXT DEFAULT 'pending',  -- pending, confirmed, cancelled, completed
        key_id INTEGER DEFAULT NULL,
        reviewed INTEGER DEFAULT 0,  -- 후기 작성 여부 (구매당 1개 제한)
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        confirmed_at TEXT DEFAULT NULL,
        FOREIGN KEY (product_id) REFERENCES products(id)
    )''')

    # 기존 DB 마이그레이션: 후기 작성 여부 컬럼 보장
    try:
        c.execute("ALTER TABLE orders ADD COLUMN reviewed INTEGER DEFAULT 0")
    except Exception:
        pass  # 이미 존재
    
    # Admins table
    c.execute('''CREATE TABLE IF NOT EXISTS admins (
        user_id TEXT PRIMARY KEY,
        username TEXT NOT NULL
    )''')
    
    # Users table (for balance/points)
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        balance INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    
    # Transactions table
    c.execute('''CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        amount INTEGER NOT NULL,
        type TEXT NOT NULL,  -- charge, purchase, admin_add, admin_remove
        description TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    
    # Charge requests table (for deposit matching)
    c.execute('''CREATE TABLE IF NOT EXISTS charge_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        username TEXT NOT NULL,
        depositor_name TEXT NOT NULL,
        amount INTEGER NOT NULL,
        status TEXT DEFAULT 'pending',  -- pending, completed, cancelled
        receipt_image_url TEXT DEFAULT '',  -- 수동 승인용 입금 스크린샷 첨부 이미지 URL
        decided_by TEXT DEFAULT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        completed_at TEXT DEFAULT NULL
    )''')

    # 기존 DB 마이그레이션: 증거이미지/결정자/리마인더/만료시각 컬럼 보장
    for _col in ('receipt_image_url TEXT DEFAULT \'\'', 'decided_by TEXT',
                 'reminder_sent INTEGER DEFAULT 0', 'expires_at TEXT',
                 'account_label TEXT'):
        try:
            c.execute(f'ALTER TABLE charge_requests ADD COLUMN {_col}')
        except Exception:
            pass  # 이미 존재
    
    # Tickets table (for inquiry/support system)
    c.execute('''CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        username TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        status TEXT DEFAULT 'open',  -- open, closed
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        closed_at TEXT DEFAULT NULL
    )''')
    
    # Coupons table (할인 쿠폰/이벤트)
    c.execute('''CREATE TABLE IF NOT EXISTS coupons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,
        discount_amount INTEGER NOT NULL,
        max_uses INTEGER DEFAULT 0,  -- 0 = 무제한
        used_count INTEGER DEFAULT 0,
        active INTEGER DEFAULT 1,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    
    conn.commit()
    conn.close()

    # DB 가 초기화되었거나(디스크 리셋) 기본 상품이 빠졌으면 자동 복원
    try:
        _seeded = seed_default_products()
        if _seeded:
            print(f"[DB] 기본 상품 {_seeded}개 자동 복원 완료")
    except Exception as _e:
        print(f"[DB] 기본 상품 시드 건너뜀: {_e}")

# ============ 재고 텍스트 정리 ============
# 재고 파일 맨 앞에 붙는 안내문을 자동 제거한다.
#   예) "Инструкция - @cookiestock_faq"
_NOISE_MARKERS = ('инструкция', 'cookiestock_faq', 'instrukciya')
_NOISE_SCAN_LINES = 6          # (호환용) 사용되지 않음
STOCK_BRAND_NAME = 'Apex로블쿠키'   # 안내문 대체 문구 / 지급 파일명

# 'Инструкция - @cookiestock_faq' **문구만** 'Apex로블쿠키'로 치환한다.
# 그 외 문자(쿠키 본문·줄바꿈·다른 문장)는 절대 건드리지 않는다.
_NOISE_RE = re.compile(
    r'(?i)Инструкция[ \t]*[-–—:][ \t]*@?cookiestock_faq'
)


def stock_file_name(original_name: str, fallback_ext: str = '.txt') -> str:
    """재고 파일 지급 시 사용할 파일명 → 'Apex로블쿠키.txt'"""
    name = (original_name or '').strip()
    if name.startswith(STOCK_BRAND_NAME):
        return name
    ext = os.path.splitext(name)[1].lower()
    if not re.fullmatch(r'\.[a-z0-9]{1,8}', ext):
        ext = fallback_ext
    return f"{STOCK_BRAND_NAME}{ext}"


def strip_stock_header_text(text: str) -> str:
    """'Инструкция - @cookiestock_faq' 문구만 'Apex로블쿠키'로 치환

    다른 글자/줄/쿠키는 절대 변경하지 않는다(그대로 보존).
    """
    if not text:
        return text
    return _NOISE_RE.sub(STOCK_BRAND_NAME, text)


def strip_stock_header_bytes(data: bytes) -> bytes:
    """재고 파일 바이트에서 안내문 제거 (텍스트 파일만, 바이너리는 그대로)"""
    if not data:
        return data
    try:
        text = bytes(data).decode('utf-8')
    except (UnicodeDecodeError, AttributeError):
        return data
    cleaned = strip_stock_header_text(text)
    return cleaned.encode('utf-8') if cleaned != text else data


# ============ SETTINGS ============
def get_setting(key, default=None):
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT value FROM settings WHERE key=?', (key,))
    row = c.fetchone()
    conn.close()
    if row:
        return row['value']
    return default

def set_setting(key, value):
    conn = get_conn()
    c = conn.cursor()
    c.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, str(value)))
    conn.commit()
    conn.close()

def get_all_settings():
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM settings')
    rows = c.fetchall()
    conn.close()
    return {row['key']: row['value'] for row in rows}

# ============ PRODUCTS ============
def seed_default_products(force=False):
    """기본 상품(DEFAULT_PRODUCTS) + 기본 설정(DEFAULT_SETTINGS)을 DB에 보장한다.

    - 상품: (이름, 가격, 설명) 조합으로 존재 여부를 판단 → 같은 이름이라도
      가격/설명이 다르면 별도 상품으로 추가된다.
    - 설정: "없는 키"만 기본값으로 채운다 (기존 값은 절대 덮어쓰지 않음).
    - 'default_products_seeded' 플래그로 판단하여, 사용자가 관리자 화면에서
      직접 삭제한 상품은 다음 부팅때 되살리지 않는다.
    - force=True 이면 플래그와 무관하게 빠진 기본 상품을 채운다.

    Returns: 새로 추가된 상품 수
    """
    inserted = 0
    try:
        conn = get_conn()
        c = conn.cursor()

        # --- 기본 설정 시드 (없는 키만) ---
        c.execute('SELECT key FROM settings')
        have = {row['key'] for row in c.fetchall()}
        for _k, _v in DEFAULT_SETTINGS.items():
            if _k not in have:
                c.execute('INSERT INTO settings (key, value) VALUES (?, ?)', (_k, str(_v)))

        c.execute('SELECT name, price, description FROM products')
        existing = {(row['name'], int(row['price'] or 0), (row['description'] or '')) for row in c.fetchall()}
        c.execute('SELECT COUNT(*) AS n FROM products')
        total = c.fetchone()['n']

        # 카테고리 백필: 기존에 만들어진 기본 상품 중 카테고리가 비어있는 것만 채운다
        for name, price, description, category in DEFAULT_PRODUCTS:
            if category:
                c.execute(
                    "UPDATE products SET category=? WHERE name=? AND (category IS NULL OR TRIM(category)='')",
                    (category, name)
                )

        # 카테고리 정정 마이그레이션(v2): 1만/3만/5만 → '로벅스사용쿠키' (1회)
        c.execute("SELECT value FROM settings WHERE key='category_migration_v2'")
        if not c.fetchone():
            for _n in ('1만로벅이상사용 쿠키', '3만로벅이상사용 쿠키', '5만로벅이상사용 쿠키'):
                c.execute(
                    "UPDATE products SET category='로벅스사용쿠키' WHERE name=? AND (category IS NULL OR TRIM(category) IN ('', '로벅쿠키'))",
                    (_n,)
                )
            c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('category_migration_v2', '1')")

        c.execute("SELECT value FROM settings WHERE key='default_products_seeded'")
        row = c.fetchone()
        seeded = (row['value'] == '1') if row else False

        # 상품이 남아있고 이미 시드한 DB라면 상품은 건드리지 않는다
        if total > 0 and seeded and not force:
            conn.commit()
            conn.close()
            return 0

        for name, price, description, category in DEFAULT_PRODUCTS:
            if (name, int(price), description) in existing:
                continue
            c.execute(
                'INSERT INTO products (name, price, description, stock, active, category) '
                'VALUES (?, ?, ?, 0, 1, ?)',
                (name, price, description, category)
            )
            inserted += 1

        c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('default_products_seeded', '1')")
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[DB] seed_default_products 실패: {e}")
        return 0
    return inserted


def add_product(name, price, description='', stock=0, category=''):
    conn = get_conn()
    c = conn.cursor()
    c.execute('INSERT INTO products (name, price, description, stock, category) VALUES (?, ?, ?, ?, ?)',
              (name, price, description, stock, category))
    conn.commit()
    pid = c.lastrowid
    conn.close()
    return pid

def get_products(active_only=False):
    conn = get_conn()
    c = conn.cursor()
    if active_only:
        c.execute('SELECT * FROM products WHERE active=1 ORDER BY id')
    else:
        c.execute('SELECT * FROM products ORDER BY id')
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_categories():
    """Get all product categories (non-empty, unique)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT DISTINCT category FROM products WHERE category != '' ORDER BY category")
    rows = c.fetchall()
    conn.close()
    return [r['category'] for r in rows if r['category']]

def get_products_by_category(category, active_only=False):
    """Get products filtered by category"""
    conn = get_conn()
    c = conn.cursor()
    if active_only:
        c.execute('SELECT * FROM products WHERE active=1 AND category=? ORDER BY id', (category,))
    else:
        c.execute('SELECT * FROM products WHERE category=? ORDER BY id', (category,))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_product(pid):
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM products WHERE id=?', (pid,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def update_product(pid, name=None, price=None, description=None, stock=None, active=None, category=None,
                   discount=None, hot=None):
    conn = get_conn()
    c = conn.cursor()
    product = get_product(pid)
    if not product:
        conn.close()
        return False
    if name is not None: product['name'] = name
    if price is not None: product['price'] = price
    if description is not None: product['description'] = description
    if stock is not None: product['stock'] = stock
    if active is not None: product['active'] = active
    if category is not None: product['category'] = category
    if discount is not None:
        try:
            product['discount'] = max(0, min(95, int(discount)))
        except Exception:
            pass
    if hot is not None:
        product['hot'] = 1 if str(hot) in ('1', 'true', 'on', 'yes', 'True') else 0
    c.execute('UPDATE products SET name=?, price=?, description=?, stock=?, active=?, category=?, '
              'discount=?, hot=? WHERE id=?',
              (product['name'], product['price'], product['description'], product['stock'],
               product['active'], product['category'],
               int(product.get('discount') or 0), int(product.get('hot') or 0), pid))
    conn.commit()
    conn.close()
    return True

def delete_product(pid):
    conn = get_conn()
    c = conn.cursor()
    c.execute('DELETE FROM products WHERE id=?', (pid,))
    c.execute('DELETE FROM keys WHERE product_id=?', (pid,))
    conn.commit()
    conn.close()

# ============ KEYS ============
# ============ 멀티 쿠키 분할 ============
_COOKIE_HEADER_RE = re.compile(r'^\s*(apex|инструкция|instruction|@?cookiestock_faq)', re.IGNORECASE)
_COOKIE_INSTR_RE = re.compile(r'^\s*(инструкция|instruction|@?cookiestock_faq)', re.IGNORECASE)
_COOKIE_USER_RE = re.compile(r'^\s*Username\s*:', re.IGNORECASE)
_LAST_SPLIT = {'files': 0, 'blocks': 0, 'dup': 0, 'skipped': 0}


def _normalize_record(seg):
    """레코드 → 'APEX로블쿠키 | <쿠키>' 형태로 정규화 (첫 줄 헤더 유지)"""
    seg = [x for x in seg if (x or '').strip()]
    if not seg:
        return ''
    first = seg[0]
    if _COOKIE_INSTR_RE.match(first):
        seg = seg[1:]
        if not seg:
            return ''
        first = seg[0]
    if _COOKIE_HEADER_RE.match(first) and 'apex' in first.lower():
        rest = first.split('|', 1)[1] if '|' in first else ''
        head = ('APEX로블쿠키 | ' + rest.strip()) if rest.strip() else 'APEX로블쿠키'
        return '\n'.join([head] + seg[1:]).strip()
    body = '\n'.join(seg).strip()
    if not body:
        return ''
    if '\n' in body:
        return 'APEX로블쿠키\n' + body
    return 'APEX로블쿠키 | ' + body


def split_cookie_blocks(text):
    """한 파일에 여러 쿠키가 있을 때 자동 분할.

    지원 형식
    1) 'Apex로블쿠키 | ...' 로 시작하는 블록 여러 개
    2) 'Инструкция - @cookiestock_faq' 헤더 1개 + 'Username: ...' 줄 여러 개
    3) 'Инструкция ...' 헤더가 쿠키마다 반복
    → 각 블록은 'APEX로블쿠키' 로 시작하도록 정규화된다.
    """
    if not text:
        return []
    norm = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = norm.split('\n')

    # 지시문(인스트럭션) 줄은 블록 경계로 사용하고 내용에서는 제외
    records, cur = [], []
    for ln in lines:
        if _COOKIE_INSTR_RE.match(ln):
            if cur:
                records.append(cur)
            cur = []
            continue
        if _COOKIE_HEADER_RE.match(ln):
            if cur:
                records.append(cur)
            cur = [ln]
            continue
        cur.append(ln)
    if cur:
        records.append(cur)

    # 헤더가 전혀 없고 'Username:' 줄이 여러 개면 각 줄을 레코드로 분리
    raw = '\n'.join(lines)
    if not _COOKIE_HEADER_RE.search(raw) and len(_COOKIE_USER_RE.findall(raw)) > 1:
        records, cur = [], []
        for ln in lines:
            if _COOKIE_USER_RE.match(ln) and cur:
                records.append(cur)
                cur = [ln]
            elif ln.strip():
                cur.append(ln)
        if cur:
            records.append(cur)

    # 한 레코드에 'Username:' 줄이 여러 개면 각각 별도 쿠키로 분해
    expanded = []
    for seg in records:
        users = [i for i, ln in enumerate(seg) if _COOKIE_USER_RE.match(ln)]
        if len(users) > 1:
            for k, i in enumerate(users):
                j = users[k + 1] if k + 1 < len(users) else len(seg)
                expanded.append(seg[i:j])
        else:
            expanded.append(seg)
    records = expanded

    out = []
    for seg in records:
        rec = _normalize_record(seg)
        if not rec:
            continue
        if ('_|WARNING' in rec) or ('Username' in rec) or ('username' in rec):
            out.append(rec)
        elif len(records) == 1:
            out.append(rec)   # 단일 블록은 형식 불문 허용(기존 파일 호환)
    return out


def get_last_split_stats():
    return dict(_LAST_SPLIT)


def add_keys(product_id, key_list):
    """텍스트 키 여러 개 등록 → 등록된 개수 반환"""
    conn = get_conn()
    c = conn.cursor()
    count = 0
    for k in key_list:
        k = strip_stock_header_text((k or '').strip())
        if not k:
            continue
        c.execute('INSERT INTO keys (product_id, key_value) VALUES (?, ?)', (product_id, k))
        count += 1
    conn.commit()
    conn.close()
    return count

def add_key_files(product_id, files, split=True):
    """파일(txt 등)을 재고로 등록 → 등록된 개수 반환

    files: [(filename, bytes), ...]
    · 파일 1개에 쿠키가 여러 개면 'APEX' 헤더 기준으로 자동 분할해 각각 재고로 등록
    · 동일 내용 중복은 자동 제외
    """
    global _LAST_SPLIT
    _LAST_SPLIT = {'files': 0, 'blocks': 0, 'dup': 0, 'skipped': 0}
    if not files:
        return 0
    import hashlib
    conn = get_conn()
    c = conn.cursor()
    count = 0
    seen = set()
    for item in files:
        try:
            name, data = item
        except (TypeError, ValueError):
            continue
        if not data:
            _LAST_SPLIT['skipped'] += 1
            continue
        name = stock_file_name((name or '').strip() or 'file.txt')
        _LAST_SPLIT['files'] += 1

        text = ''
        if split:
            try:
                text = data.decode('utf-8', 'ignore')
            except Exception:
                text = ''
        blocks = split_cookie_blocks(text) if (split and text) else []
        if len(blocks) <= 1:
            payload = [data]
            names = [name]
        else:
            ext = os.path.splitext(name)[1] or '.txt'
            base = os.path.splitext(name)[0]
            payload, names = [], []
            for idx, blk in enumerate(blocks, 1):
                payload.append(blk.encode('utf-8'))
                names.append('%s__%d%s' % (base, idx, ext))
            _LAST_SPLIT['blocks'] += len(blocks)

        for fname, fdata in zip(names, payload):
            if not fdata:
                _LAST_SPLIT['skipped'] += 1
                continue
            sig = hashlib.sha1(fdata).hexdigest()
            if sig in seen:
                _LAST_SPLIT['dup'] += 1
                continue
            seen.add(sig)
            try:
                dup_row = c.execute(
                    'SELECT id FROM keys WHERE product_id=? AND file_size=? AND file_data=? LIMIT 1',
                    (product_id, len(fdata), sqlite3.Binary(fdata))).fetchone()
                if dup_row:
                    _LAST_SPLIT['dup'] += 1
                    continue
            except Exception:
                pass
            try:
                c.execute('INSERT INTO keys (product_id, key_value, file_name, file_data, file_size) '
                          'VALUES (?, ?, ?, ?, ?)',
                          (product_id, '', fname, sqlite3.Binary(fdata), len(fdata)))
                count += 1
            except Exception:
                _LAST_SPLIT['skipped'] += 1
    conn.commit()
    conn.close()
    return count

def get_key_file(key_id):
    """재고(키)에 첨부된 파일 반환 → (file_name, bytes) 또는 None"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT file_name, file_data FROM keys WHERE id=?', (key_id,))
    row = c.fetchone()
    conn.close()
    if not row or not row['file_data']:
        return None
    return (row['file_name'] or 'file.txt'), bytes(row['file_data'])

def get_available_key(product_id):
    """판매 가능한 재고 1개 반환

    - 텍스트 키: 그대로 판매
    - 파일 재고: 쿠키 검사를 최근(기본 10분 이내) 통과한 것만 판매
      → 검사가 끝나지 않았거나 오래된(만료 가능) 파일은 절대 지급하지 않는다.
    """
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        'SELECT * FROM keys WHERE product_id=? AND used=0 AND IFNULL(invalid, 0)=0 '
        'AND (IFNULL(file_size, 0)=0 OR (cookie_checked_at IS NOT NULL '
        '     AND cookie_checked_at >= datetime(\'now\', ?))) '
        'ORDER BY id LIMIT 1',
        (product_id, '-%d minutes' % cookie_max_age_minutes())
    )
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_keys(product_id=None, used=None):
    """재고 목록 조회 (파일 원본 BLOB 제외, 쿠키/판매가능 여부 포함)"""
    conn = get_conn()
    c = conn.cursor()
    columns = ("id, product_id, key_value, used, order_id, created_at, file_name, file_size, "
               "IFNULL(invalid, 0) AS invalid, cookie_valid, cookie_username, cookie_user_id, "
               "cookie_checked_at, cookie_error, "
               "CASE WHEN IFNULL(file_size, 0) > 0 THEN 1 ELSE 0 END AS is_file, "
               "CASE WHEN used=0 AND IFNULL(invalid, 0)=0 "
               "          AND (IFNULL(file_size, 0)=0 OR (cookie_checked_at IS NOT NULL "
               "               AND cookie_checked_at >= datetime('now', ?))) "
               "     THEN 1 ELSE 0 END AS sellable")
    params = ['-%d minutes' % cookie_max_age_minutes()]
    query = 'SELECT %s FROM keys' % columns
    where = []
    if product_id:
        where.append('product_id=?')
        params.append(product_id)
    if used is not None:
        where.append('used=?')
        params.append(used)
    if where:
        query += ' WHERE ' + ' AND '.join(where)
    query += ' ORDER BY id DESC'
    c.execute(query, params)
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def delete_key(key_id):
    conn = get_conn()
    c = conn.cursor()
    c.execute('DELETE FROM keys WHERE id=?', (key_id,))
    conn.commit()
    conn.close()

def count_listable_keys(product_id):
    """재고 보드 표시용 — 사용/무효만 제외하고 신선도(쿠키검사 시간)는 무시"""
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        'SELECT COUNT(*) as cnt FROM keys WHERE product_id=? AND used=0 AND IFNULL(invalid,0)=0',
        (product_id,)
    )
    row = c.fetchone()
    conn.close()
    return int(row['cnt']) if row else 0


def count_available_keys(product_id):
    """판매 가능한 재고 수 (만료/미검사 파일은 제외)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        'SELECT COUNT(*) as cnt FROM keys WHERE product_id=? AND used=0 AND IFNULL(invalid, 0)=0 '
        'AND (IFNULL(file_size, 0)=0 OR (cookie_checked_at IS NOT NULL '
        '     AND cookie_checked_at >= datetime(\'now\', ?)))',
        (product_id, '-%d minutes' % cookie_max_age_minutes())
    )
    row = c.fetchone()
    conn.close()
    return row['cnt'] if row else 0

# ============ 로블록스 쿠키 검사 ============
_COOKIE_AGE_CACHE = {'ts': 0.0, 'minutes': 10}

def cookie_max_age_minutes():
    """쿠키 재고 판매 허용 최대 경과 시간(분)

    검사 이력이 이 시간보다 오래된 파일 재고는 '만료 가능'으로 보고 판매하지 않는다.
    (기본 10분, 설정값 cookie_max_age_minutes)
    """
    now = time.time()
    if now - _COOKIE_AGE_CACHE['ts'] < 60:
        return _COOKIE_AGE_CACHE['minutes']
    # 자동 검사를 끈 경우에는 시간 제한을 사실상 해제 (검사 개념 자체가 없으므로)
    try:
        if str(get_setting('cookie_check_enabled', 'true')).strip().lower() == 'false':
            _COOKIE_AGE_CACHE['ts'] = now
            _COOKIE_AGE_CACHE['minutes'] = 5256000  # 약 10년
            return 5256000
    except Exception:
        pass
    try:
        minutes = int(str(get_setting('cookie_max_age_minutes', '') or 10).strip())
    except (TypeError, ValueError):
        minutes = 10
    minutes = max(1, min(minutes, 1440))
    _COOKIE_AGE_CACHE['ts'] = now
    _COOKIE_AGE_CACHE['minutes'] = minutes
    return minutes
def get_unused_file_keys(limit=80, product_id=None):
    """검사 대상: 미사용 파일 재고 (파일 원본 포함)"""
    conn = get_conn()
    c = conn.cursor()
    query = ('SELECT id, product_id, file_name, file_size, file_data, invalid, '
             'cookie_valid, cookie_username, cookie_checked_at, cookie_error '
             'FROM keys WHERE used=0 AND IFNULL(file_size, 0) > 0')
    params = []
    if product_id:
        query += ' AND product_id=?'
        params.append(product_id)
    query += ' ORDER BY (cookie_checked_at IS NULL) DESC, cookie_checked_at ASC, id ASC LIMIT ?'
    params.append(int(limit))
    c.execute(query, params)
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def set_key_cookie_status(key_id, valid, username='', user_id='', error='', not_cookie=False, touch_time=True):
    """쿠키 검사 결과 저장

    valid=True  → 판매 가능(invalid=0), 검사시각 갱신
    valid=False → 판매 중지(invalid=1), 검사시각 갱신
    valid=None  → 판단 불가
        · not_cookie=True(쿠키 파일 아님) → 검사시각 갱신(판매 가능 유지)
        · 그 외(네트워크/서버 오류)      → 검사시각을 갱신하지 않음
          → 일정 시간이 지나면 '만료 위험'으로 판매가 자동 보류된다.
    """
    conn = get_conn()
    c = conn.cursor()
    if valid is True:
        c.execute('''UPDATE keys SET cookie_valid=1, cookie_username=?, cookie_user_id=?,
                     cookie_error='', cookie_checked_at=CURRENT_TIMESTAMP, invalid=0
                     WHERE id=?''', (username or '', user_id or '', key_id))
    elif valid is False:
        c.execute('''UPDATE keys SET cookie_valid=0, cookie_username=?, cookie_user_id=?,
                     cookie_error=?, cookie_checked_at=CURRENT_TIMESTAMP, invalid=1
                     WHERE id=?''', (username or '', user_id or '', error or '쿠키 무효', key_id))
    elif not_cookie or touch_time:
        c.execute('''UPDATE keys SET cookie_error=?, cookie_checked_at=CURRENT_TIMESTAMP
                     WHERE id=?''', (error or '검사 불가', key_id))
    else:
        c.execute('UPDATE keys SET cookie_error=? WHERE id=?', (error or '검사 불가', key_id))
    conn.commit()
    conn.close()

def set_key_invalid(key_id, invalid=True):
    """재고 판매 가능/불가 수동 전환"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE keys SET invalid=? WHERE id=?', (1 if invalid else 0, key_id))
    conn.commit()
    conn.close()

def count_cookie_status(product_id=None):
    """쿠키 재고 현황 집계 (미사용 파일 재고 기준)"""
    conn = get_conn()
    c = conn.cursor()
    query = ('SELECT COUNT(*) AS total, '
             'SUM(CASE WHEN IFNULL(invalid,0)=1 THEN 1 ELSE 0 END) AS invalid, '
             'SUM(CASE WHEN IFNULL(cookie_valid,1)=1 AND IFNULL(invalid,0)=0 THEN 1 ELSE 0 END) AS valid, '
             'SUM(CASE WHEN cookie_valid IS NULL THEN 1 ELSE 0 END) AS unchecked, '
             'SUM(CASE WHEN IFNULL(invalid,0)=0 AND cookie_checked_at IS NOT NULL '
             '         AND cookie_checked_at >= datetime(\'now\', ?) THEN 1 ELSE 0 END) AS sellable '
             'FROM keys WHERE used=0 AND IFNULL(file_size, 0) > 0')
    params = ['-%d minutes' % cookie_max_age_minutes()]
    if product_id:
        query += ' AND product_id=?'
        params.append(product_id)
    c.execute(query, params)
    row = c.fetchone()
    conn.close()
    if not row:
        return {'total': 0, 'invalid': 0, 'valid': 0, 'unchecked': 0, 'sellable': 0}
    return {
        'total': row['total'] or 0,
        'invalid': row['invalid'] or 0,
        'valid': row['valid'] or 0,
        'unchecked': row['unchecked'] or 0,
        'sellable': row['sellable'] or 0,
    }

# ============ ORDERS ============
def create_order(user_id, username, product_id, product_name, amount, source='bot'):
    conn = get_conn()
    c = conn.cursor()
    c.execute('''INSERT INTO orders (user_id, username, product_id, product_name, amount, status, source)
                 VALUES (?, ?, ?, ?, ?, 'pending', ?)''',
              (user_id, username, product_id, product_name, amount, (source or 'bot')))
    conn.commit()
    oid = c.lastrowid
    conn.close()
    return oid

def get_order(oid):
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM orders WHERE id=?', (oid,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def order_is_reviewed(oid):
    """해당 주문의 후기 작성 여부 확인 (1이면 이미 작성함)"""
    row = get_order(oid)
    if not row:
        return None
    return bool(row.get('reviewed', 0))

def mark_order_reviewed(oid):
    """해당 주문에 리뷰가 작성되었음을 기록"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("UPDATE orders SET reviewed=1 WHERE id=?", (oid,))
    conn.commit()
    conn.close()

def get_recent_orders(user_id, minutes=30, limit=10):
    """최근 N분 이내 구매(확정/완료) 목록 — 불량교환 상품 선택용"""
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute(
            "SELECT id, product_name, amount, created_at FROM orders "
            "WHERE user_id=? AND status IN ('confirmed','completed') "
            "AND created_at >= datetime('now', ?) ORDER BY id DESC LIMIT ?",
            (str(user_id), f'-{int(minutes)} minutes', int(limit))
        )
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def has_recent_order(user_id, minutes=30):
    """최근 N분 이내에 구매(완료/확정)한 주문이 있는지 — 불량교환 티켓 자격 확인용"""
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute(
            "SELECT id, product_name, created_at FROM orders "
            "WHERE user_id=? AND status IN ('confirmed','completed') "
            "AND created_at >= datetime('now', ?) "
            "ORDER BY id DESC LIMIT 1",
            (str(user_id), f'-{int(minutes)} minutes')
        )
        row = c.fetchone()
        conn.close()
        return dict(row) if row else None
    except Exception:
        return None


def get_orders(status=None, user_id=None, limit=100):
    conn = get_conn()
    c = conn.cursor()
    query = 'SELECT * FROM orders'
    conditions = []
    params = []
    if status:
        conditions.append('status=?')
        params.append(status)
    if user_id:
        conditions.append('user_id=?')
        params.append(user_id)
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    query += ' ORDER BY id DESC LIMIT ?'
    params.append(limit)
    c.execute(query, params)
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_order_with_key(order_id):
    """주문과 함께 지급된 키/파일 정보를 조회 (관리자 패널용)"""
    order = get_order(order_id)
    if not order:
        return None
    key_val = None
    key_file_name = None
    key_file_size = 0
    if order.get('key_id'):
        conn = get_conn()
        c = conn.cursor()
        c.execute('SELECT key_value, file_name, file_size FROM keys WHERE id=?', (order['key_id'],))
        row = c.fetchone()
        conn.close()
        if row:
            key_val = row['key_value']
            key_file_name = row['file_name']
            key_file_size = row['file_size'] or 0
    order['key_value'] = key_val
    order['key_file_name'] = key_file_name
    order['key_file_size'] = key_file_size
    return order

def get_orders_with_keys(status=None, limit=200):
    """주문 목록과 함께 지급된 키/파일 정보를 조회 (관리자 패널용)"""
    conn = get_conn()
    c = conn.cursor()
    query = '''SELECT o.*, k.key_value,
                      k.file_name AS key_file_name, k.file_size AS key_file_size
               FROM orders o 
               LEFT JOIN keys k ON o.key_id = k.id'''
    conditions = []
    params = []
    if status:
        conditions.append('o.status=?')
        params.append(status)
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    query += ' ORDER BY o.id DESC LIMIT ?'
    params.append(limit)
    c.execute(query, params)
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_pending_orders():
    return get_orders(status='pending')

def update_order_status(oid, status, key_id=None):
    conn = get_conn()
    c = conn.cursor()
    if key_id is not None:
        c.execute('UPDATE orders SET status=?, key_id=?, confirmed_at=CURRENT_TIMESTAMP WHERE id=?',
                  (status, key_id, oid))
    else:
        c.execute('UPDATE orders SET status=?, confirmed_at=CURRENT_TIMESTAMP WHERE id=?',
                  (status, oid))
    conn.commit()
    conn.close()

def get_order_stats():
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT status, COUNT(*) as cnt FROM orders GROUP BY status')
    rows = c.fetchall()
    conn.close()
    stats = {'pending': 0, 'confirmed': 0, 'cancelled': 0, 'completed': 0}
    for r in rows:
        stats[r['status']] = r['cnt']
    return stats

def get_total_revenue():
    """총 매출 (관리자 계정의 구매는 제외)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        "SELECT COALESCE(SUM(amount), 0) as total FROM orders "
        "WHERE status IN ('confirmed', 'completed') "
        "AND user_id NOT IN (SELECT user_id FROM admins)")
    row = c.fetchone()
    conn.close()
    return row['total'] if row else 0

# ============ VENDING MACHINE ============
def set_vending_message(channel_id, message_id, content_hash=''):
    """자판기 메시지 위치 저장 (content_hash: 메시지 내용이 안 바뀌면 edit을 생략하기 위한 서명)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS vending_messages (
        channel_id TEXT PRIMARY KEY,
        message_id TEXT NOT NULL,
        content_hash TEXT DEFAULT ''
    )''')
    # 기존 DB에 content_hash 컬럼 추가 (마이그레이션)
    try:
        c.execute("ALTER TABLE vending_messages ADD COLUMN content_hash TEXT DEFAULT ''")
    except Exception:
        pass  # 이미 존재
    c.execute('INSERT OR REPLACE INTO vending_messages (channel_id, message_id, content_hash) VALUES (?, ?, ?)',
              (str(channel_id), str(message_id), content_hash or ''))
    conn.commit()
    conn.close()

def get_vending_message(channel_id):
    """Get vending machine message for a channel"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS vending_messages (
        channel_id TEXT PRIMARY KEY,
        message_id TEXT NOT NULL,
        content_hash TEXT DEFAULT ''
    )''')
    try:
        c.execute("ALTER TABLE vending_messages ADD COLUMN content_hash TEXT DEFAULT ''")
    except Exception:
        pass  # 이미 존재
    c.execute('SELECT * FROM vending_messages WHERE channel_id=?', (str(channel_id),))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_vending_channels():
    """Get all channels with vending machines"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS vending_messages (
        channel_id TEXT PRIMARY KEY,
        message_id TEXT NOT NULL,
        content_hash TEXT DEFAULT ''
    )''')
    try:
        c.execute("ALTER TABLE vending_messages ADD COLUMN content_hash TEXT DEFAULT ''")
    except Exception:
        pass  # 이미 존재
    c.execute('SELECT * FROM vending_messages')
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ============ USERS (POINTS) ============
def get_or_create_user(user_id, username):
    """Get or create a user"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM users WHERE user_id=?', (str(user_id),))
    row = c.fetchone()
    if not row:
        c.execute('INSERT INTO users (user_id, username) VALUES (?, ?)', (str(user_id), username))
        conn.commit()
        c.execute('SELECT * FROM users WHERE user_id=?', (str(user_id),))
        row = c.fetchone()
    conn.close()
    return dict(row)

def get_user(user_id):
    """Get a user"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM users WHERE user_id=?', (str(user_id),))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_balance(user_id):
    """Get user balance"""
    user = get_user(user_id)
    return user['balance'] if user else 0

def add_balance(user_id, username, amount, trans_type='admin_add', description=''):
    """Add balance to user"""
    user = get_or_create_user(user_id, username)
    new_balance = user['balance'] + amount
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE users SET balance=?, username=? WHERE user_id=?', (new_balance, username, str(user_id)))
    c.execute('INSERT INTO transactions (user_id, amount, type, description) VALUES (?, ?, ?, ?)',
              (str(user_id), amount, trans_type, description))
    conn.commit()
    conn.close()
    return new_balance

def deduct_balance(user_id, amount, trans_type='purchase', description=''):
    """Deduct balance from user"""
    user = get_user(user_id)
    if not user or user['balance'] < amount:
        return False
    new_balance = user['balance'] - amount
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE users SET balance=? WHERE user_id=?', (new_balance, str(user_id)))
    c.execute('INSERT INTO transactions (user_id, amount, type, description) VALUES (?, ?, ?, ?)',
              (str(user_id), -amount, trans_type, description))
    conn.commit()
    conn.close()
    return True

def add_balance_all(amount, trans_type='admin_add', description=''):
    """모든 등록 유저에게 동일한 포인트 지급 (각 유저별 거래 내역 기록)

    Returns: 지급된 유저 수
    """
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM users')
    rows = c.fetchall()
    affected = 0
    for row in rows:
        new_balance = row['balance'] + amount
        c.execute('UPDATE users SET balance=? WHERE user_id=?', (new_balance, str(row['user_id'])))
        c.execute('INSERT INTO transactions (user_id, amount, type, description) VALUES (?, ?, ?, ?)',
                  (str(row['user_id']), amount, trans_type, description))
        affected += 1
    conn.commit()
    conn.close()
    return affected

def deduct_balance_all(amount, trans_type='admin_remove', description=''):
    """모든 등록 유저에게서 동일한 포인트 차감 (잔액이 0 미만으로는 내려가지 않음)

    Returns: (차감된 유저 수, 실제 총 차감 포인트)
    """
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM users')
    rows = c.fetchall()
    affected = 0
    total_deducted = 0
    for row in rows:
        deducted = min(amount, row['balance'])
        if deducted <= 0:
            continue
        new_balance = row['balance'] - deducted
        c.execute('UPDATE users SET balance=? WHERE user_id=?', (new_balance, str(row['user_id'])))
        c.execute('INSERT INTO transactions (user_id, amount, type, description) VALUES (?, ?, ?, ?)',
                  (str(row['user_id']), -deducted, trans_type, description))
        affected += 1
        total_deducted += deducted
    conn.commit()
    conn.close()
    return affected, total_deducted

def get_users():
    """Get all users"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM users ORDER BY balance DESC')
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_user_transactions(user_id, limit=20):
    """Get user transactions"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT ?', (str(user_id), limit))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_total_balance():
    """Get total balance across all users"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT COALESCE(SUM(balance), 0) as total FROM users')
    row = c.fetchone()
    conn.close()
    return row['total'] if row else 0

# ============ CHARGE REQUESTS ============
CHARGE_TTL_MINUTES = 5          # 웹 충전 요청 유효시간(분) — 신청 후 5분


def _norm_name(name):
    """입금자명 정규화 (공백 제거 + 소문자)"""
    return re.sub(r'\s+', '', str(name or '')).lower()


def create_charge_request(user_id, username, depositor_name, amount, ttl_minutes=CHARGE_TTL_MINUTES):
    """Create a charge request (expires_at = now + ttl_minutes, UTC)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        'INSERT INTO charge_requests (user_id, username, depositor_name, amount, expires_at) '
        "VALUES (?, ?, ?, ?, datetime('now', ?))",
        (str(user_id), username, depositor_name, amount, '+%d minutes' % max(1, int(ttl_minutes))))
    conn.commit()
    rid = c.lastrowid
    conn.close()
    return rid


def expire_stale_charge_requests():
    """유효시간이 지난 pending 요청을 expired 로 전환. 변경 건수 반환"""
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute("UPDATE charge_requests SET status='expired' "
                  "WHERE status='pending' AND expires_at IS NOT NULL "
                  "AND expires_at <= datetime('now')")
        n = c.rowcount or 0
        conn.commit()
        conn.close()
        return n
    except Exception:
        return 0


def get_pending_by_depositor(depositor_name):
    """같은 입금자명으로 대기 중인 요청 (중복 신청 차단용)"""
    target = _norm_name(depositor_name)
    if not target:
        return None
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute("SELECT * FROM charge_requests WHERE status='pending' ORDER BY id DESC")
        rows = c.fetchall()
        conn.close()
        for r in rows:
            if _norm_name(r['depositor_name']) == target:
                return dict(r)
    except Exception:
        pass
    return None

def get_pending_charge_requests():
    """Get all pending charge requests"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM charge_requests WHERE status=? ORDER BY id', ('pending',))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_charge_request(rid):
    """Get a charge request by id"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM charge_requests WHERE id=?', (rid,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def complete_charge_request(rid):
    """Mark a charge request as completed"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE charge_requests SET status=?, completed_at=CURRENT_TIMESTAMP WHERE id=?', ('completed', rid))
    conn.commit()
    conn.close()

def cancel_charge_request(rid):
    """Mark a charge request as cancelled"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE charge_requests SET status=? WHERE id=?', ('cancelled', rid))
    conn.commit()
    conn.close()

def set_charge_receipt_image(rid, image_url):
    """충전 요청에 입금 증거 스크린샷 이미지 URL 저장"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE charge_requests SET receipt_image_url=? WHERE id=?', (image_url, rid))
    conn.commit()
    conn.close()

def get_pending_charge_requests_by_user(user_id):
    """특정 유저의 대기 중인 충전 요청 (가장 오래된 것 우선, 최대 5개)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM charge_requests WHERE user_id=? AND status=? ORDER BY id ASC LIMIT 5',
              (str(user_id), 'pending'))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_recent_charge_requests(limit=20):
    """최근 충전 요청 목록 (대시보드 진단용, 최신순)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM charge_requests ORDER BY id DESC LIMIT ?', (int(limit),))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_charge_requests_needing_reminder(minutes=3, expire_minutes=30, limit=20):
    """자동 충전 리마인더가 필요한 대기 충전 요청 조회.

    조건: 아직 pending + 리마인더 미발송 + 신청 후 {minutes}분 경과 + 유효 시간({expire_minutes}분) 이내
    (created_at/completed_at은 SQLite CURRENT_TIMESTAMP = UTC 기준)
    """
    conn = get_conn()
    c = conn.cursor()
    c.execute(
        f"""SELECT * FROM charge_requests
            WHERE status='pending' AND reminder_sent=0
              AND datetime(created_at, '+{int(minutes)} minutes') <= datetime('now')
              AND created_at >= datetime('now', '-{int(expire_minutes)} minutes')
            ORDER BY id ASC LIMIT {int(limit)}"""
    )
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def mark_charge_reminder_sent(rid):
    """충전 요청에 리마인더 DM 발송 완료 표시 (중복 발송 방지)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE charge_requests SET reminder_sent=1 WHERE id=?', (int(rid),))
    conn.commit()
    conn.close()

def get_user_charge_requests(user_id, limit=10):
    """Get charge requests for a user"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM charge_requests WHERE user_id=? ORDER BY id DESC LIMIT ?', (str(user_id), limit))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ============ STOCK NOTICE QUEUE (웹→봇 알림 전달) ============
def queue_stock_notice(product_id, count, note='', name=''):
    """입고 알림 대기열에 추가 — 봇 스레드가 20초 내 처리"""
    try:
        q = json.loads(get_setting('stock_notice_queue', '[]') or '[]')
        if not isinstance(q, list):
            q = []
    except Exception:
        q = []
    q.append({'product_id': int(product_id or 0), 'count': int(count or 0),
              'note': note or '', 'name': name or ''})
    set_setting('stock_notice_queue', json.dumps(q[-30:], ensure_ascii=False))
    return len(q)


def pop_stock_notices():
    """대기열 비우고 반환"""
    raw = get_setting('stock_notice_queue', '[]') or '[]'
    try:
        q = json.loads(raw)
        if not isinstance(q, list):
            q = []
    except Exception:
        q = []
    if q:
        set_setting('stock_notice_queue', '[]')
    return q


# ============ STOCK REQUESTS (재고 요청) ============
def _ensure_stock_request_table(c):
    c.execute('''CREATE TABLE IF NOT EXISTS stock_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL,
        username TEXT NOT NULL,
        channel_id TEXT DEFAULT '',
        message_id TEXT DEFAULT '',
        content TEXT DEFAULT '',
        product_hint TEXT DEFAULT '',
        status TEXT DEFAULT 'open',
        handled_by TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        handled_at TEXT DEFAULT NULL
    )''')


def create_stock_request(user_id, username, content, channel_id='', message_id='', product_hint=''):
    """재고 요청 접수 → 요청 id"""
    conn = get_conn()
    c = conn.cursor()
    _ensure_stock_request_table(c)
    c.execute(
        'INSERT INTO stock_requests (user_id, username, channel_id, message_id, content, product_hint) '
        'VALUES (?, ?, ?, ?, ?, ?)',
        (str(user_id), username, str(channel_id or ''), str(message_id or ''),
         (content or '')[:1500], (product_hint or '')[:120])
    )
    conn.commit()
    rid = c.lastrowid
    conn.close()
    return rid


def get_stock_requests(status=None, limit=50):
    conn = get_conn()
    c = conn.cursor()
    _ensure_stock_request_table(c)
    if status:
        c.execute('SELECT * FROM stock_requests WHERE status=? ORDER BY id DESC LIMIT ?',
                  (status, int(limit)))
    else:
        c.execute('SELECT * FROM stock_requests ORDER BY id DESC LIMIT ?', (int(limit),))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]


def count_open_stock_requests():
    conn = get_conn()
    c = conn.cursor()
    _ensure_stock_request_table(c)
    c.execute("SELECT COUNT(*) AS n FROM stock_requests WHERE status='open'")
    row = c.fetchone()
    conn.close()
    return int(row['n']) if row else 0


def mark_stock_request_done(request_id, handled_by=''):
    conn = get_conn()
    c = conn.cursor()
    _ensure_stock_request_table(c)
    c.execute("UPDATE stock_requests SET status='done', handled_by=?, handled_at=CURRENT_TIMESTAMP "
              "WHERE id=?", (str(handled_by or ''), int(request_id)))
    conn.commit()
    conn.close()


def find_open_requests(product_name):
    """해당 상품을 기다리는 '대기' 요청만 추려서 반환 (요청자 1명당 1건)"""
    name = (product_name or '').strip().lower()
    if not name:
        return []
    found, seen = [], set()
    for req in get_stock_requests(status='open', limit=200):
        blob = f"{req.get('product_hint') or ''} {req.get('content') or ''}".lower()
        hit = (name in blob) or (len(name) >= 3 and name[:3] in blob)
        if not hit:
            continue
        uid = str(req.get('user_id') or '').strip()
        if not uid or uid in seen:
            continue
        seen.add(uid)
        found.append(req)
    return found


def get_recent_requesters(days=14, limit=5):
    """최근 재고요청자 목록 (입고 알림 핑용) — 중복 제거, 최신순"""
    conn = get_conn()
    c = conn.cursor()
    _ensure_stock_request_table(c)
    c.execute(
        "SELECT user_id, MAX(username) AS username, MAX(created_at) AS last_at "
        "FROM stock_requests WHERE created_at >= datetime('now', ?) "
        "GROUP BY user_id ORDER BY last_at DESC LIMIT ?",
        (f'-{int(days)} days', int(limit))
    )
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ============ PURCHASE TIERS (누적구매 금액 기준 5단계) ============
TIER_MAX = 5


def get_purchase_count(user_id):
    """누적 구매(확정/완료) 건수"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) AS n FROM orders WHERE user_id=? AND status IN ('confirmed','completed')",
              (str(user_id),))
    row = c.fetchone()
    conn.close()
    return int(row['n']) if row else 0


def get_purchase_total(user_id):
    """누적 결제 금액(원) — 확정/완료 주문 합계"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT COALESCE(SUM(amount), 0) AS total FROM orders "
              "WHERE user_id=? AND status IN ('confirmed','completed')", (str(user_id),))
    row = c.fetchone()
    conn.close()
    return int(row['total']) if row else 0


def get_tier_config():
    """설정에서 티어 5단계 목록 읽기"""
    tiers = []
    for i in range(1, TIER_MAX + 1):
        try:
            amount = int(str(get_setting(f'tier{i}_amount', '0') or '0').strip() or 0)
        except (TypeError, ValueError):
            amount = 0
        if amount <= 0:      # 예전(건수 기준) 설정 호환
            try:
                amount = int(str(get_setting(f'tier{i}_count', '0') or '0').strip() or 0)
            except (TypeError, ValueError):
                amount = 0
        try:
            disc = int(str(get_setting(f'tier{i}_discount', '0') or '0').strip() or 0)
        except (TypeError, ValueError):
            disc = 0
        name = str(get_setting(f'tier{i}_name', '') or f'티어 {i}').strip()
        tiers.append({
            'tier': i,
            'name': name or f'티어 {i}',
            'amount': max(0, amount),
            'discount': max(0, min(disc, 100)),
            'role_id': str(get_setting(f'tier{i}_role_id', '') or '').strip(),
        })
    return tiers


def _tier_enabled():
    try:
        return str(get_setting('tier_enabled', 'false')).strip().lower() == 'true'
    except Exception:
        return False


def get_user_tier(user_id):
    """현재 티어 dict (없으면 None) — 누적 결제금액 기준"""
    if not _tier_enabled():
        return None
    total = get_purchase_total(user_id)
    best = None
    for t in get_tier_config():
        if t['amount'] > 0 and total >= t['amount']:
            best = dict(t)
    if best:
        best['total'] = total
        best['purchases'] = get_purchase_count(user_id)
    return best


def get_next_tier(user_id):
    """다음 등급 정보 dict(없으면 None) — {'name','amount','remaining','discount',...}"""
    total = get_purchase_total(user_id)
    for t in get_tier_config():
        if t['amount'] > 0 and total < t['amount']:
            item = dict(t)
            item['total'] = total
            item['remaining'] = t['amount'] - total
            return item
    return None


def get_tier_discount(user_id):
    """누적구매 티어 할인율(%)"""
    tier = get_user_tier(user_id)
    return int(tier['discount']) if tier else 0


# ============ DELIVERIES (구매 후 웹 전달 페이지 / PIN 보호) ============
def _ensure_deliveries_table(c):
    c.execute('''CREATE TABLE IF NOT EXISTS deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token TEXT UNIQUE NOT NULL,
        pin TEXT NOT NULL,
        order_id INTEGER DEFAULT 0,
        user_id TEXT DEFAULT '',
        product_name TEXT DEFAULT '',
        amount INTEGER DEFAULT 0,
        content TEXT DEFAULT '',
        file_name TEXT DEFAULT '',
        file_data BLOB,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )''')


def create_delivery(order_id, user_id, product_name, content='', file_name='',
                    file_data=None, amount=0):
    """구매 1건당 웹 전달 페이지 생성 → (token, pin)"""
    import secrets
    token = secrets.token_urlsafe(18)
    pin = ''.join(secrets.choice('0123456789') for _ in range(6))

    conn = get_conn()
    c = conn.cursor()
    _ensure_deliveries_table(c)
    c.execute(
        'INSERT INTO deliveries (token, pin, order_id, user_id, product_name, amount, '
        'content, file_name, file_data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (token, pin, int(order_id or 0), str(user_id or ''), product_name or '',
         int(amount or 0), content or '', file_name or '',
         sqlite3.Binary(file_data) if file_data else None)
    )
    conn.commit()
    conn.close()
    return token, pin


def get_delivery(token):
    conn = get_conn()
    c = conn.cursor()
    _ensure_deliveries_table(c)
    c.execute('SELECT * FROM deliveries WHERE token=?', (token,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


def list_deliveries(limit=300, q=''):
    """발급된 전달 페이지 목록 (사이트 주소/PIN/구매자/상품/금액)"""
    try:
        conn = get_conn()
        c = conn.cursor()
        _ensure_deliveries_table(c)
        sql = ("SELECT token, pin, order_id, user_id, product_name, amount, file_name, created_at, "
               "(file_data IS NOT NULL) AS has_file, LENGTH(IFNULL(content,'')) AS content_len "
               "FROM deliveries ")
        params = []
        if q:
            sql += "WHERE product_name LIKE ? OR user_id LIKE ? OR CAST(order_id AS TEXT) LIKE ? "
            like = f"%{q}%"
            params = [like, like, like]
        sql += "ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        c.execute(sql, tuple(params))
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def delete_delivery(token):
    """전달 페이지 발급 기록 삭제 (잠금/회수)"""
    try:
        conn = get_conn()
        c = conn.cursor()
        _ensure_deliveries_table(c)
        c.execute("DELETE FROM deliveries WHERE token=?", (str(token),))
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def get_delivery_file(token):
    """전달 페이지의 첨부 파일 → (name, bytes) 또는 None"""
    conn = get_conn()
    c = conn.cursor()
    _ensure_deliveries_table(c)
    c.execute('SELECT file_name, file_data FROM deliveries WHERE token=?', (token,))
    row = c.fetchone()
    conn.close()
    if not row or not row['file_data']:
        return None
    return (row['file_name'] or 'file.txt'), bytes(row['file_data'])


# ============ 리뷰 보상 / 정리 유틸 ============
def count_reviews_today(user_id):
    """오늘(UTC) 후기 보상 지급 횟수"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT COALESCE(COUNT(*),0) AS n FROM transactions "
              "WHERE user_id=? AND type='review_reward' "
              "AND date(created_at) = date('now')", (str(user_id),))
    row = c.fetchone()
    conn.close()
    return int(row['n']) if row else 0


def export_table(kind):
    """CSV 내보내기용 (kind: orders/users/charges/keys/coupons) → (columns, rows)"""
    q = {
        'orders': "SELECT id, user_id, username, product_name, amount, status, created_at FROM orders ORDER BY id DESC",
        'users': "SELECT user_id, username, balance, created_at FROM users ORDER BY balance DESC",
        'charges': ("SELECT id, user_id, username, amount, depositor_name, status, created_at "
                    "FROM charge_requests ORDER BY id DESC"),
        'keys': ("SELECT id, product_id, used, IFNULL(invalid,0) AS invalid, "
                 "IFNULL(cookie_checked_at,'') AS checked_at, created_at FROM keys ORDER BY id DESC"),
        'coupons': ("SELECT id, code, discount_amount, usage_limit, used_count, active, created_at "
                    "FROM coupons ORDER BY id DESC"),
    }.get(kind)
    if not q:
        return None, None
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute(q)
        rows = c.fetchall()
    except Exception:
        rows = []
    conn.close()
    if not rows:
        return None, []
    cols = list(rows[0].keys())
    return cols, [dict(r) for r in rows]


def get_insights():
    """관리자 인사이트 (매출/재구매/이탈/재고/인기상품/시간대) — 실시간 집계"""
    out = {}
    conn = get_conn()
    c = conn.cursor()
    ADMIN_EXCL = "user_id NOT IN (SELECT user_id FROM admins)"
    OK = "status IN ('completed','confirmed')"

    def _sum(where, params=()):
        try:
            c.execute(f"SELECT COALESCE(SUM(amount),0) AS t, COUNT(*) AS n FROM orders "
                      f"WHERE {OK} AND {ADMIN_EXCL} AND {where}", params)
            r = c.fetchone()
            return int(r['t'] or 0), int(r['n'] or 0)
        except Exception:
            return 0, 0

    kst = "date(created_at, '+9 hours')"
    today_rev, today_cnt = _sum(f"{kst} = date('now','+9 hours')")
    yday_rev, yday_cnt = _sum(f"{kst} = date('now','+9 hours','-1 day')")
    week_rev, week_cnt = _sum(f"{kst} >= date('now','+9 hours','-6 day')")
    pweek_rev, pweek_cnt = _sum(
        f"{kst} >= date('now','+9 hours','-13 day') AND {kst} <= date('now','+9 hours','-7 day')")

    out['today'] = {'revenue': today_rev, 'orders': today_cnt,
                    'delta': (round((today_rev - yday_rev) / yday_rev * 100, 1) if yday_rev else None)}
    out['yesterday'] = {'revenue': yday_rev, 'orders': yday_cnt}
    out['week'] = {'revenue': week_rev, 'orders': week_cnt,
                   'delta': (round((week_rev - pweek_rev) / pweek_rev * 100, 1) if pweek_rev else None)}
    out['prev_week'] = {'revenue': pweek_rev, 'orders': pweek_cnt}

    try:
        c.execute("SELECT COALESCE(SUM(balance),0) AS t FROM users")
        out['total_points'] = int(c.fetchone()['t'] or 0)
    except Exception:
        out['total_points'] = 0

    try:
        c.execute(f"SELECT COUNT(DISTINCT user_id) AS n FROM orders WHERE {OK} AND {ADMIN_EXCL}")
        buyers = int(c.fetchone()['n'] or 0)
        c.execute(f"SELECT COUNT(*) AS n FROM (SELECT user_id FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"GROUP BY user_id HAVING COUNT(*) >= 2)")
        repeat = int(c.fetchone()['n'] or 0)
        out['buyers'], out['repeat_buyers'] = buyers, repeat
        out['repurchase_rate'] = round(repeat / buyers * 100, 1) if buyers else 0
    except Exception:
        out.update({'buyers': 0, 'repeat_buyers': 0, 'repurchase_rate': 0})

    try:
        c.execute(f"SELECT COUNT(*) AS n FROM (SELECT user_id, MAX(date(created_at,'+9 hours')) AS last_day "
                  f"FROM orders WHERE {OK} AND {ADMIN_EXCL} GROUP BY user_id "
                  f"HAVING last_day < date('now','+9 hours','-14 day'))")
        out['churn_risk'] = int(c.fetchone()['n'] or 0)
    except Exception:
        out['churn_risk'] = 0

    try:
        c.execute("SELECT COUNT(*) AS n FROM charge_requests WHERE status='pending'")
        out['pending_charges'] = int(c.fetchone()['n'] or 0)
    except Exception:
        out['pending_charges'] = 0

    try:
        c.execute(f"SELECT product_name, COUNT(*) AS cnt, COALESCE(SUM(amount),0) AS rev "
                  f"FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"GROUP BY product_name ORDER BY cnt DESC LIMIT 5")
        out['top_products'] = [{'name': r['product_name'], 'count': int(r['cnt']),
                                'revenue': int(r['rev'])} for r in c.fetchall()]
    except Exception:
        out['top_products'] = []

    try:
        c.execute("SELECT id, name, price FROM products WHERE active=1")
        prods = c.fetchall()
        low = []
        for p in prods:
            c.execute("SELECT COUNT(*) AS n FROM keys WHERE product_id=? AND IFNULL(used,0)=0 "
                      "AND IFNULL(invalid,0)=0", (p['id'],))
            n = int(c.fetchone()['n'] or 0)
            if n <= 1:
                low.append({'id': p['id'], 'name': p['name'], 'stock': n})
        out['low_stock'] = low[:8]
    except Exception:
        out['low_stock'] = []

    try:
        c.execute(f"SELECT strftime('%H', datetime(created_at,'+9 hours')) AS h, "
                  f"COALESCE(SUM(amount),0) AS rev FROM orders "
                  f"WHERE {OK} AND {ADMIN_EXCL} AND date(created_at,'+9 hours') >= date('now','+9 hours','-6 day') "
                  f"GROUP BY h ORDER BY h")
        hours = {int(r['h']): int(r['rev']) for r in c.fetchall() if r['h'] is not None}
        out['hourly'] = [{'hour': h, 'revenue': hours.get(h, 0)} for h in range(24)]
    except Exception:
        out['hourly'] = []

    # 14일 일별 매출 추이
    try:
        c.execute(f"SELECT date(created_at,'+9 hours') AS d, COALESCE(SUM(amount),0) AS rev, "
                  f"COUNT(*) AS n FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"AND date(created_at,'+9 hours') >= date('now','+9 hours','-13 day') "
                  f"GROUP BY d ORDER BY d")
        rows = {r['d']: (int(r['rev']), int(r['n'])) for r in c.fetchall()}
        from datetime import datetime as _dtm, timedelta as _td
        base = _dtm.utcnow() + _td(hours=9)
        series = []
        for i in range(13, -1, -1):
            day = (base - _td(days=i)).strftime('%Y-%m-%d')
            rev, n = rows.get(day, (0, 0))
            series.append({'date': day, 'label': day[5:], 'revenue': rev, 'orders': n})
        out['daily14'] = series
    except Exception:
        out['daily14'] = []

    # 요일별 매출 (7일)
    try:
        c.execute(f"SELECT strftime('%w', datetime(created_at,'+9 hours')) AS w, "
                  f"COALESCE(SUM(amount),0) AS rev FROM orders "
                  f"WHERE {OK} AND {ADMIN_EXCL} AND date(created_at,'+9 hours') >= date('now','+9 hours','-27 day') "
                  f"GROUP BY w")
        mp = {int(r['w']): int(r['rev']) for r in c.fetchall() if r['w'] is not None}
        names = ['일', '월', '화', '수', '목', '금', '토']
        out['weekday'] = [{'name': names[i], 'revenue': mp.get(i, 0)} for i in range(7)]
    except Exception:
        out['weekday'] = []

    # 상품별 상세 (TOP 8)
    try:
        c.execute(f"SELECT product_name, COUNT(*) AS cnt, COALESCE(SUM(amount),0) AS rev "
                  f"FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"GROUP BY product_name ORDER BY rev DESC LIMIT 8")
        out['products'] = [{'name': r['product_name'], 'count': int(r['cnt']),
                            'revenue': int(r['rev'])} for r in c.fetchall()]
    except Exception:
        out['products'] = []

    # 핵심 지표: 객단가 / 신규비중 / 전환율
    try:
        out['avg_order'] = int(week_rev / week_cnt) if week_cnt else 0
    except Exception:
        out['avg_order'] = 0
    try:
        c.execute(f"SELECT COUNT(*) AS n FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"AND user_id IN (SELECT user_id FROM users "
                  f"WHERE date(created_at,'+9 hours') >= date('now','+9 hours','-7 day')) "
                  f"AND date(created_at,'+9 hours') >= date('now','+9 hours','-6 day')")
        out['new_buyer_orders'] = int(c.fetchone()['n'] or 0)
    except Exception:
        out['new_buyer_orders'] = 0
    try:
        c.execute("SELECT COALESCE(SUM(amount),0) AS t FROM transactions "
                  "WHERE type='charge' AND date(created_at,'+9 hours') >= date('now','+9 hours','-6 day')")
        charged_7d = int(c.fetchone()['t'] or 0)
        out['charged_7d'] = charged_7d
        out['conversion'] = round(week_rev / charged_7d * 100, 1) if charged_7d else 0
    except Exception:
        out['charged_7d'] = 0
        out['conversion'] = 0

    # 쿠키 유효성 / 재고 요약
    try:
        out['cookie_stats'] = db_count_cookie_status() if 'db_count_cookie_status' in globals() else count_cookie_status()
    except Exception:
        try:
            out['cookie_stats'] = count_cookie_status()
        except Exception:
            out['cookie_stats'] = {}
    try:
        c.execute("SELECT id FROM products WHERE active=1")
        ids = [r['id'] for r in c.fetchall()]
        total_stock = 0
        for pid in ids:
            c.execute("SELECT COUNT(*) AS n FROM keys WHERE product_id=? AND IFNULL(used,0)=0 "
                      "AND IFNULL(invalid,0)=0", (pid,))
            total_stock += int(c.fetchone()['n'] or 0)
        out['stock_summary'] = {'products': len(ids), 'sellable': total_stock}
    except Exception:
        out['stock_summary'] = {'products': 0, 'sellable': 0}

    # 유저별 구매 TOP 20
    try:
        c.execute(f"SELECT user_id, username, COUNT(*) AS cnt, COALESCE(SUM(amount),0) AS rev "
                  f"FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"GROUP BY user_id ORDER BY rev DESC LIMIT 20")
        out['users_top'] = [{'user_id': r['user_id'], 'name': r['username'],
                             'count': int(r['cnt']), 'revenue': int(r['rev'])}
                            for r in c.fetchall()]
    except Exception:
        out['users_top'] = []

    # 30일 추이
    try:
        from datetime import datetime as _d3, timedelta as _t3
        c.execute(f"SELECT date(created_at,'+9 hours') AS d, COALESCE(SUM(amount),0) AS rev "
                  f"FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"AND date(created_at,'+9 hours') >= date('now','+9 hours','-29 day') GROUP BY d")
        m30 = {r['d']: int(r['rev']) for r in c.fetchall()}
        b3 = _d3.utcnow() + _t3(hours=9)
        out['daily30'] = []
        for i in range(29, -1, -1):
            day = (b3 - _t3(days=i)).strftime('%Y-%m-%d')
            out['daily30'].append({'date': day, 'label': day[5:], 'revenue': m30.get(day, 0)})
    except Exception:
        out['daily30'] = []

    # 상품 매출 비중 (전체 기간, 상위 8 + 기타)
    try:
        c.execute(f"SELECT product_name, COALESCE(SUM(amount),0) AS rev FROM orders "
                  f"WHERE {OK} AND {ADMIN_EXCL} GROUP BY product_name ORDER BY rev DESC")
        allp = [(r['product_name'], int(r['rev'])) for r in c.fetchall()]
        total_all = sum(v for _, v in allp) or 1
        share = [{'name': n, 'revenue': v, 'pct': round(v / total_all * 100, 1)}
                 for n, v in allp[:8]]
        rest = sum(v for _, v in allp[8:])
        if rest:
            share.append({'name': '기타', 'revenue': rest, 'pct': round(rest / total_all * 100, 1)})
        out['product_share'] = share
    except Exception:
        out['product_share'] = []

    # 신규 vs 재구매 매출 비중 (최근 30일 / 첫 구매 기준은 전체 기간)
    try:
        c.execute(f"SELECT o.user_id AS uid, COALESCE(SUM(o.amount),0) AS rev, "
                  f"(SELECT MIN(date(o2.created_at,'+9 hours')) FROM orders o2 "
                  f" WHERE o2.user_id = o.user_id AND o2.status IN ('completed','confirmed')) AS first_day "
                  f"FROM orders o WHERE o.status IN ('completed','confirmed') "
                  f"AND o.user_id NOT IN (SELECT user_id FROM admins) "
                  f"AND date(o.created_at,'+9 hours') >= date('now','+9 hours','-29 day') "
                  f"GROUP BY o.user_id")
        win_start = out['daily30'][0]['date'] if out.get('daily30') else ''
        new_rev = rep_rev = 0
        for r in c.fetchall():
            rev = int(r['rev'] or 0)
            first = str(r['first_day'] or '')
            if first and win_start and first >= win_start:
                new_rev += rev
            else:
                rep_rev += rev
        tot = new_rev + rep_rev or 1
        out['new_vs_repeat'] = {'new': new_rev, 'repeat': rep_rev,
                                'new_pct': round(new_rev / tot * 100, 1),
                                'repeat_pct': round(rep_rev / tot * 100, 1)}
    except Exception:
        out['new_vs_repeat'] = {'new': 0, 'repeat': 0, 'new_pct': 0, 'repeat_pct': 0}

    # 충전 vs 사용 (최근 30일)
    try:
        c.execute("SELECT COALESCE(SUM(amount),0) AS t FROM transactions "
                  "WHERE type='charge' AND date(created_at,'+9 hours') >= date('now','+9 hours','-29 day')")
        ch30 = int(c.fetchone()['t'] or 0)
        c.execute(f"SELECT COALESCE(SUM(amount),0) AS t FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"AND date(created_at,'+9 hours') >= date('now','+9 hours','-29 day')")
        sp30 = int(c.fetchone()['t'] or 0)
        out['flow_30d'] = {'charged': ch30, 'spent': sp30,
                           'burn_pct': round(sp30 / ch30 * 100, 1) if ch30 else 0}
    except Exception:
        out['flow_30d'] = {'charged': 0, 'spent': 0, 'burn_pct': 0}

    # 요일×시간 히트맵 (최근 28일)
    try:
        c.execute(f"SELECT strftime('%w', datetime(created_at,'+9 hours')) AS w, "
                  f"strftime('%H', datetime(created_at,'+9 hours')) AS h, "
                  f"COALESCE(SUM(amount),0) AS rev FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"AND date(created_at,'+9 hours') >= date('now','+9 hours','-27 day') "
                  f"GROUP BY w, h")
        grid = [[0] * 24 for _ in range(7)]
        for r in c.fetchall():
            try:
                grid[int(r['w'])][int(r['h'])] = int(r['rev'] or 0)
            except Exception:
                pass
        out['heatmap'] = grid
    except Exception:
        out['heatmap'] = [[0] * 24 for _ in range(7)]

    # 세부 통계
    try:
        c.execute(f"SELECT date(created_at,'+9 hours') AS d, COALESCE(SUM(amount),0) AS rev "
                  f"FROM orders WHERE {OK} AND {ADMIN_EXCL} GROUP BY d ORDER BY rev DESC LIMIT 1")
        r = c.fetchone()
        out['best_day'] = {'date': r['d'], 'revenue': int(r['rev'] or 0)} if r else {'date': '-', 'revenue': 0}
        c.execute(f"SELECT COALESCE(MAX(amount),0) AS m FROM orders WHERE {OK} AND {ADMIN_EXCL}")
        out['max_order'] = int(c.fetchone()['m'] or 0)
        c.execute(f"SELECT COUNT(*) AS n, COUNT(DISTINCT user_id) AS u FROM orders WHERE {OK} AND {ADMIN_EXCL}")
        rr = c.fetchone()
        n_orders, n_users = int(rr['n'] or 0), int(rr['u'] or 0)
        out['orders_total'] = n_orders
        out['users_bought'] = n_users
        out['orders_per_user'] = round(n_orders / n_users, 2) if n_users else 0
        out['avg_daily_30'] = int(sum(x['revenue'] for x in out.get('daily30', [])) / 30)
    except Exception:
        out.update({'best_day': {'date': '-', 'revenue': 0}, 'max_order': 0,
                    'orders_total': 0, 'users_bought': 0, 'orders_per_user': 0, 'avg_daily_30': 0})

    # 유저별 상세 TOP 50 (평균객단가/최근구매 포함)
    try:
        c.execute(f"SELECT user_id, username, COUNT(*) AS cnt, COALESCE(SUM(amount),0) AS rev, "
                  f"MAX(date(created_at,'+9 hours')) AS last_day "
                  f"FROM orders WHERE {OK} AND {ADMIN_EXCL} "
                  f"GROUP BY user_id ORDER BY rev DESC LIMIT 50")
        ut = []
        for r in c.fetchall():
            cnt = int(r['cnt'] or 0)
            rev = int(r['rev'] or 0)
            ut.append({'user_id': r['user_id'], 'name': r['username'], 'count': cnt,
                       'revenue': rev, 'avg': int(rev / cnt) if cnt else 0,
                       'last': str(r['last_day'] or '')})
        out['users_all'] = ut
    except Exception:
        out['users_all'] = []

    # ===== AI 조언 (규칙 기반 분석) =====
    adv = []
    rp = out.get('repurchase_rate', 0)
    if rp < 30:
        adv.append({'level': 'warn', 'title': '재구매율이 낮습니다',
                    'text': f'재구매율 {rp}% — 첫 구매 후 재방문 유도가 필요합니다. 구매 3일 뒤 재구매 쿠폰 DM을 권장합니다.'})
    elif rp >= 55:
        adv.append({'level': 'good', 'title': '재구매율 양호',
                    'text': f'재구매율 {rp}% — 충성 고객 확보 상태입니다. VIP 전용 상품/정기 갱신 도입을 검토하세요.'})
    conv = out.get('conversion', 0)
    if conv and conv < 60:
        adv.append({'level': 'warn', 'title': '충전 대비 구매 전환율 개선 여지',
                    'text': f'전환율 {conv}% — 충전만 하고 쓰지 않는 잔액이 많습니다. 자판기에 "잔액으로 구매" 유도를 강화하세요.'})
    elif conv >= 90:
        adv.append({'level': 'good', 'title': '전환율 매우 높음',
                    'text': f'전환율 {conv}% — 재고 확보가 곧 매출 상한입니다. 인기 상품 재고를 우선 확보하세요.'})
    burn = (out.get('flow_30d') or {}).get('burn_pct', 0)
    if burn and burn < 45:
        adv.append({'level': 'info', 'title': '미사용 포인트(부채) 증가',
                    'text': f'30일 소진율 {burn}% — 잔액 상위 유저에게 "잔액 소진 추천 상품" DM을 보내면 즉시 매출로 전환됩니다.'})
    ps = out.get('product_share') or []
    if ps and ps[0].get('pct', 0) >= 40:
        adv.append({'level': 'warn', 'title': '매출 편중 위험',
                    'text': f"1위 상품이 전체 매출의 {ps[0]['pct']}%({ps[0]['name']})입니다. 품절 시 타격이 크니 2~3위 상품 노출을 늘리세요."})
    if out.get('low_stock'):
        names = ', '.join(x['name'] for x in out['low_stock'][:3])
        adv.append({'level': 'warn', 'title': f"품절 임박 {len(out['low_stock'])}건",
                    'text': f'{names} 등 — 재입고 후 즉시 알림을 보내면 대기 수요를 바로 잡을 수 있습니다.'})
    if out.get('churn_risk', 0) >= 3:
        adv.append({'level': 'info', 'title': f"이탈 예상 {out['churn_risk']}명",
                    'text': '14일 이상 미구매 고객입니다. 복귀 쿠폰 + 신상품 안내 DM으로 회수하세요.'})
    hm = out.get('heatmap') or []
    if hm:
        bd = max(range(7), key=lambda i: sum(hm[i]))
        bh = max(range(24), key=lambda h: sum(row[h] for row in hm))
        adv.append({'level': 'good', 'title': '매출 집중 시간대',
                    'text': '{}요일 · {}시에 매출이 가장 많습니다. 그 30분 전 입고 알림/한정 할인을 띄우면 반응률이 높습니다.'.format(
                        ['일', '월', '화', '수', '목', '금', '토'][bd], bh)})
    if (out.get('pending_charges') or 0) > 0:
        adv.append({'level': 'warn', 'title': f"미처리 충전 {out['pending_charges']}건",
                    'text': '충전 대기 건이 남아 있습니다. 3분 내 처리하지 않으면 이탈 위험이 커집니다.'})
    out['advice'] = adv

    # ===== 표시 보정 (관리자 대시보드 표기용, 실제 데이터는 불변) =====
    try:
        off_o = int(str(get_setting('stats_offset_orders', '0') or '0').strip() or 0)
        off_u = int(str(get_setting('stats_offset_users', '0') or '0').strip() or 0)
        out['orders_real'] = out.get('orders_total', 0)
        out['users_real'] = out.get('users_bought', 0)
        out['orders_total'] = out.get('orders_total', 0) + off_o
        out['users_bought'] = out.get('users_bought', 0) + off_u
        out['stats_offset'] = {'orders': off_o, 'users': off_u}
    except Exception:
        out['stats_offset'] = {'orders': 0, 'users': 0}

    conn.close()

    parts = []
    d = out['today'].get('delta')
    if d is not None:
        parts.append(f"어제보다 매출 {abs(d)}% {'증가' if d >= 0 else '감소'}")
    if out.get('top_products'):
        parts.append(f"최고 상품 '{out['top_products'][0]['name']}'")
    parts.append(f"재구매율 {out.get('repurchase_rate', 0)}%")
    if out.get('low_stock'):
        parts.append(f"품절 임박 {len(out['low_stock'])}건")
    if out.get('pending_charges'):
        parts.append(f"미처리 충전 {out['pending_charges']}건")
    out['summary'] = ' · '.join(parts)
    return out


def log_action(actor, action, detail=''):
    """관리자 감사 로그 기록"""
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor TEXT, action TEXT, detail TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        c.execute('INSERT INTO audit_logs (actor, action, detail) VALUES (?,?,?)',
                  (str(actor or ''), str(action or '')[:80], str(detail or '')[:500]))
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def get_audit_logs(limit=100):
    """감사 로그 최근 N건"""
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor TEXT, action TEXT, detail TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        c.execute('SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?', (int(limit),))
        rows = [dict(r) for r in c.fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def approve_charge_requests(ids, approve=True, actor=''):
    """충전 요청 일괄 승인/거절 → (성공건수, 실패건수)"""
    ok = fail = 0
    for rid in ids or []:
        try:
            conn = get_conn()
            c = conn.cursor()
            c.execute("SELECT * FROM charge_requests WHERE id=? AND status='pending'", (int(rid),))
            req = c.fetchone()
            conn.close()
            if not req:
                fail += 1
                continue
            req = dict(req)
            if approve:
                new_balance = add_balance(
                    req['user_id'], req['username'], int(req['amount']),
                    trans_type='charge',
                    description=f"관리자 일괄 승인 ({actor or 'admin'}, {int(req['amount']):,}원)")
                complete_charge_request(req['id'])
                try:
                    conn = get_conn()
                    c = conn.cursor()
                    c.execute("UPDATE charge_requests SET decided_by=? WHERE id=?",
                              (str(actor or ''), req['id']))
                    conn.commit()
                    conn.close()
                except Exception:
                    pass
                log_action(actor, '충전 일괄 승인',
                           f"#{req['id']} {req['username']} {int(req['amount']):,}원 → 잔액 {new_balance:,}P")
            else:
                cancel_charge_request(req['id'])
                log_action(actor, '충전 일괄 거절', f"#{req['id']} {req['username']}")
            ok += 1
        except Exception:
            fail += 1
    return ok, fail


def get_today_summary():
    """오늘 요약 (매출/충전/가입/주문건수) — KST 기준"""
    out = {'revenue': 0, 'orders': 0, 'charged': 0, 'new_users': 0}
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute("SELECT COALESCE(SUM(amount),0) AS t, COUNT(*) AS n FROM orders "
                  "WHERE status IN ('completed','confirmed') "
                  "AND date(created_at,'+9 hours') = date('now','+9 hours') "
                  "AND user_id NOT IN (SELECT user_id FROM admins)")
        r = c.fetchone()
        out['revenue'], out['orders'] = int(r['t'] or 0), int(r['n'] or 0)
        c.execute("SELECT COALESCE(SUM(amount),0) AS t FROM transactions "
                  "WHERE type='charge' AND date(created_at,'+9 hours') = date('now','+9 hours')")
        out['charged'] = int(c.fetchone()['t'] or 0)
        c.execute("SELECT COUNT(*) AS n FROM users WHERE date(created_at,'+9 hours') = date('now','+9 hours')")
        out['new_users'] = int(c.fetchone()['n'] or 0)
        conn.close()
    except Exception:
        pass
    return out


def count_sellable_keys(product_id):
    """판매 가능 재고 수 (사용 안 됨 + 무효 아님) — 쿠키 검사 전이라도 집계"""
    try:
        conn = get_conn()
        c = conn.cursor()
        c.execute(
            "SELECT COUNT(*) AS n FROM keys WHERE product_id = ? "
            "AND IFNULL(used,0) = 0 AND IFNULL(invalid,0) = 0", (int(product_id),))
        row = c.fetchone()
        conn.close()
        return int(row['n']) if row else 0
    except Exception:
        return 0


def purge_dead_keys():
    """사용 완료 / 무효 쿠키만 정리 → (삭제 수, 설명)

    ⚠️ '판매보류'(미사용·무효 아님, 쿠키 재검사 대기) 재고는 절대 삭제하지 않는다.
    """
    conn = get_conn()
    c = conn.cursor()

    # 1) 이미 판매(사용)된 재고
    c.execute("SELECT COUNT(*) AS n FROM keys WHERE used=1")
    used = c.fetchone()['n'] or 0

    # 2) 무효 판정된 미사용 재고
    c.execute("SELECT COUNT(*) AS n FROM keys WHERE IFNULL(invalid,0)=1 AND used=0")
    invalid = c.fetchone()['n'] or 0

    c.execute("DELETE FROM keys WHERE used=1")
    c.execute("DELETE FROM keys WHERE IFNULL(invalid,0)=1 AND used=0")
    conn.commit()

    c.execute('SELECT COUNT(*) AS n FROM keys')
    remain = c.fetchone()['n'] or 0
    conn.close()
    return used + invalid, {'used': used, 'invalid': invalid, 'expired': 0, 'remain': remain}


def get_user_purchase_totals():
    """유저별 누적 결제 금액 {user_id: total}"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT user_id, COALESCE(SUM(amount),0) AS total FROM orders "
              "WHERE status IN ('confirmed','completed') GROUP BY user_id")
    rows = c.fetchall()
    conn.close()
    return {str(r['user_id']): int(r['total']) for r in rows}


# ============ ADMINS ============
def add_admin(user_id, username):
    conn = get_conn()
    c = conn.cursor()
    c.execute('INSERT OR REPLACE INTO admins (user_id, username) VALUES (?, ?)', (user_id, username))
    conn.commit()
    conn.close()

def remove_admin(user_id):
    conn = get_conn()
    c = conn.cursor()
    c.execute('DELETE FROM admins WHERE user_id=?', (user_id,))
    conn.commit()
    conn.close()

def get_admins():
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM admins')
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def is_admin(user_id):
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM admins WHERE user_id=?', (user_id,))
    row = c.fetchone()
    conn.close()
    return row is not None

# ============ TICKETS (INQUIRY SYSTEM) ============
def create_ticket(user_id, username, channel_id):
    """Create a new ticket - only 1 open ticket per user"""
    # Check if user already has an open ticket
    existing = get_open_ticket_by_user(user_id)
    if existing:
        return -1
    
    conn = get_conn()
    c = conn.cursor()
    c.execute('INSERT INTO tickets (user_id, username, channel_id) VALUES (?, ?, ?)',
              (str(user_id), username, str(channel_id)))
    conn.commit()
    tid = c.lastrowid
    conn.close()
    return tid

def get_ticket(tid):
    """Get a ticket by id"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM tickets WHERE id=?', (tid,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_ticket_by_channel(channel_id):
    """Get a ticket by channel id"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM tickets WHERE channel_id=?', (str(channel_id),))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_open_ticket_by_user(user_id):
    """Get open ticket for a user"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM tickets WHERE user_id=? AND status=?', (str(user_id), 'open'))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_open_tickets():
    """Get all open tickets"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM tickets WHERE status=? ORDER BY id', ('open',))
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def close_ticket(tid):
    """Close a ticket"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE tickets SET status=?, closed_at=CURRENT_TIMESTAMP WHERE id=?', ('closed', tid))
    conn.commit()
    conn.close()

# ============ COUPONS (할인 쿠폰) ============
def create_coupon(code, discount_amount, max_uses=0):
    """쿠폰 생성 - 코드 중복 시 -1 반환"""
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute('INSERT INTO coupons (code, discount_amount, max_uses) VALUES (?, ?, ?)',
                  (code.strip().upper(), int(discount_amount), int(max_uses)))
        conn.commit()
        cid = c.lastrowid
    except sqlite3.IntegrityError:
        cid = -1  # 중복 코드
    conn.close()
    return cid

def get_coupons(active_only=False):
    """쿠폰 목록 조회"""
    conn = get_conn()
    c = conn.cursor()
    if active_only:
        c.execute('SELECT * FROM coupons WHERE active=1 ORDER BY id DESC')
    else:
        c.execute('SELECT * FROM coupons ORDER BY id DESC')
    rows = c.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_coupon(cid):
    """쿠폰 단건 조회"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM coupons WHERE id=?', (cid,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None

def get_coupon_by_code(code):
    """코드로 쿠폰 조회 (유효성 검사 포함: 활성화 + 사용횟수)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('SELECT * FROM coupons WHERE code=?', (str(code).strip().upper(),))
    row = c.fetchone()
    conn.close()
    if not row:
        return None
    coupon = dict(row)
    if not coupon['active']:
        return None
    if coupon['max_uses'] > 0 and coupon['used_count'] >= coupon['max_uses']:
        return None
    return coupon

def use_coupon(cid):
    """쿠폰 사용 처리 (사용 횟수 +1)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE coupons SET used_count=used_count+1 WHERE id=?', (cid,))
    conn.commit()
    conn.close()

def delete_coupon(cid):
    """쿠폰 삭제"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('DELETE FROM coupons WHERE id=?', (cid,))
    conn.commit()
    conn.close()

def toggle_coupon(cid):
    """쿠폰 활성화/비활성화 토글"""
    conn = get_conn()
    c = conn.cursor()
    c.execute('UPDATE coupons SET active = CASE WHEN active=1 THEN 0 ELSE 1 END WHERE id=?', (cid,))
    conn.commit()
    conn.close()


# ============ WEB ASSETS (배경 이미지) ============
def set_asset(key, data, mime='image/png'):
    conn = get_conn()
    c = conn.cursor()
    c.execute("INSERT INTO web_assets (key, mime, data, updated_at) VALUES (?,?,?,CURRENT_TIMESTAMP) "
              "ON CONFLICT(key) DO UPDATE SET mime=excluded.mime, data=excluded.data, "
              "updated_at=CURRENT_TIMESTAMP", (str(key), mime, sqlite3.Binary(data)))
    conn.commit()
    conn.close()


def get_asset(key):
    try:
        conn = get_conn()
        row = conn.execute("SELECT mime, data, updated_at FROM web_assets WHERE key=?",
                           (str(key),)).fetchone()
        conn.close()
        if row and row['data']:
            return {'mime': row['mime'] or 'image/png',
                    'data': bytes(row['data']),
                    'updated_at': row['updated_at'] or ''}
    except Exception:
        pass
    return None


def delete_asset(key):
    conn = get_conn()
    conn.execute("DELETE FROM web_assets WHERE key=?", (str(key),))
    conn.commit()
    conn.close()


# ============ 쿠폰 ============
def coupon_create(code, discount_amount=0, discount_type='amount', percent=0,
                  max_uses=0, expires_at='', min_amount=0, per_user=1):
    conn = get_conn()
    c = conn.cursor()
    c.execute("INSERT INTO coupons (code, discount_amount, discount_type, percent, max_uses, "
              "min_amount, per_user, expires_at, active) VALUES (?,?,?,?,?,?,?,?,1)",
              (str(code).strip().upper(), int(discount_amount or 0), discount_type,
               int(percent or 0), int(max_uses or 0), int(min_amount or 0),
               int(per_user or 1), (expires_at or '').strip() or None))
    conn.commit()
    conn.close()


def coupon_list():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM coupons ORDER BY id DESC LIMIT 200").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def coupon_delete(cid):
    conn = get_conn()
    conn.execute("DELETE FROM coupons WHERE id=?", (int(cid),))
    conn.commit()
    conn.close()


def coupon_toggle(cid):
    conn = get_conn()
    conn.execute("UPDATE coupons SET active = CASE WHEN COALESCE(active,1)=1 THEN 0 ELSE 1 END WHERE id=?",
                 (int(cid),))
    conn.commit()
    conn.close()


def coupon_check(code, user_id, amount):
    """(사용가능여부, 할인액, 메시지)"""
    code = str(code or '').strip().upper()
    if not code:
        return False, 0, '코드를 입력해 주세요.'
    conn = get_conn()
    row = conn.execute("SELECT * FROM coupons WHERE UPPER(code)=?", (code,)).fetchone()
    conn.close()
    if not row:
        return False, 0, '존재하지 않는 쿠폰입니다.'
    d = dict(row)
    if not int(d.get('active') or 0):
        return False, 0, '사용 중지된 쿠폰입니다.'
    exp = str(d.get('expires_at') or '').strip()
    if exp:
        try:
            from datetime import datetime as _dt2
            if _dt2.utcnow() > _dt2.strptime(exp[:19], '%Y-%m-%d %H:%M:%S'):
                return False, 0, '기간이 만료된 쿠폰입니다.'
        except Exception:
            pass
    mx = int(d.get('max_uses') or 0)
    if mx and int(d.get('used_count') or 0) >= mx:
        return False, 0, '사용 횟수가 초과된 쿠폰입니다.'
    if int(d.get('min_amount') or 0) and int(amount or 0) < int(d['min_amount']):
        return False, 0, '최소 결제금액(%dP) 이상일 때 사용할 수 있습니다.' % int(d['min_amount'])
    try:
        if int(d.get('per_user') or 1):
            conn = get_conn()
            n = conn.execute("SELECT COUNT(*) FROM transactions WHERE user_id=? AND type='coupon' "
                             "AND description LIKE ?", (str(user_id), '%' + code + '%')).fetchone()[0]
            conn.close()
            if int(n) > 0:
                return False, 0, '이미 사용한 쿠폰입니다.'
    except Exception:
        pass
    if (d.get('discount_type') or 'amount') == 'percent':
        disc = int(round(int(amount or 0) * int(d.get('percent') or 0) / 100))
    else:
        disc = int(d.get('discount_amount') or 0)
    disc = max(0, min(disc, int(amount or 0)))
    return True, disc, ''


def coupon_mark_used(code):
    try:
        conn = get_conn()
        conn.execute("UPDATE coupons SET used_count = COALESCE(used_count,0)+1 WHERE UPPER(code)=?",
                     (str(code).strip().upper(),))
        conn.commit()
        conn.close()
    except Exception:
        pass


# ============ 가입/로그인 IP ============
def ip_signup_count(ip):
    ip = str(ip or '').strip()
    if not ip:
        return 0
    try:
        conn = get_conn()
        n = conn.execute("SELECT COUNT(*) FROM store_accounts WHERE signup_ip=?", (ip,)).fetchone()[0]
        conn.close()
        return int(n or 0)
    except Exception:
        return 0


def record_signup_ip(username, ip):
    try:
        conn = get_conn()
        conn.execute("UPDATE store_accounts SET signup_ip=?, last_ip=? WHERE username=?",
                     (str(ip or ''), str(ip or ''), username))
        conn.commit()
        conn.close()
    except Exception:
        pass


def record_login_ip(username, ip):
    try:
        conn = get_conn()
        conn.execute("UPDATE store_accounts SET last_ip=? WHERE username=?", (str(ip or ''), username))
        conn.commit()
        conn.close()
    except Exception:
        pass


# ============ 후기 요청 DM ============
def pending_review_requests(minutes=45, limit=20):
    try:
        conn = get_conn()
        _since = ''
        try:
            _since = str(get_setting('review_req_since', '') or '').strip()
        except Exception:
            _since = ''
        _sql = ("SELECT d.id, d.user_id, d.order_id, d.product_name, d.created_at FROM deliveries d "
                "WHERE COALESCE(d.review_req_sent,0)=0 "
                "AND datetime(d.created_at, '+%d minutes') <= datetime('now') "
                "AND NOT EXISTS (SELECT 1 FROM store_reviews r WHERE r.user_id=d.user_id "
                "                AND r.product_name=d.product_name) ")
        _args = []
        if _since:
            _sql += "AND d.created_at >= ? "
            _args.append(_since)
        _sql += "ORDER BY d.id ASC LIMIT ?"
        _args.append(int(limit))
        rows = conn.execute(_sql % max(1, int(minutes)), tuple(_args)).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception:
        return []


def mark_review_req_sent(delivery_id):
    try:
        conn = get_conn()
        conn.execute("UPDATE deliveries SET review_req_sent=1 WHERE id=?", (int(delivery_id),))
        conn.commit()
        conn.close()
    except Exception:
        pass

