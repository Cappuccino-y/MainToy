import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
import efinance as ef
import pandas as pd
import numpy as np
from datetime import time as dt_time

# 拉 60 天 5min 数据
df = ef.stock.get_quote_history(
    stock_codes='中证1000',
    klt=5,
    beg=(pd.Timestamp.now() - pd.Timedelta(days=60)).strftime('%Y%m%d'),
    end=pd.Timestamp.now().strftime('%Y%m%d')
)

col_map = {'日期': 'datetime', '开盘': 'open', '最高': 'high', '最低': 'low', '收盘': 'close', '成交量': 'volume'}
df.rename(columns=col_map, inplace=True)
df['datetime'] = pd.to_datetime(df['datetime'])
df.set_index('datetime', inplace=True)
df = df.sort_index()

# 只保留 A 股交易时段
df['time'] = df.index.time
df = df[(df['time'] >= dt_time(9, 30)) & (df['time'] <= dt_time(15, 0))]

# 计算 RSI(14)
def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    avg_gain = np.mean(gains[-period:])
    avg_loss = np.mean(losses[-period:])
    if avg_loss == 0:
        return 100
    return 100 - 100 / (1 + avg_gain / avg_loss)

df['RSI14'] = df['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
df['vol_ma20'] = df['volume'].rolling(20).mean()
df['vol_ratio'] = df['volume'] / df['vol_ma20']
df['is_yang'] = df['close'] > df['open']
df['body_pct'] = abs(df['close'] - df['open']) / df['open'] * 100

# 左侧信号
df['long_strict'] = (df['RSI14'] < 25) & (df['vol_ratio'] >= 5) & df['is_yang'] & (df['body_pct'] > 0.3)
df['short_strict'] = (df['RSI14'] > 75) & (df['vol_ratio'] >= 5) & (~df['is_yang']) & (df['body_pct'] > 0.3)
df['long_loose'] = (df['RSI14'] < 30) & (df['vol_ratio'] >= 3) & df['is_yang']
df['short_loose'] = (df['RSI14'] > 70) & (df['vol_ratio'] >= 3) & (~df['is_yang'])
df['long_loose2'] = (df['RSI14'] < 30) & df['is_yang']
df['short_loose2'] = (df['RSI14'] > 70) & (~df['is_yang'])

print('=' * 70)
print('严格条件 (RSI<25/>75 + 量比≥5 + 实体>0.3%)')
print('=' * 70)
print(f'LONG: {df["long_strict"].sum()} 次')
print(f'SHORT: {df["short_strict"].sum()} 次')
print()
print('放宽条件 1 (RSI<30/>70 + 量比≥3)')
print(f'LONG: {df["long_loose"].sum()} 次')
print(f'SHORT: {df["short_loose"].sum()} 次')
print()
print('放宽条件 2 (RSI<30/>70, 任意量)')
print(f'LONG: {df["long_loose2"].sum()} 次')
print(f'SHORT: {df["short_loose2"].sum()} 次')
print()

# 详细看实际触发
print('=' * 70)
print('严格 LONG 信号明细:')
print('=' * 70)
for i in df.index[df['long_strict']]:
    print(f'  {i}  RSI={df.loc[i, "RSI14"]:.0f}  量比={df.loc[i, "vol_ratio"]:.1f}  实体={df.loc[i, "body_pct"]:.2f}%')
    # 看下一根
    idx = df.index.get_loc(i)
    if idx + 1 < len(df):
        next_bar = df.iloc[idx + 1]
        print(f'    → 下一根: 开={next_bar["open"]:.2f} 收={next_bar["close"]:.2f} 涨跌幅={(next_bar["close"]-next_bar["open"])/next_bar["open"]*100:+.2f}%')

print()
print('=' * 70)
print('严格 SHORT 信号明细:')
print('=' * 70)
for i in df.index[df['short_strict']]:
    print(f'  {i}  RSI={df.loc[i, "RSI14"]:.0f}  量比={df.loc[i, "vol_ratio"]:.1f}  实体={df.loc[i, "body_pct"]:.2f}%')
    idx = df.index.get_loc(i)
    if idx + 1 < len(df):
        next_bar = df.iloc[idx + 1]
        print(f'    → 下一根: 开={next_bar["open"]:.2f} 收={next_bar["close"]:.2f} 涨跌幅={(next_bar["close"]-next_bar["open"])/next_bar["open"]*100:+.2f}%')

# 更宽松的回测：放宽 RSI<30 + 量比≥3
print()
print('=' * 70)
print('放宽回测 (RSI<30/>70, 量比≥3):')
print('=' * 70)

def quick_backtest(signals_df, side):
    pnls = []
    for i in signals_df.index:
        idx = signals_df.index.get_loc(i)
        if idx + 1 < len(signals_df):
            next_open = signals_df.iloc[idx + 1]['open']
            # 假设持有 12 根 5min K 线 (1小时)
            end_idx = min(idx + 12, len(signals_df) - 1)
            next_close = signals_df.iloc[end_idx]['close']
            if side == 'LONG':
                pnl = (next_close - next_open) / next_open * 100
            else:
                pnl = (next_open - next_close) / next_open * 100
            pnls.append({'time': i, 'pnl': pnl, 'rsi': signals_df.loc[i, 'RSI14'], 'vol_ratio': signals_df.loc[i, 'vol_ratio']})
    return pnls

long_loose_trades = quick_backtest(df[df['long_loose']], 'LONG')
short_loose_trades = quick_backtest(df[df['short_loose']], 'SHORT')

print(f'\nLONG 信号 (RSI<30 + 量比≥3 + 阳线):')
for t in long_loose_trades:
    print(f'  {t["time"]}  RSI={t["rsi"]:.0f}  量比={t["vol_ratio"]:.1f}x  持有1h: {t["pnl"]:+.2f}%')
if long_loose_trades:
    pnls = [t['pnl'] for t in long_loose_trades]
    wins = [p for p in pnls if p > 0]
    print(f'  总计: {len(long_loose_trades)} 笔 | 胜率 {len(wins)/len(pnls)*100:.0f}% | 平均 {np.mean(pnls):+.2f}%')

print(f'\nSHORT 信号 (RSI>70 + 量比≥3 + 阴线):')
for t in short_loose_trades:
    print(f'  {t["time"]}  RSI={t["rsi"]:.0f}  量比={t["vol_ratio"]:.1f}x  持有1h: {t["pnl"]:+.2f}%')
if short_loose_trades:
    pnls = [t['pnl'] for t in short_loose_trades]
    wins = [p for p in pnls if p > 0]
    print(f'  总计: {len(short_loose_trades)} 笔 | 胜率 {len(wins)/len(pnls)*100:.0f}% | 平均 {np.mean(pnls):+.2f}%')
