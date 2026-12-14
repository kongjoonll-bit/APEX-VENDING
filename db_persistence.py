"""DB 영속성 v2 — Render 무료 플랜 디스크 초기화 완전 대응

Render 무료 플랜은 재배포/슬립 복귀 때 파일시스템이 git 스냅샷으로 되돌아간다.
이 모듈은 디스코드 채널을 저장소로 사용해 DB 를 자동 백업하고,
부팅 시 **로컬보다 데이터가 많은 백업**이 있으면 자동으로 되살린다.

동작
- start_backup_loop() : 주기적으로 DB 변경(mtime/size/건수)을 감지해 압축 업로드, 최근 N개 보관
- restore()           : 로컬 DB 보다 "데이터가 많은" 백업만 복원 (역덮어쓰기 방지)
                        로컬 DB 가 아예 없으면 최신 백업으로 부트스트랩
- status()            : 대시보드 표시용 상태 정보

환경변수 (Render Environment)
- DISCORD_TOKEN          : 봇 토큰 (파일 업로드/조회 권한 필요) — 필수
- DB_BACKUP_CHANNEL_ID   : 백업 채널 ID (없으면 settings.admin_channel_id 사용)
- DB_BACKUP_AUTO         : 1=자동 백업 (기본 1) / 0=수동만
- DB_BACKUP_INTERVAL_SEC : 백업 감지 주기 초 (기본 60)
- DB_BACKUP_KEEP         : 채널에 보관할 백업 개수 (기본 5)
- DB_RESTORE_ON_START    : 1=부팅 시 자동 복원 (기본 1) / 0=비활성
"""

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time

import requests

API = 'https://discord.com/api/v10'
FILE_PREFIX = 'apex-vending-db'
DEFAULT_INTERVAL = 900
DEFAULT_KEEP = 5
MAX_CANDIDATES = 12          # 복원 시도할 최대 백업 수
HTTP_TIMEOUT = 20

# 백업/복원 상태 (대시보드 노출)
_state = {
    'last_backup_at': 0.0,
    'last_backup_msg': '',
    'last_backup_size': 0,
    'last_backup_orders': 0,
    'last_restore_at': 0.0,
    'last_restore_msg': '',
    'last_restore_from': '',
    'last_error': '',
    'backups_uploaded': 0,
    'loop_running': False,
    'restore_pending': False,      # 복원이 아직 안 됐거나 실패 → 재시도 대상
    'restore_attempts': 0,
    'remote_best_orders': 0,       # 채널에서 확인된 가장 최신 백업의 주문 수
    'skipped_uploads': 0,          # 복원 대기 중이라 건너뛴 업로드 수
}
_sig = None
_lock = threading.Lock()


# ============================== 공용 유틸 ==============================

def _env(name, default=''):
    return (os.environ.get(name) or default).strip()


def _env_int(name, default):
    try:
        return int(_env(name) or default)
    except Exception:
        return default


def _token():
    return _env('DISCORD_TOKEN')


def _channel_id():
    cid = _env('DB_BACKUP_CHANNEL_ID')
    if cid:
        return cid
    try:
        import database as _db
        return str(_db.DEFAULT_SETTINGS.get('admin_channel_id', '') or '')
    except Exception:
        return ''


def role():
    """이 인스턴스의 DB 백업 역할.
    - primary : 백업/복원 수행 (Render 운영 서버)
    - standby : 잠금 대기 (같은 채널에 다른 primary 가 살아있을 때)
    - off     : 백업/복원 안 함 (로컬 개발/미리보기)
    자동 판별: Render 환경이면 primary, 그 외(내 PC)는 off.
    """
    r = _env('DB_INSTANCE_ROLE').lower()
    if r in ('primary', 'on', '1', 'yes', 'true'):
        return 'primary'
    if r in ('off', 'none', '0', 'no', 'false', 'disable', 'disabled'):
        return 'off'
    if r in ('standby', 'mirror', 'secondary', '2'):
        return 'standby'
    if _env('RENDER') or _env('RENDER_SERVICE_ID'):
        return 'primary'
    return 'off'


def enabled():
    flag = _env('DB_BACKUP_ENABLED', '1').lower()
    if flag in ('0', 'false', 'no', 'off'):
        return False
    if role() == 'off':
        return False
    return bool(_token() and _channel_id())


