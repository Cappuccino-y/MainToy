"""
交易系统配置模块
- 所有敏感信息从环境变量读取
- 集中管理所有配置常量
"""
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# 加载 .env 文件（支持项目根目录和当前目录）
for _env_path in [
    Path(__file__).parent.parent.parent / ".env",  # D:\PythonProject\MainToy\.env
    Path(__file__).parent / ".env",                 # trade/.env
    Path.cwd() / ".env",
]:
    if _env_path.exists():
        load_dotenv(_env_path)
        break


@dataclass
class AccountConfig:
    """天勤账户配置"""
    account: str = field(default_factory=lambda: os.getenv("TQ_ACCOUNT", ""))
    password: str = field(default_factory=lambda: os.getenv("TQ_PASSWORD", ""))

    def validate(self) -> bool:
        if not self.account or not self.password:
            raise ValueError("TQ_ACCOUNT 和 TQ_PASSWORD 必须在 .env 中配置")
        return True


@dataclass
class LLMConfig:
    """LLM 客户端配置"""
    model: str = field(default_factory=lambda: os.getenv("LLM_MODEL_ID", ""))
    api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", ""))
    base_url: str = field(default_factory=lambda: os.getenv("LLM_BASE_URL", ""))


@dataclass
class DingTalkConfig:
    """钉钉通知配置"""
    webhook: str = field(default_factory=lambda: os.getenv("DINGTALK_WEBHOOK", ""))
    secret: str = field(default_factory=lambda: os.getenv("DINGTALK_SECRET", ""))


@dataclass
class TradingConfig:
    """交易策略配置"""
    # 合约相关
    symbol_prefix: str = "CFFEX.IM"
    index_name: str = "中证1000"
    contract_multiplier: int = 200
    min_price_tick: float = 0.2

    # 风控相关
    margin_rate: float = 0.15
    max_capital_usage: float = 0.8  # 最大资金使用比例
    max_risk_per_trade_pct: float = 0.02  # 单笔最大风险占账户比例
    min_confidence: float = 0.55

    # 信心→手数映射
    confidence_tiers: dict = field(default_factory=lambda: {
        (0.55, 0.65): 0.12,
        (0.65, 0.75): 0.22,
        (0.75, 0.85): 0.32,
        (0.85, 1.01): 0.42,
    })
    max_confidence_ratio: float = 0.50  # 最高信心不超过 max_lots 的 50%

    # 时间相关
    ai_decision_interval_sec: int = 900  # AI 决策间隔（15分钟）
    news_fetch_interval_sec: int = 300   # 新闻抓取间隔（5分钟）
    post_open_analysis_time: str = "09:25"
    overnight_eval_time: str = "14:55"

    # 换月相关
    rollover_days_threshold: int = 2

    # 文件路径
    position_file: str = field(default_factory=lambda: str(
        Path(__file__).parent / "position_state.pkl"
    ))
    trade_log_file: str = field(default_factory=lambda: str(
        Path(__file__).parent / "trade_log.csv"
    ))
    ai_decisions_file: str = field(default_factory=lambda: str(
        Path(__file__).parent / "ai_decisions.jsonl"
    ))

    # 应激指标阈值
    stress_level_normal: float = 2.0
    stress_level_extreme: float = 3.0

    # 交易时段（IM 股指期货）
    trading_sessions: list = field(default_factory=lambda: [
        ("09:30", "11:30"),   # 上午
        ("13:00", "15:00"),   # 下午
        ("21:00", "23:00"),   # 夜盘
    ])

    # 临近收盘分钟数
    near_close_minutes: int = 5


# 全局配置实例
account_config = AccountConfig()
llm_config = LLMConfig()
dingtalk_config = DingTalkConfig()
trading_config = TradingConfig()
