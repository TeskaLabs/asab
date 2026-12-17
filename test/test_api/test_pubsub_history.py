import unittest

from asab.pubsub import PubSub


class _AppStub(object):

	Loop = None


class PubSubHistoryTest(unittest.TestCase):

	def test_enable_history_records_published_messages(self):
		app = _AppStub()
		pubsub = PubSub(app)
		pubsub.enable_history(2)

		pubsub.publish("Hello!", "world", asynchronously=False)
		pubsub.publish("Hello!", 42, flag=True)
		pubsub.publish("Other!", "dropped")

		history = pubsub.get_history()
		self.assertEqual(len(history), 2)
		self.assertEqual(history[0]["message_type"], "Hello!")
		self.assertEqual(history[0]["args"], [42])
		self.assertEqual(history[0]["kwargs"], {"flag": True})
		self.assertEqual(history[1]["message_type"], "Other!")
		self.assertNotIn("kwargs", history[1])

	def test_history_disabled_by_default(self):
		app = _AppStub()
		pubsub = PubSub(app)
		pubsub.publish("Hello!")
		self.assertEqual(pubsub.get_history(), [])

	def test_history_listener_called(self):
		app = _AppStub()
		pubsub = PubSub(app)
		pubsub.enable_history(10)
		seen = []
		pubsub.set_history_listener(seen.append)
		pubsub.publish("Ping!", 1)
		self.assertEqual(len(seen), 1)
		self.assertEqual(seen[0]["message_type"], "Ping!")
		self.assertEqual(seen[0]["args"], [1])

	def test_publish_delivers_when_history_serialization_fails(self):
		app = _AppStub()
		pubsub = PubSub(app)
		pubsub.enable_history(10)
		delivered = []

		def on_event(message_type, payload):
			delivered.append(message_type)

		pubsub.subscribe("Cycle!", on_event)
		cyclic = []
		cyclic.append(cyclic)
		pubsub.publish("Cycle!", cyclic)

		self.assertEqual(delivered, ["Cycle!"])
		self.assertEqual(pubsub.get_history(), [])


if __name__ == "__main__":
	unittest.main()
