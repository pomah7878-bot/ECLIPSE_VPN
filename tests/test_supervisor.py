"""Тесты надзора за фоновыми задачами."""
import asyncio
import contextlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SUPPORT_API_TOKEN", "dummy")


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_is_restarted_after_crash(self):
        """Упавшая задача перезапускается, а не исчезает молча."""
        import main

        calls = {"count": 0}
        restarted = asyncio.Event()

        async def factory():
            calls["count"] += 1
            if calls["count"] >= 2:
                restarted.set()
                await asyncio.Event().wait()  # «работаем» дальше
            raise RuntimeError("падение фоновой задачи")

        task = main._supervise_background("test", factory, initial_delay=0.01)
        try:
            await asyncio.wait_for(restarted.wait(), timeout=10)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        self.assertGreaterEqual(calls["count"], 2, "задача не была перезапущена")

    async def test_cancel_stops_supervisor(self):
        """Остановка бота не уходит в бесконечный перезапуск."""
        import main

        async def factory():
            raise RuntimeError("всегда падает")

        task = main._supervise_background("cancel", factory, initial_delay=0.01)
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self.assertTrue(task.cancelled() or task.done())


if __name__ == "__main__":
    unittest.main()
