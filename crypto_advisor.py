"""Совместимость: реализация в пакете jarvis_markets."""
import os
import sys

os.environ.setdefault("JARVIS_HOME", os.path.dirname(os.path.abspath(__file__)))

import jarvis_markets.crypto_advisor as _impl

if __name__ == "__main__":
    raise SystemExit(_impl.main())
else:
    sys.modules[__name__] = _impl
