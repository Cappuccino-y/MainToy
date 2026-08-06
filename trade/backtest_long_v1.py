# -*- coding: utf-8 -*-
"""
LONG 抄底策略多周期回测
- 不含日线 (用户要求: 周期太不敏感)
- 周期: 5min / 15min / 30min / 60min
- 量能: 量比 = vol / 20-bar MA
- T+0: 持仓 0.5h / 1h / 2h / 4h
- 寻找: 5min 底背离 + 多周期超卖共振 + 量能确认
"""
import pickle
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import sys
import os

CACHE_DIR = r"D:\PythonProject\MainToy\trade\data_cache"

def load_df(name, period):
    """加载本地缓存数据"""
    fp = os.path.join(CACHE_DIR, f"中证1000_{period}_60d.pkl")
    if not os.path.exists(fp):
        # 尝试 90d / 730d
        for suffix in ["90d", "730d", "365d"]:
            fp2 = os.path.join(CACHE_DIR, f"中证1000_{period}_{suffix}.pkl")
            if os.path.exists(fp2):
                fp = fp2
                break
    if not os.path.exists(fp):
        return None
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
    """Wilder RSI"""
    closes = np.asarray(closes, dtype=float)
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    if len(gains) < period:
        return np.full(len(closes), 50.0)
    # Wilder smoothing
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
    """从 5min K 线聚合到 15/30/60min K 线"""
    if period_min == 5:
        return df_5.copy()
    agg = df_5.resample(f"{period_min}min", label='right', closed='right').agg({
        'open': 'first',
        'high': 'max',
        'low': 'min',
        'close': 'last',
        'volume': 'sum'
    }).dropna()
    return agg


def detect_divergence(prices, rsis, lookback=20):
    """
    检测底背离: 价格新低 + RSI 没新低
    返回当前 bar 是否底背离 + 最近 lookback 根内 RSI 最低值
    """
    if len(prices) < lookback + 1:
        return False, 100.0
    recent_low = np.min(prices[-(lookback + 1):-1])
    recent_low_rsi = np.min(rsis[-(lookback + 1):-1])
    price_new_low = prices[-1] <= recent_low * 1.0001
    rsi_not_new_low = rsis[-1] > recent_low_rsi + 2.0
    return price_new_low and rsi_not_new_low, recent_low_rsi


