import sys
sys.path.append('D:\python_project\MainToy')

from tools import notifycation
from tqsdk import TqApi, TqAuth, tafunc
import time

account="lyy121200"
password="Lyy121200@"

from tqsdk import TqApi, TqAuth, TqSim
import pandas as pd
import time
from datetime import datetime


def monitor_wr42(api, symbol, wr_period=42, kline_period=15 * 60,
                 oversold_threshold=-98, overbought_threshold=-2.5,
                 check_interval=60):
    """
    监控指定合约的WR42指标并发送钉钉通知

    参数:
    - api: TqApi实例
    - symbol: 合约代码，如"CFFEX.IM2603"
    - wr_period: WR指标周期，默认42
    - kline_period: K线周期（秒），默认15分钟
    - oversold_threshold: 超卖阈值，默认-98
    - overbought_threshold: 超买阈值，默认-2.5
    - check_interval: 检查间隔（秒），默认60秒
    """

    def calculate_wr(df, period=42):
        """计算威廉指标"""
        high = df["high"]
        low = df["low"]
        close = df["close"]
        highest = high.rolling(window=period).max()
        lowest = low.rolling(window=period).min()
        wr = (highest - close) / (highest - lowest) * (-100)
        return wr

    # 获取K线数据，数据量足够计算WR42
    klines = api.get_kline_serial(symbol, kline_period, wr_period + 30)

    # 记录上次通知状态，避免重复通知
    last_oversold_notified = False
    last_overbought_notified = False

    print(f"开始监控 {symbol} 的WR{wr_period}指标...")
    print(f"超卖阈值: {oversold_threshold}, 超买阈值: {overbought_threshold}")

    try:
        while True:
            api.wait_update()

            if api.is_changing(klines.iloc[-1], "datetime"):
                # 计算WR指标
                wr_values = calculate_wr(klines, wr_period)
                current_wr = wr_values.iloc[-1]

                # 获取当前价格和时间
                current_price = klines.iloc[-1]["close"]
                current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                # 检查超卖条件（WR < -98）
                if current_wr < oversold_threshold:
                    if not last_oversold_notified:
                        message = f"⚠️ 买入时机提醒 ⚠️\n"
                        message += f"合约: {symbol}\n"
                        message += f"时间: {current_time}\n"
                        message += f"当前价格: {current_price:.2f}\n"
                        message += f"WR{wr_period}值: {current_wr:.2f} (低于{oversold_threshold})\n"
                        message += f"信号: 极度超卖，考虑买入机会"

                        # 发送钉钉通知
                        notifycation.send_dingtalk_message(message)
                        print(f"[{current_time}] 发送超卖通知: WR={current_wr:.2f}")
                        last_oversold_notified = True
                else:
                    last_oversold_notified = False

                # 检查超买条件（WR > -2.5）
                if current_wr > overbought_threshold:
                    if not last_overbought_notified:
                        message = f"⚠️ 卖出时机提醒 ⚠️\n"
                        message += f"合约: {symbol}\n"
                        message += f"时间: {current_time}\n"
                        message += f"当前价格: {current_price:.2f}\n"
                        message += f"WR{wr_period}值: {current_wr:.2f} (高于{overbought_threshold})\n"
                        message += f"信号: 极度超买，考虑卖出机会"

                        # 发送钉钉通知
                        notifycation.send_dingtalk_message(message)
                        print(f"[{current_time}] 发送超买通知: WR={current_wr:.2f}")
                        last_overbought_notified = True
                else:
                    last_overbought_notified = False

                # 定期打印状态（可选）
                if int(time.time()) % 300 == 0:  # 每5分钟打印一次
                    print(f"[{current_time}] {symbol} 价格:{current_price:.2f} WR{wr_period}:{current_wr:.2f}")

    except KeyboardInterrupt:
        print("\n监控已停止")
    except Exception as e:
        print(f"监控出错: {e}")



# 使用示例
if __name__ == "__main__":
    # 假设notifycation模块已导入
    # import notifycation

    # 初始化API
    api = TqApi(TqSim(), auth=TqAuth(account, password))

    # 方式1: 使用独立监控函数W（自动循环）
    monitor_wr42(api, "CFFEX.IM2603")
