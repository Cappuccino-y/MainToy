"""
IM 自动交易系统（重构版）

模块划分：
- config: 配置管理（环境变量）
- models: 数据模型
- logger: 交易日志
- position_manager: 持仓状态管理
- market_data: 市场数据服务
- risk_manager: 风控计算
- order_executor: 订单执行
- ai_decision: AI 决策引擎
- news_manager: 新闻管理
- rollover_manager: 换月管理
- notifier: 通知服务

主要修复：
1. 敏感信息从环境变量读取
2. 交易日历缓存（避免重复下载）
3. 主力合约识别增加 wait_update
4. 应急平仓增加最大重试次数
5. 持仓状态线程安全
6. 条件单失败时恢复
7. get_max_lots 逻辑简化
8. close_position docstring 位置修复
9. TradeLogger 使用文件句柄保持
10. notifycation 拼写修复 + logging 风格
"""

from .config import account_config, llm_config, trading_config
from .models import Position, ConditionalOrder, TradeEvent, AIData
from .logger import TradeLogger
from .position_manager import PositionManager
from .market_data import MarketDataProvider
from .risk_manager import RiskManager
from .order_executor import OrderExecutor
from .ai_decision import AIDecisionEngine
from .news_manager import NewsManager
from .rollover_manager import RolloverManager
from .notifier import DingTalkNotifier

__all__ = [
    "account_config", "llm_config", "trading_config",
    "Position", "ConditionalOrder", "TradeEvent", "AIData",
    "TradeLogger", "PositionManager", "MarketDataProvider",
    "RiskManager", "OrderExecutor", "AIDecisionEngine",
    "NewsManager", "RolloverManager", "DingTalkNotifier",
]
