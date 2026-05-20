"""
换月管理模块
- 检测是否需要换月
- 平旧仓开新仓
- 基差偏移计算
"""
import logging
import time

from .models import Position
from .config import trading_config

logger = logging.getLogger(__name__)


class RolloverManager:
    """换月管理服务"""

    def __init__(self, api, market_data, position_manager, order_executor, notifier):
        self.api = api
        self.market_data = market_data
        self.position_manager = position_manager
        self.order_executor = order_executor
        self.notifier = notifier

    def rollover_if_needed(self, current_symbol: str, index_price: float) -> str:
        """
        检查并执行换月
        Returns: 新合约符号（如果换月），否则返回原合约
        """
        basis_info = self.market_data.get_basis_info(
            current_symbol, index_price, self.api.get_quote(current_symbol)
        )

        if basis_info['days_to_expiry'] > trading_config.rollover_days_threshold:
            return current_symbol

        pos = self.api.get_position(current_symbol)
        if pos.volume_long == 0 and pos.volume_short == 0:
            return current_symbol

        new_symbol = self.market_data.get_next_dominant_im(current_symbol)
        if not new_symbol or new_symbol == current_symbol:
            return current_symbol

        logger.info(f"开始换月：{current_symbol} → {new_symbol}")

        old_direction = "LONG" if pos.volume_long > 0 else "SHORT"
        old_volume = pos.volume_long if old_direction == "LONG" else pos.volume_short
        old_stop_loss = self.position_manager.get_position().stop_loss
        old_take_profit = self.position_manager.get_position().take_profit

        # 平旧仓
        success = self.order_executor.close_position("换月平仓")
        if not success:
            logger.error("换月平仓失败，终止换月操作")
            self.notifier.send("⚠️ 换月平仓失败，请手动处理")
            return current_symbol

        self.api.wait_update(deadline=time.time() + 2)

        # 计算基差偏移
        old_quote = self.api.get_quote(current_symbol)
        new_quote = self.api.get_quote(new_symbol)
        old_basis = old_quote.last_price - index_price if old_quote.last_price else 0
        new_basis = new_quote.last_price - index_price if new_quote.last_price else 0
        basis_shift = new_basis - old_basis

        # 新开仓限价
        if old_direction == "LONG":
            limit_price = new_quote.ask_price1 if new_quote.ask_price1 > 0 else new_quote.last_price
        else:
            limit_price = new_quote.bid_price1 if new_quote.bid_price1 > 0 else new_quote.last_price

        new_stop_loss = old_stop_loss + basis_shift
        new_take_profit = old_take_profit + basis_shift

        avg_price = self.order_executor.execute_order_safe(
            symbol=new_symbol,
            direction='BUY' if old_direction == 'LONG' else 'SELL',
            offset='OPEN',
            volume=old_volume,
            limit_price=limit_price,
            timeout=30,
        )

        if avg_price is not None:
            self.position_manager.update_position(
                direction=old_direction,
                volume=old_volume,
                entry_price=avg_price,
                stop_loss=new_stop_loss,
                take_profit=new_take_profit,
                last_ai_decision=f"换月从 {current_symbol} 迁移",
            )
            account = self.api.get_account()
            balance = account.balance + account.position_profit if account else 0
            self.notifier.send(
                f"IM换月完成: {old_direction} {old_volume}手，新合约 {new_symbol}"
            )
            logger.info(f"换月完成: {old_direction} {old_volume}手 @ {avg_price:.2f}")
            return new_symbol
        else:
            logger.error("换月开仓失败，账户处于空仓状态！")
            self.notifier.send(
                f"🚨 紧急：IM换月开仓失败！原持仓 {old_direction} {old_volume}手已平，"
                f"新合约 {new_symbol} 开仓失败，请立即手动处理！"
            )
            self.order_executor.emergency_mode = True
            return current_symbol
