"""Persistent operational logging and fatal-signal diagnostics."""
from __future__ import annotations

import faulthandler
import logging
import os
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler

_LOCK = threading.Lock()
_CONFIGURED_PATH: str | None = None
_FAULT_STREAM = None
_ORIG_SYS_HOOK = None
_ORIG_THREAD_HOOK = None


def get_logger(name: str = "mediaslim") -> logging.Logger:
    return logging.getLogger(name)


def configure_logging(logs_dir: str) -> logging.Logger:
    """Configure rotating file logging + faulthandler under ``logs_dir``."""
    global _CONFIGURED_PATH, _FAULT_STREAM, _ORIG_SYS_HOOK, _ORIG_THREAD_HOOK
    path = os.path.abspath(os.path.join(logs_dir, "mediaslim.log"))
    with _LOCK:
        logger = logging.getLogger("mediaslim")
        if _CONFIGURED_PATH == path:
            return logger
        try:
            os.makedirs(logs_dir, exist_ok=True)
        except OSError:
            return logger
        logger.setLevel(logging.INFO)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
        handler = RotatingFileHandler(
            path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s [%(threadName)s] %(message)s"
        ))
        logger.addHandler(handler)
        logger.propagate = False
        _CONFIGURED_PATH = path
        try:
            stream = open(path, "a", encoding="utf-8", buffering=1)
            faulthandler.enable(file=stream, all_threads=True)
            _FAULT_STREAM = stream
        except Exception:
            pass
        if _ORIG_SYS_HOOK is None:
            _ORIG_SYS_HOOK = sys.excepthook

            def _sys_hook(exc_type, exc, tb):
                logger.error(
                    "未捕获的线程异常：%s",
                    "".join(traceback.format_exception(exc_type, exc, tb)),
                )
                try:
                    _ORIG_SYS_HOOK(exc_type, exc, tb)
                except Exception:
                    pass

            sys.excepthook = _sys_hook
        if _ORIG_THREAD_HOOK is None:
            _ORIG_THREAD_HOOK = threading.excepthook

            def _thread_hook(args):
                if args.exc_type is not SystemExit:
                    logger.error(
                        "后台线程异常 [%s]：%s",
                        getattr(args.thread, "name", "?"),
                        "".join(traceback.format_exception(
                            args.exc_type, args.exc_value, args.exc_traceback
                        )),
                    )
                try:
                    _ORIG_THREAD_HOOK(args)
                except Exception:
                    pass

            threading.excepthook = _thread_hook
        logger.info("日志已初始化 path=%s pid=%s", path, os.getpid())
        return logger


def log_exception(message: str, *args) -> None:
    logging.getLogger("mediaslim").exception(message, *args)
