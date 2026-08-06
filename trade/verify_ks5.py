import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from trade_data_fetcher import IndexDataFetcher

fetcher = IndexDataFetcher()
bars = fetcher.get_asian_indices_5min_bars()
if bars:
    ks = bars['indices'].get('kospi', {})
    print('KOSPI prev_close:', ks.get('prev_close'))
    print('KOSPI 5min bars (latest 10):')
    if ks.get('5min_bars'):
        for bar in ks['5min_bars'][-10:]:
            print(f"  {bar.get('datetime', 'N/A')}  O={bar.get('open'):.2f}  H={bar.get('high'):.2f}  L={bar.get('low'):.2f}  C={bar.get('close'):.2f}  pct={bar.get('change_pct_from_prev_close', 0):+.2f}%")
    print()
    n225 = bars['indices'].get('nikkei225', {})
    print('N225 prev_close:', n225.get('prev_close'))
