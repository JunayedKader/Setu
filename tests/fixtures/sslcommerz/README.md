# SSLCommerz recorded payloads

Sandbox-shaped replies and IPNs for `tests/test_payments_sslcommerz.py`, following the field names
in SSLCommerz's v4 developer docs. No real credentials: `store_id` is the dummy `test-store`, and the
tests replace `tran_id`, `amount` and `verify_sign` per test (the signature depends on the test
store password).

To replace them with real captures from a sandbox payment, copy the IPN body from the `PaymentEvent`
admin/DB row (secrets are already redacted there) and the validation reply under its
`verification` key, then swap any real IDs for dummy ones.

| File | What it is |
|---|---|
| `session_success.json` | `POST /gwprocess/v4/api.php` reply |
| `ipn_valid.json` | IPN form fields for a successful payment |
| `validation_valid.json` | `GET /validator/api/validationserverAPI.php` reply |
| `query_valid.json` | `GET /validator/api/merchantTransIDvalidationAPI.php?tran_id=…` reply |
| `refund_success.json` | `GET /validator/api/merchantTransIDvalidationAPI.php?bank_tran_id=…` reply |
