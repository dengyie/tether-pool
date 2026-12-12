import unittest

from mango_shared.versioning import parse_contract_version


class VersioningTests(unittest.TestCase):
    def test_strict_contract_version(self):
        self.assertEqual(parse_contract_version("Ingress-Manifest.v1"), ("ingress-manifest", 1))
        self.assertIsNone(parse_contract_version("v1"))
        self.assertIsNone(parse_contract_version("ingress-manifest.v0"))
        self.assertIsNone(parse_contract_version("ingress-manifest.v1.extra"))


if __name__ == "__main__":
    unittest.main()
