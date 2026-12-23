"""Optional run-local channel observations; AnyIO propagates context to worker threads."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from typing import Any
from uuid import uuid4

observer: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar(
    'retrieval_observer', default=None,
)


@contextmanager
def observe_channel(channel: str) -> Iterator[dict[str, Any]]:
    publish = observer.get()
    result: dict[str, Any] = {}
    if publish is None:
        yield result
        return
    base = {'channel': channel, 'channel_id': uuid4().hex}
    publish({**base, 'status': 'RUNNING'})
    start = monotonic()
    try:
        yield result
    except Exception:
        publish({**base, 'status': 'FAILED', 'duration_ms': int((monotonic() - start) * 1000)})
        raise
    else:
        data = {**base, 'status': 'DEGRADED' if result.get('degraded') else 'SUCCEEDED',
                'duration_ms': int((monotonic() - start) * 1000)}
        if isinstance(result.get('count'), int):
            data['count'] = result['count']
        publish(data)
