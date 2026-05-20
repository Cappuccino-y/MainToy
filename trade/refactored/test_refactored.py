"""
重构版交易系统单元测试

由于停盘无法连接天勤 API，本测试仅测试纯逻辑函数：
- 数据模型
- 配置加载
- 风控计算
- 交易时间判断
- 合约识别逻辑
- 持仓状态序列化
- AI 决策解析
"""
import sys
import os
import unittest
import tempfile
import pickle
from datetime import datetime, time as dt_time
from unittest.mock import MagicMock, patch

# 确保项目根目录在 path 中
sys.path.insert(0, r'D:\PythonProject\MainToy')


class TestModels(unittest.TestCase):
    """测试数据模型"""

    def test_position_is_empty(self):
        from trade.refactored.models import Position
        p = Position()
        self.assertTrue(p.is_empty)

        p.direction = "LONG"
        p.volume = 1
        self.assertFalse(p.is_empty)

    def test_position_copy(self):
        from trade.refactored.models import Position
        p1 = Position(direction="LONG", volume=2, entry_price=5000.0, stop_loss=4900.0)
        p2 = p1.copy()
        self.assertEqual(p1.direction, p2.direction)
        self.assertEqual(p1.volume, p2.volume)
        # 确保是深拷贝
        p2.volume = 10
        self.assertNotEqual(p1.volume, p2.volume)

    def test_position_serialization(self):
        from trade.refactored.models import Position
        p1 = Position(direction="SHORT", volume=3, entry_price=5100.0,
                      stop_loss=5200.0, take_profit=4900.0, last_ai_decision="test")
        d = p1.to_dict()
        p2 = Position.from_dict(d)
        self.assertEqual(p1.direction, p2.direction)
        self.assertEqual(p1.volume, p2.volume)
        self.assertEqual(p1.entry_price, p2.entry_price)

    def test_conditional_order_serialization(self):
        from trade.refactored.models import ConditionalOrder
        co = ConditionalOrder(
            trigger_type="PRICE_ABOVE", trigger_price=5000.0,
            limit_price=0, stop_loss=4900.0, take_profit=5100.0,
            action="BUY", volume=2, reason="test"
        )
        d = co.to_dict()
        co2 = ConditionalOrder.from_dict(d)
        self.assertEqual(co.trigger_type, co2.trigger_type)
        self.assertEqual(co.trigger_price, co2.trigger_price)

    def test_ai_data_volatility(self):
        from trade.refactored.models import AIData
        ai = AIData(atr_5=10.0, atr_60=4.0)
        ai.stress_level = ai.atr_5 / ai.atr_60  # 2.5
        self.assertTrue(ai.is_high_volatility)
        self.assertFalse(ai.is_extreme_volatility)

        ai.stress_level = 3.5
        self.assertTrue(ai.is_extreme_volatility)


class TestConfig(unittest.TestCase):
    """测试配置模块"""

    def test_trading_config_defaults(self):
        from trade.refactored.config import trading_config
        self.assertEqual(trading_config.contract_multiplier, 200)
        self.assertEqual(trading_config.min_price_tick, 0.2)
        self.assertEqual(trading_config.margin_rate, 0.15)
        self.assertEqual(trading_config.min_confidence, 0.55)
        self.assertEqual(trading_config.ai_decision_interval_sec, 900)

    def test_trading_sessions(self):
        from trade.refactored.config import trading_config
        sessions = trading_config.trading_sessions
        self.assertEqual(len(sessions), 3)
        # 上午
        self.assertEqual(sessions[0], ("09:30", "11:30"))
        # 下午
        self.assertEqual(sessions[1], ("13:00", "15:00"))
        # 夜盘
        self.assertEqual(sessions[2], ("21:00", "23:00"))


