---
paths:
  - "ttstats/pingpong/push.py"
  - "ttstats/pingpong/notifications.py"
  - "ttstats/pingpong/notification_limits.py"
  - "ttstats/pingpong/templates/pingpong/sw.js"
  - "ttstats/pingpong/templates/pingpong/manifest.webmanifest"
  - "ttstats/pingpong/templates/pingpong/notification_settings.html"
  - "ttstats/pingpong/static/pingpong/js/push.js"
  - "ttstats/pingpong/management/commands/generate_vapid_keys.py"
  - "tests/e2e/pwa*.js"
---

# PWA and web push

`push.py` is the transport (talks to push services, prunes dead devices, never
raises). `notifications.py` is the vocabulary (what each event says, to whom).

- **Push is off unless `VAPID_PUBLIC_KEY` and `VAPID_PRIVATE_KEY` are set**; every
  send is then a no-op and the app emails as before. Rotating the keys
  unsubscribes every device.
- **`/sw.js` and `/manifest.webmanifest` are Django views at the site root.** A
  worker under `/static/` could only control `/static/`; the manifest needs
  `{% static %}` for hashed icon URLs. **Both render without the request**
  (`_RenderedWithoutRequestMixin`): the browser fetches them in the
  background, sometimes cookie-less, and a context processor's `get_token`
  minted a `csrftoken` that broke the next login (403, KAN-131 CI).
- **Registering the worker and supporting push are different capabilities.**
  iOS exposes `PushManager` only after install. `push.js` splits `swSupported`
  from `pushSupported`; don't re-merge them.
- **The endpoint is untrusted input that this server POSTs to.**
  `push.is_push_endpoint` allows only https on the known push services
  (`PUSH_SERVICE_HOSTS`, `PUSH_SERVICE_DOMAINS`) and gates it twice:
  `PushSubscribeView` refuses it (400, logged) and `send_to_subscription`
  never posts to, and prunes, a stored row that fails. A new browser push
  service must be added there. Redirects are never followed.
- **Push preferred, email as fallback.** Every `notify_*` returns the Player ids
  it reached; callers email the rest. A muted preference or failed send falls
  back to email.
- **Daily limits are enforced in `push.send_to_user`**, the one path every
  `notify_*` uses (`notification_limits.allow`). The cache holds per-kind and
  overall counters per user per UTC day, and they expire at UTC midnight.
  Defaults: `NOTIFICATION_DAILY_LIMITS = {'season_ended': 1}` and
  `NOTIFICATION_DAILY_CEILING = 50`, so existing kinds are unaffected in
  normal use. The limiter **fails closed**: if the cache errors, no push is
  sent. A suppressed push counts as not reached, so the caller emails instead,
  and the suppression is logged. Limits count only pushes that would really go
  out: muted kinds and users without a device don't count. The test push
  (`respect_preferences=False`) bypasses the limits.
- **A new `NotificationKind` needs a `push_<value>` field and a migration.**
  The settings page renders every kind. `test_push_views` fails for a kind
  with no field, because without the field it could not be muted.
- **`Match.result_notified_at` makes the result push exactly-once**
  (conditional `.update()` claim). Never set it by hand.
- The result push names the recipient's own achievements last ("... Unlocked:
  First Blood and 2 more."): a lock screen cuts the end. No kind of its own,
  which would be a second buzz for the same match.
- **Everything the worker caches, and the offline e2e rules**, live in
  `offline.md` (KAN-82 scoreboard, KAN-131 snapshots).
- **`push.js` is plain JS and fails closed**: every `[data-push-state]` block
  starts `hidden` and JS reveals exactly one.
- The CSRF cookie is `HttpOnly`, so `push.js` reads its token (and the public
  VAPID key) from the `push_config` json_script blob (`push_context`).
- `CSP_WORKER_SRC` and `CSP_MANIFEST_SRC` are named explicitly in `prod.py` and
  `PROD_CSP`.
- **Icons are committed PNGs** from `python scripts/make_icons.py` (needs
  Pillow, deliberately not in requirements.txt). Keep the filenames.
- `scripts/e2e_server.sh` exports a throwaway, committed VAPID pair so e2e runs
  see a configured server.
