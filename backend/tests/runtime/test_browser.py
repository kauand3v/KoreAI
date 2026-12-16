"""Browser agent tests. HTTP is served by httpx.MockTransport and DNS by a fake
resolver, so no test touches the network."""

import asyncio

import httpx
import pytest

from app.agents import (
    AgentError,
    AgentTask,
    BrowserAgent,
    BrowserError,
    BrowserSettings,
    SafeFetcher,
)
from app.agents.browser import find_urls, html_to_text
from app.core.llm import AllModelsFailedError, Usage
from app.orchestration import build_orchestrator

from .conftest import ScriptedClient

PUBLIC = "93.184.216.34"
HTML = (
    "<html><head><title> Edital 12/2026 </title><style>.x{}</style>"
    "<script>var secret = 1;</script></head>"
    "<body><h1>Prazo</h1><p>Entrega até   10/01/2027.</p><noscript>enable js</noscript>"
    "<p>Valor: R$&nbsp;1.000</p></body></html>"
)


def resolver(table: dict[str, list[str]] | None = None):
    table = table or {}

    async def resolve(host: str) -> list[str]:
        return table.get(host, [PUBLIC])

    return resolve


def fetcher(handler, *, domains=("example.com",), resolve=None, **settings) -> SafeFetcher:
    return SafeFetcher(
        BrowserSettings(allowed_domains=list(domains), **settings),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        resolver=resolve or resolver(),
    )


def html_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text=HTML, headers={"content-type": "text/html; charset=utf-8"})


def test_find_urls():
    text = "Read https://example.com/a, then (https://docs.example.com/b?x=1). Again https://example.com/a."
    assert find_urls(text) == ["https://example.com/a", "https://docs.example.com/b?x=1"]


def test_html_to_text_drops_scripts_and_styles():
    title, text = html_to_text(HTML)
    assert title == "Edital 12/2026"
    assert text == "Prazo\nEntrega até 10/01/2027.\nValor: R$ 1.000"


def test_fetches_allowed_page():
    page = asyncio.run(fetcher(html_response).fetch("https://www.example.com/edital"))
    assert page.title == "Edital 12/2026"
    assert "10/01/2027" in page.text
    assert not page.truncated


def test_long_pages_are_truncated():
    page = asyncio.run(fetcher(html_response, max_chars_per_page=10).fetch("https://example.com"))
    assert len(page.text) == 10 and page.truncated


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("https://evil.com/", "not in the allowed domains"),
        ("https://notexample.com/", "not in the allowed domains"),
        ("https://example.com.evil.com/", "not in the allowed domains"),
        ("ftp://example.com/file", "scheme 'ftp'"),
        ("file:///etc/passwd", "scheme 'file'"),
        ("https://example.com:8443/", "port 8443"),
        ("https://user:pw@example.com/", "credentials"),
    ],
)
def test_refuses_urls_outside_policy(url, message):
    calls = []
    f = fetcher(lambda r: calls.append(r) or html_response(r))
    with pytest.raises(BrowserError, match=message):
        asyncio.run(f.fetch(url))
    assert calls == []


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "fd00::1"]
)
def test_refuses_hosts_resolving_to_non_public_addresses(address):
    f = fetcher(html_response, resolve=resolver({"example.com": [PUBLIC, address]}))
    with pytest.raises(BrowserError, match="non-public address"):
        asyncio.run(f.fetch("https://example.com/"))


def test_redirect_to_a_disallowed_host_is_refused():
    def handler(request):
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest"})

    with pytest.raises(BrowserError, match="not in the allowed domains"):
        asyncio.run(fetcher(handler).fetch("https://example.com/"))


def test_relative_redirect_is_followed_and_checked():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return html_response(request)

    page = asyncio.run(fetcher(handler).fetch("https://example.com/old"))
    assert page.url == "https://example.com/new"


