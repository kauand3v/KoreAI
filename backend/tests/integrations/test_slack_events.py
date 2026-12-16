"""Mentions start runs and get the result in the thread. Orchestrator with fake agents."""

import asyncio

from app.agents import AgentRegistry, GuardianAgent, GuardianPolicy
from app.core.llm import Usage
from app.integrations.slack import SlackEventHandler
from app.integrations.slack.events import BUSY_TEXT, HELP_TEXT
from app.orchestration import OrchestrationSettings, Orchestrator, Plan, Planner
from tests.runtime.conftest import FakeAgent, ScriptedClient

from .conftest import FakeSlack, slack_settings


class OneTaskPlanner(Planner):
    def __init__(self):
        super().__init__(ScriptedClient())

    async def plan(self, objective, agents, *, max_tasks, history=()):
        return Plan.single("analyst", objective), Usage()


def orchestrator(agent=None) -> Orchestrator:
    return Orchestrator(
        AgentRegistry([agent or FakeAgent("analyst")]),
        OneTaskPlanner(),
        guardian=GuardianAgent(GuardianPolicy(blocked_patterns=["forbidden"])),
        settings=OrchestrationSettings(review_results=False),
    )


def mention(text="<@U0BOT> analyse Q2", event_id="Ev1", **event):
    return {
        "type": "event_callback",
        "event_id": event_id,
        "authorizations": [{"user_id": "U0BOT", "is_bot": True}],
        "event": {
            "type": "app_mention",
            "user": "U0ALICE",
            "channel": "C0SALES",
            "text": text,
            "ts": "123.456",
        }
        | event,
    }


def handle(payloads, *, orch=None, slack=None, max_active=5, **settings):
    slack = slack or FakeSlack()
    orch = orch or orchestrator()
    handler = SlackEventHandler(
        slack_settings(**settings), slack.client(), orch, max_active_runs=max_active
    )

    async def go():
        for payload in payloads:
            await handler.process(payload)
        while orch.active_runs:  # noqa: ASYNC110 - runs finish in the background
            await asyncio.sleep(0.01)

    asyncio.run(go())
    return slack, orch


def test_a_mention_starts_a_run_and_the_result_is_posted_in_the_thread():
    agent = FakeAgent("analyst")
    slack, orch = handle([mention()], orch=orchestrator(agent), tenant_id="acme")

    assert agent.tasks[0].objective == "analyse Q2"
    (run,) = orch.store.list(tenant_id="acme")
    ack, result = slack.sent("chat.postMessage")
    assert ack["channel"] == "C0SALES" and ack["thread_ts"] == "123.456"
    assert ack["text"] == f"Working on it. _Run `{run.id}`_"
    assert result["thread_ts"] == "123.456"
    assert result["text"].startswith("analyst done")
    assert f"Run `{run.id}`" in result["text"]


def test_replies_in_an_existing_thread_stay_in_it():
    slack, _ = handle([mention(thread_ts="100.000")])
    assert {m["thread_ts"] for m in slack.sent("chat.postMessage")} == {"100.000"}


def test_failures_and_guardian_blocks_are_reported():
    slack, _ = handle([mention("<@U0BOT> a forbidden request")])

    (reply,) = slack.sent("chat.postMessage")
    assert reply["text"].startswith("Run failed: blocked by guardian")


def test_retried_deliveries_are_handled_once():
    agent = FakeAgent("analyst")
    handle([mention(), mention()], orch=orchestrator(agent))
    assert len(agent.tasks) == 1


def test_bots_edits_other_channels_and_other_events_are_ignored():
    agent = FakeAgent("analyst")
    slack, _ = handle(
        [
            mention(event_id="1", bot_id="B1"),
            mention(event_id="2", user="U0BOT"),
            mention(event_id="3", subtype="message_changed"),
            mention(event_id="4", channel="C0OTHER"),
            mention(event_id="5", type="message"),
            {"type": "url_verification", "challenge": "x"},
        ],
        orch=orchestrator(agent),
    )
    assert agent.tasks == [] and slack.calls == []


def test_an_empty_mention_gets_help_and_a_busy_server_says_so():
    slack, _ = handle([mention("<@U0BOT>   ")])
    assert slack.sent("chat.postMessage")[0]["text"] == HELP_TEXT

    agent = FakeAgent("analyst")
    slack, _ = handle([mention()], orch=orchestrator(agent), max_active=0)
    assert slack.sent("chat.postMessage")[0]["text"] == BUSY_TEXT
    assert agent.tasks == []


def test_other_user_mentions_are_kept_in_the_objective():
    agent = FakeAgent("analyst")
    handle(
        [mention("<@U0BOT> ask <@U0CAROL> about Q2 &amp; Q3 &lt;draft&gt;")],
        orch=orchestrator(agent),
    )
    assert agent.tasks[0].objective == "ask <@U0CAROL> about Q2 & Q3 <draft>"


def test_slack_errors_when_replying_do_not_break_the_run():
    slack = FakeSlack(fail={"chat.postMessage": "not_in_channel"})
    agent = FakeAgent("analyst")
    _, orch = handle([mention()], orch=orchestrator(agent), slack=slack)
    (run,) = orch.store.list()
    assert run.status == "completed"


def test_a_server_shutting_down_says_it_is_busy():
    # Phase 6: once the orchestrator drains for shutdown, mentions start no run.
    orch = orchestrator()
    orch.accepting = False
    slack, _ = handle([mention()], orch=orch)
    assert slack.sent("chat.postMessage")[0]["text"] == BUSY_TEXT
    assert orch.store.list() == []
