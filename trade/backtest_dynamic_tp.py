# -*- coding: utf-8 -*-
"""
动态技术位止盈 + 阶梯追踪止损回测
- 止盈 = 动态预测的阻力/支撑位 (布林带/VWAP/近期高/低/整数关口/缺口)
- 止损 = 阶梯追踪 (保本 → 锁利 → 再扩)
- 测试 L12a_long / L3_long / D17_short / D0_short 四种信号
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


def find_signals(df_5, df_15, mode):
    """找到所有入场信号 (entry_idx, entry_price, direction)"""
    closes = df_5['close'].values
    highs = df_5['high'].values
    lows = df_5['low'].values
    rsis_5 = calc_rsi(closes, 14)
    vol_ma = df_5['volume'].rolling(20).mean()
    vol_ratio = df_5['volume'] / vol_ma
    prev_vol_ratio = df_5['volume'].shift(1) / vol_ma
    df_15_rsi = df_15['RSI14'].reindex(df_5.index, method='ffill').values

    signals = []
    n = len(closes)
    last_entry = -100

    for i in range(50, n - 1):
        if i - last_entry < 12:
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
                triggered = True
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


def compute_vwap(df, current_idx):
    """当日 VWAP (current_idx 之前的所有 bar)"""
    # 找到当日开始
    cur_date = df.index[current_idx].date()
    day_start = None
    for j in range(current_idx, max(0, current_idx - 200), -1):
        if df.index[j].date() != cur_date:
            day_start = j + 1
            break
    if day_start is None:
        day_start = max(0, current_idx - 48)
    typical = (df['high'].values[day_start:current_idx + 1] +
               df['low'].values[day_start:current_idx + 1] +
               df['close'].values[day_start:current_idx + 1]) / 3
    volume = df['volume'].values[day_start:current_idx + 1]
    cum_tp_vol = np.cumsum(typical * volume)
    cum_vol = np.cumsum(volume)
    return cum_tp_vol[-1] / cum_vol[-1] if cum_vol[-1] > 0 else df['close'].values[current_idx]


def nearest_round_number(price):
    """最近整数关口 (50 点一档)"""
    if price < 7000:
        step = 50
    elif price < 9000:
        step = 50
    else:
        step = 100
    return round(price / step) * step


def compute_technical_levels(df_5, current_idx, direction):
    """
    计算动态技术位
    返回 dict: {'resistance': [候选阻力位], 'support': [候选支撑位]}
    """
    closes = df_5['close'].values
    highs = df_5['high'].values
    lows = df_5['low'].values
    cur_price = closes[current_idx]

    # 布林带 (20, 2)
    bb_window = closes[max(0, current_idx - 19):current_idx + 1]
    bb_mid = float(np.mean(bb_window))
    bb_std = float(np.std(bb_window))
    bb_upper = bb_mid + 2 * bb_std
    bb_lower = bb_mid - 2 * bb_std

    # VWAP
    try:
        vwap = compute_vwap(df_5, current_idx)
    except Exception:
        vwap = cur_price

    # 近期 N 根 K 线高/低
    n20_high = float(np.max(highs[max(0, current_idx - 20):current_idx + 1]))
    n20_low = float(np.min(lows[max(0, current_idx - 20):current_idx + 1]))
    n50_high = float(np.max(highs[max(0, current_idx - 50):current_idx + 1]))
    n50_low = float(np.min(lows[max(0, current_idx - 50):current_idx + 1]))

    # 前一根 K 线高/低
    if current_idx >= 1:
        prev_high = float(highs[current_idx - 1])
        prev_low = float(lows[current_idx - 1])
    else:
        prev_high = cur_price
        prev_low = cur_price

    # 整数关口
    rn_above = nearest_round_number(cur_price + 50)
    rn_below = nearest_round_number(cur_price - 50)

    resistance_candidates = sorted(set([bb_upper, n20_high, n50_high, prev_high, rn_above, vwap]))
    support_candidates = sorted(set([bb_lower, n20_low, n50_low, prev_low, rn_below, vwap]))

    return {
        'bb_upper': bb_upper,
        'bb_mid': bb_mid,
        'bb_lower': bb_lower,
        'vwap': vwap,
        'n20_high': n20_high,
        'n20_low': n20_low,
        'n50_high': n50_high,
        'n50_low': n50_low,
        'prev_high': prev_high,
        'prev_low': prev_low,
        'round_above': rn_above,
        'round_below': rn_below,
        'resistance_all': resistance_candidates,
        'support_all': support_candidates
    }


def get_dynamic_tp(cur_price, levels, direction, tp_method):
    """
    根据 tp_method 选择动态止盈位
    tp_method 选项:
    - 'bb_upper': 布林上轨
    - 'vwap': VWAP
    - 'n20_high': 20 根最高
    - 'n50_high': 50 根最高
    - 'prev_high': 前一根最高
    - 'round_above': 整数关口
    - 'nearest_resistance': 最近的阻力位 (cur_price 之上)
    - 'atr_target': cur_price + 2*ATR
    """
    if direction == 'long':
        if tp_method == 'bb_upper':
            return levels['bb_upper']
        elif tp_method == 'vwap':
            return max(levels['vwap'], cur_price + 5)  # 至少 +5 点
        elif tp_method == 'n20_high':
            return levels['n20_high']
        elif tp_method == 'n50_high':
            return levels['n50_high']
        elif tp_method == 'prev_high':
            return levels['prev_high']
        elif tp_method == 'round_above':
            return levels['round_above']
        elif tp_method == 'nearest_resistance':
            above = [x for x in levels['resistance_all'] if x > cur_price + 3]
            return above[0] if above else cur_price + 50
        elif tp_method == 'atr_target':
            return cur_price + 50  # 简化: 2×ATR ≈ 50 点
    else:  # short
        if tp_method == 'bb_lower':
            return levels['bb_lower']
        elif tp_method == 'vwap':
            return min(levels['vwap'], cur_price - 5)
        elif tp_method == 'n20_low':
            return levels['n20_low']
        elif tp_method == 'n50_low':
            return levels['n50_low']
        elif tp_method == 'prev_low':
            return levels['prev_low']
        elif tp_method == 'round_below':
            return levels['round_below']
        elif tp_method == 'nearest_support':
            below = [x for x in levels['support_all'] if x < cur_price - 3]
            return below[-1] if below else cur_price - 30
        elif tp_method == 'atr_target':
            return cur_price - 30
    return cur_price + 30 if direction == 'long' else cur_price - 30


def simulate_dynamic_trade(signal, df_5, tp_method, sl_points_init, trail_stops, time_stop_bars):
    """
    模拟带动态止盈 + 阶梯追踪止损的交易
    trail_stops: list of (trigger_points, lock_points) - 阶梯追踪
    """
    entry_idx = signal['entry_idx']
    entry_price = signal['entry_price']
    direction = signal['direction']
    n = len(df_5)
    max_idx = min(n, entry_idx + time_stop_bars)

    closes = df_5['close'].values
    highs = df_5['high'].values
    lows = df_5['low'].values

    # 计算动态技术位
    levels = compute_technical_levels(df_5, entry_idx, direction)
    tp = get_dynamic_tp(entry_price, levels, direction, tp_method)

    # 初始止损
    if direction == 'long':
        sl = entry_price - sl_points_init
    else:
        sl = entry_price + sl_points_init

    current_sl = sl  # 当前止损
    trail_stops_sorted = sorted(trail_stops, key=lambda x: x[0])  # 按触发点排序

    for j in range(entry_idx + 1, max_idx):
        h = highs[j]
        l = lows[j]

        # 检查追踪止损阶梯 (LONG: 价格上移时更新; SHORT: 价格下移时更新)
        profit_pts = (h - entry_price) if direction == 'long' else (entry_price - l)
        for trigger_pts, lock_pts in trail_stops_sorted:
            if profit_pts >= trigger_pts:
                new_sl = entry_price + lock_pts if direction == 'long' else entry_price - lock_pts
                if direction == 'long' and new_sl > current_sl:
                    current_sl = new_sl
                elif direction == 'short' and new_sl < current_sl:
                    current_sl = new_sl

        # 动态重新计算 TP (可选：每根 bar 重算)
        # 这里简化为入场时算一次 (因为测试数量大)

        # 检查止损
        if direction == 'long' and l <= current_sl:
            return (current_sl - entry_price) / entry_price * 100
        elif direction == 'short' and h >= current_sl:
            return (entry_price - current_sl) / entry_price * 100

        # 检查止盈
        if direction == 'long' and h >= tp:
            return (tp - entry_price) / entry_price * 100
        elif direction == 'short' and l <= tp:
            return (entry_price - tp) / entry_price * 100

    # 时间止损
    exit_price = closes[max_idx - 1]
    if direction == 'long':
        return (exit_price - entry_price) / entry_price * 100
    else:
        return (entry_price - exit_price) / entry_price * 100


def backtest_tp_methods(df_5, df_15, mode):
    signals = find_signals(df_5, df_15, mode)
    if not signals:
        return None

    # LONG: 上方止盈位
    if 'long' in mode:
        tp_methods = ['bb_upper', 'vwap', 'n20_high', 'n50_high', 'prev_high', 'round_above', 'nearest_resistance', 'atr_target']
    else:
        tp_methods = ['bb_lower', 'vwap', 'n20_low', 'n50_low', 'prev_low', 'round_below', 'nearest_support', 'atr_target']

    sl_init_list = [10, 15, 20, 25, 30]
    # 追踪止损阶梯: (触发浮盈点, 锁利点)
    trail_options = [
        [],
        [(15, 5)],                                  # 1级: 浮盈 15 锁 5
        [(15, 5), (30, 15)],                        # 2级
        [(10, 5), (20, 10), (40, 20)],              # 3级
        [(10, 5), (25, 12), (50, 25)],              # 3级宽幅
        [(15, 8), (30, 15), (50, 25), (80, 40)],    # 4级
        [(10, 0), (20, 8), (40, 20), (60, 35)],     # 4级含保本
    ]
    time_stops = [12, 24, 48]

    results = []
    for tp_m in tp_methods:
        for sl_init in sl_init_list:
            for trail in trail_options:
                for time_stop in time_stops:
                    pnls = []
                    for sig in signals:
                        pnl = simulate_dynamic_trade(sig, df_5, tp_m, sl_init, trail, time_stop)
                        pnls.append(pnl)
                    cum_pnl = sum(pnls)
                    avg_pnl = np.mean(pnls)
                    win_rate = sum(1 for p in pnls if p > 0) / len(pnls) * 100
                    max_dd = min(pnls)
                    max_win = max(pnls)
                    trail_str = '|'.join(f"{t[0]}->{t[1]}" for t in trail) if trail else '无'
                    results.append({
                        'signal': mode,
                        'tp_method': tp_m,
                        'sl_init': sl_init,
                        'trail': trail_str,
                        'time_stop_h': time_stop * 5 / 60,
                        'trades': len(pnls),
                        'win_rate': win_rate,
                        'cum_pnl_pct': cum_pnl,
                        'avg_pnl_pct': avg_pnl,
                        'max_dd': max_dd,
                        'max_win': max_win,
                    })

    return pd.DataFrame(results), signals


def main():
    df_5 = load_df("5min")
    df_15 = load_df("15min")
    if df_5 is None or df_15 is None:
        print("数据缺失")
        return
    df_15['RSI14'] = calc_rsi(df_15['close'].values, 14)
    print(f"5min: {len(df_5)} | 15min: {len(df_15)}")

    summary = []
    for mode in ['L12a_long', 'L3_long', 'D17_short', 'D0_short']:
        print(f"\n回测 {mode}...")
        df_res, signals = backtest_tp_methods(df_5, df_15, mode)
        if df_res is None:
            print(f"  无信号")
            continue

        # 至少 3 次信号
        df_filt = df_res[df_res['trades'] >= 3].copy()
        if len(df_filt) == 0:
            continue

        top5 = df_filt.sort_values('cum_pnl_pct', ascending=False).head(5)
        print(f"\n--- {mode} (共 {len(signals)} 次信号) ---")
        print(top5[['tp_method', 'sl_init', 'trail', 'time_stop_h', 'trades', 'win_rate', 'cum_pnl_pct', 'avg_pnl_pct', 'max_dd']].to_string(index=False))

        best = top5.iloc[0]
        summary.append({
            'signal': mode,
            'best_tp_method': best['tp_method'],
            'best_sl_init': best['sl_init'],
            'best_trail': best['trail'],
            'best_time_stop_h': best['time_stop_h'],
            'trades': best['trades'],
            'win_rate': best['win_rate'],
            'cum_pnl_pct': best['cum_pnl_pct'],
            'avg_pnl_pct': best['avg_pnl_pct'],
            'max_dd': best['max_dd'],
        })

        # 保存
        df_filt.to_csv(f"D:\\PythonProject\\MainToy\\trade\\backtest_dynamic_{mode}.csv", index=False, encoding='utf-8-sig')

    print("\n" + "=" * 100)
    print("各信号最佳动态止盈 + 追踪止损组合")
    print("=" * 100)
    df_summary = pd.DataFrame(summary)
    print(df_summary.to_string(index=False))
    df_summary.to_csv(r"D:\PythonProject\MainToy\trade\backtest_dynamic_summary.csv", index=False, encoding='utf-8-sig')


if __name__ == "__main__":
    main()
