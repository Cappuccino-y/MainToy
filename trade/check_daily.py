import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from trade_data_fetcher import IndexDataFetcher
fetcher = IndexDataFetcher()
df_d = fetcher.get_kline_data('中证1000', '日线')
print(f'日线: {len(df_d)} 根')
print(df_d[['date','open','close','high','low','volume']].tail(15))
print()
print('总字段:', df_d.columns.tolist())
