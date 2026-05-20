"""
IM AI 交易系统 - 主入口（重构版）

使用方式：
1. 在 .env 文件中配置：
   TQ_ACCOUNT=你的天勤账户
   TQ_PASSWORD=你的天勤密码
   LLM_MODEL_ID=模型ID
   LLM_API_KEY=API Key
   LLM_BASE_URL=Base URL
   DINGTALK_WEBHOOK=钉钉 webhook
   DINGTALK_SECRET=钉钉 secret

2. 运行：python autotrade.py
"""
import sys
import logging
import time
from datetime import datetime, timedelta, time as dt_time

# 确保项目根目录在 sys.path 中
sys.path.append(r'D:\PythonProject\MainToy')

from tqsdk import TqApi, TqAuth, TqKq

from tools import llm_client

# 导入重构后的模块
from trade.refactored import (
    account_config, llm_config, trading_config,
    TradeLogger, PositionManager, MarketDataProvider,
    RiskManager, OrderExecutor, AIDecisionEngine,
    NewsManager, RolloverManager, DingTalkNotifier,
)
from trade.trade_data_fetcher import IndexDataFetcher
from trade.jin10_news_fetcher import Jin10FlashFetcher

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class IMTradingSystem:
    """IM AI 交易系统（重构版主类）"""

    def __init__(self):
        # 验证配置
        account_config.validate()

        # 初始化天勤 API
        self.api = TqApi(TqKq(), auth=TqAuth(account_config.account, account_config.password))

        # 识别主力合约
        self.symbol = self._get_dominant_im()
        self.im_quote = self.api.get_quote(self.symbol)

        # 初始化各服务
        self.notifier = DingTalkNotifier()
        self.trade_logger = TradeLogger(trading_config.trade_log_file)
        self.position_manager = PositionManager(trading_config.position_file)

        # 市场数据
        self.market_data = MarketDataProvider(self.api)
        self.risk_manager = RiskManager(self.api, self.symbol)

        # 订单执行
        self.order_executor = OrderExecutor(
            self.api, self.symbol, self.position_manager,
            self.trade_logger, self.notifier
        )

        # 指数数据
        self.index_fetcher = IndexDataFetcher()
        self.index_name = trading_config.index_name
        self.index_price = 0.0
        self.tech_data_text = ""

        # AI 决策引擎
        ai_client = llm_client.OpenAICompatibleClient(
            model=llm_config.model,
            api_key=llm_config.api_key,
            base_url=llm_config.base_url,
        )
        self.ai_engine = AIDecisionEngine(
            ai_client=ai_client,
            index_fetcher=self.index_fetcher,
            index_name=self.index_name,
            position_manager=self.position_manager,
            market_data_provider=self.market_data,
            risk_manager=self.risk_manager,
            notifier=self.notifier,
        )

        # 新闻管理
        self.news_manager = NewsManager(Jin10FlashFetcher())

        # 换月管理
        self.rollover_manager = RolloverManager(
            self.api, self.market_data, self.position_manager,
            self.order_executor, self.notifier
        )

        # 启动时初始化
        self._update_index_price()
        self.news_manager.start()

        # 校验持仓状态
        self._validate_position_state()
        self._refresh_tech_data()
        self.risk_manager.calculate_fut_atr()

        logger.info(f"IM AI交易系统初始化完成，主力合约: {self.symbol}")

    # ---------- 初始化辅助方法 ----------

    def _get_dominant_im(self) -> str:
        """获取主力合约（委托给 MarketDataProvider）"""
        # 在 MarketDataProvider 初始化前，先临时创建一个
        temp_md = MarketDataProvider(self.api)
        return temp_md.get_dominant_im()

    def _validate_position_state(self):
        """校验本地持仓与云端是否一致"""
        consistent = self.position_manager.validate_with_cloud(self.api)
        if not consistent:
            position = self.position_manager.get_position()
            self.notifier.send(
                f"⚠️ 持仓状态已用云端数据纠正："
                f"{position.direction} {position.volume}手"
            )
            logger.info("本地状态已纠正并与云端同步")

    def _update_index_price(self):
        """更新指数价格"""
        try:
            df = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df is not None and not df.empty:
                self.index_price = df.iloc[-1]['close']
            else:
                logger.warning("无法获取中证1000指数价格，基差计算可能异常")
        except Exception as e:
            logger.error(f"更新指数价格失败: {e}")

    def _refresh_tech_data(self):
        """刷新技术数据"""
        try:
            self.tech_data_text = self.index_fetcher.generate_ai_prompt(
                index_name=self.index_name,
                periods=["5min", "15min", "30min", "60min", "日线", "周线"]
            )
            logger.info("指数技术数据刷新成功")
        except Exception as e:
            logger.error(f"刷新指数技术数据失败: {e}")

    # ---------- 过夜评估 ----------

    def _evaluate_overnight_holding(self):
        """评估是否持仓过夜"""
        position = self.position_manager.get_position()
        if position.is_empty:
            return

        # 尾盘新开仓强制保留
        now = datetime.now()
        if now.time() >= dt_time(14, 30):
            logger.info("尾盘新开仓，强制保留过夜")
            return

        self._refresh_tech_data()
        self.risk_manager.calculate_fut_atr()

        # 计算浮动盈亏
        if position.direction == 'LONG':
            unreal_pnl = ((self.im_quote.last_price - position.entry_price) *
                          position.volume * trading_config.contract_multiplier)
        else:
            unreal_pnl = ((position.entry_price - self.im_quote.last_price) *
                          position.volume * trading_config.contract_multiplier)

        sys_prompt = """你是一个期货持仓过夜风险评估专家。你的默认立场是**趋势未完，持仓应延续**，只在出现明确不利变化时才平仓。

**输出要求：**
- 纯JSON：{"action": "HOLD" | "CLOSE", "reason": "简短理由"}
- 如果决定 CLOSE，必须指出至少一条客观触发条件被满足；否则必须 HOLD。

**决策规则（按优先级）：**
1. **强制CLOSE条件**（满足任一即平仓）：
   - 重大黑天鹅事件直接冲击持仓方向
   - 止损或止盈已被触及
   - 技术结构明确反转

2. **如果以上条件均不满足，你必须 HOLD**，哪怕市场暂时小幅不利于你。
"""
        user_prompt = (
            f"请基于以下信息决定是否持仓过夜：\n\n"
            f"## 当前持仓\n"
            f"- 方向: {position.direction}\n"
            f"- 手数: {position.volume}\n"
            f"- 开仓均价: {position.entry_price:.2f}\n"
            f"- 当前价格: {self.im_quote.last_price:.2f}\n"
            f"- 浮动盈亏: {unreal_pnl:.2f} 元\n"
            f"- 止损: {position.stop_loss:.2f}\n"
            f"- 止盈: {position.take_profit:.2f}\n\n"
            f"## 市场数据\n{self.tech_data_text}\n\n"
            f"## 重要新闻\n{self.news_manager.get_all_news_text()}\n\n"
            f"注意：当前时间 {datetime.now().strftime('%H:%M:%S')}，即将收盘。请决策。"
        )

        try:
            response = self.ai_engine.ai_client.chat(messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ])
            decision = self.ai_engine.parse_decision(response)
            if decision and decision.get('action') == 'CLOSE':
                self.order_executor.close_position(
                    f"收盘前平仓（AI建议不过夜，理由：{decision.get('reason')}）"
                )
            else:
                reason = decision.get('reason', '未知') if decision else '解析失败'
                logger.info(f"AI建议持仓过夜，理由：{reason}")
        except Exception as e:
            logger.error(f"过夜评估失败: {e}，默认保留持仓")

    # ---------- 开盘后分析 ----------

    def _post_open_analysis(self):
        """开盘后持仓分析（9:25执行）"""
        position = self.position_manager.get_position()
        if position.is_empty:
            logger.info("当前空仓，跳过开盘后持仓分析")
            return

        self._update_index_price()
        self._refresh_tech_data()
        self.risk_manager.calculate_fut_atr()

        yesterday_index_close = self._get_yesterday_index_close()
        yesterday_im_close = self.im_quote.last_price

        basis_info = ""
        if yesterday_index_close is not None and yesterday_im_close > 0:
            yesterday_basis = yesterday_im_close - yesterday_index_close
            yesterday_basis_pct = (yesterday_basis / yesterday_index_close) * 100
            basis_info = (
                f"## 昨日收盘基差\n"
                f"- 昨日期货收盘: {yesterday_im_close:.2f}\n"
                f"- 昨日指数收盘: {yesterday_index_close:.2f}\n"
                f"- 昨日基差: {yesterday_basis:.2f}点 ({yesterday_basis_pct:.2f}%)\n"
            )

        sys_prompt = (
            "你是一个风险控制专家。当前为开盘后（9:25），指数已产生开盘价，但期货尚未开盘。\n"
            "用户持有IM期货隔夜仓位。请根据指数开盘价、隔夜新闻、技术面数据以及昨日收盘基差，"
            "判断是否需要调整现有持仓的止损价或止盈价。\n"
            "输出严格JSON格式：\n"
            '{"adjust_stop_loss": 数字|null, "adjust_take_profit": 数字|null, "reason": "简短理由"}\n'
            "如果无需调整，对应字段设为null。"
        )

        pos_desc = (
            f"{position.direction} {position.volume}手，"
            f"开仓均价{position.entry_price:.2f}，"
            f"当前止损{position.stop_loss:.2f}，止盈{position.take_profit:.2f}"
        )

        user_prompt = (
            f"## 指数开盘状态\n"
            f"- 中证1000指数今日开盘价：{self.index_price:.2f}\n"
            f"{basis_info}\n\n"
            f"## 当前持仓\n{pos_desc}\n\n"
            f"## 隔夜重要新闻摘要\n{self.news_manager.get_all_news_text()}\n\n"
            f"## 指数技术面数据\n{self.tech_data_text}\n\n"
            f"请判断是否需要调整止盈/止损。"
        )

        try:
            response = self.ai_engine.ai_client.chat(messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ])
            decision = self.ai_engine.parse_decision(response)
            if not decision:
                logger.warning("开盘后分析未返回有效JSON")
                return

            new_sl = decision.get('adjust_stop_loss')
            new_tp = decision.get('adjust_take_profit')
            changed = False

            if new_sl is not None and new_sl != position.stop_loss:
                self.position_manager.update_position(stop_loss=new_sl)
                logger.info(f"开盘后止损调整为 {new_sl}")
                changed = True
            if new_tp is not None and new_tp != position.take_profit:
                self.position_manager.update_position(take_profit=new_tp)
                logger.info(f"开盘后止盈调整为 {new_tp}")
                changed = True

            if changed:
                self.notifier.send(
                    f"IM开盘后调整: 止损{new_sl if new_sl else '不变'}, "
                    f"止盈{new_tp if new_tp else '不变'}, "
                    f"理由:{decision.get('reason')}"
                )
            else:
                logger.info("开盘后分析：无需调整止盈止损")
        except Exception as e:
            logger.error(f"开盘后分析失败: {e}")

    def _get_yesterday_index_close(self):
        """获取昨日指数收盘价"""
        try:
            df = self.index_fetcher.get_kline_data(self.index_name, "日线")
            if df is not None and len(df) >= 2:
                return df.iloc[-2]['close']
            else:
                logger.warning("无法获取昨日指数收盘价")
                return None
        except Exception as e:
            logger.error(f"获取昨日指数收盘价失败: {e}")
            return None

    # ---------- 主循环 ----------

    def run(self):
        """主循环"""
        logger.info("IM AI交易系统启动（重构版）...")
        self.order_executor.cancel_all_orders()

        last_decision_time = datetime.now() - timedelta(minutes=15)
        now = datetime.now()

        # 开盘后分析
        if self.market_data.is_trading_day(now):
            target = now.replace(hour=9, minute=25, second=0, microsecond=0)
            if now < target:
                wait_sec = (target - now).total_seconds()
                logger.info(f"等待 {wait_sec:.0f} 秒至 9:25 执行开盘后分析...")
                time.sleep(wait_sec)
                self._update_index_price()
                self._post_open_analysis()
            elif now.time() >= dt_time(9, 26):
                self._update_index_price()
                self._post_open_analysis()

        try:
            while True:
                # 等待行情推送
                if self.market_data.is_trading_time():
                    self.api.wait_update()
                else:
                    self.api.wait_update(deadline=time.time() + 1)

                now = datetime.now()

                # 应急模式：仅检查止损止盈
                if self.order_executor.emergency_mode:
                    self.order_executor.check_stop_profit(self.im_quote)
                    time.sleep(1)
                    continue

                # 高频检查：条件单 + 止损止盈
                self.ai_engine.check_conditional_order(
                    self.im_quote, self.order_executor, self.symbol
                )
                self.order_executor.check_stop_profit(self.im_quote)

                # 收盘前过夜评估
                if (self.market_data.is_trading_day(now) and
                        now.hour == 14 and now.minute >= 55):
                    self._evaluate_overnight_holding()
                    last_decision_time = now

                # 每 15 分钟触发 AI 决策
                if (now - last_decision_time).total_seconds() >= trading_config.ai_decision_interval_sec:
                    if self.market_data.is_near_close(now):
                        logger.info("临近收盘，跳过本次AI决策")
                        last_decision_time = now
                    elif self.market_data.is_trading_time(now):
                        last_decision_time = now
                        self._update_index_price()
                        logger.info("触发15分钟AI决策...")
                        self._refresh_tech_data()
                        self.risk_manager.calculate_fut_atr()

                        sys_prompt, user_prompt = self.ai_engine.build_decision_prompt(
                            symbol=self.symbol,
                            im_quote=self.im_quote,
                            index_price=self.index_price,
                            news_cache=self.news_manager.news_cache,
                            news_lock=self.news_manager.lock,
                            tech_data_text=self.tech_data_text,
                            ai_data=self.risk_manager.ai_data,
                        )

                        try:
                            response = self.ai_engine.ai_client.chat(messages=[
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": user_prompt},
                            ])
                            decision = self.ai_engine.parse_decision(response)
                            if decision:
                                self._save_ai_decision(decision)
                                self.ai_engine.execute_decision(
                                    decision, self.symbol, self.im_quote,
                                    self.index_price, self.order_executor
                                )
                            else:
                                logger.warning("AI返回无有效JSON")
                        except Exception as e:
                            logger.error(f"AI决策失败: {e}")
                    else:
                        last_decision_time = now

                # 换月检查
                self.symbol = self.rollover_manager.rollover_if_needed(
                    self.symbol, self.index_price
                )
                # 更新 quote 引用
                self.im_quote = self.api.get_quote(self.symbol)

        except KeyboardInterrupt:
            logger.info("收到退出信号")
        finally:
            self.stop()

    def _save_ai_decision(self, decision: dict):
        """保存 AI 决策到 jsonl 文件"""
        import json
        record = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "decision": decision,
        }
        try:
            with open(trading_config.ai_decisions_file, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, ensure_ascii=False) + '\n')
        except Exception as e:
            logger.error(f"保存 AI 决策失败: {e}")

    def stop(self):
        """安全退出"""
        self.order_executor.cancel_all_orders()
        self.news_manager.stop()
        if hasattr(self, 'api'):
            self.api.close()
        self.position_manager.save()
        self.trade_logger.close()
        logger.info("系统已安全退出")


if __name__ == "__main__":
    system = IMTradingSystem()
    system.run()