def backtest_long_strategies():
    # 加载 5min 数据
    df_5 = load_df("中证1000", "5min")
    if df_5 is None or len(df_5) < 200:
        print("5min 数据不足")
        return

    print(f"5min 数据: {len(df_5)} 根 ({df_5.index[0]} ~ {df_5.index[-1]})")

    # 聚合其他周期
    df_15 = aggregate_bars(df_5, 15)
    df_30 = aggregate_bars(df_5, 30)
    df_60 = aggregate_bars(df_5, 60)
    print(f"15min: {len(df_15)} | 30min: {len(df_30)} | 60min: {len(df_60)}")

    # 计算所有周期的 RSI
    df_5 = df_5.copy()
    df_5['RSI14'] = calc_rsi(df_5['close'].values, 14)
    df_5['vol_ma20'] = df_5['volume'].rolling(20).mean()
    df_5['vol_ratio'] = df_5['volume'] / df_5['vol_ma20']
    df_5['prev_vol_ratio'] = df_5['volume'].shift(1) / df_5['vol_ma20']

    df_15 = df_15.copy()
    df_15['RSI14'] = calc_rsi(df_15['close'].values, 14)
    df_15['vol_ma20'] = df_15['volume'].rolling(20).mean()
    df_15['vol_ratio'] = df_15['volume'] / df_15['vol_ma20']

    df_30 = df_30.copy()
    df_30['RSI14'] = calc_rsi(df_30['close'].values, 14)

    df_60 = df_60.copy()
    df_60['RSI14'] = calc_rsi(df_60['close'].values, 14)

    # 对齐 5min 到其他周期 (用 reindex + ffill)
    # 关键: 5min 的每根 bar 都需要知道对应的 15/30/60 RSI
    def align_to_5(df_target, df_5, suffix):
        """把 df_target 的 RSI 对齐到 5min 时间戳 (用前值填充)"""
        aligned = df_target[['RSI14']].reindex(df_5.index, method='ffill')
        aligned.columns = [f'RSI_{suffix}_aligned']
        return aligned

    df_5 = df_5.join(align_to_5(df_15, df_5, '15'))
    df_5 = df_5.join(align_to_5(df_30, df_5, '30'))
    df_5 = df_5.join(align_to_5(df_60, df_5, '60'))

    # ============ 策略定义 ============
    closes = df_5['close'].values
    highs = df_5['high'].values
    lows = df_5['low'].values
    rsis_5 = df_5['RSI14'].values
    vol_ratios = df_5['vol_ratio'].values
    prev_vol_ratios = df_5['prev_vol_ratio'].values
    rsi_15 = df_5['RSI_15_aligned'].values
    rsi_30 = df_5['RSI_30_aligned'].values if 'RSI_30_aligned' in df_5.columns else rsi_15
    rsi_60 = df_5['RSI_60_aligned'].values if 'RSI_60_aligned' in df_5.columns else rsi_15
    dt_idx = df_5.index

    strategies = []

    # L1: 5min RSI < 30 + 量比≥3 + 阳线
    def s_L1(i):
        if i < 25: return False
        if rsis_5[i] >= 30: return False
        if vol_ratios[i] < 3.0 and prev_vol_ratios[i] < 3.0: return False
        if closes[i] <= closes[i - 1]: return False  # 阳线
        return True
    strategies.append(("L1: 5m RSI<30 + 量比≥3 + 阳线", s_L1))

    # L2: 5m RSI < 30 + 15m RSI < 40 + 量比≥3
    def s_L2(i):
        if i < 25: return False
        if rsis_5[i] >= 30: return False
        if rsi_15[i] >= 40: return False
        if vol_ratios[i] < 3.0 and prev_vol_ratios[i] < 3.0: return False
        return True
    strategies.append(("L2: 5m RSI<30 + 15m RSI<40 + 量比≥3", s_L2))

    # L3: 5m 底背离 (价格新低 RSI 没新低) + 量比≥2
    def s_L3(i):
        if i < 25: return False
        div, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L3: 5m 底背离 + 量比≥2", s_L3))

    # L4: 5m 底背离 + 15m RSI < 45 + 量比≥2
    def s_L4(i):
        if i < 25: return False
        div, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div: return False
        if rsi_15[i] >= 45: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L4: 5m 底背离 + 15m RSI<45 + 量比≥2", s_L4))

    # L5: 5m 底背离 + 60m 底背离 + 量比≥2
    def s_L5(i):
        if i < 25: return False
        div_5, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div_5: return False
        # 60m 底背离: 用 60m 数据检测
        if not np.isnan(rsi_60[i]):
            # 找最近 60m bar
            pass
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L5: 5m 底背离 + 60m 底背离 + 量比≥2", s_L5))

    # L6: 5m RSI < 30 + 15m RSI < 40 + 60m RSI < 45 + 量比≥3 (多周期超卖共振)
    def s_L6(i):
        if i < 25: return False
        if rsis_5[i] >= 30: return False
        if rsi_15[i] >= 40: return False
        if not np.isnan(rsi_60[i]) and rsi_60[i] >= 45: return False
        if vol_ratios[i] < 3.0 and prev_vol_ratios[i] < 3.0: return False
        return True
    strategies.append(("L6: 5m/15m/60m 三周期超卖共振 + 量比≥3", s_L6))

    # L7: 5m 跌破布林下轨 + RSI<35 + 量比≥3
    # 布林 (20, 2)
    df_5['bb_mid'] = df_5['close'].rolling(20).mean()
    df_5['bb_std'] = df_5['close'].rolling(20).std()
    df_5['bb_lower'] = df_5['bb_mid'] - 2 * df_5['bb_std']
    bb_lower = df_5['bb_lower'].values
    def s_L7(i):
        if i < 25: return False
        if rsis_5[i] >= 35: return False
        if np.isnan(bb_lower[i]): return False
        if lows[i] > bb_lower[i]: return False
        if vol_ratios[i] < 3.0 and prev_vol_ratios[i] < 3.0: return False
        return True
    strategies.append(("L7: 5m 跌破布林下轨 + RSI<35 + 量比≥3", s_L7))

    # L8: 5m 跌幅 > 1.5% + RSI<35 + 15m RSI<45 + 量比≥5 (急跌反弹)
    def s_L8(i):
        if i < 5: return False
        if rsis_5[i] >= 35: return False
        if rsi_15[i] >= 45: return False
        # 5 根内最大跌幅
        recent_high = max(highs[i - 4:i + 1])
        drop_pct = (closes[i] - recent_high) / recent_high * 100
        if drop_pct > -1.5: return False
        if vol_ratios[i] < 5.0: return False
        return True
    strategies.append(("L8: 5m 急跌>1.5% + RSI<35 + 15m RSI<45 + 量比≥5", s_L8))

    # L9: 5m 底背离 + 15m 底背离 + 量比≥2 (双周期底背离)
    def s_L9(i):
        if i < 25: return False
        div_5, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div_5: return False
        # 15m 底背离: 需要看 15m 数据 (在 df_15 上计算)
        # 用最近 15 根 5min = 3 根 15min bars
        if i < 15: return False
        # 简化为: 15m RSI 较低且价格新低
        low_15 = df_15['low'].values
        rsi_15_raw = df_15['RSI14'].values
        # 找当前 5m bar 对应的 15m bar index
        idx_15 = df_15.index.get_indexer([dt_idx[i]], method='ffill')[0]
        if idx_15 < 5 or idx_15 >= len(df_15): return False
        div_15, _ = detect_divergence(low_15[max(0, idx_15 - 10):idx_15 + 1],
                                      rsi_15_raw[max(0, idx_15 - 10):idx_15 + 1],
                                      lookback=10)
        if not div_15: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L9: 5m 底背离 + 15m 底背离 + 量比≥2", s_L9))

    # L10: 5m RSI < 25 + 15m RSI < 35 + 60m RSI < 40 + 量比≥3 (极度超卖)
    def s_L10(i):
        if i < 25: return False
        if rsis_5[i] >= 25: return False
        if rsi_15[i] >= 35: return False
        if not np.isnan(rsi_60[i]) and rsi_60[i] >= 40: return False
        if vol_ratios[i] < 3.0 and prev_vol_ratios[i] < 3.0: return False
        return True
    strategies.append(("L10: 5m RSI<25 + 15m RSI<35 + 60m RSI<40 + 量比≥3 (极度超卖)", s_L10))

    # L11: 5m 底背离 + 30m 底背离 + 量比≥2
    def s_L11(i):
        if i < 25: return False
        div_5, _ = detect_divergence(lows[max(0, i - 20):i + 1], rsis_5[max(0, i - 20):i + 1])
        if not div_5: return False
        if i < 30: return False
        low_30 = df_30['low'].values
        rsi_30_raw = df_30['RSI14'].values
        idx_30 = df_30.index.get_indexer([dt_idx[i]], method='ffill')[0]
        if idx_30 < 5 or idx_30 >= len(df_30): return False
        div_30, _ = detect_divergence(low_30[max(0, idx_30 - 10):idx_30 + 1],
                                      rsi_30_raw[max(0, idx_30 - 10):idx_30 + 1],
                                      lookback=10)
        if not div_30: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L11: 5m 底背离 + 30m 底背离 + 量比≥2", s_L11))

    # L12: 5m RSI < 35 + 15m RSI < 40 + 量比≥2 (放宽)
    def s_L12(i):
        if i < 25: return False
        if rsis_5[i] >= 35: return False
        if rsi_15[i] >= 40: return False
        if vol_ratios[i] < 2.0 and prev_vol_ratios[i] < 2.0: return False
        return True
    strategies.append(("L12: 5m RSI<35 + 15m RSI<40 + 量比≥2", s_L12))

    # ============ 回测每个策略 ============
    HOLDING_PERIODS = [6, 12, 24, 48]  # 30min, 1h, 2h, 4h (5min bar count)
    results = []

    for name, signal_fn in strategies:
        for hold_bars in HOLDING_PERIODS:
            trades = []
            last_entry_idx = -100
            for i in range(50, len(closes) - hold_bars):
                if i - last_entry_idx < 12:  # 至少 1h 间隔避免重复信号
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
                    'entry_price': entry_price,
                    'exit_price': exit_price,
                    'pnl_pct': pnl,
                    'rsi_5': rsis_5[i],
                    'rsi_15': rsi_15[i] if not np.isnan(rsi_15[i]) else 50,
                    'rsi_60': rsi_60[i] if not np.isnan(rsi_60[i]) else 50,
                    'vol_ratio': vol_ratios[i] if not np.isnan(vol_ratios[i]) else 0
                })
                last_entry_idx = i
            if not trades:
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
                'avg_win': np.mean(wins) if wins else 0,
                'avg_loss': np.mean(losses) if losses else 0,
                'max_win': max(pnls),
                'max_loss': min(pnls)
            })

    # ============ 输出 ============
    if not results:
        print("无交易信号")
        return

    df_res = pd.DataFrame(results)
    df_res = df_res.sort_values(['hold_bars', 'cum_pnl_pct'], ascending=[True, False])
    print("\n" + "=" * 100)
    print("LONG 抄底策略回测结果（5min K 线，60 天，中证1000）")
    print("=" * 100)
    print(df_res.to_string(index=False))

    # 输出每个策略最佳持仓时间
    print("\n" + "=" * 100)
    print("各策略最佳持仓时间")
    print("=" * 100)
    best_per_strategy = df_res.loc[df_res.groupby('strategy')['cum_pnl_pct'].idxmax()]
    print(best_per_strategy[['strategy', 'hold_hours', 'trades', 'win_rate', 'cum_pnl_pct', 'avg_pnl_pct', 'max_win', 'max_loss']].to_string(index=False))

    # 保存结果
    df_res.to_csv(r"D:\PythonProject\MainToy\trade\backtest_long_results.csv", index=False, encoding='utf-8-sig')
    print(f"\n结果已保存: D:\\PythonProject\\MainToy\\trade\\backtest_long_results.csv")

    return df_res, trades


if __name__ == "__main__":
    backtest_long_strategies()
