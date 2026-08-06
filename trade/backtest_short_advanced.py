"""
精细化摸顶回测：5min RSI + 量能 + 小周期转弱
目标：比 L11 (跌破日线 MA5) 提前捕捉高点
"""
import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from data_cache_loader import get_cached_data
import pandas as pd
import numpy as np
from datetime import time as dt_time

df_5m = get_cached_data('中证1000', '5min', 60)
df_15m = get_cached_data('中证1000', '15min', 60)
df_30m = get_cached_data('中证1000', '30min', 60)
df_60m = get_cached_data('中证1000', '60min', 90)
df_d = get_cached_data('中证1000', '日线', 365)

for name, d in [('5min', df_5m), ('15min', df_15m), ('30min', df_30m), ('60min', df_60m), ('日线', df_d)]:
    if not isinstance(d.index, pd.DatetimeIndex):
        for col in ['datetime', 'date']:
            if col in d.columns:
                d.index = pd.to_datetime(d[col])
                d.drop(columns=[col], inplace=True, errors='ignore')
                break

df_5m['time'] = df_5m.index.time
df_5m = df_5m[(df_5m['time'] >= dt_time(9, 30)) & (df_5m['time'] <= dt_time(15, 0))].copy()

print(f'5min A股: {len(df_5m)} 根')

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

# 各周期 RSI
for d in [df_5m, df_15m, df_30m, df_60m, df_d]:
    d['RSI14'] = d['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)

# 各周期 MA
for d, period in [(df_15m, 10), (df_30m, 10), (df_60m, 10)]:
    d[f'MA{period}'] = d['close'].rolling(period).mean()

# 5min 指标
df_5m['vol_ma20'] = df_5m['volume'].rolling(20).mean()
df_5m['vol_ratio'] = df_5m['volume'] / df_5m['vol_ma20']
df_5m['bar_amp'] = (df_5m['high'] - df_5m['low']) / df_5m['open'] * 100
df_5m['upper_shadow'] = (df_5m['high'] - df_5m[['open','close']].max(axis=1)) / df_5m['open'] * 100

# 映射高级别到 5min
def align(higher_df, col, name):
    s = higher_df[[col]].copy()
    s.columns = [name]
    return s.reindex(df_5m.index, method='ffill')[name]

df_5m['RSI_15m'] = align(df_15m, 'RSI14', 'r15m')
df_5m['RSI_30m'] = align(df_30m, 'RSI14', 'r30m')
df_5m['RSI_60m'] = align(df_60m, 'RSI14', 'r60m')
df_5m['MA10_15m'] = align(df_15m, 'MA10', 'ma15m')
df_5m['MA10_30m'] = align(df_30m, 'MA10', 'ma30m')
df_5m['MA10_60m'] = align(df_60m, 'MA10', 'ma60m')

# 形态条件
df_5m['break_15m_ma'] = df_5m['close'] < df_5m['MA10_15m']
df_5m['break_30m_ma'] = df_5m['close'] < df_5m['MA10_30m']
df_5m['break_60m_ma'] = df_5m['close'] < df_5m['MA10_60m']
df_5m['vol_surge'] = df_5m['vol_ratio'] >= 3.0
df_5m['vol_big'] = df_5m['vol_ratio'] >= 5.0
df_5m['upper_shadow_long'] = df_5m['upper_shadow'] > 0.3
df_5m['is_yang_drop'] = (df_5m['close'] > df_5m['open']) & (df_5m['close'] < df_5m['MA10_15m'])  # 阳线但跌破中级MA (冲高回落形态)

print()
print('=' * 70)
print('精细化摸顶策略 (提前捕捉高点)')
print('=' * 70)

# 候选策略
scenarios = [
    ('B0: RSI>80 基础', df_5m['RSI14'] > 80),
    ('B1: RSI>80 + 量比≥3', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3)),
    ('B2: RSI>80 + 量比≥5', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 5)),
    ('B3: RSI>80 + 量比≥3 + 跌破15m MA10', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['break_15m_ma']),
    ('B4: RSI>80 + 量比≥3 + 跌破30m MA10', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['break_30m_ma']),
    ('B5: RSI>80 + 量比≥3 + 跌破60m MA10', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['break_60m_ma']),
    ('B6: RSI>80 + 量比≥3 + 跌破15m + 振幅>1%', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['break_15m_ma'] & (df_5m['bar_amp'] > 1.0)),
    ('B7: RSI>80 + 振幅>1% + 上影线>0.3%', (df_5m['RSI14'] > 80) & (df_5m['bar_amp'] > 1.0) & df_5m['upper_shadow_long']),
    ('B8: RSI>80 + 量比≥3 + 上影线>0.3%', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['upper_shadow_long']),
    ('B9: RSI>80 + 量比≥3 + 跌破15m + 上影线>0.3%', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['break_15m_ma'] & df_5m['upper_shadow_long']),
    ('B10: RSI>80 + 30m RSI>70', (df_5m['RSI14'] > 80) & (df_5m['RSI_30m'] > 70)),
    ('B11: RSI>80 + 30m RSI>70 + 量比≥3', (df_5m['RSI14'] > 80) & (df_5m['RSI_30m'] > 70) & (df_5m['vol_ratio'] >= 3)),
    ('B12: RSI>80 + 30m RSI>70 + 跌破15m MA', (df_5m['RSI14'] > 80) & (df_5m['RSI_30m'] > 70) & df_5m['break_15m_ma']),
    ('B13: RSI>85 + 量比≥3 + 跌破15m MA', (df_5m['RSI14'] > 85) & (df_5m['vol_ratio'] >= 3) & df_5m['break_15m_ma']),
    ('B14: RSI>85 + 量比≥3 + 跌破30m MA', (df_5m['RSI14'] > 85) & (df_5m['vol_ratio'] >= 3) & df_5m['break_30m_ma']),
]

