"""
数据模型模块
- Position: 持仓状态
- ConditionalOrder: 条件单
- TradeEvent: 交易日志事件
- AIData: ATR 和应激指标
"""
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional, Literal
import copy

DirectionType = Optional[Literal["LONG", "SHORT"]]
ActionType = Literal["BUY", "SELL", "WAIT"]


@dataclass
class Position:
    """持仓状态（线程安全拷贝）"""
    direction: DirectionType = None
    volume: int = 0
    entry_price: float = 0.0
    stop_loss: float = 0.0
    take_profit: float = 0.0
    last_ai_decision: str = ""

    @property
    def is_empty(self) -> bool:
        return self.direction is None or self.volume == 0

    def copy(self) -> "Position":
        """返回深拷贝，用于线程安全读取"""
        return copy.deepcopy(self)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Position":
        return cls(
            direction=data.get("direction"),
            volume=data.get("volume", 0),
            entry_price=data.get("entry_price", 0.0),
            stop_loss=data.get("stop_loss", 0.0),
            take_profit=data.get("take_profit", 0.0),
            last_ai_decision=data.get("last_ai_decision", ""),
        )


@dataclass
class ConditionalOrder:
    """条件单"""
    trigger_type: str  # "PRICE_ABOVE" | "PRICE_BELOW"
    trigger_price: float
    limit_price: float
    stop_loss: float
    take_profit: float
    action: ActionType  # "BUY" | "SELL"
    volume: int = 1
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ConditionalOrder":
        return cls(
            trigger_type=data.get("trigger_type", "PRICE_ABOVE"),
            trigger_price=data.get("trigger_price", 0),
            limit_price=data.get("limit_price", 0),
            stop_loss=data.get("stop_loss", 0),
            take_profit=data.get("take_profit", 0),
            action=data.get("action", "BUY"),
            volume=data.get("volume", 1),
            reason=data.get("reason", ""),
        )


@dataclass
class TradeEvent:
    """交易日志事件"""
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    event_type: str = ""       # OPEN, CLOSE, ADD, ADJUST_STOP, ADJUST_PROFIT, FAILED
    symbol: str = ""
    direction: str = ""
    volume: int = 0
    price: float = 0.0
    pnl: float = 0.0
    balance_after: float = 0.0
    ai_reason: str = ""

    def to_row(self) -> list:
        return [
            self.timestamp, self.event_type, self.symbol, self.direction,
            self.volume, f"{self.price:.2f}", f"{self.pnl:.2f}",
            f"{self.balance_after:.2f}", self.ai_reason,
        ]


@dataclass
class AIData:
    """ATR 和应激指标"""
    atr_5: float = 0.0
    atr_15: float = 0.0
    atr_60: float = 0.0
    stress_level: float = 1.0

    @property
    def is_high_volatility(self) -> bool:
        return self.stress_level >= 2.0

    @property
    def is_extreme_volatility(self) -> bool:
        return self.stress_level >= 3.0
