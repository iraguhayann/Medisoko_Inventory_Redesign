"""Small integration test for Medisoko's API and inventory lifecycle."""
import json
import os
import sqlite3
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server
import seed


def request(base, method, path, token=None, body=None, expected=200):
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = Request(base + path, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=4) as response:
            status, raw = response.status, response.read()
    except HTTPError as exc:
        status, raw = exc.code, exc.read()
    payload = json.loads(raw.decode() or '{}')
    assert status == expected, f'{method} {path}: expected {expected}, got {status}: {payload}'
    return payload



def test_legacy_migration():
    """A pre-inventory database should gain columns without losing price rows."""
    with tempfile.TemporaryDirectory(prefix='medisoko-legacy-') as folder:
        old_path = os.path.join(folder, 'legacy.db')
        db = sqlite3.connect(old_path)
        db.executescript("""
            CREATE TABLE products(id TEXT PRIMARY KEY, name TEXT, strength TEXT, form TEXT, pack TEXT, base_price INTEGER);
            CREATE TABLE price_lists(wholesaler_id INTEGER, product_id TEXT, price INTEGER, in_stock INTEGER NOT NULL DEFAULT 1,
              PRIMARY KEY(wholesaler_id, product_id));
            CREATE TABLE request_items(id INTEGER PRIMARY KEY, request_id INTEGER NOT NULL, product_id TEXT,
              name TEXT NOT NULL, detail TEXT, qty INTEGER NOT NULL CHECK(qty>0));
            CREATE TABLE requests(id INTEGER PRIMARY KEY, pharmacy_id INTEGER NOT NULL, created_at INTEGER NOT NULL,
              needed_by TEXT, note TEXT, cancelled INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE request_wholesalers(request_id INTEGER, wholesaler_id INTEGER, declined INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY(request_id, wholesaler_id));
            INSERT INTO products VALUES('paracetamol-500','Paracetamol','500 mg','Tablet','Box of 100',2500);
            INSERT INTO price_lists VALUES(7,'paracetamol-500',2500,1);
            INSERT INTO request_items(id,request_id,product_id,name,detail,qty)
              VALUES(11,3,'paracetamol-500','Paracetamol','500 mg',2);
            INSERT INTO requests(id,pharmacy_id,created_at,needed_by,note,cancelled)
              VALUES(3,1,1700000000000,'2026-12-01','legacy request',0);
            INSERT INTO request_wholesalers(request_id,wholesaler_id,declined) VALUES(3,7,0);
        """)
        db.commit()
        db.close()
        original_path = server.DB_PATH
        server.DB_PATH = old_path
        try:
            db = server.connect()
            server.init_db(db)
            price = db.execute("SELECT price,in_stock,packs_on_hand FROM price_lists WHERE wholesaler_id=7").fetchone()
            item = db.execute("SELECT purchase_unit,units_per_pack FROM request_items WHERE id=11").fetchone()
            request_row = db.execute("SELECT quote_deadline FROM requests WHERE id=3").fetchone()
            participation = db.execute("SELECT missed_at,missed_reason,outcome,missed_seen_at FROM request_wholesalers WHERE request_id=3 AND wholesaler_id=7").fetchone()
            assert tuple(price) == (2500, 1, 0)
            assert tuple(item) == ('pack', 1)
            assert server.now() < request_row['quote_deadline'] <= server.now() + 24*60*60*1000 + 1000
            assert tuple(participation) == (None, None, None, None)
            db.close()
        finally:
            server.DB_PATH = original_path


