"""Unit and contract validation tests covering contracts/validate_contracts.py & check_breaking.py."""

import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONTRACTS_DIR = _REPO_ROOT / "contracts"
if str(_CONTRACTS_DIR) not in sys.path:
    sys.path.insert(0, str(_CONTRACTS_DIR))

import check_breaking  # noqa: E402
import validate_contracts  # noqa: E402


class ContractsTests(unittest.TestCase):
    def test_all_contracts_and_examples_valid_openapi_31(self):
        checked = validate_contracts.validate_all(_REPO_ROOT)
        self.assertIn("health-events.v1.yaml", checked)
        self.assertIn("clash-export.v1.yaml", checked)
        self.assertIn("node-export.v1.yaml", checked)
        self.assertIn("health-events.v1.json", checked)
        self.assertIn("clash-export.v1.json", checked)

    def test_breaking_detector_allows_additive_and_catches_removals(self):
        base = {
            "openapi": "3.1.0",
            "paths": {
                "/v1/demo": {
                    "post": {
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {"type": "object", "required": ["a"]}
                                }
                            }
                        },
                        "responses": {
                            "200": {
                                "description": "ok",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {"id": {"type": "string"}},
                                        }
                                    }
                                },
                            }
                        },
                    }
                }
            },
        }
        additive = {
            "openapi": "3.1.0",
            "paths": {
                "/v1/demo": {
                    "post": {
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {"type": "object", "required": ["a"]}
                                }
                            }
                        },
                        "responses": {
                            "200": {
                                "description": "ok",
                                "content": {
                                    "application/json": {
                                        "schema": {
                                            "type": "object",
                                            "properties": {
                                                "id": {"type": "string"},
                                                "extra": {"type": "string"},
                                            },
                                        }
                                    }
                                },
                            }
                        },
                    }
                }
            },
        }
        self.assertEqual(check_breaking.detect_breaking_changes(base, additive), [])

        breaking = {
            "openapi": "3.1.0",
            "paths": {
                "/v1/demo": {
                    "post": {
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {"type": "object", "required": ["a", "b"]}
                                }
                            }
                        },
                        "responses": {
                            "200": {
                                "description": "ok",
                                "content": {
                                    "application/json": {
                                        "schema": {"type": "object", "properties": {}}
                                    }
                                },
                            }
                        },
                    }
                }
            },
        }
        found = check_breaking.detect_breaking_changes(base, breaking)
        self.assertEqual(len(found), 2)


if __name__ == "__main__":
    unittest.main()
