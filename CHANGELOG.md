# Medisoko update — Inventory redesign

## Wholesaler Inventory
- Replaced the wholesaler's **Price list** label and compact price rows with an Inventory workspace.
- Added full-pack quantity, loose-unit quantity, wholesale pack price, loose-unit price, low-stock threshold and availability controls.
- Added search and stock filters for available, low-stock and unavailable products.
- Added per-product inventory summaries and stock-value estimates.

## Pharmacy purchasing
- Added a pack-versus-loose-unit selector for products that contain multiple sale units per pack.
- Quotations prefill the corresponding pack or unit price.
- The API validates inventory before accepting an available quote and again when an order is placed.
- Orders deduct full packs or normalize loose-unit counts back into packs plus loose units.

## Database and setup
- Added non-destructive SQLite schema migrations for existing databases.
- Added an idempotent `seed.py` with the 30-product catalogue and local demo accounts.
- Added API integration and frontend end-to-end tests.


## 2026-11-28 — Quotation outcome notifications

- Added a configurable quotation response window (6, 12, 24 or 48 hours; 24-hour default), separate from the delivery-needed date.
- Persisted per-wholesaler outcomes: won, lost, missed, declined and cancelled.
- Automatically marks unanswered invitations as missed when the response deadline passes, or when the pharmacy awards the order before that deadline.
- Added a dedicated Missed requests tab, a clear failure explanation, missed-deadline dashboard count and win/loss performance figures.
- Added 30-second in-app polling for newly missed outcomes while a wholesaler is signed in.
- Prevented late quote submissions and edits with a clear response-deadline message.
- Preserved privacy: wholesalers see only their own quote/order details and their own outcome.
- Added SQLite migrations for response deadlines and outcome columns without deleting existing records; legacy requests receive a fresh 24-hour response window on upgrade.


## 2026-11-28 — Missed notification acknowledgement and same-day delivery

- Added a per-wholesaler `missed_seen_at` timestamp and an authenticated acknowledgement endpoint.
- Opening a missed request, or opening the Missed filter, acknowledges the alert; the Requests navigation badge and dashboard alert clear for acknowledged outcomes.
- Missed requests remain in the Missed history and continue to count in performance statistics; acknowledgement does not erase the loss.
- Fixed same-day delivery: `delivery_days = 0` is now a valid whole-number value, while negative, fractional and boolean values remain invalid.
- Updated delivery labels to display “same day” instead of “0 days”.
- Added migration, API and frontend regression coverage for both fixes.


## 2026-12-01 — MEDISOKO Smart Import engine foundation

- Added staged `.xlsx` and UTF-8 `.csv` import parsing (5 MB, 1,000-row and 60-column limits); `.xls` is explicitly unsupported for now.
- Added conservative column detection, editable column mappings, original-row preservation and normalized staging values.
- Added validation, conservative catalogue matching, manual product matching, row editing, exclusion and re-inclusion.
- Added pharmacy procurement commit from matched rows into the existing requisition workflow, with selected wholesalers and the existing 24-hour quote deadline.
- Added role/purpose checks, organisation ownership checks, import event history and one-time commit protection.
- Inventory imports can be staged and validated with batch/expiry requirements but do not yet update live inventory.
- Added `openpyxl` dependency and focused Smart Import regression tests.
- No existing request, quote, order or inventory records are rewritten by an upload.

## Smart Import UI integration — 2026-12-01
- Added a pharmacy-facing **Import Excel** entry point to the Orders workspace.
- Added the guided upload and review workspace for `.xlsx` and `.csv` files, with file-size/type checks and server-side staging.
- Added editable column mapping, row-level correction, manual catalogue matching, exclusion/restoration, and wholesaler selection before procurement commit.
- Kept spreadsheet uploads staged: no requisition is created until the user explicitly confirms the accepted matched rows.
- Added clear status counts and row validation feedback; retained the existing manual requisition builder.


## Smart Import v3 — Spreadsheet Explorer

- Replaced first-ten-row header guessing with complete workbook staging.
- Reads every worksheet in XLSX files and retains original cell positions, including blank leading columns.
- Added worksheet selection, preview pagination, optional header-row selection, explicit data start/end rows, and user-controlled column mapping.
- Added support for spreadsheets without headings.
- Increased upload limits to 25 MB for XLSX and 15 MB for CSV; raised HTTP request size to account for base64 encoding.
- Added ZIP expansion safety checks and workbook dimensions/cell-count limits.
- Replaced prompt-based row editing with an inline multi-field editor.
- Added regression coverage for non-A1 tables, multiple worksheets, no-header files, and non-contiguous source columns.
## Public entry and wholesaler discovery — 2026-12-07
- Added a public landing page with top text navigation, a responsive landscape medicine image, an overview of the service, and paths to sign in or create an account.
- Added a pharmacy/wholesaler account creation screen backed by the existing registration endpoint; wholesaler registrations can supply usual working days.
- Added a backward-compatible `working_days` organisation field, profile editing for wholesaler schedules, and weekday filtering for pharmacies. Existing demo wholesalers receive an example Monday-to-Friday schedule; real organisations remain unset until configured.
- Added wholesaler search, favourite-only and works-today filters, distance sort/radius controls, and a comparable historical quote-price index. Approximate distance is calculated between mapped district centres and shown as unavailable when location data is missing.
- Added responsive image derivatives for the landing and account pages while retaining the original source photographs in `Images/`.
- Documented the distance and price estimates and attributed the Rwanda district coordinates to the CC BY 4.0 administrative divisions dataset.
- Existing completed purchase records remain unchanged; they are stored history and are not recreated by the seed script.