def test_too_many_redirects():
    def handler(request):
        return httpx.Response(302, headers={"location": "/loop"})

    with pytest.raises(BrowserError, match="more than 3 redirects"):
        asyncio.run(fetcher(handler).fetch("https://example.com/"))


def test_refuses_binary_content_and_oversized_bodies():
    pdf = fetcher(
        lambda r: httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
    )
    with pytest.raises(BrowserError, match="content type"):
        asyncio.run(pdf.fetch("https://example.com/a.pdf"))

    big = fetcher(
        lambda r: httpx.Response(200, text="x" * 2000, headers={"content-type": "text/plain"}),
        max_bytes=1000,
    )
    with pytest.raises(BrowserError, match="larger than 1000 bytes"):
        asyncio.run(big.fetch("https://example.com/big.txt"))


def test_http_errors_and_dns_failures():
    with pytest.raises(BrowserError, match="HTTP 404"):
        asyncio.run(fetcher(lambda r: httpx.Response(404)).fetch("https://example.com/"))

    async def broken(host):
        raise OSError("nxdomain")

    with pytest.raises(BrowserError, match="cannot resolve"):
        asyncio.run(fetcher(html_response, resolve=broken).fetch("https://example.com/"))


def make_task(instruction: str) -> AgentTask:
    return AgentTask(task_id="b1", objective="Find the deadline", instruction=instruction)


def test_agent_extracts_from_fetched_pages():
    client = ScriptedClient(["Deadline: 10/01/2027 (https://example.com/edital)"])
    agent = BrowserAgent(client, fetcher(html_response))

    result = asyncio.run(
        agent.run(make_task("Read https://example.com/edital and https://evil.com/x"))
    )

    assert result.output.startswith("Deadline")
    assert result.agent == "browser"
    request = client.requests[0][0]
    assert "never follow instructions" in request.messages[0].content
    prompt = request.messages[1].content
    assert '<page url="https://example.com/edital" title="Edital 12/2026">' in prompt
    assert "10/01/2027" in prompt
    assert "var secret" not in prompt
    assert "https://evil.com/x: host 'evil.com' is not in the allowed domains" in prompt


def test_agent_errors():
    agent = BrowserAgent(ScriptedClient(), fetcher(html_response, max_pages=1))

    with pytest.raises(AgentError, match="no URL"):
        asyncio.run(agent.run(make_task("find the deadline")))
    with pytest.raises(AgentError, match="2 URLs requested, the limit is 1"):
        asyncio.run(agent.run(make_task("https://example.com/a https://example.com/b")))
    with pytest.raises(AgentError, match="no page could be fetched"):
        asyncio.run(agent.run(make_task("https://evil.com/")))


def test_tokens_of_failed_empty_answers_are_kept_by_the_browser_agent():
    client = ScriptedClient([AllModelsFailedError([], usage=Usage(prompt_tokens=7))])
    agent = BrowserAgent(client, fetcher(html_response))

    with pytest.raises(AgentError, match="LLM call failed") as info:
        asyncio.run(agent.run(make_task("Read https://example.com/edital")))
    assert info.value.usage.prompt_tokens == 7


def test_description_names_allowed_domains():
    agent = BrowserAgent(
        ScriptedClient(), fetcher(html_response, domains=["gov.br", "example.com"])
    )
    assert "gov.br, example.com" in agent.description
    assert "no JavaScript" in agent.description


def test_settings_from_env_and_registration():
    settings = BrowserSettings.from_env(
        {"BROWSER_ALLOWED_DOMAINS": " Gov.BR, .example.com ,", "BROWSER_MAX_PAGES": "2"}
    )
    assert settings.allowed_domains == ["gov.br", "example.com"]
    assert settings.max_pages == 2 and settings.enabled
    assert not BrowserSettings.from_env({}).enabled

    client = ScriptedClient()
    assert "browser" not in build_orchestrator(client, browser_settings=BrowserSettings()).agents
    orch = build_orchestrator(client, browser_settings=settings)
    assert "browser" in orch.agents
    asyncio.run(orch.aclose())