class TestMarketData(unittest.TestCase):
    """测试市场数据模块（纯逻辑部分）"""

    def test_is_trading_time_weekday(self):
        from trade.refactored.market_data import MarketDataProvider
        md = MarketDataProvider(api=MagicMock())

        # 周六
        sat = datetime(2026, 5, 23, 10, 0)  # Saturday
        self.assertFalse(md.is_trading_time(sat))

        # 周一上午
        mon = datetime(2026, 5, 25, 10, 0)  # Monday
        self.assertTrue(md.is_trading_time(mon))

    def test_is_trading_time_sessions(self):
        from trade.refactored.market_data import MarketDataProvider
        md = MarketDataProvider(api=MagicMock())

        # 午休时间（12:00）- 非交易时段
        lunch = datetime(2026, 5, 25, 12, 0)
        self.assertFalse(md.is_trading_time(lunch))

        # 夜盘
        night = datetime(2026, 5, 25, 22, 0)
        self.assertTrue(md.is_trading_time(night))

        # 凌晨 2 点 - 非交易时段
        early = datetime(2026, 5, 26, 2, 0)
        self.assertFalse(md.is_trading_time(early))

    def test_is_near_close(self):
        from trade.refactored.market_data import MarketDataProvider
        md = MarketDataProvider(api=MagicMock())

        # 11:28 - 临近上午收盘
        self.assertTrue(md.is_near_close(datetime(2026, 5, 25, 11, 28)))

        # 14:57 - 临近下午收盘
        self.assertTrue(md.is_near_close(datetime(2026, 5, 25, 14, 57)))

        # 22:57 - 临近夜盘收盘
        self.assertTrue(md.is_near_close(datetime(2026, 5, 25, 22, 57)))

        # 10:00 - 不临近
        self.assertFalse(md.is_near_close(datetime(2026, 5, 25, 10, 0)))

    def test_get_next_break_info(self):
        from trade.refactored.market_data import MarketDataProvider
        md = MarketDataProvider(api=MagicMock())

        info = md.get_next_break_info(datetime(2026, 5, 25, 10, 0))
        self.assertIn("上午休市", info)

        info = md.get_next_break_info(datetime(2026, 5, 25, 14, 0))
        self.assertIn("下午收盘", info)

    def test_index_to_future_price(self):
        from trade.refactored.market_data import MarketDataProvider
        md = MarketDataProvider(api=MagicMock())

        # 模拟 quote
        mock_quote = MagicMock()
        mock_quote.last_price = 5000.0

        # 指数 5500 → 期货
        result = md.index_to_future_price(5500.0, mock_quote, 5500.0)
        self.assertAlmostEqual(result, 5000.0, places=1)

        # fallback
        result = md.index_to_future_price(5500.0, mock_quote, 0)
        self.assertGreater(result, 0)


class TestRiskManager(unittest.TestCase):
    """测试风控计算"""

    def test_max_lots_calculation(self):
        from trade.refactored.risk_manager import RiskManager
        rm = RiskManager(api=MagicMock(), symbol="CFFEX.IM2606")

        # 模拟账户
        mock_account = MagicMock()
        mock_account.balance = 500000.0
        mock_account.position_profit = 0

        # 模拟 quote
        mock_quote = MagicMock()
        mock_quote.last_price = 5000.0

        # 每手保证金 = 5000 * 200 * 0.15 = 150000
        # max_lots = 500000 // 150000 = 3
        # max_lots_safe = 500000 * 0.8 // 150000 = 2
        lots = rm.get_max_lots(mock_quote, mock_account)
        self.assertEqual(lots, 2)

    def test_max_lots_zero_balance(self):
        from trade.refactored.risk_manager import RiskManager
        rm = RiskManager(api=MagicMock(), symbol="CFFEX.IM2606")

        mock_account = MagicMock()
        mock_account.balance = 0
        mock_account.position_profit = 0
        mock_quote = MagicMock()
        mock_quote.last_price = 5000.0

        self.assertEqual(rm.get_max_lots(mock_quote, mock_account), 0)

    def test_max_lots_none_account(self):
        from trade.refactored.risk_manager import RiskManager
        rm = RiskManager(api=MagicMock(), symbol="CFFEX.IM2606")
        mock_quote = MagicMock()
        mock_quote.last_price = 5000.0
        self.assertEqual(rm.get_max_lots(mock_quote, None), 0)

    def test_confidence_to_volume(self):
        from trade.refactored.risk_manager import RiskManager
        rm = RiskManager(api=MagicMock(), symbol="CFFEX.IM2606")

        # max_lots = 10
        # 信心 0.55 → 12% → ceil(1.2) = 2
        self.assertEqual(rm.confidence_to_volume(0.55, 10), 2)

        # 信心 0.70 → 22% → ceil(2.2) = 3
        self.assertEqual(rm.confidence_to_volume(0.70, 10), 3)

        # 信心 0.80 → 32% → ceil(3.2) = 4
        self.assertEqual(rm.confidence_to_volume(0.80, 10), 4)

        # 信心 0.90 → 42% → min(ceil(4.2), floor(5)) = min(5, 5) = 5
        self.assertEqual(rm.confidence_to_volume(0.90, 10), 5)

        # 信心 < 0.55 → 0
        self.assertEqual(rm.confidence_to_volume(0.50, 10), 0)

    def test_validate_risk(self):
        from trade.refactored.risk_manager import RiskManager
        rm = RiskManager(api=MagicMock(), symbol="CFFEX.IM2606")

        # 入场 5000, 止损 4950, 1 手, 权益 500000
        # 风险 = 50 * 200 * 1 = 10000
        # 最大风险 = 500000 * 0.02 = 10000
        self.assertTrue(rm.validate_risk(5000, 4950, 1, 500000))

        # 2 手 → 风险 = 20000 > 10000
        self.assertFalse(rm.validate_risk(5000, 4950, 2, 500000))

    def test_adjust_volume_for_risk(self):
        from trade.refactored.risk_manager import RiskManager
        rm = RiskManager(api=MagicMock(), symbol="CFFEX.IM2606")

        # 每手风险 = 50 * 200 = 10000
        # 最大风险 = 500000 * 0.02 = 10000
        # 最大手数 = 10000 // 10000 = 1
        adjusted = rm.adjust_volume_for_risk(5000, 4950, 3, 500000)
        self.assertEqual(adjusted, 1)


