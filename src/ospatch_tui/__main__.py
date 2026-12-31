import sys

from ospatch_server.config import load_config

from .app import PatchApp
from .client import AdminClient


def main() -> int:
    try:
        config = load_config()
    except (OSError, ValueError) as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return 2
    PatchApp(AdminClient(config.tui.server_url or config.local_url()), config.tui.refresh_seconds).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
