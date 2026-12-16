# Session: Welcome image (MDY-213)

**Date:** 2026-12-14
**Agent:** Claude Code
**Branch:** `feature/welcome-image` (from `main`; nothing committed or pushed from the session)
**Ticket:** MDY-213 — « [BOT] Bienvenue — Générer et joindre l'image de bienvenue »

## Summary

`welcome_channel` messages can now carry a generated banner: the newcomer's round
avatar, their name and a line of text, on a preset colour, a custom colour or an
uploaded picture. The banner is attached to the message and shown inside the same
Components V2 container through a media gallery. It is configured from `/config`,
and the existing **Send a test** button renders it for whoever clicks.

The image never costs the welcome message: a missing / stale / unreadable
background, a failed avatar download, a render error or timeout, a missing
*Attach Files* permission, or Discord refusing the upload all end with the message
sent without the image and the reason logged.

## What was done

- **Renderer** (`tools/welcome_image.py`, pure Pillow, Inter Bold from
  `assets/fonts`): banner 1000 × 360, supersampled round avatar with a ring, text
  colour chosen by WCAG luminance, dark veil over uploaded pictures, name / text
  shrunk then cut with `…`, characters the font cannot draw dropped (no empty
  boxes), lettered disc when the avatar is missing.
- **Saving the images**: `prepare_background` runs an upload through the existing
  safe decoder (`tools/image_ops.py`: pixel guard, first frame, EXIF dropped),
  flattens transparency, cover-crops to the banner size and re-encodes a small
  JPEG. New table `welcome_images` (PK `guild_id, entry_id`, `BYTEA`) +
  `WelcomeImageRepository`; the guild config only stores the sha256 and a render
  refuses a row whose hash differs. The row is written **before** the config that
  references it (validation checks it exists) and rolled back if the save is refused;
  every `/config` save prunes rows of removed messages.
- **Config** (`modules/welcome_channel.py`): optional `image` object per message
  (`enabled`, `background_type`, `background_preset`, `background_color`,
  `background_image`, `text`), additive — existing configs stay valid, schema
  version unchanged. Validation (text length, colour range, stored picture exists
  and matches), and `attach_files` added to the channel requirements only when the
  image is on.
- **Discord container**: `build_welcome_view(..., image_filename=…)` adds a
  `MediaGallery` (`attachment://welcome.png`, alt text) inside the accent
  container; `post_entry` is the single send path for real joins and the test button.
- **/config**: *Image* section + button on the manage screen (current setting shown
  as text since a Modal displays nothing), `WelcomeImageModal` (Modal V2, 5 labels:
  mode, preset, hex colour, text, file upload).
- **Resource limits**: renders run in `asyncio.to_thread` behind a semaphore of 2,
  15 s timeout each, 5 s avatar download.
- **i18n**: 5 locales (`modules.welcome_channel.image.*` + 3 validation errors).
- **Docs**: `WELCOME_MESSAGES.md` §7, `DATABASE.md` §21, `CLAUDE.md` structure,
  `assets/fonts/README.md`.
- **Tests**: `tests/test_welcome_image.py`.

## Files modified

- New: `tools/welcome_image.py`, `db/repositories/welcome_images.py`,
  `tests/test_welcome_image.py`, this log.
- Modified: `modules/welcome_channel.py`, `modules/configs/welcome_channel_config.py`,
  `db/base.py`, `locales/{fr,en-US,es-ES,pt-BR,de}.json`,
  `docs/features/WELCOME_MESSAGES.md`, `docs/infra/DATABASE.md`, `CLAUDE.md`,
  `assets/fonts/README.md`.

## Decisions

- **Stored in PostgreSQL, not as a URL.** Discord attachment URLs expire and the bot
  has no object storage; at ≈ 100–200 kB per image and 5 messages per server a
  `BYTEA` row is the smallest thing that is durable. The config keeps a hash, not a
  path, so a stale reference degrades to "no image" instead of showing the wrong one.
- **No external background URL on the bot side.** The ticket mentions an
  "inaccessible background": here that is a missing / stale / corrupt stored row.
  Fetching arbitrary URLs would need SSRF handling for little gain; MDY-214 (backend)
  owns the dashboard upload endpoint and can write the same table.
- **Image is opt-in per message and disabled by default**, so nothing changes for
  existing servers.
- **Old module model.** This is written on the current module system (no
  `CONFIG_SCHEMA`). MDY-262 (porting the Shades module foundation to `main`) is not
  merged; the image part will need adapting to it afterwards.

## Known issues / follow-ups

- MDY-214: dashboard upload endpoint must write `welcome_images` with the same
  normalisation and delete the row when it removes a message (a dashboard save does
  not prune).
- MDY-215: dashboard settings and preview.
- Emoji / CJK / Arabic in names are dropped from the banner (font coverage).
- Animated avatars and backgrounds are drawn from their first frame.
- `/config` image modal has no live preview; the **Send a test** button is the preview.

## Addendum (2026-12-16): MDY-214 — upload endpoint

MDY-214 is a `[BCK]` ticket and no backend repository is reachable from here, so the
upload endpoint lives in the bot's own internal API, which already shares the
PostgreSQL database and the picture normaliser (decision: work in this repo, on this
branch).

- New `internal_api/routes/welcome.py`: `PUT/GET/DELETE /welcome/{guild_id}/{entry_id}/background`.
  Raw image body, `image/*` only, 8 MiB cap enforced while streaming, decoding in a
  worker thread (semaphore of 2), same `prepare_background` as `/config`, refuses
  unknown messages (no orphan rows). It stores the picture and returns the sha256;
  the caller then writes the config (the bot's validation checks it).
- New `tests/internal_api/test_welcome_routes.py` (33 tests: formats, size, bomb, auth,
  unknown entry, DB failures, read-back with ETag, idempotent delete, round trip with
  `validate_config`).
- Docs: `WELCOME_MESSAGES.md` §8 (routes, error table, order of operations),
  `CLAUDE.md`, `internal_api/server.py` docstring.
- The ticket's "background URL" option is a content hash (`background_image`) rather
  than a link: nothing expires and nothing can point at a third-party host.
- Follow-up for the backend/dashboard (MDY-215): proxy the upload to these routes,
  keep the `image` object when rewriting an entry, `DELETE` the picture when a message
  is removed. The bot-side deployment must expose `INTERNAL_API_SECRET` to the backend
  (already the case for `/status` and `/automod/rules_check`).

