import os

import aiohttp.web

from .. import Config
from ..web.rest import json_response
from ..web.auth import noauth, require_superuser
from ..web.tenant import NO_TENANT_ROUTES


class APIWebHandler(object):

	def __init__(self, api_svc, webapp, log_handler, pubsub_handler=None):
		self.App = api_svc.App
		self.ApiService = api_svc

		# Add routes
		# webapp.router.add_get("/asab/v1/environ", self.environ)  # Disabled for security reasons
		# webapp.router.add_get("/asab/v1/config", self.config)  # Disabled for security reasons

		webapp.router.add_get("/asab/v1/logs", log_handler.get_logs)
		webapp.router.add_get("/asab/v1/logws", log_handler.ws)

		if pubsub_handler is not None:
			webapp.router.add_get("/asab/v1/pubsub", pubsub_handler.get_events)
			webapp.router.add_get("/asab/v1/pubsubws", pubsub_handler.ws)

		webapp.router.add_get("/asab/v1/changelog", self.changelog)
		webapp.router.add_get("/asab/v1/manifest", self.manifest)

		NO_TENANT_ROUTES.update({
			"/asab/v1/logs",
			"/asab/v1/logws",
			"/asab/v1/changelog",
			"/asab/v1/manifest",
		})
		if pubsub_handler is not None:
			NO_TENANT_ROUTES.update({"/asab/v1/pubsub", "/asab/v1/pubsubws"})


	@noauth
	async def changelog(self, request):
		"""
		Get the application changelog

		Returns the changelog file as Markdown when available.
		---
		tags: ["ASAB"]
		"""

		if self.ApiService.ChangeLog is None:
			return aiohttp.web.HTTPNotFound()

		with open(self.ApiService.ChangeLog, 'r') as f:
			result = f.read()

		return aiohttp.web.Response(text=result, content_type="text/markdown")


	@noauth
	async def manifest(self, request):
		"""
		Get the application build manifest

		Returns creation time and version from `MANIFEST.json` when available.

		---
		tags: ["ASAB"]

		responses:
			"200":
				description: Manifest of the application.
				content:
					application/json:
						schema:
							type: object
							properties:
								created_at:
									type: str
									example: 2024-12-10T15:49:37.14000
								version:
									type: str
									example: v24.50.01
		"""

		if self.ApiService.Manifest is None:
			return aiohttp.web.HTTPNotFound()

		return json_response(request, self.ApiService.Manifest)


	@require_superuser
	async def environ(self, request):
		"""
		Get process environment variables.

		Returns the current environment as JSON. Requires superuser access.

		---
		tags: ["ASAB"]

		responses:
			"200":
				description: Environment variables.
				content:
					application/json:
						schema:
							type: object
							properties:
								LANG:
									type: str
									example: "en_GB.UTF-8"
								SHELL:
									type: str
									example: "/bin/zsh"
								HOME:
									type: str
									example: "/home/foobar"
		"""
		return json_response(request, dict(os.environ))


	@require_superuser
	async def config(self, request):
		"""
		Get the application configuration.

		Returns configuration as JSON with password values redacted. Requires superuser access.

		Example:

		```
		{
			"general": {
				"config_file": "",
				"tick_period": "1",
				"uid": "",
				"gid": ""
			},
			"asab:metrics": {
				"native_metrics": "true",
				"expiration": "60"
			}
		}
		```

		---
		tags: ["ASAB"]

		responses:
			"200":
				description: Configuration of the service.
				content:
					application/json:
						schema:
							type: object
							example: {"general": {"config_file": "", "tick_period": "1", "uid": "", "gid": ""}, "asab:metrics": {"native_metrics": "true", "expiration": "60"}}
		"""

		# Copy the config and erase all passwords
		result = {}
		for section in Config.sections():
			result[section] = {}
			# Access items in the raw mode (they are not interpolated)
			for option, value in Config.items(section, raw=True):
				if section == "passwords":
					result[section][option] = "***"
				else:
					result[section][option] = value
		return json_response(request, result)