# ── 인스턴스 잠금 (같은 채널에 두 인스턴스가 동시에 쓰지 못하게) ──
OWNER_PREFIX = 'APEX-DB-OWNER'
_own = {'ok': False, 'checked_at': 0.0, 'msg_id': '', 'owner': ''}


def _instance_id():
    iid = _env('DB_INSTANCE_ID')
    if iid:
        return iid[:64]
    try:
        import socket
        host = socket.gethostname()
    except Exception:
        host = 'host'
    return ('%s-%d' % (host[:20], os.getpid()))[:64]


def _iso_to_epoch(iso):
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp()
    except Exception:
        return time.time()


def _acquire_owner(channel, force=False):
    """채널의 APEX-DB-OWNER 메시지로 '한 번에 한 인스턴스만' 백업/복원하게 한다.
    다른 인스턴스가 DB_OWNER_TTL(기본 180초) 안에 활동했으면 False."""
    now = time.time()
    if not force and _own['checked_at'] and now - _own['checked_at'] < 45:
        return _own['ok']
    _own['checked_at'] = now
    iid = _instance_id()
    ttl = max(60, _env_int('DB_OWNER_TTL', 180))
    try:
        r = _request('GET', f'{API}/channels/{channel}/messages',
                     headers=_headers(), params={'limit': 30})
        msgs = r.json() if r.status_code == 200 else []
    except Exception as e:
        print('[DB-BACKUP] OWNER 조회 실패 → 진행: %s' % e)
        _own['ok'] = True
        return True

    owner_msg = None
    for m in (msgs or []):
        if str(m.get('content') or '').startswith(OWNER_PREFIX):
            owner_msg = m
            break

    if owner_msg is not None:
        content = str(owner_msg.get('content') or '')
        other = content.split('|', 1)[1].strip() if '|' in content else ''
        age = now - _iso_to_epoch(owner_msg.get('timestamp'))
        if other == iid:
            try:   # 내 잠금 갱신 (하트비트)
                _request('PATCH',
                         '%s/channels/%s/messages/%s'
                         % (API, channel, owner_msg.get('id')),
                         headers=_headers(),
                         data={'payload_json': json.dumps(
                             {'content': '%s|%s' % (OWNER_PREFIX, iid)})})
            except Exception:
                pass
            _own.update({'ok': True, 'msg_id': str(owner_msg.get('id')), 'owner': iid})
            return True
        if age < ttl:
            _own.update({'ok': False, 'msg_id': str(owner_msg.get('id')), 'owner': other})
            _state['last_error'] = '다른 인스턴스가 운영 중 (%s)' % other
            return False

    # 잠금 획득
    try:
        r = _request('POST', f'{API}/channels/{channel}/messages',
                     headers=_headers(),
                     data={'payload_json': json.dumps(
                         {'content': '%s|%s' % (OWNER_PREFIX, iid)})})
        mid = ''
        if r.status_code in (200, 201):
            try:
                mid = str((r.json() or {}).get('id') or '')
            except Exception:
                mid = ''
        _own.update({'ok': True, 'msg_id': mid, 'owner': iid})
        return True
    except Exception as e:
        print('[DB-BACKUP] OWNER 등록 실패 → 진행: %s' % e)
        _own['ok'] = True
        return True


def _headers():
    return {'Authorization': f'Bot {_token()}'}


# 전역(봇 토큰 단위) 레이트리밋 백오프 — 429가 오면 모든 Discord 호출을 잠시 멈춘다
_RL = {'until': 0.0, 'hits': 0}


def _rl_wait():
    left = float(_RL['until']) - time.time()
    return max(0.0, left)