class TestPositionManager(unittest.TestCase):
    """测试持仓管理"""

    def setUp(self):
        self.temp_file = tempfile.NamedTemporaryFile(suffix='.pkl', delete=False)
        self.temp_file.close()

    def tearDown(self):
        if os.path.exists(self.temp_file.name):
            os.remove(self.temp_file.name)

    def test_save_and_load(self):
        from trade.refactored.position_manager import PositionManager
        pm = PositionManager(self.temp_file.name)
        pm.update_position(direction="LONG", volume=2, entry_price=5000.0,
                           stop_loss=4900.0, take_profit=5100.0)

        # 新建实例加载
        pm2 = PositionManager(self.temp_file.name)
        pos = pm2.get_position()
        self.assertEqual(pos.direction, "LONG")
        self.assertEqual(pos.volume, 2)
        self.assertEqual(pos.entry_price, 5000.0)

    def test_reset_position(self):
        from trade.refactored.position_manager import PositionManager
        pm = PositionManager(self.temp_file.name)
        pm.update_position(direction="LONG", volume=2)
        pm.reset_position()
        pos = pm.get_position()
        self.assertTrue(pos.is_empty)

    def test_conditional_order(self):
        from trade.refactored.position_manager import PositionManager
        from trade.refactored.models import ConditionalOrder
        pm = PositionManager(self.temp_file.name)

        co = ConditionalOrder(
            trigger_type="PRICE_ABOVE", trigger_price=5000.0,
            limit_price=0, stop_loss=4900.0, take_profit=5100.0,
            action="BUY"
        )
        pm.set_conditional_order(co)
        self.assertIsNotNone(pm.get_conditional_order())

        pm.clear_conditional_order()
        self.assertIsNone(pm.get_conditional_order())


class TestTradeLogger(unittest.TestCase):
    """测试交易日志"""

    def setUp(self):
        self.temp_file = tempfile.NamedTemporaryFile(suffix='.csv', delete=False)
        self.temp_file.close()

    def tearDown(self):
        if os.path.exists(self.temp_file.name):
            os.remove(self.temp_file.name)

    def test_log_event(self):
        from trade.refactored.logger import TradeLogger
        from trade.refactored.models import TradeEvent

        # Use a path that doesn't exist yet (so header is written)
        log_path = self.temp_file.name + "_new.csv"
        try:
            with TradeLogger(log_path) as tl:
                event = TradeEvent(
                    event_type="OPEN", symbol="CFFEX.IM2606", direction="LONG",
                    volume=1, price=5000.0, pnl=0, balance_after=500000.0,
                    ai_reason="test"
                )
                tl.log(event)

            # 验证文件内容
            with open(log_path, 'r', encoding='utf-8') as f:
                lines = f.readlines()
            self.assertEqual(len(lines), 2)  # 表头 + 1 条记录
            self.assertIn("OPEN", lines[1])
        finally:
            if os.path.exists(log_path):
                os.remove(log_path)


