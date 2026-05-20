"""
交易日志模块
- 使用文件句柄保持，避免频繁 open/close
- 支持 CSV 格式日志
"""
import csv
import os
import logging
import threading
from typing import Optional

from .models import TradeEvent

logger = logging.getLogger(__name__)


class TradeLogger:
    """交易日志记录器（保持文件句柄，线程安全）"""

    CSV_HEADERS = [
        "timestamp", "event_type", "symbol", "direction", "volume",
        "price", "pnl", "balance_after", "ai_reason",
    ]

    def __init__(self, log_file: str = "trade_log.csv"):
        self.log_file = log_file
        self._lock = threading.Lock()
        self._file_handle: Optional[csv.writer] = None
        self._fp = None
        self._init_csv()

    def _init_csv(self):
        """初始化 CSV 文件（如不存在则创建并写表头）"""
        file_exists = os.path.exists(self.log_file)
        self._fp = open(self.log_file, 'a', newline='', encoding='utf-8')
        self._file_handle = csv.writer(self._fp)
        if not file_exists:
            self._file_handle.writerow(self.CSV_HEADERS)
            self._fp.flush()

    def log(self, event: TradeEvent):
        """记录交易事件（线程安全）"""
        with self._lock:
            if self._file_handle is None:
                self._init_csv()
            self._file_handle.writerow(event.to_row())
            self._fp.flush()

    def close(self):
        """关闭文件句柄"""
        with self._lock:
            if self._fp:
                try:
                    self._fp.close()
                except Exception:
                    pass
                self._fp = None
                self._file_handle = None

    def __del__(self):
        self.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
