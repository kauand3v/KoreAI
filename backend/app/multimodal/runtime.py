"""The multimodal runtime: what the backend builds when ``MULTIMODAL_ENABLED``
is on, and how media processing fits the existing service lifecycle.

:class:`MultimodalRuntime` holds the temporary media store, the consent
registry, the media usage meter, the speech router (``None`` until a
speech model is configured) and the concurrency limits. It plugs into the
same lifecycle as the orchestrator and the knowledge service
(:class:`app.main.Services`): it stops accepting new media work on a
shutdown signal, waits for work in progress during the grace period, and
removes every temporary file when it closes. While the app runs,
:meth:`MultimodalRuntime.start` sweeps stale temporary media every
``MEDIA_TMP_MAX_AGE_SECONDS / 2``, even when no request arrives.

:meth:`MultimodalRuntime.processing` is the one way to handle media in a
request. It refuses work while shutting down (``503``), checks the tenant's
allowed modalities (``403``), applies the concurrency limits (``429``) and
yields a private temporary workspace that is removed when the block ends.

Phase 7.0 adds no route. Phase 7.1 adds the audio routes
(:mod:`app.api.routes.audio`, behind ``VOICE_ENABLED``), which use the
runtime's :attr:`MultimodalRuntime.audio_notice` and its ``guardian`` (the
Guardian's output rules, applied to transcripts). Runs, agents, memory and
tools are unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING

from app.core.db import SQLiteDatabase
from app.core.llm.circuit import CircuitBreakers
from app.security.audit import AuditLog
from app.security.tenants import TenantPermissions

from .config import MultimodalSettings
from .consent import ConsentRegistry, InMemoryConsentStore, ProcessingNotice, SQLiteConsentStore
from .errors import MediaBusyError, MediaUnavailableError, ModalityNotAllowedError
from .formats import Modality
from .speech import SpeechRouter, SpeechToTextProvider
from .tempfiles import TempMediaStore, TempWorkspace
from .usage import InMemoryMediaUsageStore, MediaPriceTable, MediaUsageMeter, SQLiteMediaUsageStore

if TYPE_CHECKING:
    from app.agents.guardian import GuardianAgent

logger = logging.getLogger(__name__)

#: The actor of events the backend records by itself.
SYSTEM_ACTOR = "system"


class MediaSlots:
    """Media requests in progress, capped in total and per tenant."""

    def __init__(self, max_active: int, max_active_per_tenant: int | None = None):
        if max_active < 1:
            raise ValueError("max_active must be at least 1")
        if max_active_per_tenant is not None and max_active_per_tenant < 1:
            raise ValueError("max_active_per_tenant must be at least 1")
        self.max_active = max_active
        self.max_active_per_tenant = max_active_per_tenant
        self._per_tenant: dict[str | None, int] = {}
        self._total = 0

    @property
    def active(self) -> int:
        return self._total

    def active_for(self, tenant_id: str | None) -> int:
        return self._per_tenant.get(tenant_id, 0)

    @contextmanager
    def acquire(self, tenant_id: str | None) -> Iterator[None]:
        if self._total >= self.max_active:
            raise MediaBusyError("too many media requests in progress", retry_after=1)
        if (
            self.max_active_per_tenant is not None
            and self.active_for(tenant_id) >= self.max_active_per_tenant
        ):
            raise MediaBusyError(
                "too many media requests in progress for this tenant", retry_after=1
            )
        self._total += 1
        self._per_tenant[tenant_id] = self.active_for(tenant_id) + 1
        try:
            yield
        finally:
            self._total -= 1
            left = self._per_tenant[tenant_id] - 1
            if left:
                self._per_tenant[tenant_id] = left
            else:
                del self._per_tenant[tenant_id]


class MultimodalRuntime:
    def __init__(
        self,
        settings: MultimodalSettings,
        *,
        temp: TempMediaStore,
        consents: ConsentRegistry,
        usage: MediaUsageMeter,
        speech: SpeechRouter | None = None,
        tenant_permissions: TenantPermissions | None = None,
        guardian: GuardianAgent | None = None,
    ):
        self.settings = settings
        self.temp = temp
        self.consents = consents
        self.usage = usage
        self.speech = speech
        self.tenant_permissions = tenant_permissions
        #: Checks transcripts with the Guardian's output rules (credentials,
        #: blocked patterns) before they are returned.
        self.guardian = guardian
        #: What callers accept before audio goes to the speech provider;
        #: ``None`` without a speech model.
        self.audio_notice = audio_notice(settings)
        self.slots = MediaSlots(settings.max_active, settings.max_active_per_tenant)
        #: False from a shutdown signal on: new media work is refused (503).
        self.accepting = True
        self._idle = asyncio.Event()
        self._idle.set()
        #: How often the background sweep runs (see :meth:`start`).
        self.sweep_interval_seconds = temp.max_age_seconds / 2
        self._sweeper: asyncio.Task[None] | None = None
        self._sweep_round: asyncio.Future[int] | None = None

    def allows(self, tenant_id: str | None, modality: Modality) -> bool:
        if self.tenant_permissions is None:
            return True
        return self.tenant_permissions.allows_modality(tenant_id, modality.value)

    @asynccontextmanager
    async def processing(
        self, tenant_id: str | None, modality: Modality
    ) -> AsyncIterator[TempWorkspace]:
        """Admit one media request and give it a private temporary workspace."""
        if not self.accepting:
            raise MediaUnavailableError(
                "the server is shutting down and does not accept new media", code="shutting_down"
            )
        if not self.allows(tenant_id, modality):
            raise ModalityNotAllowedError(f"{modality} processing is not allowed for this tenant")
        with self.slots.acquire(tenant_id):
            self._idle.clear()
            try:
                async with self.temp.workspace() as workspace:
                    yield workspace
            finally:
                if self.slots.active <= 1:
                    # This request is the last one in progress (the slot is
                    # released right after this block).
                    self._idle.set()

    @property
    def sweeping(self) -> bool:
        """Whether the background sweep is running."""
        return self._sweeper is not None and not self._sweeper.done()

    def start(self) -> None:
        """Start sweeping stale temporary media in the background, so what a
        crashed process left is removed on time even when no request comes.
        Called by the app at startup (it needs a running event loop)."""
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep_periodically(), name="media-temp-sweep")

    async def _sweep_periodically(self) -> None:
        while True:
            await asyncio.sleep(self.sweep_interval_seconds)
            # The sweep runs in a thread, which cancelling this task cannot
            # stop: aclose() waits for the round in progress instead.
            self._sweep_round = asyncio.ensure_future(asyncio.to_thread(self.temp.sweep))
            self._sweep_round.add_done_callback(_report_sweep_failure)
            await asyncio.wait([self._sweep_round])

    def stop_accepting(self) -> None:
        self.accepting = False

    async def drain(self, grace_seconds: float) -> int:
        """Stop accepting and wait up to ``grace_seconds`` for media work in
        progress. Returns how many requests are still running; they are
        cancelled with their requests, and their workspaces removed then."""
        self.stop_accepting()
        if self.slots.active == 0:
            return 0
        try:
            async with asyncio.timeout(grace_seconds):
                await self._idle.wait()
        except TimeoutError:
            logger.warning(
                "media requests still in progress at shutdown count=%d", self.slots.active
            )
        return self.slots.active

    async def check_ready(self) -> None:
        """Readiness: a temporary workspace can be created."""
        await asyncio.to_thread(self.temp.check_writable)

    async def aclose(self) -> None:
        if self._sweeper is not None:
            self._sweeper.cancel()
            await asyncio.wait([self._sweeper])
        if self._sweep_round is not None and not self._sweep_round.done():
            # Finish the sweep in progress before the final cleanup, and
            # before the database its audit entry goes to is closed.
            await asyncio.wait([self._sweep_round])
        if self.speech is not None:
            await self.speech.aclose()
        try:
            self.temp.clear()
        except OSError as exc:
            # The rest of the shutdown (tools, cache, database) must still run.
            logger.error(
                "temporary media could not be cleared at shutdown error=%s: %s",
                type(exc).__name__,
                exc,
            )


def audio_notice(settings: MultimodalSettings) -> ProcessingNotice | None:
    """The processing notice for audio, from the speech chain, the region and
    ``AUDIO_NOTICE_EXTRA``. Any change to them changes its version."""
    chain = settings.speech_chain()
    if not chain:
        return None
    destinations = ", or if it is unavailable, ".join(
        f"{ref.provider} (model {ref.model})" for ref in chain
    )
    region = f", which processes it in {settings.stt_region}" if settings.stt_region else ""
    minutes = max(1, round(settings.tmp_max_age_seconds / 60))
    text = (
        f"Your audio file is sent to the speech-to-text provider {destinations}{region}, "
        "to be transcribed. This server keeps the audio only in temporary storage while "
        "your request is processed and deletes it when the request ends (at the latest "
        f"{minutes} minutes later if the server stops unexpectedly). It does not store the "
        "transcript: the text is returned to you only. Deleting the local copy does not "
        "delete anything the provider received: the provider's own data retention terms "
        "for its transcription service apply."
    )
    if settings.audio_notice_extra:
        text = f"{text}\n\n{settings.audio_notice_extra.strip()}"
    return ProcessingNotice(
        modality=Modality.AUDIO,
        providers=tuple(str(ref) for ref in chain),
        region=settings.stt_region,
        text=text,
    )


def _report_sweep_failure(round_: asyncio.Future[int]) -> None:
    # The next round tries again; readiness reports a lasting fault.
    if round_.cancelled():
        return
    exc = round_.exception()
    if exc is not None:
        logger.error("temporary media sweep failed error=%s: %s", type(exc).__name__, exc)


def build_multimodal_runtime(
    settings: MultimodalSettings,
    *,
    db: SQLiteDatabase | None = None,
    audit: AuditLog | None = None,
    tenant_permissions: TenantPermissions | None = None,
    speech_providers: Mapping[str, SpeechToTextProvider] | None = None,
    breakers: CircuitBreakers | None = None,
    prices: MediaPriceTable | None = None,
    guardian: GuardianAgent | None = None,
) -> MultimodalRuntime:
    """Build the runtime and prepare its temporary directory (sweeping what a
    previous process left). ``speech_providers`` are the speech-to-text
    adapters available by provider name; ``STT_MODEL`` must name one of them.

    A temporary directory that must not be used (``ValueError``) stops
    startup. One the file system refuses for now (``OSError``, e.g. a mount
    not there yet) does not: the backend starts, media requests answer
    ``media_storage_unavailable`` and the ``media_storage`` readiness check
    fails until the directory can be prepared on next use."""

    def on_sweep(count: int) -> None:
        if audit is not None:
            audit.record("media.temp_swept", actor=SYSTEM_ACTOR, details={"count": count})

    speech = None
    chain = settings.speech_chain()
    if chain:
        speech = SpeechRouter(
            speech_providers or {},
            chain,
            timeout_seconds=settings.stt_timeout_seconds,
            breakers=breakers,
        )
    temp = TempMediaStore(
        settings.tmp_dir, max_age_seconds=settings.tmp_max_age_seconds, on_sweep=on_sweep
    )
    try:
        temp.prepare()
    except OSError as exc:
        logger.error(
            "temporary media storage is unavailable at startup; media requests fail "
            "until it can be prepared error=%s: %s",
            type(exc).__name__,
            exc,
        )
    return MultimodalRuntime(
        settings,
        temp=temp,
        consents=ConsentRegistry(
            SQLiteConsentStore(db) if db is not None else InMemoryConsentStore(), audit=audit
        ),
        usage=MediaUsageMeter(
            prices or MediaPriceTable.from_env(),
            SQLiteMediaUsageStore(db) if db is not None else InMemoryMediaUsageStore(),
        ),
        speech=speech,
        tenant_permissions=tenant_permissions,
        guardian=guardian,
    )
