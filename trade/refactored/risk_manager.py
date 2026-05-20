"""
风控计算模块
- ATR 计算
- 应激指标
- 最大手数计算
- 信心→手数映射
"""
import logging
import math
import time
from typing import Optional

import pandas as pd

from .models import AIData
from .config import trading_config

logger = logging.getLogger(__name__)


class RiskManager:
    """风控计算服务"""

    def __init__(self, api, symbol: str):
        self.api = api
        self.symbol = symbol
        self.ai_data = AIData()

    # ---------- ATR 计算 ----------

    def calculate_fut_atr(self) -> AIData:
        """计算 IM 主力合约的 5/15/60 分钟 ATR，并更新 stress_level"""
        try:
            kline_5m = self.api.get_kline_serial(self.symbol, 5 * 60, data_length=200)
            kline_15m = self.api.get_kline_serial(self.symbol, 15 * 60, data_length=200)
            kline_60m = self.api.get_kline_serial(self.symbol, 60 * 60, data_length=200)

            self.api.wait_update(deadline=time.time() + 5)

            self.ai_data.atr_5 = self._calc_atr(kline_5m)
            self.ai_data.atr_15 = self._calc_atr(kline_15m)
            self.ai_data.atr_60 = self._calc_atr(kline_60m)

            if self.ai_data.atr_60 > 0:
                self.ai_data.stress_level = self.ai_data.atr_5 / self.ai_data.atr_60
            else:
                self.ai_data.stress_level = 1.0

            logger.info(
                f"期货ATR: 5min={self.ai_data.atr_5:.2f}, "
                f"15min={self.ai_data.atr_15:.2f}, "
                f"60min={self.ai_data.atr_60:.2f}, "
                f"Stress={self.ai_data.stress_level:.2f}"
            )
        except Exception as e:
            logger.error(f"计算期货ATR失败: {e}，使用默认值")
            self.ai_data = AIData()

        return self.ai_data

    @staticmethod
    def _calc_atr(df, period: int = 14) -> float:
        """计算 ATR"""
        if df is None or len(df) < period + 1:
            return 0.0
        high = df['high']
        low = df['low']
        close = df['close']
        prev_close = close.shift(1)
        tr = pd.concat([
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs()
        ], axis=1).max(axis=1)
        atr = tr.rolling(period).mean().iloc[-1]
        return float(atr) if not pd.isna(atr) else 0.0

    # ---------- 最大手数计算 ----------

    def get_max_lots(self, im_quote, api_account) -> int:
        """
        计算最大可开手数（考虑资金使用比例限制）
        修复：简化冗余逻辑，直接返回 80% 资金可开手数
        """
        if api_account is None:
            return 0

        balance = api_account.balance + api_account.position_profit
        im_price = im_quote.last_price

        if im_price <= 0 or balance <= 0:
            return 0

        margin_per_lot = im_price * trading_config.contract_multiplier * trading_config.margin_rate
        max_lots = int(balance // margin_per_lot)

        # 直接使用 80% 安全比例
        max_lots_safe = int(balance * trading_config.max_capital_usage // margin_per_lot)
        return max_lots_safe

    # ---------- 信心→手数映射 ----------

    def confidence_to_volume(self, confidence: float, max_lots: int) -> int:
        """
        根据信心级别计算开仓手数
        与 AI prompt 中的规则严格对齐
        """
        if confidence < trading_config.min_confidence or max_lots < 1:
            return 0

        for (low, high), ratio in trading_config.confidence_tiers.items():
            if low <= confidence < high:
                volume = max(1, math.ceil(max_lots * ratio))
                break
        else:
            # confidence >= 0.85
            volume = max(1, min(
                math.ceil(max_lots * trading_config.confidence_tiers[(0.85, 1.01)]),
                int(max_lots * trading_config.max_confidence_ratio)
            ))

        return min(volume, max_lots)

    # ---------- 风险校验 ----------

    def validate_risk(self, entry_price: float, stop_loss: float,
                      volume: int, account_equity: float) -> bool:
        """
        校验单笔风险是否超过账户权益的 2%
        (入场价 - 止损价) × 200 × 手数 ≤ 账户权益 × 2%
        """
        if entry_price <= 0 or stop_loss <= 0:
            return False
        risk_amount = abs(entry_price - stop_loss) * trading_config.contract_multiplier * volume
        max_risk = account_equity * trading_config.max_risk_per_trade_pct
        return risk_amount <= max_risk

    def adjust_volume_for_risk(self, entry_price: float, stop_loss: float,
                               volume: int, account_equity: float) -> int:
        """根据风险约束调整手数"""
        if entry_price <= 0 or stop_loss <= 0 or account_equity <= 0:
            return 0
        risk_per_lot = abs(entry_price - stop_loss) * trading_config.contract_multiplier
        max_risk = account_equity * trading_config.max_risk_per_trade_pct
        if risk_per_lot <= 0:
            return volume
        max_volume_by_risk = int(max_risk // risk_per_lot)
        return min(volume, max(1, max_volume_by_risk))
