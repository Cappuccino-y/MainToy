import sys
sys.path.append(r'D:\PythonProject\MainToy')

from tools import notifycation
from tqsdk import TqApi, TqAuth, TqSim
import time
from datetime import datetime
import pandas as pd

# ---------- 钉钉消息限流器（全局，每分钟最多5次）----------
_sent_timestamps = []  # 记录最近发送的时间戳

def _can_send_dingtalk(limit=2, window=60):
    """
    检查当前是否可以发送钉钉消息（基于时间窗口限流）
    如果可以发送，则记录本次发送时间并返回 True；否则返回 False
    """
    now = time.time()
    # 清理超出时间窗口的旧时间戳
    while _sent_timestamps and _sent_timestamps[0] < now - window:
        _sent_timestamps.pop(0)
    if len(_sent_timestamps) < limit:
        _sent_timestamps.append(now)
        return True
    else:
        return False
# ---------------------------------------------------------

def get_dominant_im(api, date=None):
    """
    获取IM股指期货的主力合约（持仓量最大）
    """
    if date is None:
        date = datetime.now()
    year = date.year % 100
    month = date.month

    def format_code(y, m):
        return f"CFFEX.IM{y:02d}{m:02d}"

    # 当月合约
    current = format_code(year, month)

    # 下月合约
    if month == 12:
        next_month = 1
        next_year = (year + 1) % 100
    else:
        next_month = month + 1
        next_year = year
    next_month_contract = format_code(next_year, next_month)

    # 季月合约
    quarter_months = [3, 6, 9, 12]
    found = False
    for qm in quarter_months:
        if qm > month:
            next_quarter_month = qm
            next_quarter_year = year
            found = True
            break
    if not found:
        next_quarter_month = 3
        next_quarter_year = (year + 1) % 100
    next_quarter = format_code(next_quarter_year, next_quarter_month)

    # 隔季合约
    q_index = quarter_months.index(next_quarter_month)
    next_quarter2_month = quarter_months[(q_index + 1) % 4]
    next_quarter2_year = next_quarter_year
    if next_quarter2_month <= next_quarter_month and next_quarter2_month != next_quarter_month:
        next_quarter2_year = (next_quarter_year + 1) % 100
    next_quarter2 = format_code(next_quarter2_year, next_quarter2_month)

    candidate_symbols = [current, next_month_contract, next_quarter, next_quarter2]
    print("候选合约:", candidate_symbols)

    quotes = {}  # 存储所有合约的 quote 对象
    for symbol in candidate_symbols:
        quotes[symbol] = api.get_quote(symbol)

    max_oi = -1
    dominant = None
    max_retries = 20          # 最多等待 20 次更新
    retry_count = 0

    while retry_count < max_retries:
        api.wait_update()     # 等待任意数据更新，不传参数

        all_valid = True
        for symbol, q in quotes.items():
            oi = q.open_interest
            if oi is None or oi == 0:
                all_valid = False
            else:
                print(f"{symbol} 持仓量: {oi}")
                if oi > max_oi:
                    max_oi = oi
                    dominant = symbol

        if all_valid:
            break
        retry_count += 1

    if dominant is None:
        dominant = current
        print(f"警告: 无法获取有效持仓量，默认使用合约 {dominant}")
    else:
        print(f"识别到主力合约: {dominant} (持仓量 {max_oi})")
    return dominant

def monitor_wr42(api, symbol, wr_period=42, kline_period=15 * 60,
                 oversold_threshold=-97.5, overbought_threshold=-2.5,
                 check_interval=60):
    """
    监控指定合约的WR42指标并发送钉钉通知（受限流控制，每分钟最多5条）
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

    klines = api.get_kline_serial(symbol, kline_period, wr_period + 30)

    last_oversold_notified = False
    last_overbought_notified = False

    print(f"开始监控 {symbol} 的WR{wr_period}指标...")
    print(f"超卖阈值: {oversold_threshold}, 超买阈值: {overbought_threshold}")

    try:
        while True:
            api.wait_update()

            if api.is_changing(klines):
                wr_values = calculate_wr(klines, wr_period)
                current_wr = wr_values.iloc[-1]
                current_price = klines.iloc[-1]["close"]
                current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                # ----- 超卖检查 -----
                if current_wr < oversold_threshold:
                    if not last_oversold_notified:
                        # 限流检查
                        if _can_send_dingtalk():
                            message = f"⚠️ 买入时机提醒 ⚠️\n"
                            message += f"合约: {symbol}\n"
                            message += f"时间: {current_time}\n"
                            message += f"当前价格: {current_price:.2f}\n"
                            message += f"WR{wr_period}值: {current_wr:.2f} (低于{oversold_threshold})\n"
                            message += f"信号: 极度超卖，考虑买入机会"
                            notifycation.send_dingtalk_message(message)
                            print(f"[{current_time}] 发送超卖通知: WR={current_wr:.2f}")
                            last_oversold_notified = True
                        else:
                            print(f"[{current_time}] 限流: 超卖通知未发送 (WR={current_wr:.2f})")
                else:
                    last_oversold_notified = False

                # ----- 超买检查 -----
                if current_wr > overbought_threshold:
                    if not last_overbought_notified:
                        if _can_send_dingtalk():
                            message = f"⚠️ 卖出时机提醒 ⚠️\n"
                            message += f"合约: {symbol}\n"
                            message += f"时间: {current_time}\n"
                            message += f"当前价格: {current_price:.2f}\n"
                            message += f"WR{wr_period}值: {current_wr:.2f} (高于{overbought_threshold})\n"
                            message += f"信号: 极度超买，考虑卖出机会"
                            notifycation.send_dingtalk_message(message)
                            print(f"[{current_time}] 发送超买通知: WR={current_wr:.2f}")
                            last_overbought_notified = True
                        else:
                            print(f"[{current_time}] 限流: 超买通知未发送 (WR={current_wr:.2f})")
                else:
                    last_overbought_notified = False

                # 可选：定期打印状态
                if int(time.time()) % 100 == 0:
                    print(f"[{current_time}] {symbol} 价格:{current_price:.2f} WR{wr_period}:{current_wr:.2f}")

    except KeyboardInterrupt:
        print("\n监控已停止")
    except Exception as e:
        print(f"监控出错: {e}")

if __name__ == "__main__":
    account = "lyy121200"
    password = "Lyy121200@"
    api = TqApi(TqSim(), auth=TqAuth(account, password))
    dominant_im = get_dominant_im(api)
    monitor_wr42(api, dominant_im)