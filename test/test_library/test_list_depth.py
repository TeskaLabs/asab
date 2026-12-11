"""
Unit tests for optional ``depth`` on ``LibraryService.list``.

Fixture layout under ``/base/`` (two providers, merged names):

- ``A/`` with ``nested/leaf.yaml`` (layer 0) plus ``A/extra.yaml`` (layer 1)
- ``B/other.yaml`` (layer 1)

Pass: bounded listing returns expected names and provider ``list`` call counts.
Fail: extra provider calls past ``depth``, wrong merge, or invalid ``depth`` accepted.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

from asab.library.service import LibraryService
from .library_schema_test_utils import make_filesystem_provider


class TestLibraryListDepth(unittest.IsolatedAsyncioTestCase):
	"""
	``LibraryService.list`` depth vs default one level vs full recursion.
	"""

	def setUp(self) -> None:
		self.service = LibraryService.__new__(LibraryService)
		self.service.wait_for_library_ready = AsyncMock()
		self.service.check_disabled = Mock(return_value=False)
		self.service.check_favorite = Mock(return_value=False)
		self.service.Libraries = []
		for layer, files in enumerate((("A/nested/leaf.yaml",), ("A/extra.yaml", "B/other.yaml"))):
			root = tempfile.TemporaryDirectory()
			self.addCleanup(root.cleanup)
			for name in files:
				path = Path(root.name, "base", name)
				path.parent.mkdir(parents=True, exist_ok=True)
				path.touch()
			provider = make_filesystem_provider(root.name)
			provider.Layer = layer
			provider.list = AsyncMock(wraps=provider.list)
			self.service.Libraries.append(provider)

	async def test_depth_one_and_default_only_open_requested_directory(self) -> None:
		"""
		Default (no recursive) and explicit ``depth=1`` list only ``/base/`` once per provider.
		"""
		first, second = self.service.Libraries
		for options in ({}, {"recursive": True, "depth": 1}):
			with self.subTest(options=options):
				items = await self.service.list("/base/", **options)
				self.assertEqual([item.name for item in items], ["/base/A/", "/base/B/"])
				self.assertEqual(items[0].providers, [first, second])
				for provider in self.service.Libraries:
					provider.list.assert_awaited_once_with("/base/")
					provider.list.reset_mock()

	async def test_depth_two_stops_before_listing_boundary_directories(self) -> None:
		"""
		``depth=2`` includes level-2 items but does not call providers inside ``/base/A/nested/``.
		"""
		items = await self.service.list("/base/", depth=2)
		self.assertEqual([item.name for item in items], [
			"/base/A/", "/base/B/", "/base/A/nested/", "/base/A/extra.yaml", "/base/B/other.yaml",
		])
		first, second = self.service.Libraries
		self.assertEqual(first.list.await_args_list, [call("/base/"), call("/base/A/")])
		self.assertEqual(second.list.await_args_list, [call("/base/"), call("/base/A/"), call("/base/B/")])

	async def test_unlimited_recursion_and_depth_beyond_tree(self) -> None:
		"""
		``recursive=True`` without ``depth`` walks the full tree; large ``depth`` matches that set.
		"""
		items = await self.service.list("/base/", True, 5)
		self.service.wait_for_library_ready.assert_awaited_once_with(5)
		self.assertEqual([item.name for item in items], [
			"/base/A/", "/base/B/", "/base/A/nested/", "/base/A/extra.yaml", "/base/B/other.yaml",
			"/base/A/nested/leaf.yaml",
		])
		self.assertEqual(await self.service.list("/base/", depth=10), items)

	async def test_invalid_depth(self) -> None:
		"""
		Non-positive or non-integer ``depth`` raises ``ValueError`` and never hits providers.
		"""
		for depth in (0, -1, 1.5, True, "2"):
			with self.subTest(depth=depth), self.assertRaises(ValueError):
				await self.service.list("/base/", depth=depth)
		for provider in self.service.Libraries:
			provider.list.assert_not_awaited()
