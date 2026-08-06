import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from trade_data_fetcher import IndexDataFetcher
import pandas as pd
import numpy as np
from datetime import time as dt_time

# 拉多周期数据
fetcher = IndexDataFetcher(period_config={
    "5min": {"klt": 5, "days_back": 60},
    "15min": {"klt": 15, "days_back": 60},
    "30min": {"klt": 30, "days_back": 60},
    "60min": {"klt": 60, "days_back": 90},
    "日线": {"klt": 101, "days_back": 365},
    "周线": {"klt": 102, "days_back": 365*3},
})

df_5m = fetcher.get_kline_data('中证1000', '5min')
df_15m = fetcher.get_kline_data('中证1000', '15min')
df_30m = fetcher.get_kline_data('中证1000', '30min')
df_60m = fetcher.get_kline_data('中证1000', '60min')
df_d = fetcher.get_kline_data('中证1000', '日线')

# 只保留 A 股时段 9:30-15:00
df_5m['time'] = df_5m.index.time
df_5m = df_5m[(df_5m['time'] >= dt_time(9, 30)) & (df_5m['time'] <= dt_time(15, 0))]
df_15m['time'] = df_15m.index.time
df_15m = df_15m[(df_15m['time'] >= dt_time(9, 30)) & (df_15m['time'] <= dt_time(15, 0))]
df_30m['time'] = df_30m.index.time
df_30m = df_30m[(df_30m['time'] >= dt_time(9, 30)) & (df_30m['time'] <= dt_time(15, 0))]
df_60m['time'] = df_60m.index.time
df_60m = df_60m[(df_60m['time'] >= dt_time(9, 30)) & (df_60m['time'] <= dt_time(15, 0))]

print(f'5min A股时段: {len(df_5m)} 根')
print(f'15min A股时段: {len(df_15m)} 根')
print(f'30min A股时段: {len(df_30m)} 根')
print(f'60min A股时段: {len(df_60m)} 根')
print(f'日线: {len(df_d)} 根')
print()

