"""Seed Medisoko's catalogue and safe demo accounts.

Usage:
  python seed.py                 # catalogue + demo accounts + sample wholesaler stock
  python seed.py --products-only # catalogue only; preserves all existing accounts/stock

Idempotent: existing catalogue rows, accounts, and wholesaler inventory are not overwritten.
"""
import argparse
import math
import re
import sqlite3

import server

CATALOG = [
    ('paracetamol-500', 'Paracetamol', '500 mg', 'Tablet', 'Box of 100', 2500),
    ('amoxicillin-500', 'Amoxicillin', '500 mg', 'Capsule', 'Box of 100', 6500),
    ('amoxiclav-625', 'Amoxicillin + Clavulanic acid', '625 mg', 'Tablet', 'Box of 14', 5200),
    ('galvusmet-50-1000', 'Galvus Met (Vildagliptin + Metformin)', '50/1000 mg', 'Tablet', 'Box of 60', 28000),
    ('metformin-500', 'Metformin', '500 mg', 'Tablet', 'Box of 100', 3500),
    ('amlodipine-5', 'Amlodipine', '5 mg', 'Tablet', 'Box of 30', 2200),
    ('losartan-50', 'Losartan', '50 mg', 'Tablet', 'Box of 30', 3800),
    ('hctz-25', 'Hydrochlorothiazide', '25 mg', 'Tablet', 'Box of 100', 2100),
    ('ibuprofen-400', 'Ibuprofen', '400 mg', 'Tablet', 'Box of 100', 3000),
    ('diclofenac-50', 'Diclofenac sodium', '50 mg', 'Tablet', 'Box of 100', 2600),
    ('al-20-120', 'Artemether + Lumefantrine', '20/120 mg', 'Tablet', 'Pack of 24', 1800),
    ('omeprazole-20', 'Omeprazole', '20 mg', 'Capsule', 'Box of 28', 2400),
    ('ciprofloxacin-500', 'Ciprofloxacin', '500 mg', 'Tablet', 'Box of 10', 1500),
    ('metronidazole-250', 'Metronidazole', '250 mg', 'Tablet', 'Box of 100', 2800),
    ('cotrimoxazole-960', 'Cotrimoxazole', '960 mg', 'Tablet', 'Box of 100', 4500),
    ('azithromycin-500', 'Azithromycin', '500 mg', 'Tablet', 'Box of 3', 1500),
    ('ceftriaxone-1g', 'Ceftriaxone', '1 g', 'Injection (vial)', '1 vial', 900),
    ('cetirizine-10', 'Cetirizine', '10 mg', 'Tablet', 'Box of 100', 2400),
    ('salbutamol-inh', 'Salbutamol inhaler', '100 mcg/dose', 'Inhaler', '200 doses', 3500),
    ('ors-zinc', 'ORS + Zinc co-pack', '—', 'Sachet + tablets', '1 co-pack', 1200),
    ('insulin-mix', 'Insulin Mixtard 30/70', '100 IU/ml', 'Injection (vial)', '10 ml vial', 9500),
    ('glibenclamide-5', 'Glibenclamide', '5 mg', 'Tablet', 'Box of 100', 1500),
    ('prednisolone-5', 'Prednisolone', '5 mg', 'Tablet', 'Box of 100', 2000),
    ('fluconazole-150', 'Fluconazole', '150 mg', 'Capsule', '1 capsule', 600),
    ('folic-5', 'Folic acid', '5 mg', 'Tablet', 'Box of 100', 1200),
    ('ferrous-folic', 'Ferrous sulfate + Folic acid', '200/0.4 mg', 'Tablet', 'Box of 100', 1800),
    ('vitc-500', 'Vitamin C', '500 mg', 'Tablet', 'Box of 100', 3000),
    ('ns-500', 'Sodium chloride 0.9%', '500 ml', 'IV infusion', '1 bottle', 800),
    ('gloves-m', 'Examination gloves (M)', '—', 'Consumable', 'Box of 100', 7000),
    ('syringe-5', 'Syringes 5 ml with needle', '—', 'Consumable', 'Box of 100', 6000),
]


def pack_metadata(form, pack):
    m = re.search(r'\b(?:box|pack) of (\d+)\b', pack, re.I)
    units = int(m.group(1)) if m else 1
    f = form.lower()
    if 'tablet' in f:
        label = 'tablets'
    elif 'capsule' in f:
        label = 'capsules'
    elif 'vial' in f:
        label = 'vials'
    elif 'inhaler' in f:
        label = 'inhalers'
    elif 'sachet' in f:
        label = 'co-packs'
    elif 'bottle' in f or 'infusion' in f:
        label = 'bottles'
    elif 'glove' in f:
        label = 'pairs'
    elif 'syringe' in f:
        label = 'syringes'
    else:
        label = 'units'
    return units, label


def ensure_account(db, email, password, kind, name, district, phone, licence):
    existing = db.execute('SELECT org_id FROM users WHERE email=?', (email,)).fetchone()
    if existing:
        # Known demo accounts are explicitly verified for the local demo only.
        db.execute('UPDATE orgs SET verified=1 WHERE id=?', (existing['org_id'],))
        return existing['org_id']
    org_id = db.execute(
        'INSERT INTO orgs(kind,name,district,phone,licence,verified) VALUES(?,?,?,?,?,1)',
        (kind, name, district, phone, licence)).lastrowid
    server.create_user(db, email, password, kind, org_id)
    return org_id


