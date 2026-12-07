# Medisoko — Pharmacy procurement + wholesaler inventory

Medisoko connects pharmacies and licensed wholesalers. Pharmacies create requisitions, compare quotations, choose suppliers, and follow orders. Wholesalers maintain inventory, quote against requests, and process orders.

The public landing page is the entry point for signed-out visitors. It explains the procurement flow and links to sign in or create a pharmacy/wholesaler account. Pharmacy registration asks for the pharmacy licence, operator/contact person, address, and responsible pharmacist before creating the account. New accounts remain unverified until an administrator approves the licence. Wholesalers can set their usual working days in their profile; pharmacies can filter suppliers by day and favourites, sort by estimated distance or comparable historical prices, and search by name or district. Price comparisons and distance are indicative: distance uses known district-centre coordinates (straight line, not a delivery route), and a price index only appears when the pharmacy has at least two comparable supplier quotes for past requests. Districts without a mapped centre are labelled unavailable.

Landing imagery is served from `Images/`. The original user-added source files remain in place; the landing page has one wide hero image plus two supporting medicine photos, with resized JPEG derivatives to reduce transfer size. District-centre reference coordinates are adapted from the Rwanda administrative divisions dataset, licensed CC BY 4.0: https://github.com/open-admin-data/rwanda-administrative-divisions.

## Requirements

- Python 3.9 or later
- Node.js only if you want to run the optional browser-flow checks
- `openpyxl` is required for `.xlsx` imports (install with `python -m pip install -r requirements.txt`)

## Project files

- `server.py` — HTTP API, authentication, SQLite schema and automatic database migrations
- `index.html` — connected pharmacy and wholesaler screens
- `seed.py` — idempotent product catalogue and local demo data seeder
- `test_flow.py` — API integration test, including stock deduction, deadlines, missed/lost/won outcomes and late-quote rejection
- `test_smart_import.py` — Smart Import parser, staging, mapping, exclusion and procurement-commit tests
- `requirements.txt` — Excel workbook reader dependency
- `test_frontend.js` — frontend-to-backend end-to-end checks (optional; requires Node.js)

## Run Medisoko

1. Extract the ZIP into a project folder and open that folder in VS Code.
2. Open **Terminal → New Terminal**.
3. Install dependencies (required for `.xlsx` imports):

   ```powershell
   python -m pip install -r requirements.txt
   ```

4. Seed the medicine catalogue:

   ```powershell
   python seed.py
   ```

   On Windows, `py seed.py` also works if `python` is not on PATH.

5. Start the server:

   ```powershell
   python server.py
   ```

6. Open `http://127.0.0.1:8000` in Chrome or Edge. You can use both browsers at the same time; run only one server.

The database is created as `medisoko.db` beside `server.py`. The default seeder adds catalogue entries only; it does not create sample pharmacy/wholesaler accounts or stock. For a local showcase, run `python seed.py --demo-data` to add optional demo accounts and sample inventory. To remove those named demo accounts and their sample activity while keeping the medicine catalogue, run `python seed.py --clear-demo-data`.

## Demo accounts

Optional local showcase accounts use the password `demo1234`:

- Pharmacy: `pharmacy@demo.rw`
- Wholesalers: `wholesaler1@demo.rw` through `wholesaler4@demo.rw`
- Admin API account: `admin@demo.rw`

The optional local demo seeder verifies its named sample accounts for testing. New registrations remain unverified until an administrator verifies the licence.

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

## MEDISOKO Smart Import — engine foundation

The first Smart Import engine release adds secure spreadsheet staging APIs for pharmacy procurement imports and wholesaler inventory imports.

- Accepts `.xlsx` and UTF-8 `.csv` files up to 5 MB; legacy `.xls` is not supported in this release.
- Detects a likely header row in the first ten rows and suggests column mappings for medicine, strength, form, pack size, quantity, unit, price, batch, expiry, brand, manufacturer and notes.
- Preserves each source row and stores normalized values separately in staging. Uploading a file does not change live requests or inventory.
- Supports manual column remapping, row editing, explicit catalogue matching, and excluding/re-including rows.
- Catalogue matching is deliberately conservative: medicine name must match exactly after basic normalization, and any supplied strength/form/pack must agree. Unmatched rows remain unresolved; the system does not silently substitute a similar medicine.
- Pharmacy procurement imports can be committed as a new draft-like requisition only from valid, matched, non-excluded rows. The commit operation creates a 24-hour quote window and sends the request to the wholesalers selected at commit time.
- Inventory imports are currently staged and validated only. Batch-aware stock commit is a subsequent release; this engine does not yet change wholesaler stock.
- Import activity is retained in `import_batches`, `import_rows` and `import_events` for traceability.

