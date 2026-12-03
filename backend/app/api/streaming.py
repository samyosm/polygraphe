from collections.abc import AsyncIterator
from contextlib import aclosing

import anyio
from fastapi import WebSocket, WebSocketDisconnect


async def send_until_disconnect(websocket: WebSocket, messages: AsyncIterator[dict]) -> None:
    """Forward ``messages``, stopping as soon as the client leaves.

    Without the receiving side, a disconnect would go unnoticed until the next send,
    which may never come if no data is flowing. anyio (what Starlette runs on) is used
    rather than raw asyncio tasks so cancellation composes with the server's own.
    """
    async with anyio.create_task_group() as tasks:

        async def send() -> None:
            # aclosing: the feed's bus subscription must end with the connection.
            async with aclosing(messages) as feed:
                try:
                    async for message in feed:
                        await websocket.send_json(message)
                except WebSocketDisconnect:
                    pass
            tasks.cancel_scope.cancel()

        async def wait_for_disconnect() -> None:
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass
            tasks.cancel_scope.cancel()

        tasks.start_soon(send)
        tasks.start_soon(wait_for_disconnect)
