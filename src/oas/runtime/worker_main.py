"""Standalone worker daemon entrypoint."""

from __future__ import annotations

import asyncio
import signal

from oas.config import get_settings
from oas.container import build_container
from oas.db.migrate import ensure_database_migrated
from oas.observability import configure_logging, get_logger
from oas.runtime.worker import WorkerRuntime

logger = get_logger(__name__)


async def _run_worker_forever(concurrency: int) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env == "prod")
    if settings.env != "test":
        await asyncio.to_thread(ensure_database_migrated, settings.database_url)
    container = build_container(settings, can_spawn_local_browser=False)
    runtime = WorkerRuntime(container, concurrency=concurrency)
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
    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await runtime.stop()
        await container.close()


def main(concurrency: int = 4) -> None:
    """Run OAS worker pool until interrupted."""
    try:
        asyncio.run(_run_worker_forever(concurrency))
    except KeyboardInterrupt:
        logger.info("worker_interrupted")


if __name__ == "__main__":
    main()
