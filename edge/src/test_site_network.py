import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import site_network as n


class NetworkBoundaryTests(unittest.TestCase):
    def handler(self, peer, host, **extra):
        return SimpleNamespace(client_address=(peer, 12345), headers={"Host": host, **extra})

    def test_missing_config_denies(self):
        with patch.dict(os.environ, {}, clear=True):
            h = self.handler("127.0.0.1", "127.0.0.1:8080")
            self.assertFalse(n.operator_allowed(h))
            self.assertFalse(n.sync_allowed(h))
            with self.assertRaises(ValueError):
                n.analytics_origin()

    def test_explicit_private_configuration(self):
        config = {"SF_OPERATOR_ORIGIN": "http://10.42.7.10:8080",
                  "SF_TRUSTED_LAN": "10.42.7.0/24",
                  "SF_ANALYTICS_PEER": "10.42.7.20",
                  "SF_ANALYTICS_ORIGIN": "http://10.42.7.20:9190"}
        host = "10.42.7.10:8080"
        with patch.dict(os.environ, config, clear=True):
            self.assertTrue(n.operator_allowed(self.handler("10.42.7.30", host)))
            self.assertTrue(n.operator_allowed(self.handler("127.0.0.1", host)))
            self.assertFalse(n.operator_allowed(self.handler("10.42.8.30", host)))
            self.assertFalse(n.operator_allowed(self.handler("10.42.7.0", host)))
            self.assertFalse(n.operator_allowed(self.handler("10.42.7.255", host)))
            self.assertFalse(n.operator_allowed(self.handler("10.42.7.30", "wrong:8080")))
            self.assertFalse(n.operator_allowed(self.handler("203.0.113.5", host, **{"X-Forwarded-For": "10.42.7.30"})))
            self.assertTrue(n.sync_allowed(self.handler("10.42.7.20", host)))
            self.assertFalse(n.sync_allowed(self.handler("10.42.7.30", host)))
            self.assertFalse(n.sync_allowed(self.handler("10.42.7.20", "wrong:8080")))
            self.assertEqual(n.analytics_origin(), config["SF_ANALYTICS_ORIGIN"])

    def test_invalid_networks_and_endpoints(self):
        for value in ("0.0.0.0/0", "10.0.0.0/8", "10.42.7.9/24", "203.0.113.0/24", ""):
            self.assertIsNone(n.trusted_network(value))
        for value in ("https://10.42.7.20:9190", "http://10.42.7.20:9190/path",
                      "http://user:password@10.42.7.20:9190", "http://203.0.113.5:9190",
                      "http://10.42.7.20", "http://127.0.0.1:9190", ""):
            self.assertEqual(n.private_http_origin(value), "")


if __name__ == "__main__":
    unittest.main()
