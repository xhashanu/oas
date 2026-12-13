"""Unified Typer CLI for OAS v2.0."""

from __future__ import annotations

import asyncio
import json
import secrets
import signal
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import typer
from alembic import command
from alembic.config import Config as AlembicConfig
from cryptography.fernet import Fernet

from oas.config import get_settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.migrate import ensure_database_migrated
from oas.db.uow import AsyncUnitOfWork
from oas.observability import configure_logging, get_logger

app = typer.Typer(name="oas", help="OAS v2.0 Autonomous Multi-Agent & Workspace Host CLI")
db_app = typer.Typer(name="db", help="Database migrations, seeding, and key generation")
config_app = typer.Typer(name="config", help="Inspect and update DB-backed OAS runtime config")
ops_app = typer.Typer(name="ops", help="Operational remediation and maintenance commands")
app.add_typer(db_app, name="db")
app.add_typer(config_app, name="config")
app.add_typer(ops_app, name="ops")

DEFAULT_SEED_QUERIES: list[tuple[str, str, int]] = [
    ('intitle:"resources" "unit conversion" site:.edu', "broken_link", 80),
    ('intitle:"physics" "converter" "links" site:.edu', "broken_link", 75),
    ('intitle:"engineering" "calculators" site:.edu', "broken_link", 70),
    ('"libguides" "unit converter" OR "metric conversion" site:.edu', "libguide", 85),
    ('inurl:libguides "conversion" "calculator" site:.edu', "libguide", 85),
    ('intitle:"resources" ("pdf converter" OR "pdf tools") site:.edu', "broken_link", 75),
    ('intitle:"resources" ("image converter" OR "webp" OR "avif") site:.org', "broken_link", 75),
    ('intitle:"developer tools" ("json formatter" OR "base64" OR "regex tester") site:.org', "broken_link", 72),
    ('intitle:"calculators" ("torque" OR "pressure" OR "temperature") site:.edu', "broken_link", 78),
    ('"toolbox24" -site:toolbox24.org -site:toolbox24.at', "brand_mention", 90),
]


def _alembic_config(database_url: str | None = None) -> AlembicConfig:
    repo_root = Path(__file__).resolve().parents[2]
    ini_path = repo_root / "alembic.ini"
    cfg = AlembicConfig(str(ini_path))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url or get_settings().database_url)
    return cfg


@db_app.command("upgrade")
def db_upgrade(
    revision: str = typer.Argument("head", help="Target Alembic revision"),
    database_url: str | None = typer.Option(None, help="Override OAS_DATABASE_URL"),
) -> None:
    """Apply Alembic database migrations."""
    settings = get_settings()
    target_url = database_url or settings.database_url
    if target_url.startswith("sqlite+aiosqlite:///"):
        db_file = Path(target_url.removeprefix("sqlite+aiosqlite:///"))
        db_file.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(_alembic_config(target_url), revision)
    typer.echo(f"Migrated database to '{revision}'.")


@db_app.command("downgrade")
def db_downgrade(
    revision: str = typer.Argument("base", help="Target Alembic revision"),
    database_url: str | None = typer.Option(None, help="Override OAS_DATABASE_URL"),
) -> None:
    """Rollback Alembic database migrations."""
    command.downgrade(_alembic_config(database_url), revision)
    typer.echo(f"Rolled back database to '{revision}'.")


@db_app.command("seed-queries")
def db_seed_queries() -> None:
    """Seed initial discovery queries into query_queue if absent."""

    async def _run() -> int:
        settings = get_settings()
        engine = create_db_engine(settings.database_url)
        session_factory = create_session_factory(engine)
        inserted = 0
        try:
            async with AsyncUnitOfWork(session_factory) as uow:
                for query_text, category, priority in DEFAULT_SEED_QUERIES:
                    if await uow.queries.seed_if_absent(query_text, category=category, priority=priority):
                        inserted += 1
        finally:
            await engine.dispose()
        return inserted

    count = asyncio.run(_run())
    typer.echo(f"Seeded {count} new query_queue entries.")


