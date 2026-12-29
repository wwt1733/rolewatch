"""Short SQL transactions surround I/O. A lost lease revokes the returned response."""

import asyncio
import logging
from uuid import uuid4

from .monitor import Monitor, Observation, Rejected
from .net import Network

LOG = logging.getLogger(__name__)


def online(db):
    with db.tx(False) as tx:
        row = tx.one(
            "SELECT count(*) AS nodes,coalesce(sum(slots),0) AS slots FROM rw_worker WHERE touched_ms>=?",
            (tx.now() - 12000,),
        )
    return {k: int(v) for k, v in row.items()}


class Engine:
    def __init__(self, monitor: Monitor, feeds, slots=2, network=None, deliver=None):
        self.monitor = monitor
        self.slots = slots
        self.feeds = feeds
        self.network = network or Network()
        self.deliver = deliver
        self.node = uuid4().hex
        self.quit = asyncio.Event()
        self.tasks = []

    async def poll_once(self):
        ticket = await asyncio.to_thread(self.monitor.claim)
        if not ticket:
            return None
        feed = self.feeds.get(ticket["code"])
        if not feed:
            observation = Observation(status=None, error="feed_not_configured")
        else:
            observation = await self.network.read(ticket, feed)
        return await asyncio.to_thread(self.monitor.finish, ticket, observation)

    async def _wait(self, seconds):
        try:
            await asyncio.wait_for(self.quit.wait(), timeout=seconds)
        except TimeoutError:
            pass

    async def _loop(self, fn):
        while not self.quit.is_set():
            try:
                if await fn() is None:
                    await self._wait(0.75)
            except Rejected as exc:
                if exc.code != "lost_lease":
                    LOG.warning("Operation rejected: %s", exc.code)
            except Exception as exc:
                # URLs and endpoint credentials must not enter error logs.
                LOG.error("Operation deferred after %s", type(exc).__name__)
                await self._wait(2)

    def _beat(self, stop=False):
        with self.monitor.db.tx() as tx:
            now = tx.now()
            if stop:
                tx.execute("DELETE FROM rw_worker WHERE id=?", (self.node,))
                return
            tx.execute(
                """INSERT INTO rw_worker VALUES(?,?,?)
                ON CONFLICT(id) DO UPDATE SET touched_ms=excluded.touched_ms""",
                (self.node, self.slots, now),
            )
            tx.execute("DELETE FROM rw_worker WHERE touched_ms<?", (now - 600000,))

    async def _heartbeat(self):
        while not self.quit.is_set():
            await self._wait(3)
            if not self.quit.is_set():
                try:
                    await asyncio.to_thread(self._beat)
                except Exception as exc:
                    LOG.error("Heartbeat deferred after %s", type(exc).__name__)

    async def start(self):
        if not 1 <= self.slots <= 12 or self.tasks:
            raise ValueError("invalid worker state")
        await asyncio.to_thread(self._beat)
        self.tasks = [asyncio.create_task(self._heartbeat())]
        self.tasks.extend(asyncio.create_task(self._loop(self.poll_once)) for _ in range(self.slots))
        if self.deliver:
            self.tasks.append(asyncio.create_task(self._loop(self.deliver)))

    async def close(self):
        self.quit.set()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await asyncio.to_thread(self._beat, True)
