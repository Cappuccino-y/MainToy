import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime, time as dt_time

# 用中证1000 5min 数据回测（最长 60 天）
df = yf.Ticker('000852.SS').history(period='60d', interval='5m')
df = df.tz_convert('Asia/Shanghai')

print(f'数据时间范围: {df.index[0]} ~ {df.index[-1]}')
print(f'5min bars 总数: {len(df)}')
print()

# 只保留 A 股交易时段 9:30-15:00 (剔除夜盘/早盘噪声)
df['time'] = df.index.time
df = df[(df['time'] >= dt_time(9, 30)) & (df['time'] <= dt_time(15, 0))]
print(f'A股时段 bars: {len(df)}')

# 计算 5min RSI(14)
def calc_rsi(closes, period=14):
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    if len(gains) < period:
        return 50
    avg_gain = np.mean(gains[-period:])
    avg_loss = np.mean(losses[-period:])
    if avg_loss == 0:
        return 100
    return 100 - 100 / (1 + avg_gain / avg_loss)

df['RSI14'] = df['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
df['vol_ma20'] = df['volume'].rolling(20).mean()
df['vol_ratio'] = df['volume'] / df['vol_ma20']

# K线形态
df['is_yang'] = df['close'] > df['open']
df['body_pct'] = abs(df['close'] - df['open']) / df['open'] * 100

# ========== 左侧信号检测 ==========
# LONG 超卖反弹：RSI<25 + 量比≥5 + 阳线 + 实体>0.3%
df['long_signal'] = (
    (df['RSI14'] < 25) &
    (df['vol_ratio'] >= 5) &
    df['is_yang'] &
    (df['body_pct'] > 0.3)
)

# SHORT 冲高衰竭：RSI>75 + 量比≥5 + 阴线 + 实体>0.3%
df['short_signal'] = (
    (df['RSI14'] > 75) &
    (df['vol_ratio'] >= 5) &
    (~df['is_yang']) &
    (df['body_pct'] > 0.3)
)

print(f'\n左侧信号统计:')
print(f'  LONG 超卖反弹: {df["long_signal"].sum()} 次')
print(f'  SHORT 冲高衰竭: {df["short_signal"].sum()} 次')

# ========== 简化回测 ==========
# 入场: 信号 bar 的下一根 open
# 出场: SL = -1.0×ATR (5min), TP = +1.5×ATR
# 持仓: 最多 60 根 5min K 线（5 小时）
trades = []
i = 14  # 跳过 RSI 预热期

while i < len(df) - 60:
    if df['long_signal'].iloc[i]:
        entry_price = df['open'].iloc[i + 1]
        atr = (df['high'].iloc[i-14:i] - df['low'].iloc[i-14:i]).mean()
        sl = entry_price - 1.0 * atr
        tp = entry_price + 1.5 * atr
        # 模拟 60 根 5min K 线内的持仓
        for j in range(i + 1, min(i + 61, len(df))):
            if df['low'].iloc[j] <= sl:
                trades.append({'time': df.index[i], 'side': 'LONG', 'pnl': (sl - entry_price) / entry_price * 100})
                i = j + 1
                break
            elif df['high'].iloc[j] >= tp:
                trades.append({'time': df.index[i], 'side': 'LONG', 'pnl': (tp - entry_price) / entry_price * 100})
                i = j + 1
                break
        else:
            # 60 根 K 线后强制平
            exit_price = df['close'].iloc[i + 60]
            trades.append({'time': df.index[i], 'side': 'LONG', 'pnl': (exit_price - entry_price) / entry_price * 100})
            i += 60

    elif df['short_signal'].iloc[i]:
        entry_price = df['open'].iloc[i + 1]
        atr = (df['high'].iloc[i-14:i] - df['low'].iloc[i-14:i]).mean()
        sl = entry_price + 1.0 * atr
        tp = entry_price - 1.5 * atr
        for j in range(i + 1, min(i + 61, len(df))):
            if df['high'].iloc[j] >= sl:
                trades.append({'time': df.index[i], 'side': 'SHORT', 'pnl': (entry_price - sl) / entry_price * 100})
                i = j + 1
                break
            elif df['low'].iloc[j] <= tp:
                trades.append({'time': df.index[i], 'side': 'SHORT', 'pnl': (entry_price - tp) / entry_price * 100})
                i = j + 1
                break
        else:
            exit_price = df['close'].iloc[i + 60]
            trades.append({'time': df.index[i], 'side': 'SHORT', 'pnl': (entry_price - exit_price) / entry_price * 100})
            i += 60
    else:
        i += 1

# ========== 报告 ==========
print(f'\n========== 回测结果 (60天数据) ==========')
print(f'总交易笔数: {len(trades)}')
if trades:
    pnls = [t['pnl'] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    print(f'盈利笔数: {len(wins)} ({len(wins)/len(trades)*100:.1f}%)')
    print(f'亏损笔数: {len(losses)} ({len(losses)/len(trades)*100:.1f}%)')
    print(f'平均收益: {np.mean(pnls):+.2f}%')
    print(f'累计收益: {np.sum(pnls):+.2f}%')
    print(f'最大单笔: {max(pnls):+.2f}%')
    print(f'最大亏损: {min(pnls):+.2f}%')
    print(f'盈亏比: {abs(np.mean(wins)/np.mean(losses)) if losses and wins else 0:.2f}')

    print(f'\n逐笔明细:')
    for t in trades:
        print(f'  {t["time"]} {t["side"]:5} {t["pnl"]:+6.2f}%')
else:
    print('60天数据内没有触发任何左侧信号')
