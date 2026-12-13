import unittest

from mango_shared.region import canonical_region, regions_match


class RegionTests(unittest.TestCase):
    def test_canonical_region_aliases(self):
        self.assertEqual(canonical_region("United-States"), "us")
        self.assertEqual(canonical_region("Hong Kong"), "hong kong")
        self.assertEqual(canonical_region("Hong_Kong"), "hk")
        self.assertEqual(canonical_region("us-west"), "us-west")

    def test_us_generic_matches_subregions(self):
        self.assertTrue(regions_match("usa", "us-west"))
        self.assertFalse(regions_match("us-east", "us-west"))

    def test_empty_and_unknown_regions_are_stable(self):
        self.assertEqual(canonical_region(None), "")
        self.assertEqual(canonical_region("mars-1"), "mars-1")
        self.assertTrue(regions_match("mars-1", "mars-1"))


if __name__ == "__main__":
    unittest.main()
