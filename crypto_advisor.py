"""Совместимость: реализация в jarvis_markets.crypto_advisor."""
import sys

import jarvis_markets.crypto_advisor as _impl

if __name__ == "__main__":
    raise SystemExit(_impl.main())
else:
    sys.modules[__name__] = _impl