def _request(method, url, **kwargs):
    """Discord API 호출 — 429 시 retry_after 만큼 대기 후 최대 3회 재시도"""
    kwargs.setdefault('timeout', HTTP_TIMEOUT)
    r = None
    for attempt in range(3):
        left = _rl_wait()
        if left > 0:
            time.sleep(min(left, 120))
        try:
            r = requests.request(method, url, **kwargs)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code != 429:
            return r
        # 429 → 백오프
        try:
            wait = float((r.json() or {}).get('retry_after', 0) or 0)
        except Exception:
            wait = 0.0
        if wait <= 0:
            try:
                wait = float(r.headers.get('Retry-After') or 0)
            except Exception:
                wait = 0.0
        if wait <= 0:
            wait = 5.0 * (attempt + 1)
        wait = min(max(wait, 1.0), 60.0)
        _RL['until'] = max(_RL['until'], time.time() + wait)
        _RL['hits'] += 1
        print('[DB-BACKUP] 429 감지 → %.1f초 후 재시도 (%d/3)' % (wait, attempt + 1))
        time.sleep(wait)
    return r


# ============================== DB 검사 ==============================

def _ro_connect(path):
    uri = 'file:' + os.path.abspath(path).replace('\\', '/') + '?mode=ro'
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _count(conn, table):
    try:
        return int(conn.execute('SELECT COUNT(*) FROM "%s"' % table).fetchone()[0])
    except Exception:
        return 0


# 주기적으로 계속 바뀌는 설정 (백업 트리거에서 제외)
VOLATILE_SETTINGS = ('bot_heartbeat', 'last_tree_sync', 'cookie_last_check_at')

# 백업 판단에 사용하는 "의미 있는" 테이블
SIGNATURE_TABLES = ('orders', 'deliveries', 'transactions', 'users',
                    'charge_requests', 'stock_requests', 'store_reviews',
                    'store_accounts', 'keys')


def _data_signature(db_path):
    """실제 데이터 변경 감지용 지문.
    heartbeat/tree_sync 같은 주기적 설정 변경은 무시한다."""
    if not os.path.exists(db_path) or os.path.getsize(db_path) < 1024:
        return None
    try:
        conn = _ro_connect(db_path)
        try:
            counts = tuple(_count(conn, t) for t in SIGNATURE_TABLES)
            try:
                bal = int(conn.execute(
                    'SELECT COALESCE(SUM(balance),0) FROM users').fetchone()[0])
            except Exception:
                bal = 0
            try:
                h = hashlib.md5()
                for key, val in conn.execute(
                        'SELECT key, value FROM settings ORDER BY key').fetchall():
                    if key in VOLATILE_SETTINGS:
                        continue
                    h.update(('%s=%s;' % (key, val)).encode('utf-8', 'ignore'))
                settings_digest = h.hexdigest()
            except Exception:
                settings_digest = ''
        finally:
            conn.close()
        return counts + (bal, settings_digest)
    except Exception:
        return None


def score(db_path):
    """데이터량 지표 (클수록 최신). DB 가 없거나 손상되면 None"""
    if not os.path.exists(db_path) or os.path.getsize(db_path) < 1024:
        return None
    try:
        conn = _ro_connect(db_path)
        try:
            s = (
                _count(conn, 'orders'),
                _count(conn, 'deliveries'),
                _count(conn, 'transactions'),
                _count(conn, 'users'),
            )
        finally:
            conn.close()
        if s == (0, 0, 0, 0):
            return None
        return s
    except Exception:
        return None


def describe(db_path):
    """{path, exists, size, orders, deliveries, transactions, users} 요약"""
    info = {'path': db_path, 'exists': os.path.exists(db_path), 'size': 0,
            'orders': 0, 'deliveries': 0, 'transactions': 0, 'users': 0}
    if info['exists']:
        info['size'] = os.path.getsize(db_path)
    s = score(db_path)
    if s:
        info['orders'], info['deliveries'], info['transactions'], info['users'] = s
    return info


def _verify_bytes(data):
    """내려받은 바이트가 정상 SQLite 인지 확인하고 score 반환 (실패 시 None)"""
    if not data or len(data) < 1024:
        return None
    if b'SQLite format 3' not in data[:100]:
        return None
    base = os.path.dirname(os.path.abspath(__file__))
    tmp = os.path.join(base, 'data', '.verify-%d-%d.db' % (os.getpid(), int(time.time() * 1000)))
    try:
        os.makedirs(os.path.dirname(tmp), exist_ok=True)
        with open(tmp, 'wb') as f:
            f.write(data)
        conn = _ro_connect(tmp)
        try:
            row = conn.execute('PRAGMA quick_check').fetchone()
            if not row or str(row[0]).lower() != 'ok':
                print('[DB-BACKUP] 백업 무결성 검사 실패')
                return None
        finally:
            conn.close()
        return score(tmp)
    except Exception:
        return None
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


