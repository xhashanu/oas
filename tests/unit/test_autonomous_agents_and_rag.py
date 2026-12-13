"""Unit tests for scoped tool registries, OTP+link broker, RAG memory, FunnelChecker, and anti-hallucination."""

from __future__ import annotations

import pytest

from oas.agents.tool_registry import get_tools_for_agent, is_tool_allowed
from oas.config import Settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.models import Base
from oas.db.uow import make_uow_factory
from oas.infra._browser_use_runner import verify_browser_completion_dom
from oas.infra.embedding_client import EmbeddingClient
from oas.infra.llm_gateway import LlmGateway
from oas.infra.redis_client import EventBusClient
from oas.infra.workspace_otp_broker import extract_otp_code, extract_verification_links
from oas.services.funnel_checker_service import FunnelCheckerService
from oas.services.meeting_service import MeetingService
from oas.services.memory_rag_service import (
    MemoryRagService,
    sanitize_fts5_query,
    sanitize_memory_text,
)
from oas.services.orchestrator_service import OrchestratorService
from oas.services.shared_context_service import SharedContextService


def test_scoped_tool_registry_isolation() -> None:
    for slug in ("atlas", "scout", "quill", "navigator", "sentinel", "sage", "nova", "forge", "pulse"):
        tools = get_tools_for_agent(slug)
        assert 3 <= len(tools) <= 10
    assert is_tool_allowed("quill", "create_email_draft") is True
    assert is_tool_allowed("quill", "delegate_agent_task") is False
    assert is_tool_allowed("sentinel", "verify_live_backlink_dom") is True
    assert is_tool_allowed("sentinel", "browser_fill_or_act") is False
    assert is_tool_allowed("nova", "tb24_db_patch_seo") is True
    assert is_tool_allowed("forge", "execute_github_awesome_pr") is True


def test_otp_broker_extracts_both_code_and_scored_verify_link() -> None:
    html = """
    <html><body>
      <p>Your verification code is <strong>482910</strong>.</p>
      <a href="https://example.org/unsubscribe?id=1">Unsubscribe</a>
      <a href="https://ct.sendgrid.net/ls/click?upn=abc&token=xyz">Verify your email</a>
    </body></html>
    """
    code = extract_otp_code("Your verification code is 482910.")
    links = extract_verification_links("", html)
    assert code == "482910"
    assert len(links) == 1
    assert "sendgrid.net" in links[0][0]
    assert links[0][1] == "Verify your email"


def test_fts5_sanitizer_and_secret_redaction() -> None:
    q = sanitize_fts5_query("https://toolbox24.org/avif-to-png AND NOT secret")
    assert '"toolbox24"' in q
    assert '"avif"' in q
    assert "NOT" not in q
    redacted = sanitize_memory_text("api_key=sk-1234567890abcdef123456 on example.com")
    assert "sk-1234567890" not in redacted
    assert "[REDACTED]" in redacted


def test_browser_completion_dom_gate_moderation_vs_hallucination() -> None:
    ok_live, reason_live = verify_browser_completion_dom(
        current_url="https://alternativeto.net/software/toolbox24/",
        result_url="https://alternativeto.net/software/toolbox24/",
        dom_text="Toolbox24 listing page",
        hrefs=["https://toolbox24.org/"],
        target_brand_domain="toolbox24.org",
    )
    assert ok_live is True and reason_live == "verified_live_dom"

    ok_mod, reason_mod = verify_browser_completion_dom(
        current_url="https://saasdirectory.io/submit/success",
        result_url="https://saasdirectory.io/submit/success",
        dom_text="Thank you for submitting! Your tool is under review by our moderators.",
        hrefs=[],
        target_brand_domain="toolbox24.org",
    )
    assert ok_mod is True and reason_mod == "pending_moderation"

    bad_ok, bad_reason = verify_browser_completion_dom(
        current_url="https://saasdirectory.io/login",
        result_url="https://example.com/your-username",
        dom_text="Please sign in to continue",
        hrefs=[],
        target_brand_domain="toolbox24.org",
    )
    assert bad_ok is False and bad_reason == "placeholder_or_auth_url"


@pytest.mark.asyncio
async def test_memory_rag_orchestrator_skip_and_meeting(tmp_path) -> None:
    db_path = tmp_path / "test_agents.db"
    cfg = Settings(
        env="test",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        memory_embedding_provider="none",
        llm_api_key=None,
    )
    engine = create_db_engine(cfg.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.exec_driver_sql(
            "CREATE VIRTUAL TABLE IF NOT EXISTS agent_memory_fts USING fts5("
            "content_text, domain, memory_type, content='agent_memory_chunks', content_rowid='id')"
        )
        await conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS agent_memory_ai AFTER INSERT ON agent_memory_chunks BEGIN "
            "INSERT INTO agent_memory_fts(rowid, content_text, domain, memory_type) "
            "VALUES (new.id, new.content_text, COALESCE(new.domain, ''), new.memory_type); END"
        )

    sf = create_session_factory(engine)
    uow_factory = make_uow_factory(sf)
    bus = EventBusClient(None)
    llm = LlmGateway(settings=cfg, uow_factory=uow_factory)
    rag = MemoryRagService(uow_factory=uow_factory, embedding_client=EmbeddingClient(cfg))
    shared_ctx = SharedContextService(uow_factory=uow_factory, bus=bus)

    await rag.ingest(
        memory_type="domain_gotcha",
        author_agent="navigator",
        domain="alternativeto.net",
        content_text="AlternativeTo requires tagline under 120 chars.",
        importance=8,
    )
    hits = await rag.retrieve(query="alternativeto.net tagline", agent_slug="navigator", domain="alternativeto.net")
    assert len(hits) == 1
    assert "120 chars" in hits[0]["content_text"]

    from oas.infra.http_safe import SafeHttpClient

    funnel_checker = FunnelCheckerService(
        uow_factory=uow_factory,
        http_client=SafeHttpClient(),
        shared_context=shared_ctx,
        memory_rag=rag,
    )
    meetings = MeetingService(
        uow_factory=uow_factory,
        llm=llm,
        shared_context=shared_ctx,
        memory_rag=rag,
    )
    orch = OrchestratorService(
        uow_factory=uow_factory,
        llm=llm,
        shared_context=shared_ctx,
        meeting_service=meetings,
        funnel_checker=funnel_checker,
        memory_rag=rag,
    )

    first = await orch.tick()
    assert first["status"] == "evaluated"
    second = await orch.tick()
    assert second["status"] == "skipped_unchanged"
    assert second["tokens_used"] == 0

    meeting = await meetings.convene_meeting(topic="Grow backlinks", participant_slugs=["atlas", "scout"])
    assert meeting["status"] == "completed"
    assert len(meeting["messages"]) == 2

    await engine.dispose()
