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

# 指标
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
df['bar_amp'] = (df['high'] - df['low']) / df['open'] * 100  # 单根 K 线振幅
df['MA20'] = df['close'].rolling(20).mean()
df['break_ma20'] = df['close'] < df['MA20']

# ========== 不同严苛度的 SHORT 信号回测 ==========
print('=' * 70)
print('SHORT 信号不同严苛度对比（持有 1h / 2h / 4h 收益）')
print('=' * 70)

scenarios = [
    ('L0 基础 (RSI>70)', (df['RSI14'] > 70)),
    ('L1 RSI>75', (df['RSI14'] > 75)),
    ('L2 RSI>80', (df['RSI14'] > 80)),
    ('L3 RSI>80 + 振幅>1%', (df['RSI14'] > 80) & (df['bar_amp'] > 1.0)),
    ('L4 RSI>80 + 振幅>1% + 跌破MA20', (df['RSI14'] > 80) & (df['bar_amp'] > 1.0) & df['break_ma20']),
    ('L5 RSI>85 + 振幅>1.5% + 跌破MA20', (df['RSI14'] > 85) & (df['bar_amp'] > 1.5) & df['break_ma20']),
    ('L6 RSI>85 + 量比≥5 + 跌破MA20', (df['RSI14'] > 85) & (df['vol_ratio'] >= 5) & df['break_ma20']),
]

def backtest_short(df, mask, hold_bars):
    """入场下一根 open，持有 hold_bars 根 5min K 线后平"""
    trades = []
    for i in df.index[mask]:
        idx = df.index.get_loc(i)
        if idx + hold_bars + 1 >= len(df):
            continue
        entry = df.iloc[idx + 1]['open']
        exit_price = df.iloc[idx + 1 + hold_bars]['close']
        pnl = (entry - exit_price) / entry * 100
        max_high = df.iloc[idx + 1:idx + 1 + hold_bars + 1]['high'].max()
        max_low = df.iloc[idx + 1:idx + 1 + hold_bars + 1]['low'].min()
        adverse = (max_high - entry) / entry * 100  # 做空时价涨是不利
        trades.append({
            'time': i, 'pnl': pnl, 'adverse': adverse,
            'rsi': df.loc[i, 'RSI14'], 'vol_r': df.loc[i, 'vol_ratio'],
            'amp': df.loc[i, 'bar_amp']
        })
    return trades

for name, mask in scenarios:
    print(f'\n【{name}】 触发: {mask.sum()} 次')
    if mask.sum() == 0:
        print('  无触发')
        continue
    for hold in [12, 24, 48]:  # 1h / 2h / 4h
        trades = backtest_short(df, mask, hold)
        if not trades:
            continue
        pnls = [t['pnl'] for t in trades]
        adverses = [t['adverse'] for t in trades]
        wins = [p for p in pnls if p > 0]
        big_wins = [p for p in pnls if p >= 1.0]  # 大涨 1%+
        big_losses = [p for p in pnls if p <= -1.0]
        avg_adverse = np.mean(adverses) if adverses else 0
        label = {12: '1h', 24: '2h', 48: '4h'}[hold]
        print(f'  {label}: {len(trades)}笔 | 胜率 {len(wins)/len(pnls)*100:.0f}% | 平均 {np.mean(pnls):+.2f}% | 最大 {max(pnls):+.2f}% | 最大不利 {avg_adverse:.2f}%')
        if big_wins or big_losses:
            print(f'      大涨(>=1%) {len(big_wins)} 笔, 大亏(<=-1%) {len(big_losses)} 笔')

# ========== 看 L4 / L5 信号的明细 ==========
print()
print('=' * 70)
print('L4 严苛信号明细 (RSI>80 + 振幅>1% + 跌破MA20)')
print('=' * 70)

mask_L4 = (df['RSI14'] > 80) & (df['bar_amp'] > 1.0) & df['break_ma20']
for i in df.index[mask_L4]:
    idx = df.index.get_loc(i)
    rsi = df.loc[i, 'RSI14']
    amp = df.loc[i, 'bar_amp']
    ma20 = df.loc[i, 'MA20']
    # 持有 4h 看看
    if idx + 49 < len(df):
        entry = df.iloc[idx + 1]['open']
        exit_4h = df.iloc[idx + 49]['close']
        exit_2h = df.iloc[idx + 25]['close']
        exit_1h = df.iloc[idx + 13]['close']
        pnl_1h = (entry - exit_1h) / entry * 100
        pnl_2h = (entry - exit_2h) / entry * 100
        pnl_4h = (entry - exit_4h) / entry * 100
        print(f'  {i}  RSI={rsi:.0f} 振幅={amp:.2f}%  MA20={ma20:.0f}')
        print(f'    → 做空 1h:{pnl_1h:+.2f}% | 2h:{pnl_2h:+.2f}% | 4h:{pnl_4h:+.2f}%')

# ========== L5 明细 ==========
print()
print('=' * 70)
print('L5 极严苛信号明细 (RSI>85 + 振幅>1.5% + 跌破MA20)')
print('=' * 70)

mask_L5 = (df['RSI14'] > 85) & (df['bar_amp'] > 1.5) & df['break_ma20']
for i in df.index[mask_L5]:
    idx = df.index.get_loc(i)
    rsi = df.loc[i, 'RSI14']
    amp = df.loc[i, 'bar_amp']
    ma20 = df.loc[i, 'MA20']
    if idx + 49 < len(df):
        entry = df.iloc[idx + 1]['open']
        exit_4h = df.iloc[idx + 49]['close']
        exit_2h = df.iloc[idx + 25]['close']
        exit_1h = df.iloc[idx + 13]['close']
        pnl_1h = (entry - exit_1h) / entry * 100
        pnl_2h = (entry - exit_2h) / entry * 100
        pnl_4h = (entry - exit_4h) / entry * 100
        print(f'  {i}  RSI={rsi:.0f} 振幅={amp:.2f}%  MA20={ma20:.0f}')
        print(f'    → 做空 1h:{pnl_1h:+.2f}% | 2h:{pnl_2h:+.2f}% | 4h:{pnl_4h:+.2f}%')
