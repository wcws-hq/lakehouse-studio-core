# Notifications

`from app.notify import emit` then `emit("job.failed", {"title": ..., "body": ..., "url": "/jobs/1/runs/2", "owner": "alice"})`.
Delivery runs on a worker thread and never raises. Events are listed in `events.py`.

* Audience: dashboard events go to the viewer list saved with "Notify viewers" (users, groups, emails); every other event goes
  to the user named in `owner` (falls back to the workspace owner).
* Channels per user and event (Settings > User > Notifications): in-app (`/api/notifications`), email through Apprise using the
  workspace mail server (`PUT /api/notifications/mail-server`, any `mailto://` or `mailtos://` URL), the user's own Apprise
  destinations, and Web Push.
* Web Push: VAPID keys are generated on first use in `data_dir('notify')` (`vapid_private.pem`, mode 600). The browser subscribes
  with `GET /api/notifications/push/public-key`; `frontend/public/sw.js` shows the message. Set `LAKEHOUSE_VAPID_SUBJECT`
  (`mailto:` or `https:` URL) for push services that require a real contact.
* Secrets (personal destination URLs, mail server URL, push subscription keys) are Fernet-encrypted with `data/notify/secret.key`.
* Every attempt is recorded in the delivery log (`GET /api/notifications/deliveries`).
