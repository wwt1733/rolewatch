import argparse
import asyncio
import os
import signal
from dataclasses import replace

from .settings import Settings


async def worker(cfg):
    from .database import Database
    from .engine import Engine
    from .monitor import Monitor
    from .net import Network
    from .subscriptions import Dispatcher, publish

    db = Database(cfg.dsn, cfg.root)
    network = Network()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    handler = Dispatcher(db, cfg.hooks, network)
    tasks = Engine(Monitor(db, on_events=publish), cfg.feeds, cfg.workers, network, handler.once)
    try:
        await tasks.start()
        await stop.wait()
    finally:
        try:
            await tasks.close()
        finally:
            db.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["serve", "api", "worker"], nargs="?", default="serve")
    args = parser.parse_args()
    cfg = Settings.from_env()
    if args.mode == "worker":
        asyncio.run(worker(cfg))
        return
    import uvicorn

    from .api import create_app

    if args.mode == "api":
        cfg = replace(cfg, workers=0)
    uvicorn.run(
        create_app(cfg), host=cfg.host, port=int(os.getenv("PORT", "8212")), proxy_headers=False
    )


if __name__ == "__main__":
    main()