# 计算各级别 RSI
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
df_d['RSI_W'] = df_d['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)

# 计算各级别 MA
df_5m['MA20'] = df_5m['close'].rolling(20).mean()
df_15m['MA10'] = df_15m['close'].rolling(10).mean()
df_30m['MA10'] = df_30m['close'].rolling(10).mean()
df_60m['MA10'] = df_60m['close'].rolling(10).mean()
df_d['MA5'] = df_d['close'].rolling(5).mean()
df_d['MA20'] = df_d['close'].rolling(20).mean()

# 5min 振幅 / 量比
df_5m['vol_ma20'] = df_5m['volume'].rolling(20).mean()
df_5m['vol_ratio'] = df_5m['volume'] / df_5m['vol_ma20']
df_5m['bar_amp'] = (df_5m['high'] - df_5m['low']) / df_5m['open'] * 100

# 日线 5日累计涨幅
df_d['cum_ret_5d'] = df_d['close'] / df_d['close'].shift(5) - 1

# 把高级别数据映射到 5min
def align_to_5min(higher_df, col, name):
    """把日线/30min 等高级别数据映射到 5min 时间戳上"""
    higher_df = higher_df[[col]].copy()
    higher_df.columns = [name]
    # 重采样到 5min (前向填充)
    resampled = higher_df.reindex(df_5m.index, method='ffill')
    return resampled[name]

# 把 15min / 30min / 60min / 日线 RSI 映射到 5min
df_5m['RSI_15m'] = align_to_5min(df_15m, 'RSI14', 'RSI_15m')
df_5m['RSI_30m'] = align_to_5min(df_30m, 'RSI14', 'RSI_30m')
df_5m['RSI_60m'] = align_to_5min(df_60m, 'RSI14', 'RSI_60m')
df_5m['RSI_d'] = align_to_5min(df_d, 'RSI14', 'RSI_d')
df_5m['MA5_d'] = align_to_5min(df_d, 'MA5', 'MA5_d')
df_5m['MA20_d'] = align_to_5min(df_d, 'MA20', 'MA20_d')
df_5m['cum_ret_5d'] = align_to_5min(df_d, 'cum_ret_5d', 'cum_ret_5d')

# 跌破 5min MA20 + 上影线长 (摸顶形态)
df_5m['break_5m_ma20'] = df_5m['close'] < df_5m['MA20']
df_5m['upper_shadow'] = (df_5m['high'] - df_5m[['open', 'close']].max(axis=1)) / df_5m['open'] * 100

# 跌破日线 MA5 (大级别开始转弱)
df_5m['break_d_ma5'] = df_5m['close'] < df_5m['MA5_d']

print('=' * 70)
print('多周期摸顶信号回测 (5min 信号 + 高级别 RSI 过滤 + 形态)')
print('=' * 70)

scenarios = [
    ('L0: 5min RSI>70 单独', df_5m['RSI14'] > 70),
    ('L1: 5min RSI>75', df_5m['RSI14'] > 75),
    ('L2: 5min RSI>80', df_5m['RSI14'] > 80),
    ('L3: 5min RSI>80 + 跌破MA20', (df_5m['RSI14'] > 80) & df_5m['break_5m_ma20']),
    ('L4: 5min RSI>80 + 量比≥5', (df_5m['RSI14'] > 80) & (df_5m['vol_ratio'] >= 5)),
    ('L5: 5min RSI>80 + 振幅>1%', (df_5m['RSI14'] > 80) & (df_5m['bar_amp'] > 1.0)),
    ('L6: 5min RSI>80 + 上影线>0.5%', (df_5m['RSI14'] > 80) & (df_5m['upper_shadow'] > 0.5)),
    ('L7: 5min RSI>80 + 日线 RSI>70', (df_5m['RSI14'] > 80) & (df_5m['RSI_d'] > 70)),
    ('L8: 5min RSI>80 + 日线 5日累计涨幅>5%', (df_5m['RSI14'] > 80) & (df_5m['cum_ret_5d'] > 0.05)),
    ('L9: 5min RSI>80 + 跌破日线MA5', (df_5m['RSI14'] > 80) & df_5m['break_d_ma5']),
    ('L10: 5min RSI>85 + 量比≥5 + 跌破MA20', (df_5m['RSI14'] > 85) & (df_5m['vol_ratio'] >= 5) & df_5m['break_5m_ma20']),
    ('L11: 5min RSI>80 + 60min RSI>75 + 跌破日线MA5', (df_5m['RSI14'] > 80) & (df_5m['RSI_60m'] > 75) & df_5m['break_d_ma5']),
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
            adverse = (df.iloc[idx + 1:idx + 1 + hold_bars + 1]['high'].max() - entry) / entry * 100
        else:
            pnl = (exit_price - entry) / entry * 100
            adverse = (entry - df.iloc[idx + 1:idx + 1 + hold_bars + 1]['low'].min()) / entry * 100
        trades.append({'time': i, 'pnl': pnl, 'adverse': adverse,
                      'rsi_5m': df.loc[i, 'RSI14'], 'rsi_d': df.loc[i, 'RSI_d'] if 'RSI_d' in df.columns else None,
                      'cum_ret_5d': df.loc[i, 'cum_ret_5d'] if 'cum_ret_5d' in df.columns else None})
    return trades

for name, mask in scenarios:
    print(f'\n【{name}】 触发: {mask.sum()} 次')
    if mask.sum() == 0:
        continue
    for hold, label in [(12, '1h'), (24, '2h'), (48, '4h'), (96, '1天')]:
        trades = backtest(df_5m, mask, hold, 'SHORT')
        if not trades:
            continue
        pnls = [t['pnl'] for t in trades]
        adverses = [t['adverse'] for t in trades]
        wins = [p for p in pnls if p > 0]
        big_wins = [p for p in pnls if p >= 1.0]
        big_losses = [p for p in pnls if p <= -1.0]
        avg_adv = np.mean(adverses)
        cum = sum(pnls)
        print(f'  {label}: {len(trades)}笔 | 胜率{len(wins)/len(pnls)*100:.0f}% | 均{np.mean(pnls):+.2f}% | 累计{cum:+.2f}% | 不利{avg_adv:.2f}% | 大赚{len(big_wins)} 大亏{len(big_losses)}')

# 详细看 L11 信号 (最严苛)
print()
print('=' * 70)
print('L11 最严苛信号明细 (5min RSI>80 + 60min RSI>75 + 跌破日线MA5)')
print('=' * 70)
mask_L11 = (df_5m['RSI14'] > 80) & (df_5m['RSI_60m'] > 75) & df_5m['break_d_ma5']
for i in df_5m.index[mask_L11]:
    idx = df_5m.index.get_loc(i)
    if idx + 49 < len(df_5m):
        entry = df_5m.iloc[idx + 1]['open']
        exit_4h = df_5m.iloc[idx + 49]['close']
        exit_1d = df_5m.iloc[idx + 96]['close'] if idx + 96 < len(df_5m) else None
        pnl_1h = (entry - df_5m.iloc[idx + 13]['close']) / entry * 100
        pnl_4h = (entry - exit_4h) / entry * 100
        pnl_1d = (entry - exit_1d) / entry * 100 if exit_1d else 0
        max_high = df_5m.iloc[idx + 1:idx + 50]['high'].max()
        adverse = (max_high - entry) / entry * 100
        print(f'  {i}  5mRSI={df_5m.loc[i, "RSI14"]:.0f} 60mRSI={df_5m.loc[i, "RSI_60m"]:.0f} dRSI={df_5m.loc[i, "RSI_d"]:.0f}')
        print(f'    入={entry:.0f}  1h:{pnl_1h:+.2f}%  4h:{pnl_4h:+.2f}%  1d:{pnl_1d:+.2f}%  不利:{adverse:.2f}%')
