import os
import sys

from ospatch_server.config import load_config

from .app import PatchApp
from .client import AdminClient


def main() -> int:
    try:
        config = load_config()
        token = os.environ.get("OSPATCH_ADMIN_TOKEN") or config.read_secret(config.admin.token_file)
    except (OSError, ValueError) as exc:
        print(f"설정 오류: {exc}", file=sys.stderr)
        return 2
    PatchApp(AdminClient(config.tui.server_url, token), config.tui.refresh_seconds).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
