import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from trade_data_fetcher import IndexDataFetcher

# 用自定义 period_config 拉 60 天 5min
fetcher = IndexDataFetcher(period_config={
    "5min": {"klt": 5, "days_back": 60},
    "15min": {"klt": 15, "days_back": 60},
    "30min": {"klt": 30, "days_back": 60},
    "60min": {"klt": 60, "days_back": 90},
    "日线": {"klt": 101, "days_back": 365},
    "周线": {"klt": 102, "days_back": 365*3},
})

print('拉取多周期数据...')
df_5m = fetcher.get_kline_data('中证1000', '5min')
df_15m = fetcher.get_kline_data('中证1000', '15min')
df_30m = fetcher.get_kline_data('中证1000', '30min')
df_60m = fetcher.get_kline_data('中证1000', '60min')
df_d = fetcher.get_kline_data('中证1000', '日线')
df_w = fetcher.get_kline_data('中证1000', '周线')

print(f'5min: {len(df_5m)} 根')
print(f'15min: {len(df_15m)} 根')
print(f'30min: {len(df_30m)} 根')
print(f'60min: {len(df_60m)} 根')
print(f'日线: {len(df_d)} 根')
print(f'周线: {len(df_w)} 根')