def _snapshot_bytes(db_path):
    """실행 중인 SQLite 를 안전하게 백업 (sqlite backup API)"""
    tmp_path = db_path + '.snap'
    src = sqlite3.connect(db_path, timeout=15)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    try:
        with open(tmp_path, 'rb') as f:
            data = f.read()
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
    return data


# ============================== 백업 ==============================

def _parse_orders(filename):
    """파일명 apex-vending-db-o356-u79-....db.gz → 356"""
    try:
        part = str(filename).split('-o', 1)[1]
        return int(part.split('-', 1)[0])
    except Exception:
        return 0


def _collect(msgs):
    found = []
    for m in msgs or []:
        for a in (m.get('attachments') or []):
            if str(a.get('filename', '')).startswith(FILE_PREFIX):
                found.append({
                    'msg_id': m.get('id'),
                    'url': a.get('url'),
                    'filename': a.get('filename'),
                    'size': a.get('size') or 0,
                    'ts': m.get('timestamp') or '',
                    'orders': _parse_orders(a.get('filename')),
                })
                break
    return found


def _find_backups(channel_id, limit=100):
    """채널에서 DB 백업 첨부 메시지 목록 (최신순).
    고정(pin)된 백업을 먼저 보고, 없으면 최근 메시지를 본다."""
    found = []
    try:
        r = _request('GET', f'{API}/channels/{channel_id}/pins',
                     headers=_headers())
        if r.status_code == 200:
            found = _collect(r.json())
    except Exception:
        pass
    if found:
        return found
    try:
        r = _request('GET', f'{API}/channels/{channel_id}/messages',
                     headers=_headers(), params={'limit': limit})
        if r.status_code != 200:
            _state['last_error'] = '조회 실패 HTTP %s' % r.status_code
            return []
        return _collect(r.json())
    except Exception as e:
        _state['last_error'] = '목록 조회 오류: %s' % e
        print('[DB-BACKUP] 목록 조회 실패: %s' % e)
        return []


