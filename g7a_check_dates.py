"""G7a bước 1: kiểm tra CHỈ ĐỌC ngày dự báo E02/E10 theo từng mã. Chỉ chạy trên DB có chữ 'test'."""
import os
import sys

from stocktrain_e02 import config

db = os.getenv('DB_NAME', 'klcn284')
if 'test' not in db.lower():
    sys.exit('Từ chối: DB_NAME phải chứa "test" (hiện: %s)' % db)

E02 = '''SELECT c.ky_hieu, d.ngay_du_doan::text, count(DISTINCT m2.model_name)
         FROM du_doan d JOIN co_phieu c ON c.ma_co_phieu=d.ma_co_phieu
         JOIN stocktrain_prediction_meta m2 ON m2.ma_du_doan=d.ma_du_doan
         WHERE c.ky_hieu=ANY(%s) GROUP BY 1,2 ORDER BY 1,2 DESC'''
E10 = '''SELECT c.ky_hieu, d.ngay_du_lieu::text
         FROM public.du_doan_bien_dong d JOIN public.co_phieu c ON c.ma_co_phieu=d.ma_co_phieu
         WHERE c.ky_hieu=ANY(%s) GROUP BY 1,2 ORDER BY 1,2 DESC'''
TYPE = '''SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a
          WHERE a.attrelid='public.du_doan'::regclass AND a.attname='ngay_du_doan' '''

conn = config.connection()
try:
    conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
    with conn.cursor() as cur:
        print('DB:', db)
        cur.execute(TYPE)
        print('kiểu du_doan.ngay_du_doan:', cur.fetchone()[0])
        cur.execute(E02, (list(config.SYMBOLS),))
        e02 = {}
        for sym, day, n in cur.fetchall():
            e02.setdefault(sym, {})[day] = n
        cur.execute(E10, (list(config.SYMBOLS),))
        e10 = {}
        for sym, day in cur.fetchall():
            e10.setdefault(sym, []).append(day)
    for sym in config.SYMBOLS:
        common = sorted(set(e02.get(sym, {})) & set(e10.get(sym, [])), reverse=True)
        print('%s | E02 %s | E10 %s | CHUNG %s' % (
            sym, dict(list(e02.get(sym, {}).items())[:4]), e10.get(sym, [])[:4], common[:3] or 'KHÔNG CÓ'))
finally:
    conn.rollback()
    conn.close()
