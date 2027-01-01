# AltGuard: `fingerprint_tampered` reason

- The AltGuard service can now send the risk reason `fingerprint_tampered` (a browser extension
  rewrites the APIs the fingerprint reads). Label added in the 5 locales, test and doc updated.
- No wire or consent change. Before the service enables its STUN server, `CONSENT_VERSION` must
  follow the new notice (see AltGuard `docs/deploiement.md`).
