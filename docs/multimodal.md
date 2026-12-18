# Multimodal capabilities (Phase 7)

Phase 7 adds voice, images and documents to the agent runtime, in approved
stages, each behind its own approval:

| Stage | Scope | Status |
| --- | --- | --- |
| 7.0 Foundation | Contracts, provider interfaces, validation, temporary storage, consent and usage records, lifecycle wiring | Implemented, off by default (`MULTIMODAL_ENABLED`) |
| 7.1 Voice | Audio upload and transcription (REST, `multipart/form-data`) | Implemented, off by default (`VOICE_ENABLED`) |
| 7.2a Image attachments | Upload, sanitisation and storage of images with retention (no model input yet) | Implemented, off by default (`ATTACHMENTS_ENABLED`) |
| 7.2b Images for models | Images as model input (message parts, adapters, capabilities) | Planned |
| Documents | Document ingestion and understanding | Planned |
| Multimodal workflows | Agents, tools, memory and orchestration with media | Planned |

Real-time voice, live audio streaming and voice conversations are out of
scope. This page describes what Phases 7.0, 7.1 and 7.2a provide and the
rules every later stage follows.

## What Phase 7.0 is, and is not

Phase 7.0 is groundwork with no user-facing feature. It adds no route, no
dependency and no change to runs, agents, memory or tools. With
`MULTIMODAL_ENABLED=false` (the default) none of it is built; with it on,
the backend builds the multimodal runtime and its two tables, and the API
(OpenAPI document) stays exactly the same.

| Module (`backend/app/multimodal/`) | Responsibility |
| --- | --- |
| `formats.py` | Recognises media by content (signature bytes): MP3, WAV, Ogg, FLAC, M4A/MP4 audio; PNG, JPEG, GIF, WebP; PDF |
| `validation.py` | Size limit while reading (`read_limited`), format, declared type and extension checks (`identify`), duration limits (`check_duration`) |
| `errors.py` | One error per refusal or failure, with a stable code and HTTP status |
| `tempfiles.py` | Private temporary workspaces with guaranteed cleanup, and a sweep |
| `speech.py` | Provider-neutral speech-to-text interface and router (fallback, timeouts, circuit breakers) |
| `consent.py` | Versioned processing notices and recorded consent |
| `usage.py` | Per-minute usage and cost of media processing |
| `runtime.py` | Admission (shutdown, tenant modality, concurrency) and the service lifecycle |

Phase 7.1 adds these modules and the audio routes (see "Voice" below):

| Module | Responsibility |
| --- | --- |
| `providers/openai.py` | The OpenAI speech-to-text adapter (`openai/<model>`) |
| `providers/__init__.py` | Builds the adapters `STT_MODEL` and `STT_FALLBACK_MODELS` name |
| `upload.py` | Bounded `multipart/form-data` parsing in memory (no spooling to disk) |
| `duration.py` | Duration read from the audio file's headers |
| `app/api/routes/audio.py` | `/api/v1/audio/*`: notice, consent, transcription, usage |

Phase 7.2a adds:

| Module | Responsibility |
| --- | --- |
| `images.py` | Decodes an uploaded image with the four allowed decoders only, checks its pixels, drops its metadata, reduces and re-encodes it |
| `attachments.py` | `attachments` table, private image files under `ATTACHMENTS_DIR`, expiry and purge |
| `app/api/routes/attachments.py` | `/api/v1/attachments`: upload, list, metadata, content, delete |

A model of a provider without an adapter (anything but `openai/...` today)
stops startup.

## Configuration

