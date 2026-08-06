# -*- coding: utf-8 -*-
"""
模拟 6/26 数据测试左侧信号触发
"""
import sys
sys.path.insert(0, r"D:\PythonProject\MainToy\trade")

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

    closes_5 = list(df_5['close'].values)
    volumes_5 = list(df_5['volume'].values)
    n5 = len(closes_5)

    # 用修复后的逻辑
    period = 14
    win = [closes_5[i] - closes_5[i - 1] for i in range(n5 - period, n5)]
    avg_gain = sum(d for d in win if d > 0) / period
    avg_loss = sum(-d for d in win if d < 0) / period
    rsi_14 = 100.0 if avg_loss == 0 else (100.0 - 100.0 / (1.0 + avg_gain / avg_loss))

    # 量比
    vol_ma = sum(volumes_5[-21:-1]) / 20 if n5 >= 21 else 1.0
    vol_ratio = volumes_5[-1] / vol_ma if vol_ma > 0 else 1.0
    prev_vol_ratio = (volumes_5[-2] / vol_ma) if n5 >= 2 and vol_ma > 0 else 1.0

    # 15min RSI
    closes_15 = list(df_15['close'].values)
    n15 = len(closes_15)
    win_15 = [closes_15[i] - closes_15[i - 1] for i in range(n15 - 14, n15)]
    avg_g_15 = sum(d for d in win_15 if d > 0) / 14
    avg_l_15 = sum(-d for d in win_15 if d < 0) / 14
    rsi_15 = 100.0 if avg_l_15 == 0 else (100.0 - 100.0 / (1.0 + avg_g_15 / avg_l_15))

    # L12a
    l12a_rsi5 = rsi_14 < 40
    l12a_rsi15 = rsi_15 < 45
    l12a_vol = vol_ratio >= 1.5 or prev_vol_ratio >= 1.5
    l12a_complete = l12a_rsi5 and l12a_rsi15 and l12a_vol

    # L3 底背离
    min_low_20 = min([df_5['low'].iloc[i] for i in range(n5 - 20, n5)])
    rsi_window = []
    for k in range(n5 - 20, n5):
        if k >= period + 1:
            win_k = [closes_5[i] - closes_5[i - 1] for i in range(k - period, k)]
            avg_g_k = sum(d for d in win_k if d > 0) / period
            avg_l_k = sum(-d for d in win_k if d < 0) / period
            rsi_k = 100.0 if avg_l_k == 0 else (100.0 - 100.0 / (1.0 + avg_g_k / avg_l_k))
            rsi_window.append(rsi_k)
    min_rsi_20 = min(rsi_window) if rsi_window else 100
    price_new_low = df_5['low'].iloc[-1] <= min_low_20 * 1.0001
    rsi_not_new_low = rsi_14 > min_rsi_20 + 2.0
    l3_complete = price_new_low and rsi_not_new_low and (vol_ratio >= 2.0 or prev_vol_ratio >= 2.0)

    print(f"=== 当前 (最后 5min bar) 信号诊断 ===")
    print(f"数据时间: {df_5.index[-1]}")
    print(f"当前价: {df_5['close'].iloc[-1]:.2f}")
    print(f"5m RSI: {rsi_14:.1f}")
    print(f"15m RSI: {rsi_15:.1f}")
    print(f"量比: {vol_ratio:.2f}x  前根: {prev_vol_ratio:.2f}x")
    print(f"20根内最低价: {min_low_20:.2f}")
    print(f"20根内最低RSI: {min_rsi_20:.1f}")
    print()
    print(f"=== 触发判定 ===")
    print(f"L12a 抄底 (5mRSI<40 + 15mRSI<45 + 量比>=1.5):")
    print(f"  5mRSI<40: {'[YES]' if l12a_rsi5 else '[NO]'} ({rsi_14:.1f})")
    print(f"  15mRSI<45: {'[YES]' if l12a_rsi15 else '[NO]'} ({rsi_15:.1f})")
    print(f"  量比>=1.5: {'[YES]' if l12a_vol else '[NO]'} ({vol_ratio:.2f}/{prev_vol_ratio:.2f})")
    print(f"  L12a_complete: {'[TRIGGER]' if l12a_complete else '[NO]'}")
    print()
    print(f"L3 抄底 (底背离 + 量比>=2):")
    print(f"  价格新低: {'[YES]' if price_new_low else '[NO]'} (cur={df_5['low'].iloc[-1]:.2f} <= 20根min {min_low_20:.2f})")
    print(f"  RSI底背离: {'[YES]' if rsi_not_new_low else '[NO]'} (cur={rsi_14:.1f} > 20根min {min_rsi_20:.1f}+2)")
    print(f"  量比>=2: {'[YES]' if vol_ratio >= 2.0 or prev_vol_ratio >= 2.0 else '[NO]'}")
    print(f"  L3_complete: {'[TRIGGER]' if l3_complete else '[NO]'}")
    print()

    # D17 顶背离
    max_high_20 = max([df_5['high'].iloc[i] for i in range(n5 - 20, n5)])
    rsi_20_values = []
    for k in range(n5 - 20, n5):
        if k >= period + 1:
            win_k = [closes_5[i] - closes_5[i - 1] for i in range(k - period, k)]
            avg_g_k = sum(d for d in win_k if d > 0) / period
            avg_l_k = sum(-d for d in win_k if d < 0) / period
            rsi_k = 100.0 if avg_l_k == 0 else (100.0 - 100.0 / (1.0 + avg_g_k / avg_l_k))
            rsi_20_values.append(rsi_k)
    max_rsi_20 = max(rsi_20_values) if rsi_20_values else 0
    is_price_new_high = df_5['high'].iloc[-1] >= max_high_20
    is_rsi_not_new_high = rsi_14 < max_rsi_20 - 3

    print(f"D17 摸顶 (5m顶背离):")
    print(f"  价格新高: {'[YES]' if is_price_new_high else '[NO]'} (cur high={df_5['high'].iloc[-1]:.2f} >= 20根max {max_high_20:.2f})")
    print(f"  RSI顶背离: {'[YES]' if is_rsi_not_new_high else '[NO]'} (cur={rsi_14:.1f} < 20根max {max_rsi_20:.1f}-3)")
    d17_complete = is_price_new_high and is_rsi_not_new_high
    print(f"  D17_complete: {'[TRIGGER]' if d17_complete else '[NO]'}")


if __name__ == "__main__":
    main()
