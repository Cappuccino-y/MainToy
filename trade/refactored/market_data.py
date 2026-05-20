"""
市场数据模块
- 主力合约识别
- 交易时间判断
- 交易日历缓存
- 基差计算
"""
import logging
import time
from datetime import datetime, timedelta, time as dt_time
from typing import Optional, Dict, Tuple

from .config import trading_config

logger = logging.getLogger(__name__)


class MarketDataProvider:
    """市场数据辅助服务"""

    def __init__(self, api):
        self.api = api
        self._trading_dates_cache: Optional[set] = None
        self._cache_loaded_at: Optional[datetime] = None
        self._cache_ttl = timedelta(hours=12)  # 缓存 12 小时

    # ---------- 主力合约识别 ----------

    def get_dominant_im(self) -> str:
        """获取 IM 股指期货的主力合约（基于持仓量）"""
        date = datetime.now()
        year = date.year % 100
        month = date.month

        def fmt(y, m):
            return f"{trading_config.symbol_prefix}{y:02d}{m:02d}"

        current = fmt(year, month)

        if month == 12:
            next_month, next_year = 1, (year + 1) % 100
        else:
            next_month, next_year = month + 1, year
        next_month_contract = fmt(next_year, next_month)

        quarter_months = [3, 6, 9, 12]
        found = False
        for qm in quarter_months:
            if qm > month:
                next_quarter_month, next_quarter_year = qm, year
                found = True
                break
        if not found:
            next_quarter_month, next_quarter_year = 3, (year + 1) % 100
        next_quarter = fmt(next_quarter_year, next_quarter_month)

        q_index = quarter_months.index(next_quarter_month)
        next_quarter2_month = quarter_months[(q_index + 1) % 4]
        next_quarter2_year = next_quarter_year
        if next_quarter2_month <= next_quarter_month:
            next_quarter2_year = (next_quarter_year + 1) % 100
        next_quarter2 = fmt(next_quarter2_year, next_quarter2_month)

        candidates = [current, next_month_contract, next_quarter, next_quarter2]
        logger.info(f"候选合约: {candidates}")

        # 批量订阅后等待数据到达
        quotes = {sym: self.api.get_quote(sym) for sym in candidates}
        self.api.wait_update(deadline=time.time() + 5)

        max_oi = -1
        dominant = current
        for sym in candidates:
            q = quotes[sym]
            oi = q.open_interest
            if oi is not None and oi > 0:
                logger.info(f"{sym} 持仓量: {oi}")
                if oi > max_oi:
                    max_oi = oi
                    dominant = sym

        if max_oi == -1:
            logger.warning("无法获取有效持仓量，默认使用当月合约")
        else:
            logger.info(f"识别主力合约: {dominant} (持仓量 {max_oi})")
        return dominant

    def get_next_dominant_im(self, current_symbol: str) -> str:
        """获取下一个主力合约（用于换月）"""
        code = current_symbol.split('.')[-1]
        year = 2000 + int(code[2:4])
        month = int(code[4:6])
        if month == 12:
            next_year, next_month = year + 1, 1
        else:
            next_year, next_month = year, month + 1
        return f"{trading_config.symbol_prefix}{next_year % 100:02d}{next_month:02d}"

    # ---------- 交易时间判断 ----------

    def is_trading_time(self, now: Optional[datetime] = None) -> bool:
        """判断当前是否在 IM 期货交易时段内"""
        if now is None:
            now = datetime.now()
        if now.weekday() >= 5:
            return False
        t = now.time()
        return any(
            dt_time(int(start.split(':')[0]), int(start.split(':')[1])) <= t <=
            dt_time(int(end.split(':')[0]), int(end.split(':')[1]))
            for start, end in trading_config.trading_sessions
        )

    def is_trading_day(self, date: Optional[datetime] = None) -> bool:
        """判断是否为交易日（带缓存）"""
        if date is None:
            date = datetime.now()

        # 检查缓存
        if (self._trading_dates_cache is not None and
                self._cache_loaded_at is not None and
                datetime.now() - self._cache_loaded_at < self._cache_ttl):
            return date.date() in self._trading_dates_cache

        # 加载缓存
        self._load_trading_dates()

        if self._trading_dates_cache is not None:
            return date.date() in self._trading_dates_cache

        # 缓存加载失败，使用简易判断
        return date.weekday() < 5

    def _load_trading_dates(self):
        """加载交易日历（一次性，带缓存）"""
        try:
            import akshare as ak
            import pandas as pd
            df = ak.tool_trade_date_hist_sina()
            df['trade_date'] = pd.to_datetime(df['trade_date'])
            self._trading_dates_cache = set(df['trade_date'].dt.date)
            self._cache_loaded_at = datetime.now()
            logger.info(f"交易日历缓存已加载，共 {len(self._trading_dates_cache)} 个交易日")
        except Exception as e:
            logger.warning(f"获取交易日历失败: {e}，将使用简易判断")
            self._trading_dates_cache = None
            self._cache_loaded_at = None

    def is_near_close(self, now: Optional[datetime] = None) -> bool:
        """判断是否临近休市/收盘"""
        if now is None:
            now = datetime.now()
        t = now.time()
        minutes = trading_config.near_close_minutes
        # 上午收盘前
        if self._time_in_range(t, "11:30", minutes):
            return True
        # 下午收盘前
        if self._time_in_range(t, "15:00", minutes):
            return True
        # 夜盘收盘前
        if self._time_in_range(t, "23:00", minutes):
            return True
        return False

    @staticmethod
    def _time_in_range(t, end_str: str, minutes: int) -> bool:
        """判断时间是否在 end_str 前 minutes 分钟内"""
        h, m = map(int, end_str.split(':'))
        end = dt_time(h, m)
        start = dt_time(h, m - minutes) if m >= minutes else dt_time(h - 1, 60 + m - minutes)
        return start <= t <= end

    def get_next_break_info(self, now: Optional[datetime] = None) -> str:
        """获取下一休市信息"""
        if now is None:
            now = datetime.now()
        if not self.is_trading_time(now):
            return "当前非交易时段"

        t = now.time()
        if dt_time(9, 30) <= t <= dt_time(11, 29):
            mins = (datetime.combine(now.date(), dt_time(11, 30)) - now).seconds // 60
            info = f"下一休市: 上午休市 11:30（还有约{mins}分钟）"
        elif dt_time(13, 0) <= t <= dt_time(14, 59):
            mins = (datetime.combine(now.date(), dt_time(15, 0)) - now).seconds // 60
            info = f"下一休市: 下午收盘 15:00（还有约{mins}分钟）"
        elif dt_time(21, 0) <= t <= dt_time(22, 59):
            mins = (datetime.combine(now.date(), dt_time(23, 0)) - now).seconds // 60
            info = f"下一休市: 夜盘收盘 23:00（还有约{mins}分钟）"
        else:
            return "当前非交易时段"

        if mins <= trading_config.near_close_minutes:
            info += "（⚠️ 即将休市，慎开新仓）"
        return info

    # ---------- 基差与账户信息 ----------

    def get_basis_info(self, symbol: str, index_price: float, im_quote) -> Dict:
        """获取基差信息"""
        im_price = im_quote.last_price
        basis = im_price - index_price
        basis_pct = (basis / index_price) * 100 if index_price else 0

        try:
            contract_info = self.api.get_contract_info(symbol)
            expiry = datetime.fromtimestamp(contract_info['expire_datetime'])
        except Exception:
            code = symbol.split('.')[-1]
            year = 2000 + int(code[2:4])
            month = int(code[4:6])
            expiry = datetime(year, month, 15)

        days_to_expiry = (expiry - datetime.now()).days

        return {
            "index_price": index_price,
            "im_price": im_price,
            "basis": basis,
            "basis_pct": basis_pct,
            "days_to_expiry": days_to_expiry,
            "symbol": symbol,
        }

    def index_to_future_price(self, idx_price: float, im_quote, index_price: float) -> float:
        """将指数价格换算为期货价格，圆整到最小变动价位"""
        fut_price = im_quote.last_price
        if index_price <= 0 or fut_price <= 0:
            return round(idx_price / trading_config.min_price_tick) * trading_config.min_price_tick
        basis_rate = fut_price / index_price
        return round(idx_price * basis_rate / trading_config.min_price_tick) * trading_config.min_price_tick
