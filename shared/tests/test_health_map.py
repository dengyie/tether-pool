import unittest

from mango_shared.health_map import map_pool_health, map_share_health


class HealthMapTests(unittest.TestCase):
    def test_share_states_map_to_pool_vocabulary(self):
        self.assertEqual(map_share_health("alive"), "healthy")
        self.assertEqual(map_share_health("suspect"), "degraded")
        self.assertEqual(map_share_health("dead"), "dead")
        self.assertEqual(map_share_health("unmanaged"), "disabled")

    def test_pool_states_map_to_share_diagnostics(self):
        self.assertEqual(map_pool_health("healthy"), "alive")
        self.assertEqual(map_pool_health("degraded"), "suspect")
        self.assertEqual(map_pool_health("half_open"), "suspect")
        self.assertEqual(map_pool_health("dead"), "dead")
        self.assertEqual(map_pool_health("disabled"), "unmanaged")
        self.assertEqual(map_pool_health("unprobed"), "unmanaged")

    def test_values_are_trimmed_and_case_insensitive(self):
        self.assertEqual(map_share_health(" ALIVE "), "healthy")
        self.assertEqual(map_pool_health("Half_Open"), "suspect")

    def test_unknown_states_are_rejected_or_use_explicit_default(self):
        with self.assertRaises(ValueError):
            map_share_health("mystery")
        with self.assertRaises(ValueError):
            map_pool_health("mystery")
        self.assertEqual(map_share_health("mystery", default="unknown"), "unknown")
        self.assertEqual(map_pool_health("mystery", default="unknown"), "unknown")
        self.assertEqual(map_share_health(None, default="unknown"), "unknown")


if __name__ == "__main__":
    unittest.main()
