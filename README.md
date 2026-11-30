# Medisoko — Pharmacy procurement + wholesaler inventory

Medisoko connects pharmacies and licensed wholesalers. Pharmacies create requisitions, compare quotations, choose suppliers, and follow orders. Wholesalers maintain inventory, quote against requests, and process orders.

## Requirements

- Python 3.9 or later
- Node.js only if you want to run the optional browser-flow checks
- No third-party Python packages are required

## Project files

- `server.py` — HTTP API, authentication, SQLite schema and automatic database migrations
- `index.html` — connected pharmacy and wholesaler screens
- `seed.py` — idempotent product catalogue and local demo data seeder
- `test_flow.py` — API integration test, including stock deduction, deadlines, missed/lost/won outcomes and late-quote rejection
- `test_frontend.js` — frontend-to-backend end-to-end checks (optional; requires Node.js)

## Run Medisoko

1. Extract the ZIP into a project folder and open that folder in VS Code.
2. Open **Terminal → New Terminal**.
3. Seed the catalogue and demo accounts:

   ```powershell
   python seed.py
   ```

   On Windows, `py seed.py` also works if `python` is not on PATH.

4. Start the server:

   ```powershell
   python server.py
   ```

5. Open `http://127.0.0.1:8000` in Chrome or Edge. You can use both browsers at the same time; run only one server.

The database is created as `medisoko.db` beside `server.py`. The seeder is safe to rerun: it inserts missing catalogue/demo data and initializes untouched legacy demo inventory rows, but it does not overwrite inventory that has already been edited in this version.

### Updating an existing Medisoko folder

Back up your existing `medisoko.db` first. Replace the old `server.py` and `index.html` with the files from this ZIP, and add `seed.py`. Start the updated server once; it automatically adds the new database columns without dropping your existing accounts, requests, quotations, or orders. Existing requests from the older version receive a fresh 24-hour quotation response window on upgrade, rather than being retroactively marked missed. Then run `python seed.py` to add missing catalogue products and initialize demo inventory. Do not delete `medisoko.db` unless you intentionally want a fresh database.

## Demo accounts

All demo accounts use the password `demo1234`:

- Pharmacy: `pharmacy@demo.rw`
- Wholesalers: `wholesaler1@demo.rw` through `wholesaler4@demo.rw`
- Admin API account: `admin@demo.rw`

The local demo seeder verifies these named demo accounts for testing. New registrations remain unverified until an administrator verifies the licence.

## Wholesaler Inventory

The former **Price list** tab is now **Inventory**. It lets a wholesaler manage:

- Full packs on hand
- Loose tablets, capsules, pairs or other individual units, where the product supports them
- Wholesale price per full pack
- Loose-unit price quoted to pharmacies
- Whether loose-unit sales are allowed
- Low-stock alert threshold
- Whether a stocked product is currently available to pharmacies

Edits save automatically to the server. The wholesale pack price pre-fills full-pack quotations; the loose-unit price pre-fills individual-unit quotations.

## Quotation deadlines, missed requests and wholesaler performance

When a pharmacy creates a requisition, it chooses a quotation response window of 6, 12, 24 or 48 hours (24 hours by default). This is separate from the requested delivery date. The deadline is visible to invited wholesalers.

If a wholesaler has not quoted or explicitly declined by the deadline, Medisoko records the opportunity as **Missed** and as a loss. If the pharmacy awards the order before the response deadline, invited wholesalers who never submitted a quote are also marked **Missed** because the opportunity has closed. A wholesaler who did submit a quote but was not selected is recorded as **Lost**; a selected supplier is recorded as **Won**. Explicit declines and pharmacy cancellations are not counted as losses.

Wholesalers see missed requests in a dedicated **Requests → Missed** tab, with an explanation on the request detail page. Opening a missed request or the Missed tab acknowledges the notification and clears the unread Requests badge/dashboard alert; the missed item remains in the Missed history and continues to count as a loss. The dashboard shows missed-deadline counts and a win rate based on resolved opportunities (wins divided by wins plus losses). While a wholesaler is signed in, the app checks for newly missed outcomes every 30 seconds and displays an in-app alert. The result also appears the next time the wholesaler opens the app.

Same-day delivery is supported as **0 days** (shown as “same day”); future delivery estimates use positive whole days. The API closes late quote submissions and edits with an explanatory error. Missed/lost/won outcomes are persisted per wholesaler while the existing privacy rule continues to hide competitors' quotes and order details. This is an in-app notification only; SMS, WhatsApp, email and browser push notifications are not integrated.

## Pharmacy requisitions and stock accounting

For products with more than one unit per pack, a pharmacy can request either a full pack or loose individual units. Custom catalogue items and single-unit packs remain pack-based. When a wholesaler quotes, the server checks stock availability. When the pharmacy places the order, the server deducts the ordered packs or loose units from that wholesaler's inventory. If stock changed after a quote, the order is rejected instead of allowing the wholesaler to oversell.

## Tests

Run the API/inventory test:

```powershell
python test_flow.py
```

Run the connected frontend tests (requires Node.js):

```powershell
node test_frontend.js
```

The tests use a temporary database and do not alter your `medisoko.db`.

## Important limitations

This is still a local prototype, not production-ready pharmacy software. Batch/lot tracking, expiry-aware FEFO allocation, formal stock adjustment history, role-based admin screens, regulatory validation, backups, HTTPS, deployment, payment integrations, and audit logs still need implementation before real commercial use. The current loose-unit feature supports wholesaler-to-pharmacy requisitions; it is not a point-of-sale system for pharmacies selling to patients.
