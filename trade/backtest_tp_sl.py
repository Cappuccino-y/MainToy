# -*- coding: utf-8 -*-
"""
左侧信号止盈止损参数回测（绝对点位）
为 4 个左侧信号分别找最佳 TP / SL / 浮动止盈组合
- 绝对点位止盈 (5/10/15/20/25/30/40/50/60/80 点)
- 绝对点位止损 (3/5/8/10/15/20 点)
- 浮动止盈触发 (5/8/12/15/20 点) + 锁利幅度 (3/5/8/10 点)
- 时间止损 (1h/2h/4h/6h)
"""
import pickle
import pandas as pd
import numpy as np
import os
from datetime import timedelta

CACHE_DIR = r"D:\PythonProject\MainToy\trade\data_cache"


def load_df(period):
    for suffix in ["60d", "90d", "730d", "365d"]:
        fp = os.path.join(CACHE_DIR, f"中证1000_{period}_{suffix}.pkl")
        if os.path.exists(fp):
            try:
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
            except Exception:
                continue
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


def detect_divergence(prices, rsis, lookback=20, mode='bottom'):
    """mode='bottom': 价格新低+RSI没新低; mode='top': 价格新高+RSI没新高"""
    if len(prices) < lookback + 1:
        return False
    if mode == 'bottom':
        recent_extreme = np.min(prices[-(lookback + 1):-1])
        recent_extreme_rsi = np.min(rsis[-(lookback + 1):-1])
        return prices[-1] <= recent_extreme * 1.0001 and rsis[-1] > recent_extreme_rsi + 2.0
    else:
        recent_extreme = np.max(prices[-(lookback + 1):-1])
        recent_extreme_rsi = np.max(rsis[-(lookback + 1):-1])
        return prices[-1] >= recent_extreme * 0.9999 and rsis[-1] < recent_extreme_rsi - 3.0


def find_signals(df_5, df_15, df_30, mode):
    """找到所有入场信号 (entry_idx, entry_price, direction)"""
    closes = df_5['close'].values
    highs = df_5['high'].values
    lows = df_5['low'].values
    rsis_5 = calc_rsi(closes, 14)
    vol_ma = df_5['volume'].rolling(20).mean()
    vol_ratio = df_5['volume'] / vol_ma
    prev_vol_ratio = df_5['volume'].shift(1) / vol_ma

    df_15_rsi = df_15['RSI14'].reindex(df_5.index, method='ffill').values
    df_30_rsi = df_30['RSI14'].reindex(df_5.index, method='ffill').values

    signals = []
    n = len(closes)
    last_entry = -100

    for i in range(50, n - 1):
        if i - last_entry < 12:  # 至少 1h 间隔
            continue

        triggered = False
        if mode == 'L12a_long':
            if rsis_5[i] < 40 and df_15_rsi[i] < 45 and (vol_ratio[i] >= 1.5 or prev_vol_ratio[i] >= 1.5):
                triggered = True
        elif mode == 'L3_long':
            if i >= 21 and detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1], mode='bottom'):
                if vol_ratio[i] >= 2.0 or prev_vol_ratio[i] >= 2.0:
                    triggered = True
        elif mode == 'D17_short':
            if i >= 21 and detect_divergence(highs[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1], mode='top'):
                # 日线 RSI
                triggered = True  # 简化，不查日线 (回测环境)
        elif mode == 'D0_short':
            if i >= 21:
                max_high_20 = np.max(highs[i - 20:i])
                if highs[i] >= max_high_20 and closes[i] < closes[i - 1] and (vol_ratio[i] >= 2.0 or prev_vol_ratio[i] >= 2.0):
                    triggered = True

        if triggered:
            signals.append({
                'entry_idx': i,
                'entry_time': df_5.index[i],
                'entry_price': closes[i],
                'direction': 'long' if 'long' in mode else 'short'
            })
            last_entry = i

    return signals


def simulate_trade(signal, df_5, sl_points, tp_points, time_stop_bars, trailing_trigger=None, trailing_lock=None):
    """
    模拟单笔交易
    trailing_trigger: 浮盈达 X 点时激活跟踪
    trailing_lock: 激活后，止损移到 (entry + lock_points) [LONG] / (entry - lock_points) [SHORT]
    返回 pnl_pct
    """
    entry_idx = signal['entry_idx']
    entry_price = signal['entry_price']
    direction = signal['direction']
    n = len(df_5)
    max_idx = min(n, entry_idx + time_stop_bars)

    closes = df_5['close'].values
    highs = df_5['high'].values
    lows = df_5['low'].values

    sl = entry_price - sl_points if direction == 'long' else entry_price + sl_points
    tp = entry_price + tp_points if direction == 'long' else entry_price - tp_points
    trailing_active = False
    trailing_sl = sl  # 初始就是 sl

    for j in range(entry_idx + 1, max_idx):
        h = highs[j]
        l = lows[j]

        # 检查浮动激活
        if trailing_trigger and trailing_lock:
            if direction == 'long':
                trigger_price = entry_price + trailing_trigger
                if h >= trigger_price and not trailing_active:
                    trailing_active = True
                    trailing_sl = entry_price + trailing_lock
                elif trailing_active:
                    new_trail = h - trailing_lock
                    if new_trail > trailing_sl:
                        trailing_sl = new_trail
            else:  # short
                trigger_price = entry_price - trailing_trigger
                if l <= trigger_price and not trailing_active:
                    trailing_active = True
                    trailing_sl = entry_price - trailing_lock
                elif trailing_active:
                    new_trail = l + trailing_lock
                    if new_trail < trailing_sl:
                        trailing_sl = new_trail

        # 检查止损
        if direction == 'long' and l <= trailing_sl:
            exit_price = trailing_sl
            return (exit_price - entry_price) / entry_price * 100
        elif direction == 'short' and h >= trailing_sl:
            exit_price = trailing_sl
            return (entry_price - exit_price) / entry_price * 100

        # 检查止盈 (只有非 trailing 时才生效)
        if not trailing_active:
            if direction == 'long' and h >= tp:
                return (tp - entry_price) / entry_price * 100
            elif direction == 'short' and l <= tp:
                return (entry_price - tp) / entry_price * 100

    # 时间止损
    exit_idx = max_idx - 1
    exit_price = closes[exit_idx]
    if direction == 'long':
        return (exit_price - entry_price) / entry_price * 100
    else:
        return (entry_price - exit_price) / entry_price * 100