def main():
    test_legacy_migration()
    with tempfile.TemporaryDirectory(prefix='medisoko-test-') as folder:
        server.DB_PATH = os.path.join(folder, 'test.db')
        seed.run(demo_data=True)
        db = server.connect()
        server.init_db(db)
        db.close()

        httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{httpd.server_address[1]}'
        try:
            with urlopen(base + '/', timeout=4) as response:
                homepage = response.read().decode('utf-8')
                assert response.status == 200 and 'Medisoko' in homepage and 'Inventory' in homepage
            pharmacy_login = request(base, 'POST', '/api/login', body={
                'email': 'pharmacy@demo.rw', 'password': 'demo1234'})
            wholesaler_login = request(base, 'POST', '/api/login', body={
                'email': 'wholesaler1@demo.rw', 'password': 'demo1234'})
            pt, wt = pharmacy_login['token'], wholesaler_login['token']
            pharmacy = request(base, 'GET', '/api/me', token=pt)
            wholesaler = request(base, 'GET', '/api/me', token=wt)
            products = request(base, 'GET', '/api/products', token=pt)
            assert len(products) == 30, f'Expected 30 products, got {len(products)}'

            price_list = request(base, 'GET', '/api/price-list', token=wt)
            assert len(price_list) == 30
            product = next(p for p in price_list if p['product_id'] == 'paracetamol-500')
            request(base, 'PUT', '/api/price-list', token=wt, body={'items': [{
                'product_id': 'paracetamol-500', 'price': 2750, 'in_stock': True,
                'packs_on_hand': 5, 'loose_units': 35, 'allow_loose_sales': True,
                'unit_price': 35, 'reorder_level': 2
            }]})
            updated = request(base, 'GET', '/api/price-list', token=wt)
            updated = next(p for p in updated if p['product_id'] == 'paracetamol-500')
            assert updated['packs_on_hand'] == 5 and updated['loose_units'] == 35
            assert updated['allow_loose_sales'] == 1 and updated['unit_price'] == 35

            created = request(base, 'POST', '/api/requests', token=pt, body={
                'needed_by': '2099-01-01', 'note': 'inventory integration test',
                'wholesaler_ids': [wholesaler['org_id']],
                'items': [{'product_id': 'paracetamol-500', 'qty': 2}]
            })
            rid = created['id']
            detail = request(base, 'GET', f'/api/requests/{rid}', token=wt)
            item_id = detail['items'][0]['id']
            invalid_same_day = request(base, 'POST', f'/api/requests/{rid}/quotes', token=wt, expected=400, body={
                'delivery_days': -1, 'valid_until': '2099-01-01', 'lines': [
                    {'item_id': item_id, 'available': True, 'price': 2750, 'expiry': '2099-12-01'}
                ]
            })
            assert 'equal to or greater than zero' in invalid_same_day['error']
            request(base, 'POST', f'/api/requests/{rid}/quotes', token=wt, body={
                'delivery_days': 0, 'valid_until': '2099-01-01', 'lines': [
                    {'item_id': item_id, 'available': True, 'price': 2750, 'expiry': '2099-12-01'}
                ]
            })
            same_day_detail = request(base, 'GET', f'/api/requests/{rid}', token=wt)
            assert same_day_detail['quotes'][str(wholesaler['org_id'])]['delivery_days'] == 0
            placed = request(base, 'POST', f'/api/requests/{rid}/place', token=pt, body={
                'selection': {str(item_id): wholesaler['org_id']}
            })
            assert placed['total'] == 5500
            after = request(base, 'GET', '/api/price-list', token=wt)
            after = next(p for p in after if p['product_id'] == 'paracetamol-500')
            assert after['packs_on_hand'] == 3, f"Expected 3 packs after order, got {after['packs_on_hand']}"

            # A pharmacy can also request individual tablets when the wholesaler enables loose sales.
            loose_request = request(base, 'POST', '/api/requests', token=pt, body={
                'needed_by': '2099-01-01', 'note': 'loose tablet integration test',
                'wholesaler_ids': [wholesaler['org_id']],
                'items': [{'product_id': 'paracetamol-500', 'qty': 20, 'purchase_unit': 'unit'}]
            })
            loose_detail = request(base, 'GET', f"/api/requests/{loose_request['id']}", token=wt)
            loose_item = loose_detail['items'][0]
            assert loose_item['purchase_unit'] == 'unit' and loose_item['units_per_pack'] == 100
            request(base, 'POST', f"/api/requests/{loose_request['id']}/quotes", token=wt, body={
                'delivery_days': 1, 'valid_until': '2099-01-01', 'lines': [
                    {'item_id': loose_item['id'], 'available': True, 'price': 35, 'expiry': '2099-12-01'}
                ]
            })
            request(base, 'POST', f"/api/requests/{loose_request['id']}/place", token=pt, body={
                'selection': {str(loose_item['id']): wholesaler['org_id']}
            })
            after_loose = request(base, 'GET', '/api/price-list', token=wt)
            after_loose = next(p for p in after_loose if p['product_id'] == 'paracetamol-500')
            assert after_loose['packs_on_hand'] == 3 and after_loose['loose_units'] == 15

            over_request = request(base, 'POST', '/api/requests', token=pt, body={
                'needed_by': '2099-01-01', 'note': 'oversell guard test',
                'wholesaler_ids': [wholesaler['org_id']],
                'items': [{'product_id': 'paracetamol-500', 'qty': 400, 'purchase_unit': 'unit'}]
            })
            over_detail = request(base, 'GET', f"/api/requests/{over_request['id']}", token=wt)
            request(base, 'POST', f"/api/requests/{over_request['id']}/quotes", token=wt, expected=409, body={
                'delivery_days': 1, 'valid_until': '2099-01-01', 'lines': [
                    {'item_id': over_detail['items'][0]['id'], 'available': True, 'price': 35}
                ]
            })

            # A request has a separate response deadline. An expired, unanswered request
            # becomes a visible, persisted loss and a late quote gets a firm explanation.
            w2_login = request(base, 'POST', '/api/login', body={
                'email': 'wholesaler2@demo.rw', 'password': 'demo1234'})
            w2t = w2_login['token']
            expired = request(base, 'POST', '/api/requests', token=pt, body={
                'quote_window_hours': 6, 'needed_by': '2099-01-01',
                'wholesaler_ids': [request(base, 'GET', '/api/me', token=w2t)['org_id']],
                'items': [{'product_id': 'paracetamol-500', 'qty': 1}]
            })
            db = server.connect()
            db.execute('UPDATE requests SET quote_deadline=? WHERE id=?', (server.now()-1000, expired['id']))
            db.commit(); db.close()
            expired_list = request(base, 'GET', '/api/requests', token=w2t)
            expired_row = next(x for x in expired_list if x['id'] == expired['id'])
            assert expired_row['outcome'] == 'missed' and expired_row['missed_at'] is not None
            assert expired_row['missed_seen_at'] is None
            ack = request(base, 'POST', f"/api/requests/{expired['id']}/acknowledge", token=w2t, body={})
            assert ack == {'ok': True, 'seen': True}
            acknowledged_list = request(base, 'GET', '/api/requests', token=w2t)
            acknowledged_row = next(x for x in acknowledged_list if x['id'] == expired['id'])
            assert acknowledged_row['missed_seen_at'] is not None
            # Acknowledgement is idempotent and does not erase the historical missed outcome.
            request(base, 'POST', f"/api/requests/{expired['id']}/acknowledge", token=w2t, body={})
            expired_detail = request(base, 'GET', f"/api/requests/{expired['id']}", token=w2t)
            assert expired_detail['wholesalers'][0]['missed_reason'] == 'deadline'
            assert any('missed the quotation deadline' in h['text'] for h in expired_detail['history'])
            late_quote = request(base, 'POST', f"/api/requests/{expired['id']}/quotes", token=w2t, expected=409, body={
                'delivery_days': 1, 'valid_until': '2099-01-01', 'lines': [
                    {'item_id': expired_detail['items'][0]['id'], 'available': True, 'price': 2500, 'expiry': '2099-12-01'}
                ]
            })
            assert 'missed the quotation deadline' in late_quote['error'].lower()

            # When a pharmacy awards an order before deadline, suppliers with no quote
            # still receive a missed-opportunity outcome; the selected supplier is marked won.
            early = request(base, 'POST', '/api/requests', token=pt, body={
                'quote_window_hours': 48, 'needed_by': '2099-01-01',
                'wholesaler_ids': [wholesaler['org_id'],
                                   request(base, 'GET', '/api/me', token=w2t)['org_id']],
                'items': [{'product_id': 'paracetamol-500', 'qty': 1}]
            })
            early_w1 = request(base, 'GET', f"/api/requests/{early['id']}", token=wt)
            early_item = early_w1['items'][0]['id']
            request(base, 'POST', f"/api/requests/{early['id']}/quotes", token=wt, body={
                'delivery_days': 1, 'valid_until': '2099-01-01', 'lines': [
                    {'item_id': early_item, 'available': True, 'price': 2700, 'expiry': '2099-12-01'}
                ]
            })
            request(base, 'POST', f"/api/requests/{early['id']}/place", token=pt, body={
                'selection': {str(early_item): wholesaler['org_id']}
            })
            early_w2 = request(base, 'GET', f"/api/requests/{early['id']}", token=w2t)
            assert early_w2['wholesalers'][0]['outcome'] == 'missed'
            assert early_w2['wholesalers'][0]['missed_reason'] == 'order_awarded'
            early_w1_after = request(base, 'GET', f"/api/requests/{early['id']}", token=wt)
            assert early_w1_after['wholesalers'][0]['outcome'] == 'won'

            # A wholesaler who quoted but was not selected receives a clear loss outcome.
            loser = request(base, 'POST', '/api/requests', token=pt, body={
                'quote_window_hours': 48, 'needed_by': '2099-01-01',
                'wholesaler_ids': [wholesaler['org_id'], request(base, 'GET', '/api/me', token=w2t)['org_id']],
                'items': [{'product_id': 'paracetamol-500', 'qty': 1}]
            })
            loser_w1 = request(base, 'GET', f"/api/requests/{loser['id']}", token=wt)
            loser_w2 = request(base, 'GET', f"/api/requests/{loser['id']}", token=w2t)
            for tok, detail, price in ((wt, loser_w1, 2650), (w2t, loser_w2, 2800)):
                request(base, 'POST', f"/api/requests/{loser['id']}/quotes", token=tok, body={
                    'delivery_days': 1, 'valid_until': '2099-01-01', 'lines': [
                        {'item_id': detail['items'][0]['id'], 'available': True, 'price': price, 'expiry': '2099-12-01'}
                    ]
                })
            request(base, 'POST', f"/api/requests/{loser['id']}/place", token=pt, body={
                'selection': {str(loser_w1['items'][0]['id']): wholesaler['org_id']}
            })
            loser_w2_after = request(base, 'GET', f"/api/requests/{loser['id']}", token=w2t)
            assert loser_w2_after['wholesalers'][0]['outcome'] == 'lost'
            print('PASS: homepage, legacy migration, catalogue, inventory, pack + loose orders, stock deduction, oversell guard, same-day delivery, deadline expiry, missed notification acknowledgement, win/loss outcomes and late-quote rejection')
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


if __name__ == '__main__':
    main()
