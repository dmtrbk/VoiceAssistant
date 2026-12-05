import os
import tempfile
import unittest
from unittest.mock import patch

from jarvis_markets.home import project_dir


class TestProjectDir(unittest.TestCase):
    def test_finds_assistant_root(self):
        root = project_dir()
        self.assertTrue(os.path.isfile(os.path.join(root, "assistant.py")))

    def test_jarvis_home_overrides_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"JARVIS_HOME": tmp}):
                self.assertEqual(project_dir(), os.path.abspath(tmp))

    def test_trading_files_use_project_dir(self):
        from jarvis_markets.crypto import common as crypto_common
        from jarvis_markets.crypto.linear import settings_store
        from jarvis_markets.stocks import common as stocks_common

        root = project_dir()
        self.assertEqual(crypto_common._PROJECT_DIR, root)
        self.assertEqual(stocks_common._PROJECT_DIR, root)
        self.assertEqual(os.path.dirname(settings_store._PATH), root)
        self.assertTrue(crypto_common._HOLD_PATH.endswith("jarvis_crypto_holds.json"))
        self.assertTrue(stocks_common._TRADE_PATH.endswith("jarvis_trades.json"))
        self.assertTrue(os.path.isfile(stocks_common._RU_CA))


if __name__ == "__main__":
    unittest.main()
