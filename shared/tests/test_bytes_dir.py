import unittest

from mango_shared.bytes_dir import usage_payload


class BytesDirectionTests(unittest.TestCase):
    def test_share_directions_map_to_pool_fields(self):
        self.assertEqual(usage_payload(123, 456), {"bytes_out": 123, "bytes_in": 456})

    def test_invalid_counts_are_rejected(self):
        with self.assertRaises(ValueError):
            usage_payload(-1, 0)
        with self.assertRaises(TypeError):
            usage_payload(True, 0)


if __name__ == "__main__":
    unittest.main()
