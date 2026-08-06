# -*- coding: utf-8 -*-
"""
诊断：今天 (6/26) 5min 数据是否真的没触发任何左侧信号？
"""
import pickle
import pandas as pd
import numpy as np
import os

CACHE_DIR = r"D:\PythonProject\MainToy\trade\data_cache"

def load_df(period):
    for suffix in ["60d", "90d", "730d", "365d"]:
        fp = os.path.join(CACHE_DIR, f"中证1000_{period}_{suffix}.pkl")
        if os.path.exists(fp):
            with open(fp, "rb") as f:
                data = pickle.load(f)
            if isinstance(data, pd.DataFrame):
                df = data
            else:
                df = pd.DataFrame(data)
            if 'datetime' in df.columns:
                df['datetime'] = pd.to_datetime(df['datetime'])
                df = df.set_index('datetime')
            elif not isinstance(df.index, pd.DatetimeIndex):
                df.index = pd.to_datetime(df.index)
            return df
    return None


def calc_rsi(closes, period=14):
    closes = np.asarray(closes, dtype=float)
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    if len(gains) < period:
        return np.full(len(closes), 50.0)
    avg_g = np.zeros(len(closes))
    avg_l = np.zeros(len(closes))
    avg_g[period] = gains[:period].mean()
    avg_l[period] = losses[:period].mean()
    for i in range(period + 1, len(closes)):
        avg_g[i] = (avg_g[i - 1] * (period - 1) + gains[i - 1]) / period
        avg_l[i] = (avg_l[i - 1] * (period - 1) + losses[i - 1]) / period
    rsi = np.full(len(closes), 50.0)
    for i in range(period, len(closes)):
        if avg_l[i] == 0:
            rsi[i] = 100.0
        else:
            rs = avg_g[i] / avg_l[i]
            rsi[i] = 100.0 - 100.0 / (1.0 + rs)
    return rsi


def main():
    df_5 = load_df("5min")
    df_15 = load_df("15min")

    if df_5 is None or df_15 is None:
        print("数据缺失")
        return

    # 6/26 数据
    today = pd.Timestamp("2026-06-26").date()
    df_5_today = df_5[df_5.index.date == today].copy() if any(df_5.index.date == today) else df_5.iloc[-50:].copy()

    print(f"=== 5min K 线诊断 ===")
    print(f"总数据: {len(df_5)} 根 ({df_5.index[0]} ~ {df_5.index[-1]})")
    print(f"今天 6/26 数据: {len(df_5_today)} 根")
    if len(df_5_today) > 0:
        print(f"今天首根: {df_5_today.index[0]}")
        print(f"今天末根: {df_5_today.index[-1]}")
        print(f"今天最低价: {df_5_today['low'].min():.2f} @ {df_5_today['low'].idxmax() if False else df_5_today['low'].idxmin()}")
        print(f"今天最高价: {df_5_today['high'].max():.2f} @ {df_5_today['high'].idxmax()}")
        print(f"今天收盘: {df_5_today['close'].iloc[-1]:.2f}")
        print(f"今天振幅: {(df_5_today['high'].max() - df_5_today['low'].min()) / df_5_today['low'].min() * 100:.2f}%")

    # 计算 5min RSI
    df_5['RSI14'] = calc_rsi(df_5['close'].values, 14)
    df_5['vol_ma20'] = df_5['volume'].rolling(20).mean()
    df_5['vol_ratio'] = df_5['volume'] / df_5['vol_ma20']
    df_5['prev_vol_ratio'] = df_5['volume'].shift(1) / df_5['vol_ma20']

    # 15min RSI
    df_15['RSI14'] = calc_rsi(df_15['close'].values, 14)
    df_15_aligned = df_15[['RSI14']].reindex(df_5.index, method='ffill')
    df_5['RSI_15'] = df_15_aligned['RSI14']

    # 检查今天每根 5min bar 的 RSI/量比
    if len(df_5_today) > 0:
        print(f"\n=== 今天每根 5min bar 的指标 ===")
        df_5_today_full = df_5.loc[df_5_today.index]
        for i, (idx, row) in enumerate(df_5_today_full.iterrows()):
            rsi5 = row['RSI14']
            rsi15 = row['RSI_15'] if not pd.isna(row['RSI_15']) else 50
            vol_r = row['vol_ratio'] if not pd.isna(row['vol_ratio']) else 0
            pvr = row['prev_vol_ratio'] if not pd.isna(row['prev_vol_ratio']) else 0
            close = row['close']
            high = row['high']
            low = row['low']
            print(f"  {idx.strftime('%H:%M')}  close={close:7.2f}  5mRSI={rsi5:5.1f}  15mRSI={rsi15:5.1f}  量比={vol_r:.2f}  前量比={pvr:.2f}")

    # 检查 6/26 之前 (60 天 5min) 的极值
    print(f"\n=== 6/26 之前 5 天 (历史最近 5 天) 5min RSI 极值 ===")
    recent = df_5.iloc[-5 * 48:].copy()  # 5 天 * 48 根
    if len(recent) > 0:
        print(f"5m RSI 最低: {recent['RSI14'].min():.1f} @ {recent['RSI14'].idxmin()}")
        print(f"5m RSI 最高: {recent['RSI14'].max():.1f} @ {recent['RSI14'].idxmax()}")
        print(f"15m RSI 最低: {recent['RSI_15'].min():.1f} @ {recent['RSI_15'].idxmin()}")
        print(f"15m RSI 最高: {recent['RSI_15'].max():.1f} @ {recent['RSI_15'].idxmax()}")
        print(f"量比最高: {recent['vol_ratio'].max():.2f}x @ {recent['vol_ratio'].idxmax()}")

    # 6/26 触发诊断
    if len(df_5_today) > 0:
        print(f"\n=== 6/26 触发诊断 ===")
        for i, (idx, row) in enumerate(df_5_today_full.iterrows()):
            rsi5 = row['RSI14']
            rsi15 = row['RSI_15'] if not pd.isna(row['RSI_15']) else 50
            vol_r = row['vol_ratio'] if not pd.isna(row['vol_ratio']) else 0
            pvr = row['prev_vol_ratio'] if not pd.isna(row['prev_vol_ratio']) else 0

            l12a = rsi5 < 40 and rsi15 < 45 and (vol_r >= 1.5 or pvr >= 1.5)
            l12a_rsi5 = rsi5 < 40
            l12a_rsi15 = rsi15 < 45
            l12a_vol = vol_r >= 1.5 or pvr >= 1.5

            if l12a_rsi5 or l12a_rsi15 or l12a_vol or rsi5 > 70:
                status = "🔥 触发" if l12a else "⚠️"
                print(f"  {idx.strftime('%H:%M')}  5mRSI={rsi5:5.1f}  15mRSI={rsi15:5.1f}  量比={vol_r:.2f}/{pvr:.2f}  {status}")
                if l12a_rsi5: print(f"        5mRSI<40 ✅")
                if l12a_rsi15: print(f"        15mRSI<45 ✅")
                if l12a_vol: print(f"        量比>=1.5 ✅")
                if rsi5 > 70: print(f"        5mRSI>70 (摸顶候选)")
        print(f"\n  总触发: L12a={'🔥' if any('触发' in line for line in []) else '未触发'}")


if __name__ == "__main__":
    main()
