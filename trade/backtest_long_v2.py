# -*- coding: utf-8 -*-
"""
LONG 抄底 v2: 放宽触发频率
- 测试更宽松条件: RSI<40 + 量比≥1.5
- 新增价格行为信号: 长下影线 / 连续阴线后阳线 / 跌幅阈值
- 输出 Top 10 频率+胜率组合
"""
import pickle
import pandas as pd
import numpy as np
import sys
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
            except Exception as e:
                print(f"加载 {fp} 失败: {e}")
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


def aggregate_bars(df_5, period_min):
    if period_min == 5:
        return df_5.copy()
    return df_5.resample(f"{period_min}min", label='right', closed='right').agg({
        'open': 'first', 'high': 'max', 'low': 'min',
        'close': 'last', 'volume': 'sum'
    }).dropna()


def detect_divergence(prices, rsis, lookback=20):
    if len(prices) < lookback + 1:
        return False, 100.0
    recent_low = np.min(prices[-(lookback + 1):-1])
    recent_low_rsi = np.min(rsis[-(lookback + 1):-1])
    price_new_low = prices[-1] <= recent_low * 1.0001
    rsi_not_new_low = rsis[-1] > recent_low_rsi + 2.0
    return price_new_low and rsi_not_new_low, recent_low_rsi


