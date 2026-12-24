import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from autosign import vnc_bridge

HELLO = b"RFB 003.008\n"


def test_stream():
    async def scenario():
        messages = []
        delivered = asyncio.Event()
        incoming = asyncio.Queue()
        incoming.put_nowait({"type": "websocket.connect"})
        chunks = [b"abc", b"xy" * 55000, b"end"]
        for chunk in chunks:
            incoming.put_nowait({"type": "websocket.receive", "bytes": chunk})
        expected = b"".join(chunks)

        async def serve(reader, writer):
            try:
                writer.write(HELLO[:4])
                await writer.drain()
                await asyncio.sleep(0.01)
                writer.write(HELLO[4:] + b"one")
                assert await reader.readexactly(len(expected)) == expected
                writer.write(b"two")
                await writer.drain()
                delivered.set()
            finally:
                writer.close()

        async def send(data):
            messages.append(data)

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        ready, lost = Mock(), Mock()
        async with server, asyncio.timeout(3):
            await vnc_bridge.bridge(port, incoming.get, send, ready, lost, lambda: True)
        ready.assert_called_once()
        assert delivered.is_set() and lost.called
        assert messages[0]["type"] == "websocket.accept"
        assert messages[-1]["type"] == "websocket.close"
        assert b"".join(m.get("bytes", b"") for m in messages) == HELLO+b"onetwo"

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["text", "huge", "disconnect", "stall", "invalid", "owner"])
def test_refusal_and_backpressure(monkeypatch, mode):
    async def scenario():
        reader = asyncio.StreamReader()
        reader.feed_data(HELLO if mode != "invalid" else b"x"*12)
        writer = Mock(wait_closed=AsyncMock(), drain=AsyncMock(side_effect=asyncio.Event().wait))
        connect = AsyncMock(return_value=(reader, writer))
        monkeypatch.setattr(asyncio, "open_connection", connect)
        monkeypatch.setattr(vnc_bridge, "STALL", 0.02)
        event = {"type": "websocket.receive"}
        if mode == "text":
            event["text"] = "x"
        elif mode == "huge":
            event["bytes"] = bytes(vnc_bridge.MAX_FRAME+1)
        elif mode == "disconnect":
            event["type"] = "websocket.disconnect"
        else:
            event["bytes"] = bytes(100000)
        receive = AsyncMock(side_effect=[{"type": "websocket.connect"}, event])
        ready, lost = Mock(), Mock()
        call = vnc_bridge.bridge(1, receive, AsyncMock(), ready, lost, lambda: mode != "owner")
        async with asyncio.timeout(2):
            if mode in ("invalid", "owner"):
                with pytest.raises(ValueError):
                    await call
                ready.assert_not_called()
            else:
                await call
                ready.assert_called_once()
        assert lost.called
        if mode == "owner":
            connect.assert_not_awaited()
        else:
            writer.close.assert_called_once()
        if mode == "stall":
            writer.write.assert_called_once_with(bytes(vnc_bridge.BLOCK))
        else:
            writer.write.assert_not_called()

    asyncio.run(scenario())
