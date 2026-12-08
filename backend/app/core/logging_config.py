import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_done = False


def configure_logging(level: str = "INFO", log_dir: Path | None = None) -> None:
    global _done
    if _done:
        return
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s")
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    if log_dir:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            fh = RotatingFileHandler(log_dir / "copilot.log", maxBytes=20 * 1024 * 1024, backupCount=5,
                                     encoding="utf-8")
            fh.setFormatter(fmt)
            root.addHandler(fh)
        except OSError as exc:
            root.warning("File logging disabled: %s", exc)
    for noisy in ("httpx", "urllib3", "pdfminer", "PIL", "sentence_transformers", "google_genai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _done = True