@db_app.command("keygen")
def db_keygen() -> None:
    """Generate production-ready OAS auth secrets and Fernet vault key."""
    typer.echo(f"OAS_API_KEY=sk-oas-master-{secrets.token_urlsafe(32)}")
    typer.echo(f"OAS_AGENT_KEY=sk-oas-agent-{secrets.token_urlsafe(32)}")
    typer.echo(f"OAS_DASHBOARD_KEY=sk-oas-dash-{secrets.token_urlsafe(32)}")
    typer.echo(f"OAS_JWT_SECRET={secrets.token_urlsafe(48)}")
    typer.echo(f"OAS_VAULT_KEY={Fernet.generate_key().decode('ascii')}")


@db_app.command("sync-catalog")
def db_sync_catalog(
    base_url: str | None = typer.Option(None, help="Target site base URL (defaults to OAS_SITE_BASE_URL)"),
    output: Path | None = typer.Option(
        None,
        help="Destination JSON path (defaults to OAS_CATALOG_JSON_PATH or ./data/toolbox24_catalog.json)",
    ),
    include_currency: bool = typer.Option(
        True,
        "--include-currency/--no-currency",
        help="Include generated currency converter pairs from ai-catalog.json",
    ),
) -> None:
    """Scrape live site sitemaps, ai-catalog.json, and converter bundles into a local JSON catalog."""
    from oas.infra.site_adapters.live_scraper import scrape_live_catalog, write_catalog_json

    settings = get_settings()
    target_base = base_url or settings.site_base_url
    dest_path = output or settings.catalog_json_path or Path("data/toolbox24_catalog.json")

    t0 = time.monotonic()
    payload = asyncio.run(
        scrape_live_catalog(target_base, include_currency_pairs=include_currency)
    )
    written_path = write_catalog_json(payload, dest_path)
    elapsed = round(time.monotonic() - t0, 2)
    stats = dict(payload.get("stats") or {})
    stats["output_path"] = str(written_path)
    stats["elapsed_seconds"] = elapsed
    typer.echo(f"Synced live catalog: {json.dumps(stats)}")


@db_app.command("migrate-v1")
def db_migrate_v1(
    legacy_sqlite_path: Path = typer.Argument(..., exists=True, help="Path to v1.0 outreach.db"),
) -> None:
    """Losslessly import prospects, suppression_list, and query_queue from a v1.0 SQLite DB."""

    async def _run() -> dict[str, int]:
        settings = get_settings()
        engine = create_db_engine(settings.database_url)
        session_factory = create_session_factory(engine)
        counts = {"queries": 0, "suppression": 0, "prospects": 0}
        src = sqlite3.connect(str(legacy_sqlite_path))
        src.row_factory = sqlite3.Row
        try:
            async with AsyncUnitOfWork(session_factory) as uow:
                tables = {
                    r[0]
                    for r in src.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "query_queue" in tables:
                    for row in src.execute("SELECT * FROM query_queue").fetchall():
                        if await uow.queries.seed_if_absent(
                            row["query"], priority=int(row["priority"] or 50)
                        ):
                            counts["queries"] += 1
                if "suppression_list" in tables:
                    for row in src.execute("SELECT * FROM suppression_list").fetchall():
                        val = str(row["email_or_domain"]).strip().lower()
                        entry_type = "email" if "@" in val else "domain"
                        _, created = await uow.suppression.upsert_entry(
                            entry_type=entry_type,
                            value=val,
                            reason=str(row["reason"] or "manual"),
                            source_ref=f"v1_migrate:{row['source'] or 'unknown'}",
                        )
                        if created:
                            counts["suppression"] += 1
                if "prospects" in tables:
                    from oas.db.models import Prospect

                    for row in src.execute("SELECT * FROM prospects").fetchall():
                        target_url = str(row["source_url"])
                        broken_url = str(row["broken_url"]) if row["broken_url"] else None
                        if await uow.prospects.find_by_target_and_broken(target_url, broken_url):
                            continue
                        status_map = {"new": "discovered", "sent": "contacted"}
                        raw_status = str(row["status"] or "new")
                        mapped_status = status_map.get(raw_status, raw_status)
                        await uow.prospects.create(
                            Prospect(
                                domain=str(row["domain"]).lower(),
                                target_url=target_url,
                                broken_url=broken_url,
                                page_section=row["page_section"],
                                anchor_text=row["anchor_text"],
                                suggested_tool_url=row["target_toolbox_url"],
                                contact_email=row["contact_email"],
                                contact_name=row["contact_name"],
                                contact_source="v1_import",
                                contact_confidence=0.6 if row["contact_email"] else 0.0,
                                status=mapped_status,
                                notes=json.dumps({"v1_source": row["source"]}),
                            )
                        )
                        counts["prospects"] += 1
        finally:
            src.close()
            await engine.dispose()
        return counts

    migrated = asyncio.run(_run())
    typer.echo(f"Migrated v1.0 records: {json.dumps(migrated)}")


@app.command("api")
def run_api(
    host: str | None = typer.Option(None, help="Bind host"),
    port: int | None = typer.Option(None, help="Bind port"),
) -> None:
    """Run the FastAPI Dashboard, OAuth callbacks, WebSockets, and RFC 8058 server."""
    import uvicorn

    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env == "prod")
    if settings.env != "test":
        ensure_database_migrated(settings.database_url)
    get_logger(__name__).info("starting_api", host=host or settings.api_host, port=port or settings.api_port)
    uvicorn.run(
        "oas.transport.api.app:create_app",
        factory=True,
        host=host or settings.api_host,
        port=port or settings.api_port,
        log_level=settings.log_level.lower(),
    )


