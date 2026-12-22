"""Запуск: python3 run.py --config <путь к config.json>. Код выхода — из main()."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from honor_bridge.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