def backup_once(db_path, force=True, reason=''):
    """DB 스냅샷을 압축해 채널에 업로드하고 오래된 백업은 삭제.
    force=False 이면 변경이 없을 때 건너뛴다."""
    global _sig
    if not enabled():
        print('[DB-BACKUP] 백업 건너뜀 (역할 off 또는 DISCORD_TOKEN/채널 미설정)')
        return False
    channel = _channel_id()
    if not _acquire_owner(channel):
        print('[DB-BACKUP] 다른 인스턴스가 운영 중 → 이 인스턴스는 업로드 보류')
        _state['skipped_uploads'] += 1
        return False
    if not os.path.exists(db_path):
        print('[DB-BACKUP] 백업할 DB 가 없습니다')
        return False
    s = score(db_path)
    sig = _data_signature(db_path)
    # 복원이 아직 안 끝났으면(원격이 더 최신) 낡은 DB 를 새 백업으로 올리지 않는다.
    if _state['restore_pending'] and not force:
        _state['skipped_uploads'] += 1
        print('[DB-BACKUP] 복원 대기 중 → 업로드 보류 (최신 데이터 덮어쓰기 방지)')
        return False
    if not force and sig is not None:
        # 1) 의미 있는 데이터가 그대로면 업로드하지 않음 (heartbeat 등 잡음 무시)
        if _state['last_backup_at'] and sig == _sig:
            return True
        # 2) 최소 간격 보호 (디스코드 레이트리밋/대역폭)
        gap = time.time() - float(_state['last_backup_at'] or 0)
        min_gap = max(300, _env_int('DB_BACKUP_MIN_INTERVAL_SEC', 600))
        if _state['last_backup_at'] and gap < min_gap:
            return False

    if _rl_wait() > 0:
        print('[DB-BACKUP] 레이트리밋 백오프 중(%.0f초) → 업로드 스킵' % _rl_wait())
        return False
    _last_try = float(_state.get('last_try_at') or 0)
    if _last_try and (time.time() - _last_try) < 300:
        return False

    channel = _channel_id()
    stamp = time.strftime('%Y%m%d-%H%M%S')
    orders = s[0] if s else 0
    users = s[3] if s else 0
    filename = '%s-o%d-u%d-%s.db.gz' % (FILE_PREFIX, orders, users, stamp)
    try:
        raw = _snapshot_bytes(db_path)
        data = gzip.compress(raw, 6)
        text = ('DB 백업 `%s` · 주문 %d · 유저 %d · %dKB → %dKB'
                % (stamp, orders, users, len(raw) // 1024, len(data) // 1024))
        if reason:
            text += ' · ' + reason
        r = _request('POST', f'{API}/channels/{channel}/messages',
                     headers=_headers(),
                     data={'payload_json': json.dumps({'content': text})},
                     files={'files[0]': (filename, data, 'application/gzip')})
        _state['last_try_at'] = time.time()
        if r.status_code not in (200, 201):
            _state['last_error'] = '업로드 실패 HTTP %s: %s' % (r.status_code, r.text[:160])
            print('[DB-BACKUP] 업로드 실패 %s: %s' % (r.status_code, r.text[:200]))
            return False
        try:
            _state['last_backup_msg'] = str((r.json() or {}).get('id') or '')
        except Exception:
            _state['last_backup_msg'] = ''
        _state['last_backup_at'] = time.time()
        _state['last_backup_size'] = len(data)
        _state['last_backup_orders'] = orders
        _state['last_error'] = ''
        _state['backups_uploaded'] += 1
        _sig = sig
        print('[DB-BACKUP] 백업 완료 (주문 %d, %d bytes)' % (orders, len(data)))

        # 최신 백업을 고정(pin) → 채널에 잡담이 쌓여도 복원 시 바로 찾힌다
        if _state['last_backup_msg']:
            try:
                _request('PUT', '%s/channels/%s/pins/%s'
                         % (API, channel, _state['last_backup_msg']),
                         headers=_headers())
            except Exception:
                pass

        # 오래된 백업 정리 (단, 이번 백업보다 데이터가 많은 백업은 보존)
        keep = max(1, _env_int('DB_BACKUP_KEEP', DEFAULT_KEEP))
        for i, item in enumerate(_find_backups(channel)):
            if i < keep:
                continue
            if item.get('orders', 0) > orders:
                print('[DB-BACKUP] 보존: 더 최신 데이터 백업 %s' % item['filename'])
                continue
            try:
                _request('DELETE', '%s/channels/%s/messages/%s'
                         % (API, channel, item['msg_id']), headers=_headers())
            except Exception:
                pass
        return True
    except Exception as e:
        _state['last_error'] = '백업 오류: %s' % e
        print('[DB-BACKUP] 백업 실패: %s' % e)
        return False


# ============================== 복원 ==============================

def _local_backup_copy(db_path, tag='pre-restore'):
    """복원 직전 로컬 DB 를 data/backups 에 보관"""
    try:
        folder = os.path.join(os.path.dirname(os.path.abspath(db_path)), 'backups')
        os.makedirs(folder, exist_ok=True)
        dst = os.path.join(folder, '%s-%s.db' % (tag, time.strftime('%Y%m%d-%H%M%S')))
        shutil.copy2(db_path, dst)
        return dst
    except Exception as e:
        print('[DB-BACKUP] 로컬 백업 실패: %s' % e)
        return ''


def _apply_bytes(db_path, data):
    """검증된 바이트를 로컬 DB 로 원자적 교체"""
    tmp = db_path + '.incoming'
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    with open(tmp, 'wb') as f:
        f.write(data)
    for suffix in ('-wal', '-shm'):
        try:
            os.remove(db_path + suffix)
        except Exception:
            pass
    os.replace(tmp, db_path)


def restore(db_path, force=False):
    """백업 채널에서 복원.
    - 로컬 DB 가 없으면 → 최신 정상 백업으로 복원
    - 로컬 DB 가 있으면 → '데이터가 더 많은' 백업일 때만 복원 (역덮어쓰기 방지)
    - force=True → 조건 무시하고 최신 정상 백업으로 교체
    복원 성공 시 True"""
    if not enabled():
        print('[DB-BACKUP] 복원 건너뜀 (역할 off 또는 DISCORD_TOKEN/채널 미설정)')
        return False
    _ch = _channel_id()
    if not _acquire_owner(_ch):
        # 다른 인스턴스가 운영 중 → 이 인스턴스는 DB 를 건드리지 않고 대기
        _state['restore_pending'] = True
        print('[DB-BACKUP] 다른 인스턴스가 운영 중 → 복원 대기(재시도 예정)')
        return False
    if not _lock.acquire(blocking=False):
        print('[DB-BACKUP] 이미 백업/복원 작업 중 — 건너뜀')
        return False
    try:
        _state['restore_attempts'] += 1
        local_score = score(db_path)
        local_desc = describe(db_path)
        channel = _channel_id()
        _state['last_error'] = ''          # 조회 실패 여부를 구분하기 위해 초기화
        candidates = _find_backups(channel)[:MAX_CANDIDATES]
        if not candidates:
            # 조회 자체가 실패했는지 구분: 에러가 있으면 재시도 대상
            if _state.get('last_error'):
                _state['restore_pending'] = True
                print('[DB-BACKUP] 백업 조회 실패 → 재시도 예약 (%s)' % _state['last_error'])
            else:
                _state['restore_pending'] = False
                print('[DB-BACKUP] 복원할 백업이 없습니다 (첫 배포)')
            return False

        best = None
        failures = 0
        evaluated = 0
        for item in candidates:
            try:
                r = _request('GET', item['url'])
                if r.status_code != 200 or not r.content:
                    failures += 1
                    continue
                raw = r.content
                if item['filename'].endswith('.gz') or raw[:2] == b'\x1f\x8b':
                    try:
                        raw = gzip.decompress(raw)
                    except Exception:
                        failures += 1
                        continue
                remote_score = _verify_bytes(raw)
                if remote_score is None:
                    print('[DB-BACKUP] 손상된 백업 건너뜀 (%s)' % item['filename'])
                    failures += 1
                    continue
                evaluated += 1
                if remote_score[0] > (_state['remote_best_orders'] or 0):
                    _state['remote_best_orders'] = remote_score[0]
                if force or local_score is None or remote_score > local_score:
                    best = (item, raw, remote_score)
                # 최신 백업이 로컬보다 적으면 더 볼 필요 없음
                break
            except Exception as e:
                failures += 1
                _state['last_error'] = '복원 시도 오류: %s' % e
                print('[DB-BACKUP] 복원 시도 실패: %s' % e)
                if failures >= 3:
                    break

        if not best:
            if evaluated == 0:
                # 한 개도 검증하지 못함 → 네트워크/레이트리밋 문제일 수 있으니 재시도
                _state['restore_pending'] = True
                print('[DB-BACKUP] 백업 검증 실패(%d회) → 재시도 예약' % failures)
            else:
                _state['restore_pending'] = False
                print('[DB-BACKUP] 복원 불필요 (로컬 주문 %d ≥ 백업 %d)'
                      % (local_desc['orders'], _state['remote_best_orders']))
            return False

        item, raw, remote_score = best
        if os.path.exists(db_path):
            _local_backup_copy(db_path)
        _apply_bytes(db_path, raw)

        # 복원 결과 실제 검증 (적용된 파일을 다시 읽어 확인)
        applied = score(db_path)
        if applied != remote_score:
            _state['restore_pending'] = True
            _state['last_error'] = '복원 후 검증 불일치: %s != %s' % (applied, remote_score)
            print('[DB-BACKUP] 복원 검증 실패 → 재시도 예약 (%s)' % _state['last_error'])
            return False

        _state['restore_pending'] = False
        _state['remote_best_orders'] = remote_score[0]
        _state['last_restore_at'] = time.time()
        _state['last_restore_msg'] = str(item['msg_id'])
        _state['last_restore_from'] = item['filename']
        _state['last_error'] = ''
        print('[DB-BACKUP] 복원 완료 ← %s (주문 %d · 배송 %d · 유저 %d) [검증 OK]'
              % (item['filename'], remote_score[0], remote_score[1], remote_score[3]))
        return True
    except Exception as e:
        _state['last_error'] = '복원 오류: %s' % e
        _state['restore_pending'] = True
        print('[DB-BACKUP] 복원 실패 → 재시도 예약: %s' % e)
        return False
    finally:
        _lock.release()


def restore_if_newer(db_path):
    """부팅 시 호출 — 로컬보다 최신 백업이 있으면 복원 (DB_RESTORE_ON_START=0 이면 생략)"""
    if _env('DB_RESTORE_ON_START', '1').lower() in ('0', 'false', 'no', 'off'):
        print('[DB-BACKUP] 시작 복원 비활성 (DB_RESTORE_ON_START=0)')
        return False
    return restore(db_path, force=False)


def start_restore_retry_loop(db_path, on_restored=None, interval=60, max_attempts=30):
    """복원이 실패/보류 상태면 주기적으로 재시도.
    (Render 무료 콜드스타트에서 디스코드 응답이 느리거나 429여도 결국 복구된다)"""
    if _env('DB_RESTORE_RETRY', '1').lower() in ('0', 'false', 'no', 'off'):
        return None

    def _loop():
        time.sleep(10)
        tries = 0
        while tries < max_attempts:
            if not _state['restore_pending']:
                return
            tries += 1
            print('[DB-BACKUP] 복원 재시도 %d/%d' % (tries, max_attempts))
            try:
                if restore(db_path, force=False):
                    print('[DB-BACKUP] 재시도 복원 성공 — 최신 데이터 복구 완료')
                    if on_restored:
                        try:
                            on_restored()
                        except Exception as e:
                            print('[DB-BACKUP] 복원 후 초기화 오류: %s' % e)
                    return
            except Exception as e:
                print('[DB-BACKUP] 재시도 오류: %s' % e)
            time.sleep(max(15, interval))
        if _state['restore_pending']:
            print('[DB-BACKUP] 복원 재시도 한도 도달 (수동: 대시보드 "백업에서 복원")')

    t = threading.Thread(target=_loop, daemon=True, name='db-restore-retry')
    t.start()
    return t


# ============================== 자동 루프 ==============================

def start_backup_loop(db_path):
    """자동 백업 루프. DB_BACKUP_AUTO=0 이면 수동 백업만."""
    global _sig
    flag = _env('DB_BACKUP_AUTO', '1').lower()
    if flag in ('0', 'false', 'no', 'off'):
        print('[DB-BACKUP] 자동 백업 꺼짐 (수동: 대시보드 "DB 백업" 버튼)')
        return None
    if not enabled():
        print('[DB-BACKUP] 자동 백업 비활성 (역할=%s, 토큰/채널 설정 확인)' % role())
        return None
    interval = max(300, _env_int('DB_BACKUP_INTERVAL_SEC', DEFAULT_INTERVAL))

    def _loop():
        _state['loop_running'] = True
        time.sleep(5)
        while True:
            try:
                if os.path.exists(db_path):
                    sig = _data_signature(db_path)
                    if sig is not None and sig != _sig:
                        # 마지막 백업 이후 '의미 있는' 데이터가 바뀐 경우에만 업로드
                        # (heartbeat/트리동기화 같은 주기 변경은 여기서 걸러진다)
                        backup_once(db_path, force=False, reason='auto')
            except Exception as e:
                _state['last_error'] = '루프 오류: %s' % e
                print('[DB-BACKUP] 루프 오류: %s' % e)
            time.sleep(interval)

    t = threading.Thread(target=_loop, daemon=True, name='db-backup')
    t.start()
    print('[DB-BACKUP] 자동 백업 루프 시작 (%d초 주기)' % interval)
    return t


def status(db_path=None):
    """대시보드 표시용 상태"""
    info = dict(_state)
    info['enabled'] = enabled()
    info['role'] = role()
    info['instance_id'] = _instance_id()
    info['owner'] = _own.get('owner', '')
    info['channel'] = _channel_id()
    info['interval'] = _env_int('DB_BACKUP_INTERVAL_SEC', DEFAULT_INTERVAL)
    info['min_interval'] = max(30, _env_int('DB_BACKUP_MIN_INTERVAL_SEC', 120))
    info['keep'] = _env_int('DB_BACKUP_KEEP', DEFAULT_KEEP)
    info['restore_on_start'] = _env('DB_RESTORE_ON_START', '1').lower() not in (
        '0', 'false', 'no', 'off')
    if db_path:
        info['local'] = describe(db_path)
    return info