def run(products_only=False):
    db = server.connect()
    try:
        server.init_db(db)
        added_products = 0
        for pid, name, strength, form, pack, base in CATALOG:
            units, unit_label = pack_metadata(form, pack)
            before = db.total_changes
            db.execute(
                'INSERT OR IGNORE INTO products(id,name,strength,form,pack,base_price,units_per_pack,unit_label) '
                'VALUES(?,?,?,?,?,?,?,?)',
                (pid, name, strength, form, pack, base, units, unit_label))
            added_products += db.total_changes - before
            # Upgrade products that an earlier catalogue-only script inserted with generic defaults.
            db.execute('UPDATE products SET units_per_pack=?, unit_label=? WHERE id=?',
                       (units, unit_label, pid))
        if products_only:
            db.commit()
            print(f'Catalogue products: {len(CATALOG)} ({added_products} newly inserted)')
            print('Existing accounts and inventory were left unchanged.')
            return

        demo_accounts = [
            ('pharmacy@demo.rw', 'pharmacy', 'GoodLife Demo Pharmacy', 'Nyarugenge, Kigali', '+250788000100', 'PH-DEMO-001'),
            ('wholesaler1@demo.rw', 'wholesaler', 'Demo Wholesaler 1', 'Nyarugenge, Kigali', '+250788000201', 'WH-DEMO-001'),
            ('wholesaler2@demo.rw', 'wholesaler', 'Demo Wholesaler 2', 'Gasabo, Kigali', '+250788000202', 'WH-DEMO-002'),
            ('wholesaler3@demo.rw', 'wholesaler', 'Demo Wholesaler 3', 'Kicukiro, Kigali', '+250788000203', 'WH-DEMO-003'),
            ('wholesaler4@demo.rw', 'wholesaler', 'Demo Wholesaler 4', 'Musanze', '+250788000204', 'WH-DEMO-004'),
        ]
        wholesaler_ids = []
        for email, kind, name, district, phone, licence in demo_accounts:
            oid = ensure_account(db, email, 'demo1234', kind, name, district, phone, licence)
            if kind == 'wholesaler':
                wholesaler_ids.append(oid)
        if not db.execute("SELECT 1 FROM users WHERE email='admin@demo.rw'").fetchone():
            org_id = db.execute(
                "INSERT INTO orgs(kind,name,district,phone,licence,verified) VALUES('admin','Medisoko Demo Admin','Kigali','','ADMIN-DEMO',1)"
            ).lastrowid
            server.create_user(db, 'admin@demo.rw', 'demo1234', 'admin', org_id)

        # Give brand-new demo wholesalers a usable sample inventory. Existing entries are never overwritten.
        products = db.execute('SELECT * FROM products ORDER BY id').fetchall()
        for w_index, wid in enumerate(wholesaler_ids):
            for p_index, product in enumerate(products):
                base = product['base_price'] or 2000
                factor = 0.94 + (w_index * 0.025) + ((p_index % 4) * 0.01)
                pack_price = max(50, int(round(base * factor / 50) * 50))
                packs = 0 if p_index % 13 == 0 else 18 + ((p_index * 7 + w_index * 5) % 35)
                allow_loose = product['unit_label'] in ('tablets', 'capsules') and product['units_per_pack'] > 1
                loose = ((p_index * 3 + w_index * 7) % 45) if allow_loose and p_index % 3 == 0 else 0
                unit_price = max(1, math.ceil(pack_price / max(1, product['units_per_pack']))) if allow_loose else None
                available = int(packs > 0 or (loose > 0 and allow_loose))
                db.execute(
                    'INSERT OR IGNORE INTO price_lists(wholesaler_id,product_id,price,in_stock,packs_on_hand,loose_units,allow_loose_sales,unit_price,reorder_level,updated_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (wid, product['id'], pack_price, available, packs, loose,
                     int(allow_loose), unit_price, 5, server.now()))
                # Older versions stored only price + an in-stock toggle. Seed sample quantities
                # for untouched migrated demo rows; never overwrite rows edited in this version.
                db.execute(
                    'UPDATE price_lists SET price=COALESCE(price,?), in_stock=CASE WHEN in_stock=0 THEN 0 ELSE ? END, packs_on_hand=?, '
                    'loose_units=?, allow_loose_sales=?, unit_price=COALESCE(unit_price,?), '
                    'reorder_level=CASE WHEN reorder_level=0 THEN 5 ELSE reorder_level END, updated_at=? '
                    'WHERE wholesaler_id=? AND product_id=? AND updated_at IS NULL '
                    'AND packs_on_hand=0 AND loose_units=0',
                    (pack_price, available, packs, loose, int(allow_loose), unit_price, server.now(), wid, product['id']))
        db.commit()
        total = db.execute('SELECT COUNT(*) FROM products').fetchone()[0]
        print(f'Catalogue products: {total} ({added_products} newly inserted)')
        print(f'Demo accounts ready: {len(demo_accounts) + 1}; wholesalers with sample inventory: {len(wholesaler_ids)}')
        print('Demo password: demo1234')
    finally:
        db.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--products-only', action='store_true', help='Seed only the catalogue; do not create or verify demo accounts or stock.')
    args = parser.parse_args()
    run(products_only=args.products_only)
