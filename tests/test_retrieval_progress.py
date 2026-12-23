import asyncio

from backend.shared.common.retrieval_progress import observe_channel, observer


def test_overlapping_runs_keep_channel_counts_private():
    async def run(channel, count):
        events = []
        token = observer.set(events.append)

        def search():
            with observe_channel(channel) as result:
                result.update(count=count, degraded=count == 0)

        try:
            await asyncio.to_thread(search)
        finally:
            observer.reset(token)
        start, end = events
        assert start['channel_id'] == end['channel_id']
        assert start['channel'] == end['channel'] == channel
        assert start['status'] == 'RUNNING'
        assert end['status'] == ('DEGRADED' if not count else 'SUCCEEDED')
        assert end['count'] == count
        assert end['duration_ms'] >= 0

    async def main():
        await asyncio.gather(run('vector', 0), run('keyword', 4))

    asyncio.run(main())
    assert observer.get() is None
