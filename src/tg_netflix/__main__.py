from __future__ import annotations

import logging

from .bot import build_application
from .config import load_settings


def main() -> None:
    settings = load_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    app = build_application(settings)
    app.run_polling(stop_signals=None)


if __name__ == "__main__":
    main()
