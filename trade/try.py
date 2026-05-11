import logging
import time
from tqsdk import TqApi, TqAuth, TqKq
from typing import Dict, Tuple, Optional, List
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')


class TqSimTrader:
    """天勤模拟交易测试类，封装账户连接、下单、状态查询等功能"""

    def __init__(self, account: str, password: str, symbol: str = "CFFEX.IM2606"):
        self.account = account
        self.password = password
        self.symbol = symbol
        self.api = None
        self.quote = None
        self._connected = False
        self._orders = []  # 记录所有提交的订单

    def connect(self) -> bool:
        """连接云端模拟账户"""
        try:
            self.api = TqApi(TqKq(), auth=TqAuth(self.account, self.password))
            self.quote = self.api.get_quote(self.symbol)
            self._connected = True
            logging.info("云端模拟账户连接成功")
            return True
        except Exception as e:
            logging.error(f"连接失败: {e}")
            return False

    def get_current_price(self) -> float:
        """获取当前参考价格（非交易时段使用昨收）"""
        if not self._connected:
            raise RuntimeError("请先调用 connect() 连接账户")
        # self.api.wait_update(deadline=time.time() + 2)
        price = self.quote.last_price
        if price <= 0:
            price = self.quote.pre_close
        return price

    def place_order(self, direction: str, offset: str, volume: int, limit_price: float) -> object:
        """下单并返回订单对象"""
        if not self._connected:
            raise RuntimeError("请先调用 connect() 连接账户")

        logging.info(f"准备下单: {direction} {volume}手 @ {limit_price:.2f}")
        order = self.api.insert_order(
            symbol=self.symbol,
            direction=direction,
            offset=offset,
            volume=volume,
            limit_price=limit_price
        )
        
        self._orders.append(order)
        return order

    def print_order_status(self, order):
        """打印订单详细信息"""
        logging.info("订单已提交！")
        logging.info(f"  订单ID: {order.order_id}")
        logging.info(f"  合约: {order.exchange_id}.{order.instrument_id}")
        logging.info(f"  方向: {order.direction}")
        logging.info(f"  开平: {order.offset}")
        logging.info(f"  数量: {order.volume_orign}")
        logging.info(f"  限价: {order.limit_price}")
        logging.info(f"  状态: {order.status}")
        logging.info(f"  已成交: {order.volume_orign - order.volume_left} / {order.volume_orign}")
        logging.info(f"  最后消息: {order.last_msg}")

    def wait_for_order_update(self, order, timeout: float = 10.0):
        """等待订单状态变化"""
        logging.info("等待订单状态更新...")
        start_time = time.time()
        while time.time() - start_time < timeout:
            
            if order.status != "ALIVE":
                break
            time.sleep(1)

    def print_final_order_status(self, order):
        """打印订单最终状态"""
        logging.info(f"最终订单状态: {order.status}")
        if order.status == "FINISHED":
            if order.volume_left == 0:
                logging.info(f"  订单已全部成交，成交均价: {order.trade_price:.2f}")
            else:
                logging.warning(f"  订单已结束但未全部成交，剩余 {order.volume_left} 手")
        elif order.status == "ALIVE":
            logging.info("  订单仍在等待成交（非交易时间属于正常现象）")
        else:
            logging.info(f"  订单状态消息: {order.last_msg}")

    def cancel_order(self, order):
        """撤销单个订单"""
        if order.status == "ALIVE":
            logging.info(f"尝试撤销订单 {order.order_id}...")
            self.api.cancel_order(order)
            
            logging.info(f"撤单后订单状态: {order.status}")

    def cancel_all_orders(self):
        """撤销所有未成交订单"""
        if not self._connected:
            raise RuntimeError("请先调用 connect() 连接账户")
        alive_orders = [o for o in self._orders if o.status == "ALIVE"]
        if not alive_orders:
            logging.info("没有需要撤销的活跃订单")
            return
        for order in alive_orders:
            logging.info(f"撤销订单 {order.order_id} ...")
            self.api.cancel_order(order)
        
        logging.info(f"已撤销 {len(alive_orders)} 个订单")
        self._orders = [o for o in self._orders if o.status == "ALIVE"]

    def print_account_status(self):
        """打印当前账户状态"""
        if not self._connected:
            raise RuntimeError("请先调用 connect() 连接账户")

        account = self.api.get_account()
        

        logging.info("--- 账户状态 ---")
        logging.info(f"当前总资产 (权益): {account.balance:.2f} 元")
        logging.info(f"可用资金: {account.available:.2f} 元")
        logging.info(f"浮动盈亏: {account.float_profit:.2f} 元")
        logging.info(f"今日平仓盈亏: {account.close_profit:.2f} 元")
        logging.info(f"保证金占用: {account.margin:.2f} 元")

    # ---------- 对手价便捷接口 ----------
    def _get_ask_price(self) -> float:
        """获取卖一价（对手价买入用）"""
        
        price = self.quote.ask_price1
        if price <= 0:
            price = self.quote.last_price if self.quote.last_price > 0 else self.quote.pre_close
            logging.warning(f"卖一价无效，使用参考价 {price:.2f}")
        return price

    def _get_bid_price(self) -> float:
        """获取买一价（对手价卖出用）"""
        
        price = self.quote.bid_price1
        if price <= 0:
            price = self.quote.last_price if self.quote.last_price > 0 else self.quote.pre_close
            logging.warning(f"买一价无效，使用参考价 {price:.2f}")
        return price

    def buy_open_market(self, volume: int = 1) -> object:
        """对手价买入开多"""
        price = self._get_ask_price()
        logging.info(f"对手价买入开多 {volume} 手 @ {price:.2f}")
        return self.place_order("BUY", "OPEN", volume, price)

    def sell_close_market(self, volume: int = 1) -> object:
        """对手价卖出平多"""
        price = self._get_bid_price()
        logging.info(f"对手价卖出平多 {volume} 手 @ {price:.2f}")
        return self.place_order("SELL", "CLOSE", volume, price)

    def sell_open_market(self, volume: int = 1) -> object:
        """对手价卖出开空"""
        price = self._get_bid_price()
        logging.info(f"对手价卖出开空 {volume} 手 @ {price:.2f}")
        return self.place_order("SELL", "OPEN", volume, price)

    def buy_close_market(self, volume: int = 1) -> object:
        """对手价买入平空"""
        price = self._get_ask_price()
        logging.info(f"对手价买入平空 {volume} 手 @ {price:.2f}")
        return self.place_order("BUY", "CLOSE", volume, price)

    # ---------- 上下文管理器 ----------
    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def close(self):
        """关闭API连接"""
        if self.api is not None:
            self.api.close()
            time.sleep(0.5)
            logging.info("连接已关闭")
        self._connected = False

    def get_current_position(self) -> Dict:
        """
        从云端实时获取当前持仓状态，替代全局变量 current_position。
        返回与原有格式兼容的字典，便于现有代码无缝迁移。
        """
        pos = self.api.get_position(self.symbol)
        # self.api.wait_update()

        if pos.volume_long > 0:
            # 注意：云端账户不存储"开仓均价"和"止损止盈"，这些需要从本地缓存或外部存储获取
            return {
                "direction": "LONG",
                "volume": pos.volume_long,
                "entry_price": pos.open_price_long,  # tqsdk提供的多头开仓均价
                "float_profit": pos.float_profit_long,  # 浮动盈亏
            }
        elif pos.volume_short > 0:
            return {
                "direction": "SHORT",
                "volume": pos.volume_short,
                "entry_price": pos.open_price_short,
                "float_profit": pos.float_profit_short,
            }
        else:
            return {"direction": None, "volume": 0, "entry_price": 0.0}

    def force_cleanup(self):
        """强制撤销所有已知挂单并平仓"""
        # 1. 撤销所有未成交订单
        alive_orders = [o for o in self._orders if o.status == "ALIVE"]
        for order in alive_orders:
            self.api.cancel_order(order)
            logging.info(f"撤销订单 {order.order_id}")
        self.api.wait_update(deadline=time.time() + 2)

        # 2. 平仓
        pos = self.api.get_position(self.symbol)
        self.api.wait_update(deadline=time.time() + 2)

        if pos.volume_long > 0:
            # 对手价平多
            quote = self.api.get_quote(self.symbol)
            self.api.wait_update(deadline=time.time() + 2)
            price = quote.bid_price1 if quote.bid_price1 > 0 else quote.last_price
            self.place_order("SELL", "CLOSE", pos.volume_long, price)
        elif pos.volume_short > 0:
            quote = self.api.get_quote(self.symbol)
            self.api.wait_update(deadline=time.time() + 2)
            price = quote.ask_price1 if quote.ask_price1 > 0 else quote.last_price
            self.place_order("BUY", "CLOSE", pos.volume_short, price)

        logging.info("强制清理完成")

# ---------- 使用示例 ----------
if __name__ == "__main__":
    with TqSimTrader(account="lyy121200", password="Lyy121200@", symbol="CFFEX.IM2606") as trader:
        trader.print_account_status()
        trader.cancel_all_orders()

        # 检查持仓并处理
        # pos = trader.api.get_position(trader.symbol)
        trader.sell_close_market(2)
        # trader.api.wait_update()
        # if pos.volume_long > 0:
        #     logging.info(f"当前持有多单 {pos.volume_long} 手，平仓")
        #     trader.sell_close_market(pos.volume_long)
        # elif pos.volume_short > 0:
        #     logging.info(f"当前持有空单 {pos.volume_short} 手，平仓")
        #     trader.buy_close_market(pos.volume_short)
        # else:
        #     logging.info("当前空仓，开多")
        #     trader.buy_open_market(1)
        # trader.force_cleanup()
        time.sleep(5)
        # print(trader.get_current_position())
        trader.print_account_status()