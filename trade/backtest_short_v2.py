"""
精细化摸顶回测 v2：放宽 RSI + 加更多形态条件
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

for d in [df_5m, df_15m, df_30m, df_60m, df_d]:
    d['RSI14'] = d['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)

# 5min MA + 量
df_5m['MA20'] = df_5m['close'].rolling(20).mean()
df_5m['vol_ma20'] = df_5m['volume'].rolling(20).mean()
df_5m['vol_ratio'] = df_5m['volume'] / df_5m['vol_ma20']
df_5m['bar_amp'] = (df_5m['high'] - df_5m['low']) / df_5m['open'] * 100
df_5m['upper_shadow'] = (df_5m['high'] - df_5m[['open','close']].max(axis=1)) / df_5m['open'] * 100
df_5m['body_pct'] = abs(df_5m['close'] - df_5m['open']) / df_5m['open'] * 100

# 高级别映射
def align(higher_df, col, name):
    s = higher_df[[col]].copy()
    s.columns = [name]
    return s.reindex(df_5m.index, method='ffill')[name]

df_5m['RSI_15m'] = align(df_15m, 'RSI14', 'r15m')
df_5m['RSI_30m'] = align(df_30m, 'RSI14', 'r30m')
df_5m['RSI_60m'] = align(df_60m, 'RSI14', 'r60m')
df_5m['MA5_d'] = align(df_d, 'close', 'last_d_close')

# 形态：5min 长上影线 (上影线 > 实体 50% 且 > 0.3%)
df_5m['long_upper_shadow'] = (df_5m['upper_shadow'] > 0.3) & (df_5m['upper_shadow'] > df_5m['body_pct'] * 0.5)
# 形态：5min 冲高回落 (冲高后收盘接近最低)
df_5m['failed_rally'] = (df_5m['high'] - df_5m['close']) / df_5m['open'] > 0.005
# 形态：5min 5根k线新高后回落 (5根内有新高)
df_5m['recent_high'] = df_5m['high'].rolling(5).max()
df_5m['fall_from_recent_high'] = (df_5m['recent_high'] - df_5m['close']) / df_5m['close'] > 0.003

# 30min RSI 拐头 (从超买区下降)
df_5m['rsi_30m_peak'] = df_5m['RSI_30m'].rolling(3).max()
df_5m['rsi_30m_falling'] = (df_5m['RSI_30m'] < df_5m['rsi_30m_peak'] - 2) & (df_5m['RSI_30m'] > 60)

# 找价格新高后回落到 5min MA20 下方
df_5m['high_break'] = df_5m['high'] >= df_5m['high'].rolling(20).max()
df_5m['pullback_from_high'] = df_5m['high_break'].shift(1) & (df_5m['close'] < df_5m['close'].rolling(5).mean())

print('=' * 70)
print('精细化摸顶策略 v2')
print('=' * 70)

scenarios = [
    ('C0: 5mRSI>80 + 量比≥3 + 长上影线', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['long_upper_shadow']),
    ('C1: 5mRSI>80 + 量比≥3 + 冲高回落', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['failed_rally']),
    ('C2: 5mRSI>80 + 长上影线 (任意量)', (df_5m['RSI14'] > 80) & df_5m['long_upper_shadow']),
    ('C3: 5mRSI>75 + 量比≥3 + 长上影线', (df_5m['RSI14'] > 75) & (df_5m['vol_ratio'] >= 3) & df_5m['long_upper_shadow']),
    ('C4: 5mRSI>75 + 量比≥3 + 冲高回落', (df_5m['RSI14'] > 75) & (df_5m['vol_ratio'] >= 3) & df_5m['failed_rally']),
    ('C5: 5mRSI>80 + 长上影线 + 跌回5根MA', (df_5m['RSI14'] > 80) & df_5m['long_upper_shadow'] & (df_5m['close'] < df_5m['close'].rolling(5).mean())),
    ('C6: 5mRSI>80 + 30mRSI转弱', (df_5m['RSI14'] > 80) & df_5m['rsi_30m_falling']),
    ('C7: 5mRSI>80 + 量比≥3 + 30mRSI转弱', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & df_5m['rsi_30m_falling']),
    ('C8: 5m新高后回落(过去20根)', df_5m['pullback_from_high'] & (df_5m['RSI14'] > 70)),
    ('C9: 5m新高后回落 + 量比≥3', df_5m['pullback_from_high'] & (df_5m['vol_ratio'] >= 3) & (df_5m['RSI14'] > 65)),
    ('C10: 5mRSI>80 + 30mRSI转弱 + 长上影线', (df_5m['RSI14'] > 80) & df_5m['rsi_30m_falling'] & df_5m['long_upper_shadow']),
    ('C11: 5mRSI>75 + 量比≥3 + 跌破日线MA5 (L11复刻)', (df_5m['RSI14'] > 75) & (df_5m['vol_ratio'] >= 3) & (df_5m['close'] < df_5m['MA5_d'])),
    ('C12: 5mRSI>80 + 量比≥3 + 跌破日线MA5', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 3) & (df_5m['close'] < df_5m['MA5_d'])),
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
                      'rsi_30m': df.loc[i, 'RSI_30m'],
                      'up_sh': df.loc[i, 'upper_shadow'],
                      'amp': df.loc[i, 'bar_amp']})
    return trades

results = []
for name, mask in scenarios:
    cnt = mask.sum()
    if cnt == 0:
        results.append({'name': name, 'cnt': 0})
        continue
    trades_4h = backtest(df_5m, mask, 48)
    trades_2h = backtest(df_5m, mask, 24)
    pnls_4h = [t['pnl'] for t in trades_4h]
    pnls_2h = [t['pnl'] for t in trades_2h]
    results.append({
        'name': name, 'cnt': cnt,
        'trades_4h': trades_4h, 'trades_2h': trades_2h,
        'pnls_4h': pnls_4h, 'pnls_2h': pnls_2h,
    })

print(f'{"策略":<46} {"触发":>6} {"2h胜率":>8} {"2h累计":>10} {"4h胜率":>8} {"4h累计":>10}')
print('-' * 95)
for r in sorted(results, key=lambda x: -(sum(x.get('pnls_4h', [])) if x.get('pnls_4h') else 0)):
    if r['cnt'] == 0:
        print(f'{r["name"]:<46} {r["cnt"]:>6} {"-":>8} {"-":>10} {"-":>8} {"-":>10}')
    else:
        p_4h = r['pnls_4h']
        p_2h = r['pnls_2h']
        w_4h = len([p for p in p_4h if p > 0]) / len(p_4h) * 100
        w_2h = len([p for p in p_2h if p > 0]) / len(p_2h) * 100
        print(f'{r["name"]:<46} {r["cnt"]:>6} {w_2h:>6.0f}% {sum(p_2h):>9.2f}% {w_4h:>6.0f}% {sum(p_4h):>9.2f}%')

# 详细看触发≥5 的有效策略
print('\n' + '=' * 70)
print('有效策略明细 (触发≥5 且 4h 累计正)')
print('=' * 70)
good = [r for r in results if r['cnt'] >= 5 and sum(r['pnls_4h']) > 0]
good.sort(key=lambda x: -sum(x['pnls_4h']))
for r in good:
    print(f'\n【{r["name"]}】 4h 累计 +{sum(r["pnls_4h"]):.2f}%')
    for t in r['trades_4h']:
        win_mark = '[胜]' if t['pnl'] > 0 else '[负]'
        print(f'  {win_mark} {t["time"]}  RSI={t["rsi"]:.0f} 量比={t["vol_r"]:.1f}x 上影={t["up_sh"]:.2f}% 振幅={t["amp"]:.2f}%  4h:{t["pnl"]:+.2f}%')
