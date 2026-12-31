import logging
import logging.config

from ospatch_server.logs import log_config


def test_writes_and_rotates(tmp_path):
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    config = log_config(tmp_path / "log", "info", 1, 2)
    config["handlers"]["file"]["maxBytes"] = 300
    try:
        logging.config.dictConfig(config)
        for index in range(20):
            logging.getLogger("ospatch").info("서버 등록 %d", index)
        logging.getLogger("ospatch").debug("숨김")
        root.handlers[0].close()
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
    names = sorted(path.name for path in (tmp_path / "log").iterdir())
    assert names == ["server.log", "server.log.1", "server.log.2"]
    last = (tmp_path / "log" / "server.log").read_text(encoding="utf-8")
    assert "INFO [ospatch] 서버 등록 19" in last and "숨김" not in last
