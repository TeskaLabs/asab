import asyncio
import datetime
import logging

import aiohttp

from ..web.rest.json import json_response
from ..web.auth import require
from ..web.tenant import allow_no_tenant
from .log import LOG_ACCESS_RESOURCE_ID

##

L = logging.getLogger(__name__)

##


class WebApiPubSubHandler(object):

	def __init__(self, app, buffer_size: int = 100):
		self.App = app
		self.WebSockets = set()
		app.PubSub.enable_history(buffer_size)
		app.PubSub.set_history_listener(self._on_pubsub_event)
		app.PubSub.subscribe("Application.stop!", self._on_stop)

	def _on_pubsub_event(self, entry):
		if len(self.WebSockets) == 0:
			return
		asyncio.ensure_future(self._send_ws(entry))

	async def _on_stop(self, _message_type, *_args, **_kwargs):
		for ws in list(self.WebSockets):
			try:
				await ws.send_json({
					"t": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
					"message_type": "Application.stop!",
					"args": [],
				})
				await ws.close()
			except Exception:
				L.debug("Failed to notify PubSub WebSocket client about application stop.", exc_info=True)
			finally:
				self.WebSockets.discard(ws)

	@require(LOG_ACCESS_RESOURCE_ID)
	@allow_no_tenant
	async def get_events(self, request):
		"""
		Get recent PubSub events published in this application.

		Returns a JSON array of buffered PubSub messages including the message type,
		serialization of positional and keyword arguments, and a UTC timestamp.

		The buffer is a ring buffer with a fixed capacity (default 100 entries).
		Recording is enabled when the ASAB API web handlers are initialized.

		---
		tags: ["ASAB"]

		responses:
			"200":
				description: PubSub events.
				content:
					application/json:
						schema:
							type: array
							items:
								type: object
								properties:
									t:
										type: string
										description: Time when the message was published.
										example: 2024-12-10T14:28:53.421079Z
									message_type:
										type: string
										description: PubSub message type.
										example: Application.tick!
									args:
										type: array
										description: Serialized positional arguments passed to publish().
									kwargs:
										type: object
										description: Serialized keyword arguments passed to publish().
									asynchronously:
										type: boolean
										description: Present and true when publish(asynchronously=True) was used.
		"""
		events = self.App.PubSub.get_history()

		limit = request.rel_url.query.get("limit")
		if limit is not None:
			try:
				limit = max(1, int(limit))
			except ValueError:
				limit = None
			if limit is not None:
				events = events[-limit:]

		return json_response(request, events)

	@require(LOG_ACCESS_RESOURCE_ID)
	@allow_no_tenant
	async def ws(self, request):
		"""
		Stream PubSub events over WebSocket.

		Sends historical buffered events first, then live events as they are published.
		Each message is a JSON object with `t`, `message_type`, `args`, and optional `kwargs`.

		---
		tags: ["ASAB"]
		"""

		ws = aiohttp.web.WebSocketResponse()
		await ws.prepare(request)

		await ws.send_json({
			"t": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
			"message_type": "asab.pubsub.connected",
			"args": ["Connected."],
		})

		for entry in self.App.PubSub.get_history():
			await ws.send_json(entry)

		self.WebSockets.add(ws)
		try:
			async for msg in ws:
				if msg.type == aiohttp.WSMsgType.ERROR:
					break

		finally:
			self.WebSockets.discard(ws)

		return ws

	async def _send_ws(self, entry):
		for ws in list(self.WebSockets):
			try:
				await ws.send_json(entry)
			except Exception:
				L.debug("Failed to send PubSub event to a WebSocket client.", exc_info=True)
				self.WebSockets.discard(ws)
