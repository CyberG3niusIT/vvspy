import pytest

from app.eventbus import EventBus


@pytest.mark.asyncio
async def test_backpressure_forces_resync():
    bus = EventBus(queue_size=1)
    async with bus.subscribe() as queue:
        bus.publish({"type":"vehicles","upserts":[{"vehicle_id":"v1"}],"removed":[]})
        bus.publish({"type":"vehicles","upserts":[],"removed":["v1"]})
        event = await queue.get()
        assert event == {"type":"resync","reason":"subscriber_backpressure"}