The API routes include `POST /api/imports`, `GET /api/imports/{id}`, `PUT /api/imports/{id}/mapping`, `PUT /api/imports/{id}/rows/{row_id}`, `GET /api/imports/{id}/catalogue`, `POST /api/imports/{id}/rows/{row_id}/catalogue-product` (add a catalogue item without importing stock quantity), and `POST /api/imports/{id}/commit` (pharmacy procurement only). All routes require an authenticated organisation and enforce the organisation role/purpose; procurement commit also requires verification.

### Workbook catalogue review

The November order workbook was reviewed item by item. Forty-nine missing catalogue medicine entries and variants were added with no workbook quantities or prices. Names, strengths and dosage forms were checked against the [Rwanda FDA product register](https://monitoring.rwandafda.gov.rw/register/hmdr/) and official product information, including the [Rwanda FDA Augmentin suspension leaflet](https://monitoring.rwandafda.gov.rw/monitoring/uploads/pils/2024/03/Augmentin_1125mg_5ml%20Amoxicillin%20trihydrate_100mg%20and%20Potassium%20clavulanate_125mg%20Powder%20for%20oral%20suspension_PIL.pdf), [Denk Pharma product information](https://www.denkpharma.com/products/pharmaceuticals/amoxi/), and medicine documents from product regulators and manufacturers. The workbook calls Flatoril a tablet, while its product information identifies a capsule; the catalogue entry uses the verified capsule form, so that spreadsheet row needs its form corrected before matching. Workbook terms still left out as medicines are `ColdCap`, `Dexa eye drops`, `Immun C sachet`, and `Trialgic`: the workbook descriptions do not uniquely identify their ingredients/strengths, and I did not substitute a guess. Blood glucose strips, machines, lancets and Sensodyne were excluded as supplies/devices or personal care. Some international labels confirm product identity but do not by themselves confirm current Rwanda marketing authorization; the catalogue is not a regulatory approval list. Run `python seed.py --products-only` to add catalogue rows while preserving existing accounts and stock. During Excel import, an unmatched row can be added from its details even when search suggestions appear; this action adds no spreadsheet quantity to stock.

This is the backend engine foundation, not yet the finished guided import screen. The next UI release will expose the upload → map columns → review → resolve rows → create requisition flow directly from Pharmacy Requests. Inventory import commit, saved mapping profiles and a user-facing import history screen remain outstanding.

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

### MEDISOKO Smart Import (pharmacy)
Pharmacies can open **Orders → Import Excel** to upload an existing `.xlsx` or `.csv` procurement spreadsheet. The upload is staged for review; it does not create a requisition automatically. Users can map spreadsheet columns, edit medicine names/quantities, manually match unmatched medicines to the catalogue, exclude or restore rows, select wholesalers, and explicitly create a requisition from matched valid rows. The current upload UI enforces an 8 MB client-side limit; server-side validation remains authoritative. Wholesaler inventory import remains a backend staging capability and is not exposed in the UI yet.


## Smart Import — Spreadsheet Explorer update

The pharmacy importer now stages the complete workbook before asking the user to interpret it. It does not assume that headings are in row 1, data starts in column A, or the active worksheet is the relevant one.

- `.xlsx` workbooks: all worksheets are read (up to 5 worksheets, 20,000 rows and 100 columns per sheet, and 500,000 total cells).
- `.csv` files: the entire CSV grid is preserved.
- Upload limits: 25 MB for XLSX and 15 MB for CSV; the HTTP request limit accounts for base64 encoding.
- Spreadsheet Explorer lets the user choose a worksheet, inspect a paginated row preview, specify an optional header row, choose the exact data row range, and map each source column to a MEDISOKO field.
- A header row of `0` means the sheet has no headings. Column positions are preserved, including blank leading columns.
- Rows remain staged until the user reviews and confirms a pharmacy requisition.
- Existing import batches are upgraded non-destructively with workbook and worksheet selection metadata.

The importer currently supports `.xlsx` and `.csv`. Legacy `.xls` files are not supported. For best results, save older workbooks as `.xlsx` or CSV first.
