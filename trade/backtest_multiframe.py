"""
多周期摸顶回测 (从本地缓存读)
SHORT 信号策略对比：纯 RSI vs 多周期组合
"""
import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from data_cache_loader import get_cached_data
import pandas as pd
import numpy as np
from datetime import time as dt_time

# 从缓存读
df_5m = get_cached_data('中证1000', '5min', 60)
df_15m = get_cached_data('中证1000', '15min', 60)
df_30m = get_cached_data('中证1000', '30min', 60)
df_60m = get_cached_data('中证1000', '60min', 90)
df_d = get_cached_data('中证1000', '日线', 365)
df_w = get_cached_data('中证1000', '周线', 730)

# 确保 datetime index
for name, d in [('5min', df_5m), ('15min', df_15m), ('30min', df_30m), ('60min', df_60m), ('日线', df_d), ('周线', df_w)]:
    if not isinstance(d.index, pd.DatetimeIndex):
        print(f'  {name}: index 类型 {type(d.index).__name__}, 转换...')
        for col in ['datetime', 'date']:
            if col in d.columns:
                d.index = pd.to_datetime(d[col])
                d.drop(columns=[col], inplace=True, errors='ignore')
                break

# 只保留 A 股时段 9:30-15:00
df_5m['time'] = df_5m.index.time
df_5m = df_5m[(df_5m['time'] >= dt_time(9, 30)) & (df_5m['time'] <= dt_time(15, 0))].copy()

print(f'5min A股: {len(df_5m)} 根')
print(f'15min: {len(df_15m)}')
print(f'30min: {len(df_30m)}')
print(f'60min: {len(df_60m)}')
print(f'日线: {len(df_d)}')
print(f'周线: {len(df_w)}')

# 计算 RSI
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