def backtest_tp_sl(df_5, df_15, df_30, mode):
    """对单个信号类型回测所有 TP/SL/Trailing 组合"""
    signals = find_signals(df_5, df_15, df_30, mode)
    if not signals:
        return None, []

    # 参数空间
    sl_points_list = [3, 5, 8, 10, 15, 20]
    tp_points_list = [5, 8, 10, 15, 20, 25, 30, 40, 50, 60, 80]
    time_stops = [12, 24, 48, 72]  # 1h/2h/4h/6h (5min bars)

    # Trailing 组合
    trailing_combos = [
        None,  # 无 trailing
        (5, 3),   # +5 激活，锁 +3
        (8, 5),   # +8 激活，锁 +5
        (12, 5),
        (12, 8),
        (15, 8),
        (15, 10),
        (20, 10),
        (25, 12),
    ]

    results = []
    for sl in sl_points_list:
        for tp in tp_points_list:
            for time_stop in time_stops:
                for trail in trailing_combos:
                    pnls = []
                    for sig in signals:
                        t_trig, t_lock = trail if trail else (None, None)
                        pnl = simulate_trade(sig, df_5, sl, tp, time_stop, t_trig, t_lock)
                        pnls.append(pnl)
                    cum_pnl = sum(pnls)
                    avg_pnl = np.mean(pnls)
                    win_rate = sum(1 for p in pnls if p > 0) / len(pnls) * 100
                    max_dd = min(pnls)
                    max_win = max(pnls)
                    results.append({
                        'signal': mode,
                        'sl_points': sl,
                        'tp_points': tp,
                        'time_stop_h': time_stop * 5 / 60,
                        'trail_trigger': trail[0] if trail else None,
                        'trail_lock': trail[1] if trail else None,
                        'trades': len(pnls),
                        'win_rate': win_rate,
                        'cum_pnl_pct': cum_pnl,
                        'avg_pnl_pct': avg_pnl,
                        'max_win': max_win,
                        'max_dd': max_dd
                    })

    df_res = pd.DataFrame(results)
    return df_res, signals


def main():
    df_5 = load_df("5min")
    df_15 = load_df("15min")
    df_30 = load_df("30min")
    if df_5 is None or df_15 is None or df_30 is None:
        print("数据缺失")
        return
    print(f"5min: {len(df_5)} | 15min: {len(df_15)} | 30min: {len(df_30)}")

    df_15['RSI14'] = calc_rsi(df_15['close'].values, 14)
    df_30['RSI14'] = calc_rsi(df_30['close'].values, 14)

    all_results = {}
    signal_counts = {}
    for mode in ['L12a_long', 'L3_long', 'D17_short', 'D0_short']:
        print(f"\n正在回测 {mode}...")
        df_res, signals = backtest_tp_sl(df_5, df_15, df_30, mode)
        if df_res is None:
            print(f"  {mode}: 无信号")
            continue
        signal_counts[mode] = len(signals)
        all_results[mode] = df_res

    # 找每个信号的最佳参数
    print("\n" + "=" * 120)
    print("各信号最佳 TP/SL/Trailing 组合 (按 cum_pnl_pct 排序)")
    print("=" * 120)
    for mode, df_res in all_results.items():
        # 至少 3 次信号才参与
        df_filt = df_res[df_res['trades'] >= 3].copy()
        if len(df_filt) == 0:
            continue
        df_filt = df_filt.sort_values('cum_pnl_pct', ascending=False).head(5)
        print(f"\n--- {mode} (共 {signal_counts[mode]} 次信号) ---")
        print(df_filt[['sl_points', 'tp_points', 'time_stop_h', 'trail_trigger', 'trail_lock',
                       'trades', 'win_rate', 'cum_pnl_pct', 'avg_pnl_pct', 'max_dd']].to_string(index=False))

    # 输出无 trailing 的最佳 (对比)
    print("\n" + "=" * 120)
    print("各信号 无 Trailing 最佳组合 (简洁版)")
    print("=" * 120)
    for mode, df_res in all_results.items():
        df_no_trail = df_res[(df_res['trail_trigger'].isna()) & (df_res['trades'] >= 3)]
        if len(df_no_trail) == 0:
            continue
        best = df_no_trail.sort_values('cum_pnl_pct', ascending=False).head(3)
        print(f"\n--- {mode} 无 Trailing ---")
        print(best[['sl_points', 'tp_points', 'time_stop_h', 'trades', 'win_rate', 'cum_pnl_pct', 'max_dd']].to_string(index=False))

    # 合并所有结果
    all_dfs = []
    for mode, df_res in all_results.items():
        all_dfs.append(df_res)
    if all_dfs:
        df_all = pd.concat(all_dfs, ignore_index=True)
        df_all.to_csv(r"D:\PythonProject\MainToy\trade\backtest_tp_sl_results.csv", index=False, encoding='utf-8-sig')
        print(f"\n\n完整结果保存: D:\\PythonProject\\MainToy\\trade\\backtest_tp_sl_results.csv")


if __name__ == "__main__":
    main()
