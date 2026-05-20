"""
新闻管理模块
- 新闻抓取后台线程
- 历史新闻回补
- 新闻缓存管理
"""
import logging
import threading
import time
from datetime import datetime
from typing import List, Dict, Any, Optional

from .config import trading_config

logger = logging.getLogger(__name__)


class NewsManager:
    """新闻管理服务"""

    def __init__(self, news_fetcher):
        self.fetcher = news_fetcher
        self.news_cache: List[Dict[str, Any]] = []
        self.lock = threading.Lock()
        self.running = False
        self.history_backfilled = False
        self._thread: Optional[threading.Thread] = None

    def start(self):
        """启动新闻后台线程"""
        self.running = True
        self._thread = threading.Thread(target=self._fetcher_loop, daemon=True)
        self._thread.start()
        logger.info("新闻管理线程已启动")

    def stop(self):
        """停止新闻后台线程"""
        self.running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        logger.info("新闻管理线程已停止")

    def get_recent_news(self, minutes: int = 60) -> List[Dict[str, Any]]:
        """获取最近 N 分钟的新闻"""
        cutoff = datetime.now() - timedelta(minutes=minutes)
        with self.lock:
            return [
                n for n in self.news_cache
                if self._parse_news_time(n) > cutoff
            ]

    def get_all_news_text(self) -> str:
        """获取所有缓存新闻的文本"""
        with self.lock:
            if not self.news_cache:
                return "（无重要快讯）"
            return "\n".join([
                f"- {item.get('time', '未知时间')}: "
                f"{item.get('data', {}).get('content', '无内容')}"
                for item in self.news_cache
            ])

    def _fetcher_loop(self):
        """后台新闻抓取循环"""
        last_fetch = datetime.now()
        while self.running:
            if not self.history_backfilled:
                self._backfill_historical_news()
                self.history_backfilled = True
                last_fetch = datetime.now()

            now = datetime.now()
            start_str = last_fetch.strftime("%Y-%m-%d %H:%M:%S")
            end_str = now.strftime("%Y-%m-%d %H:%M:%S")

            try:
                new_news = self.fetcher.fetch_important_news(start_str, end_str)
                if new_news:
                    with self.lock:
                        self.news_cache.extend(new_news)
                    logger.info(f"抓取到 {len(new_news)} 条新新闻")
            except Exception as e:
                logger.warning(f"新闻抓取失败: {e}")

            last_fetch = now
            time.sleep(trading_config.news_fetch_interval_sec)

    def _backfill_historical_news(self):
        """回补历史新闻"""
        prev_trading_day = self._get_previous_trading_day_15(datetime.now())
        start_str = prev_trading_day.strftime("%Y-%m-%d %H:%M:%S")
        end_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        logger.info(f"回补历史新闻: {start_str} → {end_str}")
        try:
            news = self.fetcher.fetch_important_news(start_str, end_str)
            if news:
                with self.lock:
                    self.news_cache.extend(news)
                logger.info(f"回补 {len(news)} 条历史新闻")
        except Exception as e:
            logger.error(f"历史新闻回补失败: {e}")

    @staticmethod
    def _get_previous_trading_day_15(dt: datetime) -> datetime:
        """获取前一个交易日的 15:00"""
        date = dt - __import__('datetime', fromlist=['timedelta']).timedelta(days=1)
        while date.weekday() >= 5:  # 简易判断（周末非交易日）
            date -= __import__('datetime', fromlist=['timedelta']).timedelta(days=1)
        return date.replace(hour=15, minute=0, second=0, microsecond=0)

    @staticmethod
    def _parse_news_time(item: Dict[str, Any]) -> datetime:
        """解析新闻时间"""
        time_str = item.get('time', '')
        try:
            return datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return datetime.min
