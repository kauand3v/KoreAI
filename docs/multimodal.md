# Multimodal capabilities (Phase 7)

Phase 7 adds voice, images and documents to the agent runtime, in approved
stages, each behind its own approval:

| Stage | Scope | Status |
| --- | --- | --- |
| 7.0 Foundation | Contracts, provider interfaces, validation, temporary storage, consent and usage records, lifecycle wiring | Implemented, off by default (`MULTIMODAL_ENABLED`) |
| Voice | Audio upload and transcription (REST, `multipart/form-data`) | Planned, waits for approval |
| Images | Image input and understanding | Planned |
| Documents | Document ingestion and understanding | Planned |
| Multimodal workflows | Agents, tools, memory and orchestration with media | Planned |

Real-time voice, live audio streaming and voice conversations are out of
scope. This page describes what Phase 7.0 provides and the rules every
later stage follows.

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

No speech-to-text adapter ships with Phase 7.0. `STT_MODEL` is refused at
startup until the voice stage adds the first one.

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
| `media_too_large` | 413 | Larger than the size limit (checked from `Content-Length` before reading, and while reading) |
| `unsupported_media_type` | 415 | Format not recognised or not accepted, or the declared type or extension disagrees with the content |
| `duration_unreadable` / `duration_too_short` / `duration_too_long` | 422 | Duration unknown or outside the limits (unknown durations are refused, not guessed) |
| `media_unprocessable` | 422 | The provider rejected the content itself (not retried elsewhere) |
| `no_speech_detected` | 422 | The transcription came back empty |
| `modality_not_allowed` | 403 | The tenant may not use this modality |
| `consent_required` | 428 | The caller has not accepted the current processing notice |
| `too_many_media_requests` | 429 | The concurrency limit is reached |
| `provider_misconfigured` | 502 | Every provider refused the configured credentials |
| `provider_error` | 502 | A provider adapter failed in a way it does not describe (a bug); not retried elsewhere |
| `media_unavailable` / `shutting_down` | 503 | No provider could answer (an open circuit gives `Retry-After`), or the server is stopping |
| `media_storage_unavailable` | 503 | Temporary media storage cannot be used (see "Readiness" above) |
| `provider_timeout` | 504 | Every provider timed out |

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

- **Authentication and roles.** Media routes will reuse the existing
  authentication and roles (the voice decision): no new permission.
- **Tenant permissions.** The tenant permissions file
  (`TENANT_PERMISSIONS_PATH`) accepts `"modalities"` per tenant, among
  `"audio"`, `"image"` and `"document"`, or `"*"` (the default). An empty
  list keeps a tenant out of media processing; unknown values stop the
  backend at startup.
- **Audit.** New actions: `consent.accepted`, `consent.revoked`,
  `media.temp_swept`. Events never contain media or text.
- **Isolation.** Consent and usage are per tenant; workspaces are per
  request and private.

## Data kept, and for how long

| Data | Where | How long |
| --- | --- | --- |
| Uploaded media | Temporary workspace (`MEDIA_TMP_DIR`) | Until its request ends; at most `MEDIA_TMP_MAX_AGE_SECONDS` after a crash |
| Consent | `media_consents` (SQLite) | Until revoked |
| Usage | `media_usage` (SQLite) | Kept, like the token ledger |
| Audit events | `audit_events` (SQLite, append-only) | Kept |

## Transcripts and the run lifecycle

Runs cannot be deleted today: with `MEMORY_ENABLED` every run, including its
objective, is kept in SQLite. The voice stage therefore returns transcripts
to the caller and stores none, and never starts a run by itself: a
transcript reaches the run history only if a client submits it as a run's
objective. Ephemeral runs, or deletion of runs with a retention period, are
architectural changes proposed for decision before voice is enabled in
production; neither is part of Phase 7.0.
