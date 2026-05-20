import os
os.environ['no_proxy'] = 'push2his.eastmoney.com,eastmoney.com,anonflow2.eastmoney.com'

# 启用补丁（必须在 import efinance 之前）
from eastmoney_patch import enable_eastmoney_patch
enable_eastmoney_patch()

import efinance as ef

print("测试获取中证1000日线数据...")
try:
    df = ef.stock.get_quote_history('中证1000', klt=101, beg='20260501', end='20260518')
    if df is not None and not df.empty:
        print(f"成功! 获取 {len(df)} 条数据")
        print(df[['日期', '开盘', '收盘', '最高', '最低', '成交量']].tail(5))
    else:
        print("失败: 未返回数据")
except Exception as e:
    print(f"失败: {type(e).__name__}: {e}")
