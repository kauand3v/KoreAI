"""Media usage: per-minute prices, a ledger per tenant, never raising."""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from app.core.db import SQLiteDatabase
from app.multimodal import (
    InMemoryMediaUsageStore,
    MediaPrice,
    MediaPriceTable,
    MediaUsageMeter,
    SQLiteMediaUsageStore,
)

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


def test_prices_from_env():
    table = MediaPriceTable.from_env(
        {
            "MEDIA_PRICES": '{"openai/gpt-transcribe": {"per_minute": 0.0045}, '
            '"local/*": {"per_minute": 0}}',
            "LLM_PRICE_CURRENCY": "EUR",
        }
    )
    assert table.currency == "EUR"
    assert table.cost("openai", "gpt-transcribe", 120) == pytest.approx(0.009)
    assert table.cost("local", "whisper", 60) == 0
    assert table.cost("openai", "other", 60) is None
    assert MediaPriceTable.from_env({}).prices == {}


@pytest.mark.parametrize(
    "raw, message",
    [
        ("{", "not valid JSON"),
        ("[]", "must be a JSON object"),
        ('{"openai/x": {"per_minute": -1}}', "invalid"),
        ('{"openai/x": {"per_minute": 1, "input": 2}}', "invalid"),
        ('{"OpenAI": {"per_minute": 1}}', "must be '<provider>/<model>'"),
    ],
)
def test_invalid_prices_are_refused(raw, message):
    with pytest.raises(ValueError, match=message):
        MediaPriceTable.from_env({"MEDIA_PRICES": raw})


def test_invalid_currency_is_refused():
    with pytest.raises(ValueError, match="three-letter"):
        MediaPriceTable(currency="dollars")


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryMediaUsageStore()
    return SQLiteMediaUsageStore(SQLiteDatabase(tmp_path / "usage.db"))


def test_meter_records_and_totals_per_tenant(store):
    clock = [T0]
    prices = MediaPriceTable({"openai/gpt-transcribe": MediaPrice(per_minute=0.0045)})
    meter = MediaUsageMeter(prices, store, clock=lambda: clock[0])
    first = meter.record(
        "transcription",
        provider="openai",
        model="gpt-transcribe",
        seconds=60,
        size_bytes=1000,
        tenant_id="acme",
    )
    assert first.cost == pytest.approx(0.0045)
    clock[0] = T0 + timedelta(hours=1)
    meter.record(
        "transcription",
        provider="openai",
        model="gpt-transcribe",
        seconds=30,
        size_bytes=500,
        tenant_id="acme",
    )
    meter.record(
        "transcription",
        provider="local",
        model="whisper",
        seconds=10,
        size_bytes=100,
        tenant_id="acme",
    )
    meter.record(
        "transcription",
        provider="openai",
        model="gpt-transcribe",
        seconds=600,
        size_bytes=1,
        tenant_id="globex",
    )
    totals = {(t.provider, t.model): t for t in meter.totals(tenant_id="acme")}
    assert totals[("openai", "gpt-transcribe")].items == 2
    assert totals[("openai", "gpt-transcribe")].seconds == 90
    assert totals[("openai", "gpt-transcribe")].cost == pytest.approx(0.00675)
    assert totals[("local", "whisper")].unpriced_items == 1
    recent = meter.totals(tenant_id="acme", since=T0 + timedelta(minutes=30))
    assert sum(t.items for t in recent) == 2
    assert meter.currency == "USD"


def test_a_failing_ledger_is_logged_not_raised(caplog):
    class Broken(InMemoryMediaUsageStore):
        def add(self, record):
            raise RuntimeError("disk full")

    meter = MediaUsageMeter(MediaPriceTable(), Broken())
    record = meter.record(
        "transcription", provider="a", model="b", seconds=1, size_bytes=1, tenant_id=None
    )
    assert record.cost is None
    assert "media usage not recorded" in caplog.text
    assert caplog.records[0].levelno == logging.ERROR