@app.command("mcp")
def run_mcp(
    transport: str = typer.Option("stdio", help="stdio | http"),
    host: str | None = typer.Option(None, help="HTTP bind host"),
    port: int | None = typer.Option(None, help="HTTP bind port"),
) -> None:
    """Run the authenticated OAS MCPServer."""
    from oas.transport.mcp.__main__ import main as mcp_main

    mcp_main(transport=transport, host=host, port=port)


@app.command("worker")
def run_worker(
    concurrency: int = typer.Option(4, min=1, max=32, help="Concurrent worker coroutines"),
) -> None:
    """Run background worker pool and outbox relay."""
    from oas.runtime.worker_main import main as worker_main

    worker_main(concurrency=concurrency)


@app.command("telegram")
def run_telegram() -> None:
    """Run the interactive owner Telegram bot daemon."""
    from oas.transport.telegram.__main__ import main as telegram_main

    telegram_main()


@app.command("scheduler")
def run_scheduler(
    poll_interval: float = typer.Option(30.0, min=1.0, max=300.0, help="Leader poll interval (seconds)"),
    ttl: int = typer.Option(45, min=10, max=300, help="Redis leader lease TTL (seconds)"),
    once: bool = typer.Option(False, help="Run a single scheduler tick and exit"),
    at: str | None = typer.Option(None, help="Override UTC timestamp (ISO-8601) for --once testing"),
    force_due: bool = typer.Option(False, help="Force-enqueue all native jobs regardless of cron clock"),
) -> None:
    """Run Redis-leader-elected native scheduler dispatching idempotent OAS and agent jobs."""
    from oas.container import build_container
    from oas.runtime.scheduler import SchedulerRuntime

    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env == "prod")
    if settings.env != "test":
        ensure_database_migrated(settings.database_url)
    parsed_at = datetime.fromisoformat(at) if at else None

    async def _run() -> dict[str, object] | None:
        container = build_container(settings)
        runtime = SchedulerRuntime(
            container,
            poll_interval_seconds=poll_interval,
            ttl_seconds=ttl,
        )
        try:
            if once:
                return await runtime.tick(
                    now_utc=parsed_at,
                    force_due=force_due,
                )
            stop_event = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig_name in ("SIGINT", "SIGTERM"):
                sig = getattr(signal, sig_name, None)
                if sig is not None:
                    try:
                        loop.add_signal_handler(sig, stop_event.set)
                    except NotImplementedError:
                        pass
            await runtime.start()
            await stop_event.wait()
            return None
        finally:
            await runtime.stop()
            await container.close()

    try:
        out = asyncio.run(_run())
        if out is not None:
            typer.echo(json.dumps(out, indent=2, default=str))
    except KeyboardInterrupt:
        get_logger(__name__).info("scheduler_interrupted")


