from pathlib import Path


def log_config(directory: Path, level: str, max_size_mb: int, backup_count: int) -> dict:
    """uvicorn과 업무 로그를 log/server.log 하나에 모으고 크기가 차면 교체한다."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {"format": "%(asctime)s %(levelname)s [%(name)s] %(message)s"},
        },
        "handlers": {
            "file": {
                "class": "logging.handlers.RotatingFileHandler",
                "filename": str(directory / "server.log"),
                "maxBytes": max_size_mb * 1024 * 1024,
                "backupCount": backup_count,
                "encoding": "utf-8",
                "formatter": "default",
            },
        },
        "root": {"level": level.upper(), "handlers": ["file"]},
    }
