# MEDISOKO 2.0 — remaining implementation backlog

This document distinguishes completed foundations from work still required. It is intentionally conservative: a data table or API is not considered a complete business capability until it is integrated into the user workflow and tested end to end.

## Delivered in this iteration
- Organisation profile fields for licence type, expiry and responsible person.
- Admin review decisions and notes through the API.
- Audit event table and initial audit events.
- Batch/lot records, expiry date, quantity, status, reasoned adjustments and movement listing.
- Restrained visual palette and flatter surface treatment.
- Regression tests for existing marketplace workflows and new API foundations.

## Next engineering stages

### 1. Pharmaceutical catalogue
- Product master with INN, brand, strength, dosage form, pack presentation, manufacturer and registration identifier.
- Explicit product registration status and source/effective date.
- Prevent invalid product equivalence during quote comparison.
- Data import pipeline with source provenance and human review.

### 2. Batch-aware stock as the source of truth
- Make batch balances authoritative for available stock.
- FEFO allocation with expiry policy configurable by product/customer.
- Reserve batches when orders are accepted; release reservations on cancellation.
- Prevent quarantined, recalled and expired batches from being quoted or allocated.
- Batch-level dispatch manifests and receiving confirmation.
- Reconcile batch balances with physical inventory and legacy aggregate stock.
- Record every receipt, sale, transfer, adjustment, write-off and return in a stock ledger.
- Migration and reconciliation report before retiring aggregate `price_lists` quantities.

### 3. Procurement and supplier comparison
- Landed cost including delivery and fees.
- Quote-level expiry/batch information from actual allocatable stock.
- Supplier service area, delivery commitments and terms.
- Partial fulfilment and split-order decision support.
- Supplier performance based on completed, reconciled transactions.

### 4. Fulfilment and disputes
- Separate supplier-dispatched and pharmacy-received events.
- Line-level received, short, damaged, rejected and substituted quantities.
- Evidence attachment and dispute workflow.
- Return authorisation and recall handling.
- Immutable event timeline.

### 5. Payments and credit
- Provider selection and sandbox integration.
- Payment intents, callbacks/webhooks, idempotency and reconciliation.
- Bank transfer reference workflow.
- Credit agreements, limits, due dates, partial payments and outstanding balances.
- No representation of payment as completed without provider confirmation or verified manual reconciliation.

### 6. Security and production engineering
- Move from custom `http.server` to a maintained application framework and production WSGI/ASGI server.
- PostgreSQL, migrations and concurrency-safe stock reservations.
- Secure cookies or carefully designed token lifecycle, CSRF protections where applicable, rate limiting and password reset.
- Role/permission matrix, admin workspace and immutable audit access controls.
- HTTPS, backups, restore drills, monitoring, alerting and incident procedures.
- Automated dependency and security review.

### 7. User experience
- Replace single-file frontend with maintainable components and typed API contracts.
- Dedicated pharmacy, wholesaler and admin workspaces.
- Signature quotation comparison experience.
- Responsive mobile-first workflows, accessible controls, clear empty/error/loading states.
- Kinyarwanda/French/English localisation and low-bandwidth optimisation.
- CSV/XLSX inventory import and export.

## Production gate
Do not onboard real pharmaceutical transactions until Rwanda-specific regulatory requirements have been reviewed by qualified professionals, establishment licences and product registration data have authoritative verification procedures, batch stock is integrated into fulfilment, and security/payment/deployment controls have been independently reviewed.
