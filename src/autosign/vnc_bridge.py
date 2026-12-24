"""单连接 RFB 字节流，两个方向分别施加背压。"""

import asyncio
import re
from contextlib import suppress

MAX_FRAME = 1 << 20
BLOCK = 65536
STALL = 10


async def bridge(port, receive, send, ready, lost, owns):
    writer = None
    tasks = []
    accepted = False
    disconnected = False

    async def upstream():
        nonlocal disconnected
        while True:
            event = await receive()
            if event["type"] == "websocket.disconnect":
                disconnected = True
                return
            data = event.get("bytes")
            if (event["type"] != "websocket.receive" or type(data) is not bytes
                    or len(data) > MAX_FRAME or event.get("text") is not None):
                raise ValueError
            for start in range(0, len(data), BLOCK):
                writer.write(data[start:start + BLOCK])
                async with asyncio.timeout(STALL):
                    await writer.drain()

    async def downstream():
        while data := await reader.read(BLOCK):
            async with asyncio.timeout(STALL):
                await send({"type": "websocket.send", "bytes": data})

    async def watch(pump):
        try:
            await pump()
        finally:
            lost()

    try:
        async with asyncio.timeout(5):
            if (await receive())["type"] != "websocket.connect" or not owns():
                raise ValueError
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            hello = await reader.readexactly(12)
            if not re.fullmatch(rb"RFB 003\.00[378]\n", hello) or not owns():
                raise ValueError
            await send({"type": "websocket.accept"})
            accepted = True
            await send({"type": "websocket.send", "bytes": hello})
            ready()
        tasks = [asyncio.create_task(watch(p)) for p in (upstream, downstream)]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        lost()
        for task in tasks:
            task.cancel()
        if writer:
            writer.close()
        async with asyncio.timeout(2):
            await asyncio.gather(*tasks, return_exceptions=True)
            if writer:
                with suppress(ConnectionError):
                    await writer.wait_closed()
            if accepted and not disconnected:
                await send({"type": "websocket.close", "code": 1000})
