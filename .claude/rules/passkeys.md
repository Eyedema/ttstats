---
paths:
  - "ttstats/pingpong/templates/pingpong/passkey_management.html"
  - "ttstats/pingpong/templates/registration/**"
  - "ttstats/pingpong/views.py"
  - "ttstats/pingpong/admin.py"
  - "ttstats/ttstats/settings/base.py"
  - "tests/e2e/account-pages*"
---

# Passkeys

- Optional WebAuthn/FIDO2 via django-otp + django-otp-webauthn.
- **Use localhost, not 127.0.0.1**, in dev; WebAuthn rejects IP addresses.
  HTTPS is required in production.
- django-otp-webauthn's scripts swap a `...-placeholder` for one of two
  templates and find everything by id. Required, each once per page:
  `passkey-registration-placeholder`, `passkey-register-button`,
  `passkey-register-status-message` (settings page);
  `passkey-verification-placeholder`, `passkey-verification-button`,
  `passkey-verification-status-message` (login); and a
  `<template id="...-available-template">` and `...-unavailable-template`.
- **The buttons are only in the templates** (KAN-184), so no script means no
  dead button. On login the password button is the red one as rendered; the
  `[data-passkey-ready]` rule demotes it once the passkey button is there.
  `.has-passkeys` reserves that height: change both together.
- The scripts set the button's `textContent` (keep its icon outside it) and show
  the status by adding `.visible`, which each page's `<style>` turns into
  `display:block`.
- `account-pages*.spec.js`, user `e2e-account` (`account.json`). The full
  ceremony is in `.desktop`: only Chromium has a virtual authenticator, and
  `settings/e2e.py` must name the server's port as the allowed origin.
- `PasskeyManagementView` handles a missing `django_otp_webauthn` with try/except.
- **DRF renders JSON only** (`REST_FRAMEWORK` in `base.py`): `rest_framework` is
  not in `INSTALLED_APPS`, so its HTML renderer would turn a browser GET on
  `/webauthn/*` into a 500 instead of a 405.
- Admin inline: staff can view and delete passkeys but cannot add them.
