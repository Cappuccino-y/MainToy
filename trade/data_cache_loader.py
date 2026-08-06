"""
数据缓存工具：避免反复拉数据被东财拉黑
- 缓存目录: D:\PythonProject\MainToy\trade\data_cache\
- 文件命名: {symbol}_{frequency}_{days_back}d.pkl
- 24h 内直接读缓存
"""
import os
import pickle
import time
from datetime import datetime, timedelta
import pandas as pd
import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from trade_data_fetcher import IndexDataFetcher

CACHE_DIR = r'D:\PythonProject\MainToy\trade\data_cache'
CACHE_TTL_HOURS = 24

# 缓存内的字段名 (从 IndexDataFetcher 拉取的字段)
def get_cached_data(symbol: str, frequency: str, days_back: int, force_refresh: bool = False) -> pd.DataFrame:
    """
    拉取并缓存指定 symbol/frequency/days_back 的数据。
    - 缓存命中 (TTL 24h): 直接读本地
    - 缓存未命中或过期: 重新拉取并保存
    """
    cache_key = f'{symbol}_{frequency}_{days_back}d'
    cache_file = os.path.join(CACHE_DIR, f'{cache_key}.pkl')

    # 检查缓存
    if not force_refresh and os.path.exists(cache_file):
        mtime = datetime.fromtimestamp(os.path.getmtime(cache_file))
        if datetime.now() - mtime < timedelta(hours=CACHE_TTL_HOURS):
            with open(cache_file, 'rb') as f:
                df = pickle.load(f)
            print(f'[缓存命中] {cache_key} | {len(df)} 根 | 更新于 {mtime.strftime("%Y-%m-%d %H:%M")}')
            return df

    # 拉取
    print(f'[拉取] {cache_key}...')
    fetcher = IndexDataFetcher(period_config={
        "5min": {"klt": 5, "days_back": days_back},
        "15min": {"klt": 15, "days_back": days_back},
        "30min": {"klt": 30, "days_back": days_back},
        "60min": {"klt": 60, "days_back": days_back},
        "日线": {"klt": 101, "days_back": max(days_back, 365)},
        "周线": {"klt": 102, "days_back": max(days_back*2, 365*2)},
    })
    df = fetcher.get_kline_data(symbol, frequency)

    if df is None or df.empty:
        print(f'[失败] {cache_key} 拉取为空')
        return df

    # 确保 index 是 datetime
    if not isinstance(df.index, pd.DatetimeIndex):
        if 'datetime' in df.columns:
            df['datetime'] = pd.to_datetime(df['datetime'])
            df = df.set_index('datetime')
        elif 'date' in df.columns:
            df['date'] = pd.to_datetime(df['date'])
            df = df.set_index('date')

    # 保存
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(cache_file, 'wb') as f:
        pickle.dump(df, f)
    print(f'[已缓存] {cache_key} | {len(df)} 根 | -> {cache_file}')

    # 友好地等待，避免被拉黑
    time.sleep(1)

    return df


if __name__ == '__main__':
    # 一次性拉取多个周期，缓存到本地
    print('=' * 60)
    print('初始化本地数据缓存')
    print('=' * 60)

    symbol = '中证1000'
    configs = [
        ('5min', 60),
        ('15min', 60),
        ('30min', 60),
        ('60min', 90),
        ('日线', 365),
        ('周线', 365 * 2),
    ]

    for freq, days in configs:
        get_cached_data(symbol, freq, days)

    print()
    print('=' * 60)
    print('缓存完成。下次回测直接用 data_cache_loader.py 加载')
    print('=' * 60)
