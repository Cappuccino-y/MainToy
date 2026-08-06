import sys
sys.path.insert(0, r'D:\PythonProject\MainToy')
from trade_data_fetcher import IndexDataFetcher
import yfinance as yf

# 直接调 yfinance 看 prev_close
ticker = yf.Ticker('^KS11')
info = ticker.info
print('ticker.info previousClose:', info.get('previousClose'))
print('ticker.info regularMarketPreviousClose:', info.get('regularMarketPreviousClose'))
print('ticker.info previousClose (date):', info.get('previousClose'))

# daily history
daily = ticker.history(period='5d', interval='1d')
print('\nDaily history:')
print(daily[['Close']].tail(5))

# 5min data
df5 = ticker.history(period='1d', interval='5m')
if not df5.empty:
    print('\n5min bars (latest 5):')
    for idx, row in df5.tail(5).iterrows():
        print(f"  {idx}  O={row['Open']:.2f}  H={row['High']:.2f}  L={row['Low']:.2f}  C={row['Close']:.2f}")
