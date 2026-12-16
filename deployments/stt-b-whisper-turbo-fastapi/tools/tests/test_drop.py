import asyncio
import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec("websockets"), "needs websockets (uv run --with websockets)")
class DropTest(unittest.TestCase):
    def test_drop_is_a_network_cut(self):
        from websockets.asyncio.client import connect
        from websockets.asyncio.server import serve

        from listen_client import drop

        async def run():
            seen = asyncio.get_running_loop().create_future()

            async def handler(ws):
                try:
                    async for _ in ws:
                        pass
                finally:
                    seen.set_result(ws.close_code)

            async with serve(handler, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                async with connect(f"ws://127.0.0.1:{port}") as ws:
                    await ws.send(b"x")
                    await drop(ws)
                return await asyncio.wait_for(seen, 5)

        self.assertEqual(asyncio.run(run()), 1006)  # no close frame, as a gateway cut or a network loss


if __name__ == "__main__":
    unittest.main()
