"""
Unit tests for ``recursive`` on ``LibraryService.list`` (bool or bounded int).

Fixture layout under ``/base/`` (two providers, merged names):

- ``A/`` with ``nested/leaf.yaml`` (layer 0) plus ``A/extra.yaml`` (layer 1)
- ``B/other.yaml`` (layer 1)

Pass: bounded listing returns expected names and provider ``list`` call counts.
Fail: extra provider calls past limit, wrong merge, or invalid ``recursive`` accepted.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

from asab.library.service import LibraryService
from .library_schema_test_utils import make_filesystem_provider


class TestLibraryListDepth(unittest.IsolatedAsyncioTestCase):
	"""
	``LibraryService.list`` one level, numeric depth, and full recursion.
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

	async def test_false_and_recursive_one_only_open_requested_directory(self) -> None:
		"""
		``recursive=False`` and ``recursive=1`` list only ``/base/`` once per provider.
		"""
		first, second = self.service.Libraries
		for recursive in (False, 1):
			with self.subTest(recursive=recursive):
				items = await self.service.list("/base/", recursive=recursive)
				self.assertEqual([item.name for item in items], ["/base/A/", "/base/B/"])
				self.assertEqual(items[0].providers, [first, second])
				for provider in self.service.Libraries:
					provider.list.assert_awaited_once_with("/base/")
					provider.list.reset_mock()

	async def test_recursive_two_stops_before_listing_boundary_directories(self) -> None:
		"""
		``recursive=2`` includes level-2 items but does not call providers inside ``/base/A/nested/``.
		"""
		items = await self.service.list("/base/", recursive=2)
		self.assertEqual([item.name for item in items], [
			"/base/A/", "/base/B/", "/base/A/nested/", "/base/A/extra.yaml", "/base/B/other.yaml",
		])
		first, second = self.service.Libraries
		self.assertEqual(first.list.await_args_list, [call("/base/"), call("/base/A/")])
		self.assertEqual(second.list.await_args_list, [call("/base/"), call("/base/A/"), call("/base/B/")])

	async def test_recursive_true_and_large_int_walk_full_tree(self) -> None:
		"""
		``recursive=True`` and a large positive int walk the full tree on this fixture.
		"""
		items = await self.service.list("/base/", True, 5)
		self.service.wait_for_library_ready.assert_awaited_once_with(5)
		expected = [
			"/base/A/", "/base/B/", "/base/A/nested/", "/base/A/extra.yaml", "/base/B/other.yaml",
			"/base/A/nested/leaf.yaml",
		]
		self.assertEqual([item.name for item in items], expected)
		self.assertEqual(
			[item.name for item in await self.service.list("/base/", recursive=10)],
			expected,
		)

	async def test_invalid_recursive_int(self) -> None:
		"""
		Non-positive ``recursive`` int raises ``ValueError`` and never hits providers.
		"""
		for recursive in (0, -1):
			with self.subTest(recursive=recursive), self.assertRaises(ValueError):
				await self.service.list("/base/", recursive=recursive)
		for provider in self.service.Libraries:
			provider.list.assert_not_awaited()
