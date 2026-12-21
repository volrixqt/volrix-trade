import asyncio
from unittest.mock import AsyncMock, Mock, call

import pytest

from backend.nats.connection import Messaging


@pytest.mark.parametrize("fail_first", [False, True])
def test_shutdown_releases_pull_inboxes_before_drain(fail_first):
    async def exercise():
        events = Mock()
        first, second = AsyncMock(), AsyncMock()
        if fail_first:
            first.unsubscribe.side_effect = RuntimeError("already closed")
        js = AsyncMock()
        js.pull_subscribe.side_effect = [first, second]
        messaging = Messaging()
        messaging.nc = AsyncMock()
        events.attach_mock(first.unsubscribe, "first")
        events.attach_mock(second.unsubscribe, "second")
        events.attach_mock(messaging.nc.drain, "drain")
        options = dict(durable="events", stream="test")
        assert await messaging.pull_subscribe(js, "events.>", **options) is first
        js.pull_subscribe.assert_awaited_once_with("events.>", **options)
        assert await messaging.pull_subscribe(js, "jobs.>", durable="jobs") is second
        assert not events.mock_calls
        await messaging.close()
        assert events.mock_calls == [call.first(), call.second(), call.drain()]
        js.delete_consumer.assert_not_called()

    asyncio.run(exercise())
