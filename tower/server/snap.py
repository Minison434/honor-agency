"""Подключает tools/snapshot.py: снимок башни строится тем же кодом, копии нет."""
import os
import sys

_TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools')
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
import snapshot  # noqa: E402
