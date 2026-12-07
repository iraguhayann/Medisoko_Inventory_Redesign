"""Seed Medisoko's catalogue and optional local demo accounts.

Usage:
  python seed.py                 # catalogue only; preserves existing accounts/stock
  python seed.py --demo-data     # catalogue + demo accounts + sample wholesaler stock
  python seed.py --clear-demo-data # remove named demo accounts and sample activity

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
    # Additional medicines identified in the user's November order form.
    # Identity/strength/form checks use Rwanda FDA's public product register; Malarone's
    # composition is cross-checked against the UK eMC SmPC. No order quantities or prices are imported.
    ('albendazole-400-chewable', 'Albendazole', '400 mg', 'Chewable tablet', 'Box of 100', None),
    ('amoxicillin-1000-dispersible', 'Amoxicillin', '1 g', 'Dispersible tablet', 'Box of 12', None),
    ('amoxiclav-infant-suspension', 'Amoxicillin + Clavulanic acid', '100 mg/12.5 mg per ml', 'Oral suspension', 'Unspecified bottle', None),
    ('bisoprolol-2-5', 'Bisoprolol fumarate', '2.5 mg', 'Tablet', 'Box of 30', None),
    ('bisoprolol-5', 'Bisoprolol fumarate', '5 mg', 'Tablet', 'Box of 30', None),
    ('clarithromycin-500-tablet', 'Clarithromycin', '500 mg', 'Film-coated tablet', 'Box of 20', None),
    ('fervex-adult', 'Fervex Adult', 'Paracetamol 500 mg + Ascorbic acid 200 mg + Pheniramine 25 mg', 'Granulated oral powder', 'Box of 8 sachets', None),
    ('flatoril-capsule', 'Flatoril', 'Clebopride 0.68 mg + Simeticone 200 mg', 'Capsule', 'Box of 45', None),
    ('gynofast-vaginal-suppository', 'Gynofast', 'Clindamycin 100 mg + Clotrimazole 200 mg', 'Vaginal suppository', 'Pack of 3', None),
    ('malarone-adult', 'Malarone', 'Atovaquone 250 mg + Proguanil hydrochloride 100 mg', 'Film-coated tablet', 'Unspecified pack', None),
    ('polygynax-vaginal-capsule', 'Polygynax', 'Neomycin 35,000 IU + Polymyxin B 35,000 IU + Nystatin 100,000 IU', 'Vaginal capsule', 'Pack of 6', None),
    ('rennie-peppermint', 'Rennie Peppermint', 'Calcium carbonate 680 mg + Magnesium carbonate 80 mg', 'Tablet', 'Pack of 24', None),
    ('telmisartan-hydrochlorothiazide-40-12-5', 'Telmisartan + Hydrochlorothiazide', '40 mg/12.5 mg', 'Tablet', 'Box of 30', None),
    ('verzol-oral-suspension', 'Verzol', 'Albendazole 400 mg/10 ml', 'Oral suspension', '10 ml bottle', None),
    ('zalain-300-ovule', 'Zalain', 'Sertaconazole nitrate 300 mg', 'Ovule', 'Single ovule', None),
    # Additional workbook medicines confirmed against Rwanda FDA product records.
    ('augmentin-enfant-suspension', 'Augmentin Enfant', 'Amoxicillin 100 mg + Clavulanic acid 12.5 mg per ml', 'Powder for oral suspension', '30 ml or 60 ml bottle', None),
    ('augmentin-500-62-5-tablet', 'Augmentin', 'Amoxicillin 500 mg + Clavulanic acid 62.5 mg', 'Tablet', 'Pack of 16', None),
    ('amoxi-denk-1000-tablet', 'Amoxi-Denk 1000', 'Amoxicillin 1000 mg', 'Tablet', 'Pack of 10', None),
    ('amoxi-denk-500-tablet', 'Amoxi-Denk 500', 'Amoxicillin 500 mg', 'Tablet', 'Pack of 20', None),
    ('respimax-syrup', 'Respimax', 'Ambroxol 15 mg + Salbutamol 1 mg + Guaifenesin 100 mg per 5 ml', 'Syrup', '100 ml bottle', None),
    ('ventolin-100-inhaler', 'Ventolin', 'Salbutamol 100 mcg per dose', 'Pressurized inhalation suspension', '200 actuations per inhaler', None),
    ('aldactone-25', 'Aldactone 25', 'Spironolactone 25 mg', 'Film-coated tablet', 'Unspecified pack', None),
    ('dulcolax-5', 'Dulcolax', 'Bisacodyl 5 mg', 'Gastro-resistant tablet', 'Unspecified pack', None),
    ('efferalgan-vitamin-c', 'Efferalgan Vitamin C', 'Paracetamol 500 mg + Ascorbic acid 200 mg', 'Effervescent tablet', 'Unspecified pack', None),
    ('eryfluid-4-lotion', 'Eryfluid', 'Erythromycin 4% (40 mg/ml)', 'Topical lotion', '30 ml bottle', None),
    ('erythrogel-4', 'Erythrogel', 'Erythromycin 4% (40 mg/g)', 'Topical gel', 'Unspecified tube', None),
    ('flagyl-500-tablet', 'Flagyl', 'Metronidazole 500 mg', 'Film-coated tablet', 'Unspecified pack', None),
    ('hactosec-6-syrup', 'Hactosec', 'Levodropropizine 6 mg/ml', 'Syrup', '150 ml bottle', None),
    ('lipiloc-200', 'Lipiloc', 'Fenofibrate 200 mg', 'Capsule', 'Pack of 30', None),
    ('magne-b6-tablet', 'Magne B6', 'Magnesium lactate dihydrate 470 mg + Pyridoxine hydrochloride 5 mg', 'Coated tablet', 'Unspecified pack', None),
    ('sekrol-adult-syrup', 'Sekrol Adults', 'Ambroxol hydrochloride 30 mg/5 ml', 'Syrup', '150 ml bottle', None),
    ('sekrol-pediatric-syrup', 'Sekrol Pediatric', 'Ambroxol hydrochloride 15 mg/5 ml', 'Syrup', '100 ml bottle', None),
    ('rozex-075-cream', 'Rozex', 'Metronidazole 0.75% w/w', 'Cream', 'Unspecified tube', None),
    ('sinutab-500-30', 'Sinutab', 'Paracetamol 500 mg + Pseudoephedrine hydrochloride 30 mg', 'Tablet', 'Unspecified pack', None),
    ('smecta-3g-sachet', 'Smecta', 'Diosmectite 3 g', 'Powder for oral suspension', 'Sachet', None),
    ('strepsils-lemon', 'Strepsils Citron', 'Amylmetacresol 0.6 mg + 2,4-Dichlorobenzyl alcohol 1.2 mg', 'Lozenge', 'Unspecified pack', None),
    ('strepsils-honey-lemon', 'Strepsils Citron Honey', 'Amylmetacresol 0.6 mg + 2,4-Dichlorobenzyl alcohol 1.2 mg', 'Lozenge', 'Unspecified pack', None),
    ('vicks-vaporub', 'Vicks VapoRub', 'Camphor + Eucalyptus oil + Menthol', 'Topical ointment', 'Unspecified jar', None),
    ('imonogas-240', 'Imonogas', 'Simeticone 240 mg', 'Soft capsule', 'Unspecified pack', None),
    ('albendazole-400-tablet', 'Albendazole', '400 mg', 'Tablet', 'Single tablet', None),
    ('calci-d-denk-effervescent', 'Calci-D-Denk', 'Calcium carbonate 1000 mg + Cholecalciferol 22 mcg (880 IU)', 'Effervescent tablet', 'Tube of 20 tablets', None),
    ('pilorect-suppository', 'Pilorect', 'Hydrocortisone acetate 0.25% + Lidocaine 3% + Zinc oxide 5% + Allantoin 0.5%', 'Suppository', 'Pack of 10', None),
    ('rhinathiol-promethazine-syrup', 'Rhinathiol Promethazine', 'Carbocisteine 100 mg + Promethazine hydrochloride 2.5 mg per 5 ml', 'Syrup', '125 ml bottle', None),
    ('safetelm-40-h', 'SafeTelm 40 H', 'Telmisartan 40 mg + Hydrochlorothiazide 12.5 mg', 'Tablet', 'Unspecified pack', None),
    ('juvamine-vitamin-c-500', 'Juvamine Vitamin C', 'Ascorbic acid 500 mg', 'Effervescent tablet', 'Unspecified pack', None),
    ('nat-b-capsule', 'Nat B', 'B-complex with choline and inositol', 'Capsule', 'Unspecified pack', None),
    ('nat-d-1000-tablet', 'Nat D', 'Cholecalciferol 1000 IU (25 mcg)', 'Coated tablet', 'Unspecified pack', None),
    ('neuroba-300-capsule', 'Neuroba', 'Gabapentin 300 mg', 'Capsule', 'Pack of 30', None),
    ('osteomin-tablet', 'Osteomin', 'Glucosamine sulfate 500 mg + Chondroitin sulfate 400 mg', 'Film-coated tablet', 'Box of 30', None),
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
        if kind == 'wholesaler':
            db.execute("UPDATE orgs SET working_days='[1,2,3,4,5]' WHERE id=? AND working_days='[]'", (existing['org_id'],))
        return existing['org_id']
    org_id = db.execute(
        'INSERT INTO orgs(kind,name,district,phone,licence,verified,working_days) VALUES(?,?,?,?,?,1,?)',
        (kind, name, district, phone, licence, '[1,2,3,4,5]' if kind == 'wholesaler' else '[]')).lastrowid
    server.create_user(db, email, password, kind, org_id)
    return org_id


def remove_demo_data(db):
    emails = ('pharmacy@demo.rw', 'wholesaler1@demo.rw', 'wholesaler2@demo.rw',
              'wholesaler3@demo.rw', 'wholesaler4@demo.rw', 'admin@demo.rw')
    users = db.execute('SELECT id,org_id,role FROM users WHERE email IN (?,?,?,?,?,?)', emails).fetchall()
    if not users:
        print('No named demo accounts found.')
        return
    user_ids = [r['id'] for r in users]
    org_ids = [r['org_id'] for r in users]
    pharmacy_ids = [r['org_id'] for r in users if r['role'] == 'pharmacy']
    wholesaler_ids = [r['org_id'] for r in users if r['role'] == 'wholesaler']
    reqs = [r[0] for r in db.execute('SELECT id FROM requests WHERE pharmacy_id IN (%s)' % ','.join('?'*len(pharmacy_ids)), pharmacy_ids)] if pharmacy_ids else []
    req_clause = ','.join('?'*len(reqs))
    w_clause = ','.join('?'*len(wholesaler_ids))
    quote_where, quote_args = [], []
    order_where, order_args = [], []
    if reqs:
        quote_where.append(f'request_id IN ({req_clause})'); quote_args.extend(reqs)
        order_where.append(f'request_id IN ({req_clause})'); order_args.extend(reqs)
    if wholesaler_ids:
        quote_where.append(f'wholesaler_id IN ({w_clause})'); quote_args.extend(wholesaler_ids)
        order_where.append(f'wholesaler_id IN ({w_clause})'); order_args.extend(wholesaler_ids)
    quote_ids = [r[0] for r in db.execute('SELECT id FROM quotes WHERE ' + ' OR '.join(quote_where), quote_args)] if quote_where else []
    order_ids = [r[0] for r in db.execute('SELECT id FROM orders WHERE ' + ' OR '.join(order_where), order_args)] if order_where else []
    if quote_ids:
        c = ','.join('?'*len(quote_ids)); db.execute(f'DELETE FROM quote_lines WHERE quote_id IN ({c})', quote_ids)
        db.execute(f'DELETE FROM quotes WHERE id IN ({c})', quote_ids)
    if order_ids:
        c = ','.join('?'*len(order_ids)); db.execute(f'DELETE FROM order_lines WHERE order_id IN ({c})', order_ids)
        db.execute(f'DELETE FROM orders WHERE id IN ({c})', order_ids)
    if reqs:
        db.execute(f'DELETE FROM history WHERE request_id IN ({req_clause})', reqs)
        db.execute(f'DELETE FROM request_items WHERE request_id IN ({req_clause})', reqs)
        db.execute(f'DELETE FROM request_wholesalers WHERE request_id IN ({req_clause})', reqs)
        db.execute(f'DELETE FROM requests WHERE id IN ({req_clause})', reqs)
    if wholesaler_ids:
        db.execute(f'DELETE FROM request_wholesalers WHERE wholesaler_id IN ({w_clause})', wholesaler_ids)
        db.execute(f'DELETE FROM price_lists WHERE wholesaler_id IN ({w_clause})', wholesaler_ids)
    if org_ids:
        c = ','.join('?'*len(org_ids))
        db.execute(f'DELETE FROM import_rows WHERE batch_id IN (SELECT id FROM import_batches WHERE org_id IN ({c}))', org_ids)
        db.execute(f'DELETE FROM import_events WHERE batch_id IN (SELECT id FROM import_batches WHERE org_id IN ({c}))', org_ids)
        db.execute(f'DELETE FROM import_batches WHERE org_id IN ({c})', org_ids)
    c = ','.join('?'*len(user_ids)); db.execute(f'DELETE FROM sessions WHERE user_id IN ({c})', user_ids)
    db.execute(f'DELETE FROM users WHERE id IN ({c})', user_ids)
    c = ','.join('?'*len(org_ids)); db.execute(f'DELETE FROM orgs WHERE id IN ({c})', org_ids)
    print(f'Removed {len(users)} named demo account(s), their sample activity and demo stock. Medicine catalogue preserved.')


def run(products_only=False, demo_data=False, clear_demo_data=False):
    db = server.connect()
    try:
        server.init_db(db)
        if clear_demo_data:
            remove_demo_data(db)
            db.commit()
            return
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
        if products_only or not demo_data:
            db.commit()
            print(f'Catalogue products: {len(CATALOG)} ({added_products} newly inserted)')
            print('No demo accounts or sample inventory were created. Use --demo-data for a local showcase.')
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
    parser.add_argument('--products-only', action='store_true', help='Seed only the medicine catalogue.')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--demo-data', action='store_true', help='Also create the sample demo accounts and wholesaler inventory for a local showcase.')
    group.add_argument('--clear-demo-data', action='store_true', help='Remove only the named demo accounts, their sample activity and sample stock.')
    args = parser.parse_args()
    run(products_only=args.products_only, demo_data=args.demo_data, clear_demo_data=args.clear_demo_data)