df_5m['RSI14'] = df_5m['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
df_15m['RSI14'] = df_15m['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
df_30m['RSI14'] = df_30m['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
df_60m['RSI14'] = df_60m['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
df_d['RSI14'] = df_d['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
df_w['RSI14'] = df_w['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)

# MA
df_5m['MA20'] = df_5m['close'].rolling(20).mean()
df_5m['vol_ma20'] = df_5m['volume'].rolling(20).mean()
df_5m['vol_ratio'] = df_5m['volume'] / df_5m['vol_ma20']
df_5m['bar_amp'] = (df_5m['high'] - df_5m['low']) / df_5m['open'] * 100
df_5m['upper_shadow'] = (df_5m['high'] - df_5m[['open','close']].max(axis=1)) / df_5m['open'] * 100

df_d['MA5'] = df_d['close'].rolling(5).mean()
df_d['MA20'] = df_d['close'].rolling(20).mean()
df_d['cum_ret_5d'] = df_d['close'] / df_d['close'].shift(5) - 1
df_d['cum_ret_10d'] = df_d['close'] / df_d['close'].shift(10) - 1

# 把高级别映射到 5min
def align(higher_df, col, name):
    s = higher_df[[col]].copy()
    s.columns = [name]
    return s.reindex(df_5m.index, method='ffill')[name]

df_5m['RSI_15m'] = align(df_15m, 'RSI14', 'rsi_15m')
df_5m['RSI_30m'] = align(df_30m, 'RSI14', 'rsi_30m')
df_5m['RSI_60m'] = align(df_60m, 'RSI14', 'rsi_60m')
df_5m['RSI_d'] = align(df_d, 'RSI14', 'rsi_d')
df_5m['RSI_w'] = align(df_w, 'RSI14', 'rsi_w')
df_5m['MA5_d'] = align(df_d, 'MA5', 'ma5_d')
df_5m['MA20_d'] = align(df_d, 'MA20', 'ma20_d')
df_5m['cum_ret_5d'] = align(df_d, 'cum_ret_5d', 'cum_ret_5d')
df_5m['cum_ret_10d'] = align(df_d, 'cum_ret_10d', 'cum_ret_10d')

# 跌破信号
df_5m['break_5m_ma20'] = df_5m['close'] < df_5m['MA20']
df_5m['break_d_ma5'] = df_5m['close'] < df_5m['MA5_d']
df_5m['break_d_ma20'] = df_5m['close'] < df_5m['MA20_d']

print()
print('=' * 70)
print('SHORT 摸顶信号 - 多周期严苛度对比 (60天 5min)')
print('=' * 70)

scenarios = [
    ('L0: 5min RSI>70', df_5m['RSI14'] > 70),
    ('L1: 5min RSI>80', df_5m['RSI14'] > 80),
    ('L2: 5min RSI>80 + 跌破MA20', (df_5m['RSI14'] > 80) & df_5m['break_5m_ma20']),
    ('L3: 5min RSI>80 + 量比≥5', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 5)),
    ('L4: 5min RSI>80 + 振幅>1%', (df_5m['RSI14'] > 80) & (df_5m['bar_amp'] > 1.0)),
    ('L5: 5min RSI>80 + 跌破MA20 + 振幅>1%', (df_5m['RSI14'] > 80) & df_5m['break_5m_ma20'] & (df_5m['bar_amp'] > 1.0)),
    ('L6: 5min RSI>80 + 日线 RSI>70', (df_5m['RSI14'] > 80) & (df_5m['RSI_d'] > 70)),
    ('L7: 5min RSI>80 + 日线 RSI>70 + 跌破MA20', (df_5m['RSI14'] > 80) & (df_5m['RSI_d'] > 70) & df_5m['break_5m_ma20']),
    ('L8: 5min RSI>80 + 周线 RSI>70', (df_5m['RSI14'] > 80) & (df_5m['RSI_w'] > 70)),
    ('L9: 5min RSI>80 + 日线 5日累计>5%', (df_5m['RSI14'] > 80) & (df_5m['cum_ret_5d'] > 0.05)),
    ('L10: 5min RSI>85 + 跌破MA20 + 振幅>1% + 日线RSI>70',
     (df_5m['RSI14'] > 85) & df_5m['break_5m_ma20'] & (df_5m['bar_amp'] > 1.0) & (df_5m['RSI_d'] > 70)),
    ('L11: 5min RSI>80 + 跌破日线MA5', (df_5m['RSI14'] > 80) & df_5m['break_d_ma5']),
]

def backtest(df, mask, hold_bars, side='SHORT'):
    trades = []
    for i in df.index[mask]:
        idx = df.index.get_loc(i)
        if idx + hold_bars + 1 >= len(df):
            continue
        entry = df.iloc[idx + 1]['open']
        exit_price = df.iloc[idx + 1 + hold_bars]['close']
        if side == 'SHORT':
            pnl = (entry - exit_price) / entry * 100
            high_during = df.iloc[idx + 1:idx + 1 + hold_bars + 1]['high'].max()
            adverse = (high_during - entry) / entry * 100
        else:
            pnl = (exit_price - entry) / entry * 100
            low_during = df.iloc[idx + 1:idx + 1 + hold_bars + 1]['low'].min()
            adverse = (entry - low_during) / entry * 100
        trades.append({'time': i, 'pnl': pnl, 'adverse': adverse,
                      'rsi_5m': df.loc[i, 'RSI14'],
                      'rsi_d': df.loc[i, 'RSI_d'] if 'RSI_d' in df.columns else None})
    return trades

for name, mask in scenarios:
    print(f'\n【{name}】 触发: {mask.sum()} 次')
    if mask.sum() == 0:
        continue
    for hold, label in [(12, '1h'), (24, '2h'), (48, '4h')]:
        trades = backtest(df_5m, mask, hold, 'SHORT')
        if not trades:
            continue
        pnls = [t['pnl'] for t in trades]
        adverses = [t['adverse'] for t in trades]
        wins = [p for p in pnls if p > 0]
        big_wins = [p for p in pnls if p >= 1.0]
        big_losses = [p for p in pnls if p <= -1.0]
        cum = sum(pnls)
        avg_adv = np.mean(adverses)
        print(f'  {label}: {len(trades)}笔 | 胜率{len(wins)/len(pnls)*100:.0f}% | 均{np.mean(pnls):+.2f}% | 累计{cum:+.2f}% | 不利{avg_adv:.2f}% | 大赚{len(big_wins)} 大亏{len(big_losses)}')

# 详细看 L11 / L10 信号明细
for label, mask in [('L11', scenarios[11][1]), ('L10', scenarios[10][1])]:
    print(f'\n{"=" * 70}')
    print(f'{label} 详细信号')
    print('=' * 70)
    for i in df_5m.index[mask]:
        idx = df_5m.index.get_loc(i)
        if idx + 49 < len(df_5m):
            entry = df_5m.iloc[idx + 1]['open']
            exit_1h = df_5m.iloc[idx + 13]['close']
            exit_4h = df_5m.iloc[idx + 49]['close']
            pnl_1h = (entry - exit_1h) / entry * 100
            pnl_4h = (entry - exit_4h) / entry * 100
            max_high = df_5m.iloc[idx + 1:idx + 50]['high'].max()
            adverse = (max_high - entry) / entry * 100
            print(f'  {i}  5mRSI={df_5m.loc[i, "RSI14"]:.0f}  日RSI={df_5m.loc[i, "RSI_d"]:.0f}  5日累计={df_5m.loc[i, "cum_ret_5d"]*100 if not pd.isna(df_5m.loc[i, "cum_ret_5d"]) else 0:+.1f}%')
            print(f'    入={entry:.0f} 1h:{pnl_1h:+.2f}% 4h:{pnl_4h:+.2f}% 不利:{adverse:.2f}%')
