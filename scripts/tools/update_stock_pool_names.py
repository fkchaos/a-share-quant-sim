#!/usr/bin/env python3
"""Sync stock_pool names and board from Tencent quote API.

Usage:
  python3 scripts/tools/update_stock_pool_names.py           # dry-run, show diff
  python3 scripts/tools/update_stock_pool_names.py --apply   # write to DB

- Names: fetch latest short names from qt.gtimg.cn (batch quote).
  Formatting-only diffs (padding spaces / full-width A) are skipped;
  real renames (incl. ST flags and -U/-W suffixes) are applied.
  Both stock_pool and stock_pool_zz1800 are updated: runtime name
  lookups (core/db.get_stock_name_map) read stock_pool_zz1800 by
  default and stock_pool only for the zz800 pool.
- Board: filled from code prefix (主板/创业板/科创板/北交所/B股),
  stock_pool only (stock_pool_zz1800.board stores the exchange).
"""

import argparse
import sqlite3
import sys
import time
import urllib.request

DB = 'data/quant_stocks.db'
BATCH = 60


def fetch_names(codes):
    """Batch fetch short names via qt.gtimg.cn. Returns {code: name}."""
    out = {}

    def prefix(c):
        return ('sh' if c.startswith(('6', '9')) else 'sz') + c

    for i in range(0, len(codes), BATCH):
        batch = codes[i:i + BATCH]
        url = 'https://qt.gtimg.cn/q=' + ','.join(prefix(c) for c in batch)
        req = urllib.request.Request(url, headers={'Referer': 'https://gu.qq.com/'})
        data = urllib.request.urlopen(req, timeout=15).read().decode('gbk', errors='ignore')
        for line in data.strip().split(';'):
            line = line.strip()
            if not line or '=' not in line:
                continue
            _, val = line.split('=', 1)
            parts = val.strip('"').split('~')
            if len(parts) > 2 and parts[2] and parts[1]:
                out[parts[2]] = parts[1]
        time.sleep(0.15)
    return out


def normalize(name):
    """Strip display padding and normalize full-width A for comparison."""
    return name.replace(' ', '').replace('　', '').replace('Ａ', 'A')


def board_of(code):
    if code.startswith('688'):
        return '科创板'
    if code.startswith('689'):
        return '科创板CDR'
    if code.startswith('30'):
        return '创业板'
    if code.startswith(('60', '601', '603', '605')):
        return '主板'
    if code.startswith(('00', '001', '002', '003')):
        return '主板'
    if code.startswith(('8', '4', '920')):
        return '北交所'
    if code.startswith('9'):
        return 'B股'
    return ''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='write changes to DB')
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    codes = [r[0] for r in conn.execute('SELECT code FROM stock_pool').fetchall()]

    fresh = fetch_names(codes)
    missing = [c for c in codes if c not in fresh]
    print(f'fetched={len(fresh)}/{len(codes)} missing={len(missing)}')
    if missing:
        print('MISSING:', missing[:20])

    # diff each table independently (stock_pool may already be up to date
    # while stock_pool_zz1800 still holds old names, and vice versa)
    renames_by_table = {}
    for table in ('stock_pool', 'stock_pool_zz1800'):
        rows_t = conn.execute(f'SELECT code, name FROM {table}').fetchall()
        renames_by_table[table] = [
            (c, o, normalize(fresh[c])) for c, o in rows_t
            if c in fresh and normalize(fresh[c]) != normalize(o)]

    old_board = {r[0]: r[1] for r in
                 conn.execute('SELECT code, board FROM stock_pool').fetchall()}
    board_fix = [(c, old_board[c], board_of(c)) for c in codes
                 if c in fresh and old_board.get(c) != board_of(c)]

    print('renames: ' + ', '.join(f'{t}={len(v)}' for t, v in renames_by_table.items())
          + f' board_fills={len(board_fix)}')
    for c, o, n in renames_by_table['stock_pool']:
        print(f'  RENAME {c}: {o!r} -> {n!r}')

    if not args.apply:
        print('dry-run only, use --apply to write')
        conn.close()
        return

    updated = 0
    for table, renames in renames_by_table.items():
        for c, _, n in renames:
            conn.execute(f'UPDATE {table} SET name=? WHERE code=?', (n, c))
            updated += 1
    for c, _, b in board_fix:
        conn.execute('UPDATE stock_pool SET board=? WHERE code=?', (b, c))
    conn.commit()

    # verify every rename landed in every table
    bad = [(t, c) for t, renames in renames_by_table.items()
           for c, _, n in renames
           if conn.execute(f'SELECT name FROM {t} WHERE code=?', (c,)).fetchone()[0] != n]
    empty_board = conn.execute("SELECT COUNT(*) FROM stock_pool WHERE board='' OR board IS NULL").fetchone()[0]
    print(f'applied: updated={updated} verify_bad={len(bad)} empty_board={empty_board}')
    conn.close()


if __name__ == '__main__':
    sys.exit(main())
