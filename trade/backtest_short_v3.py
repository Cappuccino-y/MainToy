"""
精细化摸顶 v3：以形态为主，量能为辅，多周期共振
目标：找到能稳定触发且 4h 累计正收益的策略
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

# 5min 指标
df_5m['vol_ma20'] = df_5m['volume'].rolling(20).mean()
df_5m['vol_ratio'] = df_5m['volume'] / df_5m['vol_ma20']
df_5m['bar_amp'] = (df_5m['high'] - df_5m['low']) / df_5m['open'] * 100
df_5m['body_pct'] = abs(df_5m['close'] - df_5m['open']) / df_5m['open'] * 100
df_5m['upper_shadow'] = (df_5m['high'] - df_5m[['open','close']].max(axis=1)) / df_5m['open'] * 100

# 高级别映射
def align(higher_df, col, name):
    s = higher_df[[col]].copy()
    s.columns = [name]
    return s.reindex(df_5m.index, method='ffill')[name]

df_5m['RSI_15m'] = align(df_15m, 'RSI14', 'r15m')
df_5m['RSI_30m'] = align(df_30m, 'RSI14', 'r30m')
df_5m['RSI_60m'] = align(df_60m, 'RSI14', 'r60m')
df_5m['MA5_d'] = align(df_d, 'close', 'last_d_close')

# 形态库
df_5m['is_yang'] = df_5m['close'] > df_5m['open']
df_5m['is_yin'] = df_5m['close'] < df_5m['open']

# 1. 5m 新高 (过去 20 根内)
df_5m['high_20'] = df_5m['high'].rolling(20).max()
df_5m['new_high_5m'] = df_5m['high'] >= df_5m['high_20'].shift(1)
df_5m['pullback_from_new_high'] = df_5m['new_high_5m'].shift(1) & (df_5m['close'] < df_5m['close'].shift(1))

# 2. 冲高回落 (上影线长)
df_5m['failed_rally'] = (df_5m['upper_shadow'] > 0.3) & (df_5m['upper_shadow'] > df_5m['body_pct'])

# 3. 量能异常
df_5m['vol_2x'] = df_5m['vol_ratio'] >= 2.0
df_5m['vol_3x'] = df_5m['vol_ratio'] >= 3.0
df_5m['vol_5x'] = df_5m['vol_ratio'] >= 5.0

# 4. 连续阴线 (出货)
df_5m['consecutive_yin'] = df_5m['is_yin'].rolling(3).sum() >= 3

# 5. RSI 顶背离 (价格新高但 RSI 没新高)
df_5m['price_new_high_20'] = df_5m['high'] >= df_5m['high'].rolling(20).max()
df_5m['rsi_new_high_20'] = df_5m['RSI14'] >= df_5m['RSI14'].rolling(20).max()
df_5m['top_divergence'] = df_5m['price_new_high_20'] & (~df_5m['rsi_new_high_20'])

# 6. 30min RSI 转弱 (从超买区下降)
df_5m['rsi_30m_peak_3'] = df_5m['RSI_30m'].rolling(3).max()
df_5m['rsi_30m_turning'] = (df_5m['RSI_30m'] < df_5m['rsi_30m_peak_3'] - 2) & (df_5m['RSI_30m'] > 55)

# 7. 日线 RSI 超买 + 5m 形态
df_5m['RSI_d'] = align(df_d, 'RSI14', 'rsi_d')
df_5m['daily_overbought'] = df_5m['RSI_d'] > 65

print('=' * 70)
print('精细化摸顶 v3：以形态+量能+多周期共振为主')
print('=' * 70)

scenarios = [
    ('D0: 新高回落(20根)+量比≥2', df_5m['pullback_from_new_high'] & df_5m['vol_2x']),
    ('D1: 新高回落(20根)+量比≥3', df_5m['pullback_from_new_high'] & df_5m['vol_3x']),
    ('D2: 新高回落(20根)+量比≥5', df_5m['pullback_from_new_high'] & df_5m['vol_5x']),
    ('D3: 新高回落(20根)+阴线+量比≥2', df_5m['pullback_from_new_high'] & df_5m['is_yin'] & df_5m['vol_2x']),
    ('D4: 新高回落(20根)+冲高回落+量比≥2', df_5m['pullback_from_new_high'] & df_5m['failed_rally'] & df_5m['vol_2x']),
    ('D5: 5m顶背离', df_5m['top_divergence']),
    ('D6: 5m顶背离+量比≥2', df_5m['top_divergence'] & df_5m['vol_2x']),
    ('D7: 5m顶背离+量比≥3', df_5m['top_divergence'] & df_5m['vol_3x']),
    ('D8: 冲高回落+量比≥2', df_5m['failed_rally'] & df_5m['vol_2x']),
    ('D9: 冲高回落+量比≥3', df_5m['failed_rally'] & df_5m['vol_3x']),
    ('D10: 新高回落+冲高回落+量比≥2', df_5m['pullback_from_new_high'] & df_5m['failed_rally'] & df_5m['vol_2x']),
    ('D11: 30minRSI转弱+新高回落', df_5m['rsi_30m_turning'] & df_5m['pullback_from_new_high']),
    ('D12: 30minRSI转弱+新高回落+量比≥2', df_5m['rsi_30m_turning'] & df_5m['pullback_from_new_high'] & df_5m['vol_2x']),
    ('D13: 30minRSI转弱+冲高回落+量比≥2', df_5m['rsi_30m_turning'] & df_5m['failed_rally'] & df_5m['vol_2x']),
    ('D14: 日线RSI>65+新高回落+量比≥2', df_5m['daily_overbought'] & df_5m['pullback_from_new_high'] & df_5m['vol_2x']),
    ('D15: 日线RSI>65+新高回落+阴线', df_5m['daily_overbought'] & df_5m['pullback_from_new_high'] & df_5m['is_yin']),
    ('D16: 5m顶背离+30minRSI转弱', df_5m['top_divergence'] & df_5m['rsi_30m_turning']),
    ('D17: 5m顶背离+日线超买', df_5m['top_divergence'] & df_5m['daily_overbought']),
    ('D18: 5m顶背离+30minRSI转弱+量比≥2', df_5m['top_divergence'] & df_5m['rsi_30m_turning'] & df_5m['vol_2x']),
    ('D19: 综合(D17+冲高回落)', df_5m['top_divergence'] & df_5m['daily_overbought'] & df_5m['failed_rally']),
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
                      'rsi_30m': df.loc[i, 'RSI_30m'], 'rsi_d': df.loc[i, 'RSI_d'],
                      'up_sh': df.loc[i, 'upper_shadow']})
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

print(f'{"策略":<48} {"触发":>6} {"2h胜率":>8} {"2h累计":>10} {"4h胜率":>8} {"4h累计":>10}')
print('-' * 95)
for r in sorted(results, key=lambda x: -(sum(x.get('pnls_4h', [])) if x.get('pnls_4h') else 0)):
    if r['cnt'] == 0:
        print(f'{r["name"]:<48} {r["cnt"]:>6} {"-":>8} {"-":>10} {"-":>8} {"-":>10}')
    else:
        p_4h = r['pnls_4h']
        p_2h = r['pnls_2h']
        w_4h = len([p for p in p_4h if p > 0]) / len(p_4h) * 100
        w_2h = len([p for p in p_2h if p > 0]) / len(p_2h) * 100
        print(f'{r["name"]:<48} {r["cnt"]:>6} {w_2h:>6.0f}% {sum(p_2h):>9.2f}% {w_4h:>6.0f}% {sum(p_4h):>9.2f}%')

# 详细看触发≥5 且 4h 累计正的策略
print('\n' + '=' * 70)
print('优选策略明细 (触发≥5 且 4h 累计正)')
print('=' * 70)
good = [r for r in results if r['cnt'] >= 5 and sum(r['pnls_4h']) > 0]
good.sort(key=lambda x: -sum(x['pnls_4h']))
for r in good:
    big_w = len([p for p in r['pnls_4h'] if p >= 1.0])
    big_l = len([p for p in r['pnls_4h'] if p <= -1.0])
    print(f'\n【{r["name"]}】 触发{r["cnt"]}次 4h累计 +{sum(r["pnls_4h"]):.2f}%  大赚{big_w} 大亏{big_l}')
    for t in r['trades_4h']:
        win = '✓' if t['pnl'] > 0 else '✗'
        print(f'  {win} {t["time"]}  RSI5m={t["rsi"]:.0f} 30m={t["rsi_30m"]:.0f} d={t["rsi_d"]:.0f} 量比={t["vol_r"]:.1f}x  4h:{t["pnl"]:+.2f}% 不利:{t["adverse"]:.2f}%')