def main():
    df_5 = load_df("5min")
    if df_5 is None:
        print("5min 数据缺失")
        return
    print(f"5min: {len(df_5)} 根 ({df_5.index[0]} ~ {df_5.index[-1]})")

    df_15 = aggregate_bars(df_5, 15)
    df_30 = aggregate_bars(df_5, 30)

    df_5['RSI14'] = calc_rsi(df_5['close'].values, 14)
    df_5['vol_ma20'] = df_5['volume'].rolling(20).mean()
    df_5['vol_ratio'] = df_5['volume'] / df_5['vol_ma20']
    df_5['prev_vol_ratio'] = df_5['volume'].shift(1) / df_5['vol_ma20']

    df_15['RSI14'] = calc_rsi(df_15['close'].values, 14)
    df_30['RSI14'] = calc_rsi(df_30['close'].values, 14)

    # 对齐
    for df_tgt, suffix in [(df_15, '15'), (df_30, '30')]:
        aligned = df_tgt[['RSI14']].reindex(df_5.index, method='ffill')
        aligned.columns = [f'RSI_{suffix}_aligned']
        df_5 = df_5.join(aligned)

    closes = df_5['close'].values
    highs = df_5['high'].values
    lows = df_5['low'].values
    opens = df_5['open'].values
    rsis_5 = df_5['RSI14'].values
    vol_ratios = df_5['vol_ratio'].values
    prev_vol_ratios = df_5['prev_vol_ratio'].values
    rsi_15 = df_5['RSI_15_aligned'].values
    rsi_30 = df_5['RSI_30_aligned'].values
    dt_idx = df_5.index

    # ========== 宽松版策略 ==========
    strategies = []

    # L3 (原版): 5m 底背离 + 量比≥2
    def s_L3(i):
        if i < 25: return False
        div, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L3(原版): 5m 底背离 + 量比≥2", s_L3))

    # L12 (放宽): 5m RSI<40 + 15m RSI<45 + 量比≥1.5
    def s_L12a(i):
        if i < 25: return False
        if rsis_5[i] >= 40: return False
        if rsi_15[i] >= 45: return False
        if vol_ratios[i] < 1.5 and prev_vol_ratios[i] < 1.5: return False
        return True
    strategies.append(("L12a: 5m RSI<40 + 15m RSI<45 + 量比≥1.5", s_L12a))

    # L12b: 5m RSI<35 + 量比≥1.5 (无 15m 过滤)
    def s_L12b(i):
        if i < 25: return False
        if rsis_5[i] >= 35: return False
        if vol_ratios[i] < 1.5 and prev_vol_ratios[i] < 1.5: return False
        return True
    strategies.append(("L12b: 5m RSI<35 + 量比≥1.5 (单周期)", s_L12b))

    # L12c: 5m RSI<40 + 量比≥2
    def s_L12c(i):
        if i < 25: return False
        if rsis_5[i] >= 40: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L12c: 5m RSI<40 + 量比≥2", s_L12c))

    # L13: 5m 长下影线 (下影>实体×2) + RSI<40 + 量比≥2
    def s_L13(i):
        if i < 25: return False
        if rsis_5[i] >= 40: return False
        # 长下影线: (low - min(open,close)) > 2 * abs(close - open)
        body_low = min(opens[i], closes[i])
        body_top = max(opens[i], closes[i])
        body = body_top - body_low
        lower_shadow = body_low - lows[i]
        if body == 0: return False
        if lower_shadow < body * 1.5: return False  # 下影/实体 ≥ 1.5
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L13: 5m 长下影线 + RSI<40 + 量比≥2", s_L13))

    # L14: 5m 连续3阴线 + RSI<40 + 量比≥2
    def s_L14(i):
        if i < 4: return False
        if rsis_5[i] >= 40: return False
        if not (closes[i - 1] < closes[i - 2] and closes[i - 2] < closes[i - 3]): return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L14: 5m 连续3阴线 + RSI<40 + 量比≥2", s_L14))

    # L15: 5m 跌幅>1% (近 5 根) + RSI<35 + 量比≥2
    def s_L15(i):
        if i < 5: return False
        if rsis_5[i] >= 35: return False
        recent_high = max(highs[i - 4:i + 1])
        drop = (closes[i] - recent_high) / recent_high * 100
        if drop > -1.0: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L15: 5m 急跌>1% + RSI<35 + 量比≥2", s_L15))

    # L16: 5m 底背离 + 15m RSI<50 (更宽松) + 量比≥1.5
    def s_L16(i):
        if i < 25: return False
        div, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div: return False
        if rsi_15[i] >= 50: return False
        if vol_ratios[i] < 1.5 and prev_vol_ratios[i] < 1.5: return False
        return True
    strategies.append(("L16: 5m 底背离 + 15m RSI<50 + 量比≥1.5", s_L16))

    # L17: 5m 底背离 + 30m RSI<45 + 量比≥1.5
    def s_L17(i):
        if i < 25: return False
        div, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div: return False
        if not np.isnan(rsi_30[i]) and rsi_30[i] >= 45: return False
        if vol_ratios[i] < 1.5 and prev_vol_ratios[i] < 1.5: return False
        return True
    strategies.append(("L17: 5m 底背离 + 30m RSI<45 + 量比≥1.5", s_L17))

    # L18: 5m 底背离 + 量比≥1.5 (最简化)
    def s_L18(i):
        if i < 25: return False
        div, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div: return False
        if vol_ratios[i] < 1.5 and prev_vol_ratios[i] < 1.5: return False
        return True
    strategies.append(("L18: 5m 底背离 + 量比≥1.5 (简化版)", s_L18))

    # L19: 5m 长下影线 + RSI<35 + 量比≥2 (更严苛形态)
    def s_L19(i):
        if i < 25: return False
        if rsis_5[i] >= 35: return False
        body_low = min(opens[i], closes[i])
        body_top = max(opens[i], closes[i])
        body = body_top - body_low
        lower_shadow = body_low - lows[i]
        if body == 0: return False
        if lower_shadow < body * 2.0: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L19: 5m 长下影×2 + RSI<35 + 量比≥2", s_L19))

    # L20: 5m 底背离 + 长下影线 + 量比≥2 (组合形态)
    def s_L20(i):
        if i < 25: return False
        div, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div: return False
        body_low = min(opens[i], closes[i])
        body_top = max(opens[i], closes[i])
        body = body_top - body_low
        lower_shadow = body_low - lows[i]
        if body == 0: return False
        if lower_shadow < body * 1.0: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L20: 5m 底背离 + 长下影 + 量比≥2", s_L20))

    # L21: 5m 跌幅>1.5% (近 8 根) + 15m RSI<45 + 量比≥3
    def s_L21(i):
        if i < 8: return False
        if rsi_15[i] >= 45: return False
        recent_high = max(highs[i - 7:i + 1])
        drop = (closes[i] - recent_high) / recent_high * 100
        if drop > -1.5: return False
        if vol_ratios[i] < 3.0: return False
        return True
    strategies.append(("L21: 5m 急跌>1.5%(8根) + 15m RSI<45 + 量比≥3", s_L21))

    # L22: 5m 底背离 (放宽 15 根对比) + 量比≥2
    def s_L22(i):
        if i < 18: return False
        div, _ = detect_divergence(lows[max(0, i - 15):i + 1], rsis_5[max(0, i - 15):i + 1], lookback=15)
        if not div: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L22: 5m 底背离(15根) + 量比≥2", s_L22))

    HOLDING_PERIODS = [6, 12, 24, 48]
    results = []

    for name, signal_fn in strategies:
        for hold_bars in HOLDING_PERIODS:
            trades = []
            last_entry_idx = -100
            for i in range(50, len(closes) - hold_bars):
                if i - last_entry_idx < 12:
                    continue
                if not signal_fn(i):
                    continue
                entry_price = closes[i]
                exit_idx = min(i + hold_bars, len(closes) - 1)
                exit_price = closes[exit_idx]
                pnl = (exit_price - entry_price) / entry_price * 100
                trades.append({
                    'entry_idx': i,
                    'entry_time': dt_idx[i],
                    'pnl_pct': pnl
                })
                last_entry_idx = i
            if not trades or len(trades) < 3:  # 至少 3 次才有意义
                continue
            pnls = [t['pnl_pct'] for t in trades]
            wins = [p for p in pnls if p > 0]
            losses = [p for p in pnls if p <= 0]
            cum_pnl = sum(pnls)
            avg_pnl = np.mean(pnls)
            win_rate = len(wins) / len(trades) * 100
            results.append({
                'strategy': name,
                'hold_bars': hold_bars,
                'hold_hours': hold_bars * 5 / 60,
                'trades': len(trades),
                'win_rate': win_rate,
                'cum_pnl_pct': cum_pnl,
                'avg_pnl_pct': avg_pnl,
                'max_win': max(pnls),
                'max_loss': min(pnls),
                'avg_win': np.mean(wins) if wins else 0,
                'avg_loss': np.mean(losses) if losses else 0,
            })

    if not results:
        print("无满足条件的结果")
        return

    df_res = pd.DataFrame(results)
    df_res = df_res.sort_values('cum_pnl_pct', ascending=False)
    print("\n" + "=" * 110)
    print("LONG 抄底 v2 放宽版 (5min K 线, 60 天, 中证1000, 至少 3 次信号)")
    print("=" * 110)
    print(df_res.head(20).to_string(index=False))

    # 按胜率排序
    print("\n" + "=" * 110)
    print("Top 10 高胜率 + 至少 5 次信号")
    print("=" * 110)
    df_filt = df_res[df_res['trades'] >= 5].sort_values('win_rate', ascending=False).head(10)
    print(df_filt.to_string(index=False))

    df_res.to_csv(r"D:\PythonProject\MainToy\trade\backtest_long_v2_results.csv", index=False, encoding='utf-8-sig')
    print(f"\n保存: D:\\PythonProject\\MainToy\\trade\\backtest_long_v2_results.csv")


if __name__ == "__main__":
    main()