def backtest(df, mask, hold_bars):
    trades = []
    for i in df.index[mask]:
        idx = df.index.get_loc(i)
        if idx + hold_bars + 1 >= len(df):
            continue
        entry = df.iloc[idx + 1]['open']
        exit_price = df.iloc[idx + 1 + hold_bars]['close']
        pnl = (entry - exit_price) / entry * 100
        high_during = df.iloc[idx + 1:idx + 1 + hold_bars + 1]['high'].max()
        adverse = (high_during - entry) / entry * 100
        trades.append({'time': i, 'pnl': pnl, 'adverse': adverse,
                      'rsi': df.loc[i, 'RSI14'], 'vol_r': df.loc[i, 'vol_ratio'],
                      'rsi_30m': df.loc[i, 'RSI_30m']})
    return trades

# 输出每个策略的结果
results = []
for name, mask in scenarios:
    cnt = mask.sum()
    if cnt == 0:
        results.append({'name': name, 'cnt': 0, 'win_4h': None, 'avg_4h': None, 'cum_4h': None, 'win_1h': None})
        continue
    trades_4h = backtest(df_5m, mask, 48)
    trades_1h = backtest(df_5m, mask, 12)
    pnls_4h = [t['pnl'] for t in trades_4h]
    pnls_1h = [t['pnl'] for t in trades_1h]
    results.append({
        'name': name, 'cnt': cnt,
        'win_4h': len([p for p in pnls_4h if p > 0]) / len(pnls_4h) * 100 if pnls_4h else 0,
        'avg_4h': np.mean(pnls_4h) if pnls_4h else 0,
        'cum_4h': sum(pnls_4h),
        'win_1h': len([p for p in pnls_1h if p > 0]) / len(pnls_1h) * 100 if pnls_1h else 0,
        'avg_1h': np.mean(pnls_1h) if pnls_1h else 0,
        'cum_1h': sum(pnls_1h),
        'trades_4h': trades_4h,
    })

print(f'{"策略":<40} {"触发":>6} {"1h胜率":>8} {"1h累计":>10} {"4h胜率":>8} {"4h累计":>10}')
print('-' * 90)
for r in sorted(results, key=lambda x: -(x.get('cum_4h') or 0)):
    if r['cnt'] == 0:
        print(f'{r["name"]:<40} {r["cnt"]:>6}  {"-":>8}  {"-":>10}  {"-":>8}  {"-":>10}')
    else:
        print(f'{r["name"]:<40} {r["cnt"]:>6} {r["win_1h"]:>6.0f}% {r["cum_1h"]:>9.2f}% {r["win_4h"]:>6.0f}% {r["cum_4h"]:>9.2f}%')

print()
# 详细看最佳 3 个策略
best = sorted([r for r in results if r['cnt'] >= 3 and r.get('trades_4h')], key=lambda x: -x['cum_4h'])[:3]
for r in best:
    print(f'\n{"=" * 70}\n{r["name"]} ({r["cnt"]} 次)\n{"=" * 70}')
    for t in r['trades_4h']:
        win_mark = '✅' if t['pnl'] > 0 else '❌'
        print(f'  {t["time"]}  5mRSI={t["rsi"]:.0f} 30mRSI={t["rsi_30m"]:.0f} 量比={t["vol_r"]:.1f}  4h:{t["pnl"]:+.2f}% 不利:{t["adverse"]:.2f}% {win_mark}')
