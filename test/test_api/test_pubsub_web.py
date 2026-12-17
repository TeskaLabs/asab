import asyncio
import unittest
from unittest.mock import MagicMock

import aiohttp
import aiohttp.web

from asab.api.pubsub import WebApiPubSubHandler
from asab.contextvars import Authz
from asab.pubsub import PubSub


class _AppStub(object):

	def __init__(self, loop):
		self.Loop = loop
		self.PubSub = PubSub(self)


@aiohttp.web.middleware
async def _authz_test_middleware(request, handler):
	authz = MagicMock()
	token = Authz.set(authz)
	try:
		return await handler(request)
	finally:
		Authz.reset(token)


class PubSubWebIntegrationTest(unittest.IsolatedAsyncioTestCase):

	async def asyncSetUp(self):
		self.AppStub = _AppStub(asyncio.get_running_loop())
		self.Handler = WebApiPubSubHandler(self.AppStub, buffer_size=50)
		self.WebApp = aiohttp.web.Application(middlewares=[_authz_test_middleware])
		self.WebApp.router.add_get("/asab/v1/pubsub", self.Handler.get_events)
		self.WebApp.router.add_get("/asab/v1/pubsubws", self.Handler.ws)
		self.Runner = aiohttp.web.AppRunner(self.WebApp)
		await self.Runner.setup()
		self.Site = aiohttp.web.TCPSite(self.Runner, "127.0.0.1", 0)
		await self.Site.start()
		self.Port = self.Site._server.sockets[0].getsockname()[1]

	async def asyncTearDown(self):
		await self.Runner.cleanup()

	async def test_get_events_returns_buffered_messages(self):
		self.AppStub.PubSub.publish("Unit.test!", "payload")
		url = "http://127.0.0.1:{}/asab/v1/pubsub".format(self.Port)
		async with aiohttp.ClientSession() as session:
			async with session.get(url) as resp:
				self.assertEqual(resp.status, 200)
				body = await resp.json()
		self.assertTrue(any(item.get("message_type") == "Unit.test!" for item in body))

	async def test_websocket_receives_live_events(self):
		ws_url = "ws://127.0.0.1:{}/asab/v1/pubsubws".format(self.Port)
		received = []
		async with aiohttp.ClientSession() as session:
			async with session.ws_connect(ws_url) as ws:
				# drain until connected marker or short wait
				for _ in range(10):
					msg = await asyncio.wait_for(ws.receive(), timeout=1.0)
					if msg.type == aiohttp.WSMsgType.TEXT:
						data = msg.json()
						received.append(data)
						if data.get("message_type") == "asab.pubsub.connected":
							break
				self.AppStub.PubSub.publish("Unit.live!", 7)
				for _ in range(20):
					if any(item.get("message_type") == "Unit.live!" for item in received):
						break
					msg = await asyncio.wait_for(ws.receive(), timeout=1.0)
					if msg.type == aiohttp.WSMsgType.TEXT:
						received.append(msg.json())
		self.assertTrue(any(item.get("message_type") == "Unit.live!" for item in received))


if __name__ == "__main__":
	unittest.main()
