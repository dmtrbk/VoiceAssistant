"""Совместимость: реализация в jarvis_markets.conky_markets."""
import sys

import jarvis_markets.conky_markets as _impl

if __name__ == "__main__":
    _impl.main()
else:
    sys.modules[__name__] = _impl