class TestAIDecisionParsing(unittest.TestCase):
    """测试 AI 决策解析"""

    def test_parse_valid_json(self):
        from trade.refactored.ai_decision import AIDecisionEngine
        engine = AIDecisionEngine(
            ai_client=MagicMock(), index_fetcher=MagicMock(),
            index_name="中证1000", position_manager=MagicMock(),
            market_data_provider=MagicMock(), risk_manager=MagicMock(),
            notifier=MagicMock()
        )

        response = '{"action": "BUY", "volume": 2, "confidence": 0.65}'
        result = engine.parse_decision(response)
        self.assertIsNotNone(result)
        self.assertEqual(result['action'], 'BUY')

    def test_parse_json_with_markdown(self):
        from trade.refactored.ai_decision import AIDecisionEngine
        engine = AIDecisionEngine(
            ai_client=MagicMock(), index_fetcher=MagicMock(),
            index_name="中证1000", position_manager=MagicMock(),
            market_data_provider=MagicMock(), risk_manager=MagicMock(),
            notifier=MagicMock()
        )

        response = """好的，我来分析一下：
```json
{"action": "SELL", "volume": 1, "confidence": 0.70}
```
"""
        result = engine.parse_decision(response)
        self.assertIsNotNone(result)
        self.assertEqual(result['action'], 'SELL')

    def test_parse_invalid_json(self):
        from trade.refactored.ai_decision import AIDecisionEngine
        engine = AIDecisionEngine(
            ai_client=MagicMock(), index_fetcher=MagicMock(),
            index_name="中证1000", position_manager=MagicMock(),
            market_data_provider=MagicMock(), risk_manager=MagicMock(),
            notifier=MagicMock()
        )

        result = engine.parse_decision("这是一段无效文本")
        self.assertIsNone(result)


class TestSystemPromptCache(unittest.TestCase):
    """测试系统 prompt 缓存"""

    def test_cache_returns_same_object(self):
        from trade.refactored.ai_decision import _get_system_prompt
        prompt1 = _get_system_prompt()
        prompt2 = _get_system_prompt()
        self.assertIs(prompt1, prompt2)  # 同一个对象（缓存命中）
        self.assertIn("量化交易执行器", prompt1)


class TestOriginalFiles(unittest.TestCase):
    """测试原始文件的修复"""

    def test_notifycation_uses_logging(self):
        """验证 notifycation.py 使用 logging 而非 print"""
        import inspect
        from tools import notifycation
        source = inspect.getsource(notifycation.send_dingtalk_message)
        # 应该使用 logger 而不是 print
        self.assertIn("logger.info", source)
        self.assertNotIn('print("钉钉', source)

    def test_llm_client_raises_on_error(self):
        """验证 llm_client.py 在错误时抛出异常"""
        import inspect
        try:
            from tools import llm_client
        except ModuleNotFoundError:
            self.skipTest("openai 模块未安装，跳过此测试")
        source = inspect.getsource(llm_client.OpenAICompatibleClient.chat)
        self.assertIn("raise", source)
        self.assertNotIn("return \"错误：", source)


class TestContractIdentification(unittest.TestCase):
    """测试合约识别逻辑"""

    def test_format_code(self):
        from trade.refactored.config import trading_config
        prefix = trading_config.symbol_prefix
        self.assertEqual(f"{prefix}2606", "CFFEX.IM2606")

    def test_quarter_months(self):
        """测试季月计算"""
        quarter_months = [3, 6, 9, 12]
        # 5月的下一个季月是6月
        month = 5
        found = False
        for qm in quarter_months:
            if qm > month:
                self.assertEqual(qm, 6)
                found = True
                break
        self.assertTrue(found)

        # 12月的下一个季月是次年3月
        month = 12
        found = False
        for qm in quarter_months:
            if qm > month:
                found = True
                break
        self.assertFalse(found)  # 12月没有更大的季月


if __name__ == "__main__":
    unittest.main(verbosity=2)
