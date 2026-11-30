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
