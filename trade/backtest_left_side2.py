import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from trade_data_fetcher import IndexDataFetcher
import pandas as pd
import numpy as np
from datetime import time as dt_time

# IndexDataFetcher 默认 5min 只取最近 5 天
# 改用 efinance 直接拉 60 天 5min
import efinance as ef

print('尝试拉中证1000 60天 5min 数据...')
try:
    df = ef.stock.get_quote_history(
        stock_codes='中证1000',
        klt=5,
        beg=(pd.Timestamp.now() - pd.Timedelta(days=60)).strftime('%Y%m%d'),
        end=pd.Timestamp.now().strftime('%Y%m%d')
    )
    print(f'成功拉取 {len(df)} 根 5min K线')
except Exception as e:
    print(f'efinance 失败: {e}')
    df = None

if df is None or df.empty:
    # 备用：60 天日线 + 5 天 5min
    print('\n降级: 60 天日线 + 5 天 5min...')
    daily = ef.stock.get_quote_history(stock_codes='中证1000', klt=101, beg=(pd.Timestamp.now() - pd.Timedelta(days=60)).strftime('%Y%m%d'))
    print(f'日线: {len(daily)} 根')

    df_5m = ef.stock.get_quote_history(stock_codes='中证1000', klt=5)
    print(f'5min: {len(df_5m)} 根')

    # 用日线 RSI 做粗略回测
    df = daily
    interval_name = '日线'
else:
    interval_name = '5min'

# 重命名列
if df is not None and not df.empty:
    col_map = {'日期': 'datetime', '开盘': 'open', '最高': 'high', '最低': 'low', '收盘': 'close', '成交量': 'volume'}
    df.rename(columns=col_map, inplace=True)
    if 'datetime' not in df.columns and '日期' in df.columns:
        df['datetime'] = pd.to_datetime(df['日期'])
    elif 'datetime' in df.columns:
        df['datetime'] = pd.to_datetime(df['datetime'])
    df.set_index('datetime', inplace=True)

    print(f'\n数据时间范围: {df.index[0]} ~ {df.index[-1]}')
    print(f'字段: {df.columns.tolist()}')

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

    df['RSI14'] = df['close'].rolling(15).apply(lambda x: calc_rsi(x.values, 14), raw=False)
    df['vol_ma20'] = df['volume'].rolling(20).mean()
    df['vol_ratio'] = df['volume'] / df['vol_ma20']
    df['is_yang'] = df['close'] > df['open']
    df['body_pct'] = abs(df['close'] - df['open']) / df['open'] * 100

    # 左侧信号
    df['long_signal'] = (df['RSI14'] < 25) & (df['vol_ratio'] >= 5) & df['is_yang'] & (df['body_pct'] > 0.3)
    df['short_signal'] = (df['RSI14'] > 75) & (df['vol_ratio'] >= 5) & (~df['is_yang']) & (df['body_pct'] > 0.3)

    print(f'\n左侧信号 ({interval_name}):')
    print(f'  LONG 超卖反弹 (RSI<25): {df["long_signal"].sum()} 次')
    print(f'  SHORT 冲高衰竭 (RSI>75): {df["short_signal"].sum()} 次')

    # 单独看 RSI 触达
    print(f'\nRSI 阈值触达统计:')
    for thresh in [20, 25, 30, 70, 75, 80]:
        cnt = (df['RSI14'] < thresh).sum() if thresh < 50 else (df['RSI14'] > thresh).sum()
        print(f'  RSI {"<" if thresh < 50 else ">"} {thresh}: {cnt} 次')

    # 放宽条件：RSI<30 或 >70 + 量比≥3
    df['long_loose'] = (df['RSI14'] < 30) & (df['vol_ratio'] >= 3) & df['is_yang']
    df['short_loose'] = (df['RSI14'] > 70) & (df['vol_ratio'] >= 3) & (~df['is_yang'])
    print(f'\n放宽条件 (RSI<30/>70, 量比≥3):')
    print(f'  LONG 超卖反弹: {df["long_loose"].sum()} 次')
    print(f'  SHORT 冲高衰竭: {df["short_loose"].sum()} 次')

    # 简化的回测（只看下一根 K 线的涨跌）
    if interval_name == '日线':
        df['next_open'] = df['open'].shift(-1)
        df['next_close'] = df['close'].shift(-1)

        print(f'\n========== 简化回测（日线，下一根开盘→收盘）==========')
        print(f'LONG 信号:')
        long_trades = []
        for i in df.index[df['long_signal']]:
            idx = df.index.get_loc(i)
            if idx + 1 < len(df):
                pnl = (df.iloc[idx + 1]['close'] - df.iloc[idx + 1]['open']) / df.iloc[idx + 1]['open'] * 100
                long_trades.append((i, pnl))
                print(f'  {i.date()} 下一根: 开盘→收盘 {pnl:+.2f}%')

        if long_trades:
            wins = [p for _, p in long_trades if p > 0]
            print(f'\n  笔数: {len(long_trades)} | 胜率: {len(wins)/len(long_trades)*100:.0f}% | 平均: {np.mean([p for _, p in long_trades]):+.2f}%')

        print(f'\nSHORT 信号:')
        short_trades = []
        for i in df.index[df['short_signal']]:
            idx = df.index.get_loc(i)
            if idx + 1 < len(df):
                pnl = (df.iloc[idx + 1]['open'] - df.iloc[idx + 1]['close']) / df.iloc[idx + 1]['open'] * 100
                short_trades.append((i, pnl))
                print(f'  {i.date()} 下一根: 开盘→收盘 {pnl:+.2f}%')

        if short_trades:
            wins = [p for _, p in short_trades if p > 0]
            print(f'\n  笔数: {len(short_trades)} | 胜率: {len(wins)/len(short_trades)*100:.0f}% | 平均: {np.mean([p for _, p in short_trades]):+.2f}%')
