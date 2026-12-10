"""HOT 상품 수동 지정 도구 (DB 컬럼 자동 생성)

사용법:
  python set_hot.py list                # 전체 상품 + HOT 상태
  python set_hot.py on  <product_id>    # HOT 지정
  python set_hot.py off <product_id>    # HOT 해제
  python set_hot.py clear               # 모든 HOT 해제
"""
import sqlite3
import sys
import os

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'vending.db')


def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def ensure_column(c):
    cols = [r[1] for r in c.execute('PRAGMA table_info(products)')]
    if not cols:
        print('products 테이블 없음')
        return False
    if 'hot' not in cols:
        c.execute('ALTER TABLE products ADD COLUMN hot INTEGER DEFAULT 0')
        c.commit()
        print('컬럼 추가: products.hot')
    else:
        print('컬럼 확인: products.hot 존재')
    return True


def main():
    if not os.path.exists(DB):
        print('DB 없음:', DB)
        return 1
    c = conn()
    if not ensure_column(c):
        return 1

    args = sys.argv[1:]
    cmd = args[0] if args else 'list'

    if cmd == 'list':
        rows = c.execute(
            'SELECT id, name, price, stock, COALESCE(hot,0) AS hot '
            'FROM products ORDER BY COALESCE(hot,0) DESC, id ASC').fetchall()
        print(f'{"ID":>5}  {"HOT":<4} {"가격":>9} {"재고":>5}  이름')
        for r in rows:
            mark = 'HOT' if r['hot'] else '-'
            print(f'{r["id"]:>5}  {mark:<4} {r["price"] or 0:>9,} {r["stock"] or 0:>5}  {r["name"]}')
        hot_n = sum(1 for r in rows if r['hot'])
        print(f'\n총 {len(rows)}개 · HOT {hot_n}개')
        return 0

    if cmd == 'clear':
        c.execute('UPDATE products SET hot = 0')
        c.commit()
        print('모든 HOT 해제 완료')
        return 0

    if cmd in ('on', 'off') and len(args) >= 2:
        try:
            pid = int(args[1])
        except ValueError:
            print('상품 ID는 숫자여야 합니다')
            return 1
        row = c.execute('SELECT id, name FROM products WHERE id = ?', (pid,)).fetchone()
        if not row:
            print('상품 없음:', pid)
            return 1
        val = 1 if cmd == 'on' else 0
        c.execute('UPDATE products SET hot = ? WHERE id = ?', (val, pid))
        c.commit()
        print(f'[{row["id"]}] {row["name"]} → HOT {"지정" if val else "해제"}')
        return 0

    print(__doc__)
    return 1


if __name__ == '__main__':
    sys.exit(main())