@config_app.command("get")
def config_get(key: str | None = typer.Argument(None, help="Optional single config key")) -> None:
    """Print active DB-backed RuntimeConfig (or a single key)."""
    from oas.container import build_container

    settings = get_settings()
    if settings.env != "test":
        ensure_database_migrated(settings.database_url)

    async def _run() -> object:
        container = build_container(settings, can_spawn_local_browser=False)
        try:
            cfg = await container.config.get_runtime_config()
            data = cfg.model_dump(mode="json")
            if key is not None:
                if key not in data:
                    raise typer.BadParameter(f"Unknown config key '{key}'")
                return {key: data[key]}
            return data
        finally:
            await container.close()

    typer.echo(json.dumps(asyncio.run(_run()), indent=2))


@config_app.command("set")
def config_set(
    key: str = typer.Argument(..., help="RuntimeConfig key"),
    value: str = typer.Argument(..., help="JSON value (or plain string/bool)"),
) -> None:
    """Update a DB-backed RuntimeConfig key safely via ConfigService."""
    from oas.container import build_container

    settings = get_settings()
    if settings.env != "test":
        ensure_database_migrated(settings.database_url)

    try:
        parsed_val = json.loads(value)
    except ValueError:
        parsed_val = value

    async def _run() -> dict[str, object]:
        container = build_container(settings, can_spawn_local_browser=False)
        try:
            updated = await container.config.update_config(
                {key: parsed_val},
                actor_id="cli:operator",
                actor_scope="admin:*",
                correlation_id="cli-config-set",
            )
            return dict(updated.model_dump(mode="json"))
        finally:
            await container.close()

    out = asyncio.run(_run())
    typer.echo(json.dumps({key: out.get(key)}, indent=2))


@ops_app.command("reconcile")
def ops_reconcile(
    apply: bool = typer.Option(
        False,
        "--apply/--dry-run",
        help="Apply reconciliation changes (default: dry-run preview)",
    ),
    all_failed_jobs: bool = typer.Option(
        True,
        "--all-failed-jobs/--only-matched-jobs",
        help="Clear all failed/dead-letter jobs after domain state reconciliation",
    ),
    ack_tasks: bool = typer.Option(
        True,
        "--ack-tasks/--no-ack-tasks",
        help="Acknowledge historical failed AgentTask rows as resolved_failed",
    ),
) -> None:
    """Reconcile failed/dead-letter jobs, wedged drafts, blocked GitHub PR actions, and failed tasks."""
    import asyncio
    import json

    from oas.config import get_settings
    from oas.db.engine import create_db_engine, create_session_factory
    from oas.db.uow import make_uow_factory
    from oas.services.job_service import JobService

    async def _run() -> dict[str, object]:
        settings = get_settings()
        engine = create_db_engine(settings.database_url)
        try:
            uow_factory = make_uow_factory(create_session_factory(engine))
            service = JobService(uow_factory)
            return await service.reconcile_errors(
                dry_run=not apply,
                include_all_failed_jobs=all_failed_jobs,
                acknowledge_tasks=ack_tasks,
                actor_id="cli:ops",
                actor_scope="ops",
                correlation_id="cli-ops-reconcile",
            )
        finally:
            await engine.dispose()

    result = asyncio.run(_run())
    typer.echo(json.dumps(result, indent=2, default=str))


@app.command("dev")
def run_dev(
    host: str | None = typer.Option(None, help="Bind host"),
    port: int | None = typer.Option(None, help="Bind port"),
    worker_concurrency: int = typer.Option(2, min=1, max=8),
    with_scheduler: bool = typer.Option(
        True, "--with-scheduler/--no-scheduler", help="Also run embedded native scheduler"
    ),
) -> None:
    """Run local single-process development mode (API + embedded worker)."""
    import uvicorn

    from oas.transport.api.app import create_app

    settings = get_settings()
    configure_logging(settings.log_level, json_output=False)
    if settings.env != "test":
        ensure_database_migrated(settings.database_url)
    get_logger(__name__).info(
        "starting_dev_embedded",
        host=host or settings.api_host,
        port=port or settings.api_port,
        worker_concurrency=worker_concurrency,
        with_scheduler=with_scheduler,
    )
    app_instance = create_app(
        embedded_worker=True,
        worker_concurrency=worker_concurrency,
        embedded_scheduler=with_scheduler,
    )
    uvicorn.run(
        app_instance,
        host=host or settings.api_host,
        port=port or settings.api_port,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    app()
