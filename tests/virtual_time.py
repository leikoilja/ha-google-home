"""An event loop for tests that jumps to its next timer instead of waiting for it.

Home Assistant and the integration then run for simulated minutes with their own timers
and scheduling, in a fraction of a second.
"""

# typeshed gives selectors.SelectorKey a field of Any
# mypy: disable-error-code="explicit-any"

import asyncio
from collections.abc import Callable
from concurrent.futures import Executor
import selectors
from typing import override


class _Selector(selectors.DefaultSelector):
    """Passes the time it's asked to wait at once, unless a thread still works."""

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0
        self.threads = 0

    @override
    def select(
        self, timeout: float | None = None
    ) -> list[tuple[selectors.SelectorKey, int]]:
        if self.threads or timeout is None:
            # Real time, in which the loop's clock stands still
            return super().select(1 if timeout is None else min(timeout, 0.01))
        # Rounding errors would add up in timers that repeat, as each starts from the last
        self.now = round(self.now + max(timeout, 0), 9)
        return super().select(0)


class VirtualTimeLoop(asyncio.SelectorEventLoop):
    """Runs timers in order without waiting. Its clock starts at 0."""

    def __init__(self) -> None:
        """Create the loop with a selector that passes the time."""
        self._time = _Selector()
        super().__init__(self._time)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        """Keep the simulated clock, which Home Assistant replaces with a real one."""
        if name != "time":
            super().__setattr__(name, value)

    def stall(self, seconds: float) -> None:
        """Let time pass in which nothing runs, as when something blocks the loop.

        Timers that are due by then run late, in the order of their times.
        """
        self._time.now += seconds

    @override
    def time(self) -> float:
        """Return the simulated time."""
        return self._time.now

    @override
    def run_in_executor[*Ts, T](
        self, executor: Executor | None, func: Callable[[*Ts], T], *args: *Ts
    ) -> asyncio.Future[T]:
        """Run in a thread, during which no simulated time passes."""
        future = super().run_in_executor(executor, func, *args)
        self._time.threads += 1

        def done(_future: asyncio.Future[T]) -> None:
            self._time.threads -= 1

        future.add_done_callback(done)
        return future

    @override
    async def shutdown_default_executor(self, timeout: float | None = None) -> None:
        """Wait for the threads to end, also during which no simulated time passes."""
        self._time.threads += 1
        try:
            await super().shutdown_default_executor(timeout)
        finally:
            self._time.threads -= 1
