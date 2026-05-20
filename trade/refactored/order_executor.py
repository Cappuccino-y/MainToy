"""
订单执行模块
- 安全下单（带超时和撤单）
- 平仓（含应急模式）
- 止损止盈检查
"""
import logging
import time
from typing import Optional, List

from .models import Position, TradeEvent
from .config import trading_config

logger = logging.getLogger(__name__)


class OrderExecutor:
    """订单执行服务"""

    def __init__(self, api, symbol: str, position_manager, trade_logger, notifier):
        self.api = api
        self.symbol = symbol
        self.position_manager = position_manager
        self.trade_logger = trade_logger
        self.notifier = notifier
        self._orders: List = []
        self._orders_lock = __import__('threading').Lock()
        self._closing = False
        self.emergency_mode = False

    # ---------- 安全下单 ----------

    def execute_order_safe(
        self, symbol: str, direction: str, offset: str,
        volume: int, limit_price: float, timeout: int = 30
    ) -> Optional[float]:
        """
        安全下单：带超时、撤单、错误处理
        Returns: 成交均价，失败返回 None
        """
        try:
            order = self.api.insert_order(symbol, direction, offset, volume, limit_price)
            with self._orders_lock:
                self._orders.append(order)

            self.api.wait_update(deadline=time.time() + 2)
            start_time = time.time()

            while True:
                self.api.wait_update(deadline=time.time() + 2)

                if order.is_error or order.status == "REJECTED":
                    logger.error(f"订单失败: {order.last_msg}")
                    self.trade_logger.log(TradeEvent(
                        event_type="FAILED", symbol=symbol, direction=direction,
                        volume=volume, ai_reason=f"下单失败: {order.last_msg}"
                    ))
                    with self._orders_lock:
                        self._orders = [o for o in self._orders if o is not order]
                    return None

                if order.status == "FINISHED":
                    with self._orders_lock:
                        self._orders = [o for o in self._orders if o is not order]
                    if order.volume_left == 0:
                        return order.trade_price
                    else:
                        logger.warning(f"订单未完全成交: {order.volume_left}手未成交")
                        return None

                if time.time() - start_time > timeout:
                    logger.error("等待成交超时，尝试撤单")
                    self.api.cancel_order(order)
                    self.api.wait_update(deadline=time.time() + 2)
                    with self._orders_lock:
                        self._orders = [o for o in self._orders if o is not order]
                    return None

        except Exception as e:
            logger.error(f"下单异常: {e}")
            return None

    # ---------- 撤单 ----------

    def cancel_all_orders(self):
        """撤销所有未成交订单"""
        with self._orders_lock:
            alive_orders = [o for o in self._orders if o.status == "ALIVE"]
        if not alive_orders:
            logger.info("没有需要撤销的活跃订单")
            return
        for order in alive_orders:
            logger.info(f"撤销订单 {order.order_id} ...")
            self.api.cancel_order(order)
        self.api.wait_update(deadline=time.time() + 2)
        with self._orders_lock:
            self._orders = [o for o in self._orders if o.status == "ALIVE"]
        logger.info(f"已撤销 {len(alive_orders)} 个订单")

    # ---------- 平仓 ----------

    def close_position(self, reason: str, is_emergency: bool = False) -> bool:
        """
        平仓操作
        Returns: 是否成功
        """
        if self._closing:
            logger.warning("已有平仓操作正在进行，跳过本次平仓请求")
            return False

        self._closing = True
        try:
            pos = self.api.get_position(self.symbol)
            if pos.volume_long == 0 and pos.volume_short == 0:
                logger.info("当前无持仓，无需平仓")
                return True

            if pos.volume_long > 0:
                volume = pos.volume_long
                direction_close = 'SELL'
                direction_full = 'LONG'
            else:
                volume = pos.volume_short
                direction_close = 'BUY'
                direction_full = 'SHORT'

            # 获取对手价
            self.api.wait_update(deadline=time.time() + 2)
            im_quote = self.api.get_quote(self.symbol)
            ask_price = im_quote.ask_price1
            bid_price = im_quote.bid_price1
            last_price = im_quote.last_price

            if direction_full == 'LONG':
                market_price = bid_price if bid_price > 0 else last_price
            else:
                market_price = ask_price if ask_price > 0 else last_price

            limit_price = market_price if (is_emergency or market_price > 0) else (last_price if last_price > 0 else 0)
            if limit_price > 0:
                logger.info(f"使用对手价平仓: {limit_price:.2f}")

            avg_price = self.execute_order_safe(
                symbol=self.symbol, direction=direction_close, offset='CLOSE',
                volume=volume, limit_price=limit_price
            )

            if avg_price is not None:
                position = self.position_manager.get_position()
                entry = position.entry_price
                pnl = ((avg_price - entry) * volume * trading_config.contract_multiplier
                       if direction_full == "LONG"
                       else (entry - avg_price) * volume * trading_config.contract_multiplier)

                account = self.api.get_account()
                balance = account.balance + account.position_profit if account else 0

                self.trade_logger.log(TradeEvent(
                    event_type="CLOSE", symbol=self.symbol, direction=direction_full,
                    volume=volume, price=avg_price, pnl=pnl,
                    balance_after=balance, ai_reason=reason
                ))
                logger.info(f"平仓成功: {reason}, 盈亏: {pnl:.2f}")
                self.position_manager.reset_position()
                self.notifier.send(f"IM平仓成功: {reason}, 盈亏: {pnl:.2f}")
                return True
            else:
                logger.error(f"平仓失败！当前持仓: {direction_full} {volume}手")
                self.notifier.send(
                    f"⚠️ 紧急：IM平仓失败！{reason}，"
                    f"持仓 {direction_full} {volume}手，请立即处理！")
                if is_emergency:
                    time.sleep(3)
                    return self.close_position(reason + " (应急重试)", is_emergency=True)
                return False
        finally:
            self._closing = False

    # ---------- 应急平仓 ----------

    def emergency_close(self, reason: str, max_retries: int = 20):
        """
        应急平仓：带最大重试次数，防止无限循环
        """
        logger.critical("启动应急平仓模式...")
        self.notifier.send(f"🚨 应急平仓启动：{reason}")
        self.emergency_mode = True

        retries = 0
        while retries < max_retries:
            success = self.close_position(reason + " (应急)", is_emergency=True)
            if success:
                break
            retries += 1
            time.sleep(3)

        if retries >= max_retries:
            logger.critical(f"应急平仓达到最大重试次数 ({max_retries})，请人工介入！")
            self.notifier.send(f"🚨 应急平仓失败！已重试 {max_retries} 次，请立即人工处理！")

        self.emergency_mode = False
        logger.info("应急平仓完成，恢复正常运行")
        self.notifier.send("应急平仓完成，系统恢复")

    # ---------- 止损止盈检查 ----------

    def check_stop_profit(self, im_quote) -> bool:
        """
        检查止损止盈是否触发
        Returns: True if triggered
        """
        if self._closing or self.position_manager.get_position().is_empty:
            return False

        current_price = im_quote.last_price
        if current_price <= 0:
            return False

        position = self.position_manager.get_position()
        trigger_reason = None

        if position.direction == 'LONG':
            if current_price <= position.stop_loss:
                trigger_reason = "止损触发"
            elif current_price >= position.take_profit:
                trigger_reason = "止盈触发"
        elif position.direction == 'SHORT':
            if current_price >= position.stop_loss:
                trigger_reason = "止损触发"
            elif current_price <= position.take_profit:
                trigger_reason = "止盈触发"

        if trigger_reason:
            success = self.close_position(trigger_reason)
            if not success:
                self.emergency_close(trigger_reason)
            return True
        return False