Media settings are read only when `MULTIMODAL_ENABLED=true`, which needs
`RUNS_API_ENABLED` (media requests use the runs API's authentication).

| Variable | Purpose | Default |
| --- | --- | --- |
| `MULTIMODAL_ENABLED` | Build the multimodal foundation | `false` |
| `MEDIA_TMP_DIR` | Absolute directory of its own for temporary media files (`/tmp` itself is refused) | `/tmp/koreai-media` |
| `MEDIA_TMP_MAX_AGE_SECONDS` | Age after which a leftover workspace is swept (60 to 86400); the background sweep runs every half of it | `900` |
| `MEDIA_MAX_ACTIVE` / `MEDIA_MAX_ACTIVE_PER_TENANT` | Media requests processed at once, in total / per tenant (empty: no per-tenant limit) | `4` / `2` |
| `AUDIO_MAX_BYTES` | Largest audio upload, in bytes | `25000000` |
| `AUDIO_MIN_SECONDS` / `AUDIO_MAX_SECONDS` | Accepted audio duration | `0.5` / `600` |
| `AUDIO_FORMATS` | Accepted audio formats, comma-separated, among `mp3`, `wav`, `ogg`, `flac`, `m4a` | all five |
| `STT_MODEL` / `STT_FALLBACK_MODELS` | Speech-to-text model and fallbacks, as `<provider>/<model>` | none |
| `STT_TIMEOUT_SECONDS` | Time limit per transcription attempt | `120` |
| `STT_REGION` | Where the provider processes audio, shown in the processing notice | none |
| `MEDIA_PRICES` | Prices per minute, JSON: `{"openai/gpt-transcribe": {"per_minute": 0.0045}}` (`provider/*` allowed), in `LLM_PRICE_CURRENCY` | none |
| `VOICE_ENABLED` (7.1) | Mount the audio routes; needs `MULTIMODAL_ENABLED` and `STT_MODEL` | `false` |
| `OPENAI_API_KEY` | Key for `openai/...` speech models (the chat models' key, reused) | none |
| `OPENAI_STT_BASE_URL` (7.1) | Base URL of the OpenAI speech API, e.g. a regional domain for data residency | `OPENAI_BASE_URL` |
| `MEDIA_UPLOAD_TIMEOUT_SECONDS` (7.1) | Time to receive an upload once it holds a processing slot (`408 upload_timeout` after) | `120` |
| `ATTACHMENTS_ENABLED` (7.2a) | Mount the attachment routes; needs `MULTIMODAL_ENABLED` | `false` |
| `IMAGE_MAX_BYTES` (7.2a) | Largest image upload, in bytes | `5000000` |
| `IMAGE_MAX_PIXELS` (7.2a) | Most pixels an image may decode to (a JPEG is measured after decoding at a reduced scale) | `24000000` |
| `IMAGE_MAX_SIDE` (7.2a) | Longest side of the stored image; larger images are reduced | `1568` |
| `IMAGE_FORMATS` (7.2a) | Accepted image formats among `png`, `jpeg`, `webp`, `gif` | all four |
| `ATTACHMENTS_DIR` (7.2a) | Absolute, private directory of the stored images | `attachments` next to `SQLITE_PATH` (`/data/attachments` in production) |
| `ATTACHMENTS_RETENTION_DAYS` (7.2a) | Days an attachment is kept before it is deleted | `7` |
| `ATTACHMENTS_MAX_PER_TENANT` (7.2a) | Attachments a tenant may keep at once (`409` beyond) | `1000` |
| `AUDIO_NOTICE_EXTRA` (7.1) | Text added to the audio processing notice (e.g. the provider's retention terms in your contract); changing it changes the notice version | none |

Speech models get their own circuit breakers with the chat models'
thresholds (`LLM_CIRCUIT_FAILURES`, `LLM_CIRCUIT_COOLDOWN_SECONDS`).

`25000000` bytes is the 25 MB limit of OpenAI's transcription endpoint, in
decimal bytes so it stays under the limit either way it is counted.

## Temporary storage and cleanup

Uploaded media is never written to the database, a log, a trace, the cache
or a backup, and is not kept after the request that brought it. When a step
needs the content as a file (to read its duration, or to send it to a
provider), it goes into a workspace of the temporary media store:

1. **Location.** `MEDIA_TMP_DIR`, which must be an absolute path, not a
   symbolic link, and a directory of its own: a shared directory such as
   `/tmp` itself (world-writable or sticky) stops startup. The backend
   creates it with mode `0700` (and tightens it to `0700` if others could
   read it). In the production Compose stack `/tmp` is a `tmpfs`, so the
   default `/tmp/koreai-media` lives in memory and never reaches the `/data`
   volume or its backups. Keep it off persistent or shared volumes.
2. **One workspace per request.** A directory with a random name and mode
   `0700`; files in it are created exclusively (never overwriting, never
   through a link) with mode `0600` and random names. The client's file
   name is never used: only its extension is compared with the content.
3. **Removal at the end of the request, whatever happens.** The workspace
   is removed when its request ends: success, error, timeout, client
   disconnect or cancellation. The removal runs in a `finally` block and
   does not await, so a second cancellation cannot skip it. A file write
   runs in a thread that a cancellation cannot stop: if the request is
   cancelled during one, the workspace is removed as soon as the write has
   finished, instead of racing it.
4. **Sweep of leftovers.** A crash can leave a workspace behind. At startup,
   then every `MEDIA_TMP_MAX_AGE_SECONDS / 2` in the background (also when
   no request arrives), and when a workspace is opened if a sweep is due,
   the store's own entries (`req-*` workspaces and `ready-*` readiness
   probes) older than `MEDIA_TMP_MAX_AGE_SECONDS` that no request holds are
   removed (links are removed, never followed). Nothing else under the root
   is ever touched, and nothing is swept unless the root was prepared and is
   still a private directory: a root replaced since (by a link or a shared
   directory) is not swept, and preparing it again on next use refuses it.
   Each sweep that removed something is logged and audited as
   `media.temp_swept` (actor `system`, with the count).
5. **Shutdown.** On a shutdown signal new media requests are refused (`503`,
   code `shutting_down`); requests in progress get `SHUTDOWN_GRACE_SECONDS`;
   then the background sweep stops (a round in progress is let finish) and
   every workspace left under the root is removed. If that cleanup fails,
   the error is logged and the rest of the shutdown still runs.
6. **Readiness.** With the flag on, `GET /ready` reports `media_storage`
   (whether a workspace can be created). It is optional: when it fails,
   media requests fail but runs keep working, so the instance stays ready
   and reports `degraded`. If the directory cannot be prepared at startup
   because the file system refuses (a mount not there yet, no permission),
   the backend still starts: media requests answer
   `media_storage_unavailable` (`503`) and the check fails until the
   directory can be prepared, which is tried again on each use and each
   readiness check.

Deleting the local file does not delete anything a provider received: what
a provider keeps is governed by that provider's terms for the endpoint
used, which the processing notice states (see below).

## Errors

Every media refusal or failure answers its HTTP status with
`{"detail": "<message>", "code": "<code>"}`. `detail` is the field every
other API error already has; `code` is stable and meant for clients.
Messages never contain media content or transcribed text. Errors that may
succeed later carry `Retry-After`.

| Code | Status | Meaning |
| --- | --- | --- |
| `media_empty` | 422 | The upload has no content |
| `malformed_upload` | 422 | The multipart body cannot be read, or a field is missing, repeated or unknown |
| `invalid_language` | 422 | The language hint is not an ISO 639 code |
| `upload_timeout` | 408 | The upload did not arrive within `MEDIA_UPLOAD_TIMEOUT_SECONDS` |
| `image_unreadable` | 422 | The image cannot be decoded |
| `image_too_large` | 422 | The image has more pixels than `IMAGE_MAX_PIXELS` (or trips Pillow's decompression-bomb check) |
| `attachment_not_found` | 404 | No such attachment for this tenant, or it expired |
| `attachment_quota_exceeded` | 409 | The tenant keeps `ATTACHMENTS_MAX_PER_TENANT` attachments already |
| `attachment_storage_unavailable` | 503 | Attachments cannot be written or read |
| `media_too_large` | 413 | Larger than the size limit (checked from `Content-Length` before reading, and while reading) |
| `unsupported_media_type` | 415 | Format not recognised or not accepted, or the declared type or extension disagrees with the content |
| `duration_unreadable` / `duration_too_short` / `duration_too_long` | 422 | Duration unknown or outside the limits (unknown durations are refused, not guessed) |
| `media_unprocessable` | 422 | The provider rejected the content itself (not retried elsewhere) |
| `no_speech_detected` | 422 | The transcription came back empty |
| `transcript_rejected` | 422 | The Guardian found a credential or a blocked pattern in the transcription; the text is not returned |
| `modality_not_allowed` | 403 | The tenant may not use this modality |
| `consent_required` | 428 | The caller has not accepted the current processing notice |
| `notice_outdated` | 409 | The notice version sent to `POST /api/v1/audio/consent` is not the current one |
| `too_many_media_requests` | 429 | The concurrency limit is reached |
| `provider_misconfigured` | 502 | Every provider refused the configured credentials |
| `provider_error` | 502 | A provider adapter failed in a way it does not describe (a bug); not retried elsewhere |
| `media_unavailable` / `shutting_down` | 503 | No provider could answer (an open circuit gives `Retry-After`), or the server is stopping |
| `media_storage_unavailable` | 503 | Temporary media storage cannot be used (see "Readiness" above) |
| `provider_timeout` | 504 | Every provider timed out |
| `client_disconnected` | 499 | The client left before the answer; the provider call was cancelled (logged and audited only: nobody receives it) |

## Speech-to-text interface

A provider adapter implements `SpeechToTextProvider.transcribe(model,
request)` and raises the provider errors of the LLM layer
(`app.core.llm.errors`), so outages, rate limits, rejected credentials and
invalid requests mean the same for speech as for chat. Consumers only use
`SpeechRouter.transcribe(request)`, which:

- tries `STT_MODEL`, then each of `STT_FALLBACK_MODELS`, each with
  `STT_TIMEOUT_SECONDS`, skipping models whose circuit is open;
- falls back on outages, timeouts, rate limits, rejected credentials and
  unusable answers, and does not retry an invalid request elsewhere;
- refuses an empty transcript (`no_speech_detected`) without trying the
  next model;
- turns an unexpected error in an adapter (a bug) into `provider_error`
  without trying the next model, dropping the original error so that a
  message quoting the provider's answer cannot reach logs or traces;
- never caches: text derived from audio is not written to Redis or memory
  caches;
- logs failures with provider, model and error type only, never the
  provider's message (which could echo content) or file paths.

A `Transcript` carries the text, the language the provider detected (or
was told), the duration when reported, and the provider and model.

## Consent and processing notices

Before media is sent to an external provider, the caller must have accepted
the current processing notice for that modality. A `ProcessingNotice`
states the modality, the provider chain (`<provider>/<model>`, in order),
the region and the text shown to people. Its version is a hash of all of
these: a new text, another model or provider (including a fallback) or
another region gives a new version, and earlier acceptances no longer
count (`428 consent_required`).

Consent is recorded per tenant, per principal (the API key, or
`shared-key`) and per modality in the `media_consents` table. Accepting and
revoking are audited (`consent.accepted`, `consent.revoked`); revoking
removes the records, and the audit log keeps the history. Records hold
identifiers and the notice version only.

## Usage and cost

Media processing billed per minute is recorded in the `media_usage` table,
not in the token ledger: tenant, provider, model, seconds, bytes and cost
(from `MEDIA_PRICES`; a model without a price is recorded with no cost).
Recording never raises.

## Governance

- **Authentication and roles.** The audio routes reuse the existing
  authentication and roles: no new permission (see "Voice" below). Image
  attachments add two permissions: `attachments:read` (viewer and up) and
  `attachments:write` (member and up).
- **Tenant permissions.** The tenant permissions file
  (`TENANT_PERMISSIONS_PATH`) accepts `"modalities"` per tenant, among
  `"audio"`, `"image"` and `"document"`, or `"*"` (the default). An empty
  list keeps a tenant out of media processing; unknown values stop the
  backend at startup.
- **Audit.** New actions: `consent.accepted`, `consent.revoked`,
  `media.temp_swept` (7.0), `audio.transcribed`, `audio.rejected` (7.1),
  `attachment.uploaded`, `attachment.rejected`, `attachment.deleted`,
  `attachment.expired` (7.2a).
  Events never contain media, file names or transcribed text.
- **Isolation.** Consent and usage are per tenant; workspaces are per
  request and private.

## Voice: audio upload and transcription (Phase 7.1)

A REST upload API: the client sends a recorded audio file and gets its
transcription back in the same response. There is no streaming, no
WebSocket and no real-time conversation.

### Enabling it

```
RUNS_API_ENABLED=true
MULTIMODAL_ENABLED=true
VOICE_ENABLED=true
STT_MODEL=openai/gpt-transcribe          # or whisper-1, gpt-4o-transcribe, gpt-4o-mini-transcribe
OPENAI_API_KEY=...                       # the chat models' key is reused
MEDIA_PRICES={"openai/gpt-transcribe": {"per_minute": 0.0045}}   # optional
```

The backend refuses to start with `VOICE_ENABLED` but no `STT_MODEL`, with
an `openai/...` model but no `OPENAI_API_KEY`, or with a model of a
provider that has no adapter. With `VOICE_ENABLED=false` (the default) the
routes do not exist and the OpenAPI document is unchanged.

### Endpoints

All are under `/api/v1/audio`, use the existing authentication (an API key,
or the shared key with `X-Tenant-ID`) and act for the key's tenant.

| Method and path | Permission (roles) | Purpose |
| --- | --- | --- |
| `GET /notice` | `runs:read` (viewer and up) | The processing notice: `version`, `modality`, `providers`, `region`, `text`, and whether this key has `accepted` it |
| `POST /consent` | `runs:write` (member and up) | Accept a notice: `{"notice_version": "..."}`; `409 notice_outdated` if it is not the current one |
| `DELETE /consent` | `runs:write` | Withdraw the acceptance (`204`) |
| `POST /transcriptions` | `runs:write` | Transcribe one audio file |
| `GET /usage` | `usage:read` (admin) | Transcription minutes and cost for the tenant (`?since=`) |

The path follows the API's existing `/api/v1` prefix rather than
`/v1/audio/transcriptions`.

### Transcribing

```
curl -X POST https://koreai.example/api/v1/audio/transcriptions \
  -H "Authorization: Bearer $KOREAI_KEY" \
  -F file=@meeting.m4a -F language=pt
```

The body is `multipart/form-data` with exactly one file in `file` and,
optionally, a language hint in `language` (an ISO 639 code: `pt`, `en`,
`zh-tw`...). Any other field, a second file or a repeated field is refused
(`malformed_upload`). The answer:

```json
{
  "text": "Bom dia, vamos começar a reunião.",
  "language": "pt",
  "duration_seconds": 312.4,
  "provider": "openai",
  "model": "gpt-transcribe",
  "notice_version": "8c9b928338efaf77",
  "format": "m4a",
  "size_bytes": 4718592
}
```

`language` is the language the provider detected, or the hint when the
provider does not report one (`null` when neither). `duration_seconds` is
read from the file's headers.

### Supported formats and limits

| Format | Recognised by | Duration read from |
| --- | --- | --- |
| MP3 (`audio/mpeg`) | ID3 tag or MPEG frame sync | Xing/VBRI header or frames |
| WAV (`audio/wav`) | `RIFF....WAVE` | `fmt`/`data` chunks |
| Ogg Opus or Vorbis (`audio/ogg`) | `OggS` | last page's granule position |
| FLAC (`audio/flac`) | `fLaC` | `STREAMINFO` |
| M4A/MP4 audio (`audio/mp4`) | `ftyp` box | `mvhd` box |

`AUDIO_FORMATS` narrows the list. The format comes from the content; a
declared type or extension that disagrees is refused (`415`). Limits:
`AUDIO_MAX_BYTES` (25 MB), `AUDIO_MIN_SECONDS` to `AUDIO_MAX_SECONDS`
(0.5 to 600 s), `MEDIA_UPLOAD_TIMEOUT_SECONDS` (120 s) to receive the body,
and `MEDIA_MAX_ACTIVE` / `MEDIA_MAX_ACTIVE_PER_TENANT` requests at once
(`429` with `Retry-After` beyond). A file whose duration cannot be read is
refused (`duration_unreadable`), never guessed.

### What happens to a request, in order

1. Authentication, role, tenant (existing dependencies). A refusal is
   audited as `access.denied`.
2. The notice must be configured and accepted by this key for this tenant
   (`428 consent_required`).
3. Admission: not shutting down, the tenant may use `audio`, a processing
   slot is free.
4. The body is parsed while it arrives, in memory: a `Content-Length` above
   the limit is refused before reading, and the file part is cut off at
   `AUDIO_MAX_BYTES` (`413`). Nothing is spooled to the system's temporary
   directory.
5. The content is identified, written to the request's private workspace
   (`0600` file, random name), and its duration read from its headers.
6. Only then is the audio sent to the provider, as `audio.<ext>` (the
   client's file name never leaves the server). If the client disconnects
   meanwhile, the provider call is cancelled.
7. The workspace is removed (whatever happened), usage is recorded, and
   the text is checked by the Guardian (the same credential and
   blocked-pattern rules as model output). A match withholds the text
   (`422 transcript_rejected`).
8. The answer is returned. The text is not stored anywhere.

### Provider: OpenAI

`POST {OPENAI_STT_BASE_URL or OPENAI_BASE_URL}/audio/transcriptions`:

- `gpt-transcribe`: `json`; the detected languages come back in
  `languages`, a hint goes in `languages[]`.
- `whisper-1` (legacy; OpenAI retires it on 2027-02-26): `verbose_json`,
  which adds the duration and the language name (only codes are passed on).
- `gpt-4o-transcribe`, `gpt-4o-mini-transcribe`: `json`, hint in
  `language`.

A rate limit, a `5xx` or a network error is tried once more after a short
wait; the router then falls back to `STT_FALLBACK_MODELS`. Rejected
credentials answer `502 provider_misconfigured`; audio the provider refuses
answers `422 media_unprocessable`. None of the provider's messages reach the
client, the logs or the audit log.

### Processing notice

Built from the speech chain, `STT_REGION` and `AUDIO_NOTICE_EXTRA`, for
example:

> Your audio file is sent to the speech-to-text provider openai (model
> gpt-transcribe), to be transcribed. This server keeps the audio only in
> temporary storage while your request is processed and deletes it when
> the request ends (at the latest 15 minutes later if the server stops
> unexpectedly). It does not store the transcript: the text is returned to
> you only. Deleting the local copy does not delete anything the provider
> received: the provider's own data retention terms for its transcription
> service apply.

Put the retention terms you agreed with the provider (for instance zero
data retention, or the region of an OpenAI project with data residency) in
`AUDIO_NOTICE_EXTRA`; a change gives the notice a new version and every
caller accepts it again.

### Audit and usage

- `audio.transcribed`, `success`: size, format, header duration, the
  duration the provider reported (`provider_seconds`, when it does),
  provider and model. `failure`: the same plus the error `code` (and the
  Guardian `rules` for `transcript_rejected`).
- `audio.rejected`, `denied`: the error code of a refusal before the
  provider (consent, tenant modality, size, format, duration, malformed
  body, slow upload).
- Usage (`media_usage`) bills the larger of the header duration and the
  duration the provider reports, so a file whose headers understate its
  length is billed for what was processed. An empty transcription is
  billed too (the provider processed the audio).
- The target of both audit actions is the notice version.

### Reverse proxy

Let the proxy pass bodies up to `AUDIO_MAX_BYTES` plus a little (e.g.
`client_max_body_size 26m;` in nginx) to `/api/v1/audio/transcriptions`
only, and allow a read timeout above `STT_TIMEOUT_SECONDS` plus the upload
time (e.g. `proxy_read_timeout 300s;`). See [deployment](deployment.md).

### Dependencies

Phase 7.1 adds two Python packages: `python-multipart` (Apache-2.0, at
least 0.0.31, which fixes the 2026 denial-of-service advisories) for the
multipart parser, and `tinytag` (MIT, pure Python) to read durations.

## Image attachments (Phase 7.2a)

Phase 7.2a stores images that a later stage (7.2b) will let runs send to
models. Nothing in 7.2a sends an image anywhere: no provider, no consent
notice and no usage cost are involved yet.

### Enabling it

```
RUNS_API_ENABLED=true
MULTIMODAL_ENABLED=true
ATTACHMENTS_ENABLED=true
```

With `ATTACHMENTS_ENABLED=false` (the default) the routes do not exist, no
directory is created and the OpenAPI document is unchanged. Turning it off
later leaves stored images and rows in place until they are deleted (no
purge runs while it is off).

### Endpoints

| Method and path | Permission (roles) | Purpose |
| --- | --- | --- |
| `POST /api/v1/attachments` | `attachments:write` (member and up) | Upload one image as `multipart/form-data` in `file`; `201` with its metadata |
| `GET /api/v1/attachments` | `attachments:read` (viewer and up) | The tenant's attachments, newest first (`?limit=`, at most 200) |
| `GET /api/v1/attachments/{id}` | `attachments:read` | One attachment's metadata |
| `GET /api/v1/attachments/{id}/content` | `attachments:read` | The stored (sanitised) image |
| `DELETE /api/v1/attachments/{id}` | `attachments:write` | Delete it now (`204`) |

```
curl -X POST https://koreai.example/api/v1/attachments \
  -H "Authorization: Bearer $KOREAI_KEY" -F file=@photo.jpg
```

```json
{
  "id": "6f1c2b0e9a8d4c7b8e5f3a2d1c0b9a87",
  "kind": "image",
  "filename": "photo.jpg",
  "format": "jpeg",
  "mime_type": "image/jpeg",
  "size_bytes": 284311,
  "width": 1568,
  "height": 1176,
  "sha256": "9b1f...",
  "created_at": "2026-12-18T12:00:00Z",
  "expires_at": "2026-12-25T12:00:00Z"
}
```

An attachment of another tenant, an expired one and a malformed id all
answer `404 attachment_not_found`, the same as one that never existed.
Uploading is refused for a tenant whose `modalities` do not include
`image` (`403`); reading and deleting stay possible.

### What happens to an upload

1. Authentication, role, tenant; admission (not shutting down, tenant may
   use `image`, a processing slot is free).
2. The body is parsed in memory with the same bounded parser as audio:
   `IMAGE_MAX_BYTES` (5 MB) for the file, `MEDIA_UPLOAD_TIMEOUT_SECONDS`
   to receive it, one file in `file` and nothing else.
3. The quota is checked (`ATTACHMENTS_MAX_PER_TENANT` live attachments).
4. The format comes from the content's signature; the declared type and
   extension must agree (`415`).
5. Pillow opens it with only the matching decoder (PNG, JPEG, WebP or GIF),
   so a crafted file cannot reach any other decoder (EPS, TIFF, PSD...).
   A JPEG far larger than needed is decoded at 1/2, 1/4 or 1/8 scale. More
   than `IMAGE_MAX_PIXELS` pixels, or Pillow's own decompression-bomb
   warning, is refused (`image_too_large`) before the pixels are decoded.
6. Only the first frame is kept; the EXIF orientation is applied; every
   piece of metadata is dropped (EXIF and GPS, XMP, ICC profile, comments,
   PNG text); the longest side is reduced to `IMAGE_MAX_SIDE` (1,568 px).
7. The pixels are encoded again: JPEG (quality 90) for JPEG and opaque
   WebP sources, PNG otherwise. The upload itself is never written
   anywhere.
8. The new image is written to `ATTACHMENTS_DIR/<tenant>/<id>` (`0600`,
   in a `0700` tenant directory, under a temporary name then renamed; no
   link is followed), then its row is added.

Decoding runs in a worker thread. The client's file name is kept only for
display (last path component, control characters removed, at most 255
characters); it is never used as a path and never written to the audit log.

### Retention and deletion

- Each attachment expires `ATTACHMENTS_RETENTION_DAYS` (7) after upload.
  Expired attachments disappear from every read at once.
- A purge runs at startup and then every hour: it deletes expired rows and
  their files, and removes files under tenant directories that have no row
  and are older than an hour (an upload interrupted between its two
  writes, or a deletion whose file removal failed). It is audited as
  `attachment.expired` (actor `system`, with the count).
- `DELETE /api/v1/attachments/{id}` deletes the row at once and then the
  file (the purge retries a file that could not be removed).
- The SQLite backup (`python -m app.core.backup`) holds attachment rows
  (metadata), not images. A snapshot of the whole `/data` volume does hold
  the images: keep such snapshots no longer than the retention you promise.
- Cascading deletion with conversations and runs comes with 7.2b, when
  attachments are first linked to them.

### Served images

`GET .../content` answers the stored image with `X-Content-Type-Options:
nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`,
`Cache-Control: private, no-store` and an `inline` disposition named after
the id, never the client's file name.

### Dependencies

Phase 7.2a adds `pillow` (MIT-CMU), at least 13.0.0, the release that fixes
the 2026 security advisories.

## Data kept, and for how long

| Data | Where | How long |
| --- | --- | --- |
| Uploaded media | Process memory while it is received, then the temporary workspace (`MEDIA_TMP_DIR`) | Until its request ends; at most `MEDIA_TMP_MAX_AGE_SECONDS` after a crash |
| Transcribed text | The HTTP response only | Not kept: not in the database, logs, traces, caches or runs |
| Audio and text at the provider | The provider (OpenAI for `openai/...`) | The provider's terms for its transcription endpoint (see the processing notice); deleting the local copy does not delete them |
| Uploaded image, as sent | Process memory while it is received and decoded | Until its request ends: never written anywhere |
| Image attachment (sanitised copy) | `ATTACHMENTS_DIR/<tenant>/<id>` (`/data` volume in production) | `ATTACHMENTS_RETENTION_DAYS` (7), or until deleted; purged hourly |
| Attachment metadata (display name, sizes, SHA-256, uploader, dates) | `attachments` (SQLite) | Same as the image |
| Consent | `media_consents` (SQLite) | Until revoked |
| Usage | `media_usage` (SQLite): tenant, provider, model, seconds, bytes, cost | Kept, like the token ledger |
| Audit events | `audit_events` (SQLite, append-only): metadata only | Kept |

## Transcripts and the run lifecycle

Runs cannot be deleted today: with `MEMORY_ENABLED` every run, including its
objective, is kept in SQLite. The voice stage (7.1) therefore returns
transcripts to the caller and stores none, and never starts a run by itself:
a transcript reaches the run history only if a client submits it as a run's
objective, and then it is kept like any other objective. Ephemeral runs, or
deletion of runs with a retention period, are architectural changes
proposed for decision before transcripts are routinely sent as run
objectives in production; neither is part of Phases 7.0 or 7.1.
