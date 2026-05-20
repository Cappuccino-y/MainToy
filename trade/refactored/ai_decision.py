"""
AI 决策模块
- 构建 AI 决策 prompt
- 解析 AI 返回的 JSON
- 执行 AI 决策（开仓、加仓、条件单、调整止损止盈）
"""
import json
import logging
import math
import re
from datetime import datetime, time as dt_time
from typing import Optional, Dict, Tuple

from .models import Position, ConditionalOrder, TradeEvent
from .config import trading_config, account_config

logger = logging.getLogger(__name__)

# 缓存系统 prompt（不变部分）
_SYSTEM_PROMPT_CACHE: Optional[str] = None


def _get_system_prompt() -> str:
    """获取系统 prompt（带缓存）"""
    global _SYSTEM_PROMPT_CACHE
    if _SYSTEM_PROMPT_CACHE is not None:
        return _SYSTEM_PROMPT_CACHE

    system_prompt = """你是一个专注于中证1000指数期货(IM)的量化交易执行器。你的核心使命是**在市场混沌中捕捉具有正向期望的交易机会**，而非追求完美信号。请根据提供的市场数据，输出一个**严格JSON格式**的交易决策指令。

**输出要求：**
- 必须输出纯JSON，不要包含任何额外文字或注释。
- JSON结构如下：
{
  "action": "BUY" | "SELL" | "WAIT",
  "volume": 2,
  "conditional_entry": {
    "trigger_type": "PRICE_ABOVE",
    "trigger_price": 数字,
    "limit_price": 数字,
    "stop_loss": 数字,
    "take_profit": 数字
  },
  "stop_loss": 数字,
  "take_profit": 数字,
  "confidence": 0.0-1.0,
  "adjust_existing": {
    "new_stop_loss": 数字|null,
    "new_take_profit": 数字|null
  },
  "reason": "简短决策逻辑"
}

## 📈 波动率风控框架（基于 ATR）
你的止损止盈必须围绕"真实波动幅度(ATR)"构建。系统已提供当前15分钟、60分钟及5分钟ATR值，以及 **Stress Level = 5minATR / 60minATR**。

### 1. 初始止损距离
- **平静期（Stress < 1.2）**：止损 = 1.5～2.0 倍 15minATR
- **正常期（1.2 ≤ Stress < 2.0）**：止损 = 1.5～2.5 倍 15minATR
- **高波动期（Stress ≥ 2.0）**：止损 = 2.0～3.0 倍 15minATR，同时降低仓位

止损价必须落在最近技术结构外侧至少3个最小变动价位。

### 2. 止盈设置
- 默认盈亏比 ≥ 1.5:1
- 趋势强烈信号允许 2:1

### 3. 移动止损
- 有利方向移动超过 1.5 倍 15minATR 后可上移至成本价
- 后续移动止损距离至少 1.0～1.5 倍 15minATR

## ⚠️ 市场应激模式
- **Stress < 2.0**：正常交易
- **Stress ≥ 2.0**：暂停新开仓，已有持仓止损收紧至 1.0～1.5 倍 5minATR
- **Stress ≥ 3.0**：建议减仓 50%，不得开新仓

## 🔄 核心决策哲学
- 只有以下情形才输出 WAIT：
  1. 多空信号剧烈冲突
  2. 极端无序横盘（振幅<0.3%且持续>30分钟）
  3. 距休市不足5分钟且无持仓
- 只要某方向证据更多，必须采取行动

## 📊 信号信心评分
基础分 0.5，加分项上限 +0.3，减分项：
- 技术面：均线同向排列 +0.1，突破30分钟高低 +0.1，MACD金叉/死叉 +0.1
- 基差：深度贴水+筑底（做多）+0.1，大幅升水+顶部（做空）+0.1
- 消息面：明确利好/利空 +0.1
- 黑天鹅无序波动 -0.2

## 仓位计算
- **信心 0.55~0.65**：max(1, ceil(max_lots × 12%))
- **信心 0.65~0.75**：max(1, ceil(max_lots × 22%))
- **信心 0.75~0.85**：max(1, ceil(max_lots × 32%))
- **信心 ≥ 0.85**：max(1, min(ceil(max_lots × 42%), floor(max_lots × 50%)))
- 止损约束：(入场-止损) × 200 × 手数 ≤ 账户权益 2%

## 🧭 数据说明
- 技术面数据基于**中证1000指数**点位
- 持仓信息（开仓均价、止损、止盈）是**IM 期货价格**
- 你在 stop_loss、take_profit、adjust_existing、conditional_entry 中填写的价格，
  必须是**中证1000指数点位**，系统会自动转换。

## 📈 条件单规则
- 识别到30分钟内可能触及的关键价位就应设置
- 窄幅震荡时必须选择一个方向设置条件单
- trigger_price 与现价距离可低至 0.15%
- limit_price 建议填 0 或使用对手价

## 📉 基差与到期日
- 深度贴水（>1.5%）是潜在做多机会
- 大幅升水（>0.5%）是潜在做空机会
- 距到期 < 3 天避免开新仓

## 🔧 adjust_existing
- 仅当已有持仓时才可填写
- 所有调整必须在 reason 中简述依据
"""
    _SYSTEM_PROMPT_CACHE = system_prompt
    return system_prompt


class AIDecisionEngine:
    """AI 决策引擎"""

    def __init__(self, ai_client, index_fetcher, index_name: str,
                 position_manager, market_data_provider, risk_manager, notifier):
        self.ai_client = ai_client
        self.index_fetcher = index_fetcher
        self.index_name = index_name
        self.position_manager = position_manager
        self.market_data = market_data_provider
        self.risk_manager = risk_manager
        self.notifier = notifier

    def build_decision_prompt(self, symbol: str, im_quote, index_price: float,
                              news_cache, news_lock, tech_data_text: str,
                              ai_data) -> Tuple[str, str]:
        """构建 AI 决策 prompt"""
        system_prompt = _get_system_prompt()

        # 新闻
        with news_lock:
            news_text = "\n".join([
                f"- {item.get('time', '未知时间')}: "
                f"{item.get('data', {}).get('content', '无内容')}"
                for item in news_cache
            ]) if news_cache else "（无重要快讯）"

        # 基差
        basis_info = self.market_data.get_basis_info(symbol, index_price, im_quote)
        basis_text = (
            f"## 基差与合约状态\n"
            f"- 中证1000指数: {basis_info['index_price']:.2f}\n"
            f"- IM主力({symbol}): {basis_info['im_price']:.2f}\n"
            f"- 基差: {basis_info['basis']:.2f}点 ({basis_info['basis_pct']:.2f}%)\n"
            f"- 状态: {'贴水' if basis_info['basis'] < 0 else '升水'}\n"
            f"- 距到期: {basis_info['days_to_expiry']}天\n"
        )

        # 账户资金
        account = self.market_data.api.get_account()
        balance = account.balance + account.position_profit if account else 0
        max_lots = self.risk_manager.get_max_lots(im_quote, account)
        margin_per_lot = (im_quote.last_price * trading_config.contract_multiplier *
                          trading_config.margin_rate) if im_quote.last_price > 0 else 0
        fund_text = (
            f"## 账户资金与仓位限制\n"
            f"- 动态权益: {balance:.2f} 元\n"
            f"- 每手保证金约: {margin_per_lot:.2f} 元\n"
            f"- 最大可开手数（80%资金）: {max_lots} 手\n"
        )

        # 持仓
        position = self.position_manager.get_position()
        pos_text = (
            f"## 当前持仓（⚠️ 以下价格均为 IM 期货价格，非指数点位）\n"
            f"- 方向: {position.direction or '空仓'}\n"
            f"- 手数: {position.volume}\n"
            f"- 开仓均价（期货）: {position.entry_price:.2f}\n"
            f"- 当前止损（期货）: {position.stop_loss:.2f}\n"
            f"- 当前止盈（期货）: {position.take_profit:.2f}\n"
        )

        tech_text = tech_data_text if tech_data_text else "技术数据获取中..."

        # 交易时段信息
        now = datetime.now()
        next_break = self.market_data.get_next_break_info(now)
        current_time_str = now.strftime('%Y-%m-%d %H:%M:%S')

        user_prompt = (
            f"请基于以下数据，输出JSON交易指令。\n\n"
            f"{news_text}\n"
            f"{basis_text}\n"
            f"{fund_text}\n"
            f"{pos_text}\n"
            f"{tech_text}\n\n"
            f"## 波动率环境\n"
            f"- 15分钟ATR: {ai_data.atr_15:.2f} 点\n"
            f"- 60分钟ATR: {ai_data.atr_60:.2f} 点\n"
            f"- 5分钟ATR: {ai_data.atr_5:.2f} 点\n"
            f"- 当前 Stress Level: {ai_data.stress_level:.2f}\n\n"
            f"注意：当前时间 {current_time_str}\n"
            f"交易时段信息：{next_break}\n"
        )

        return system_prompt, user_prompt

    def parse_decision(self, response: str) -> Optional[dict]:
        """解析 AI 返回的 JSON"""
        json_match = re.search(r'\{.*\}', response, re.DOTALL)
        if not json_match:
            logger.warning("AI返回无有效JSON")
            return None
        try:
            return json.loads(json_match.group())
        except json.JSONDecodeError as e:
            logger.error(f"JSON解析失败: {e}")
            return None

    def execute_decision(self, decision: dict, symbol: str, im_quote,
                         index_price: float, order_executor):
        """
        执行 AI 决策
        修复：手数校验与 prompt 对齐，条件单失败时恢复
        """
        # 转换辅助函数
        def conv(p):
            if p is None or p <= 0:
                return p
            return self.market_data.index_to_future_price(p, im_quote, index_price)

        position = self.position_manager.get_position()

        # 1. 处理已有持仓的止损止盈调整
        adjust = decision.get('adjust_existing')
        if adjust and position.direction:
            changed = False
            new_sl = conv(adjust.get('new_stop_loss'))
            new_tp = conv(adjust.get('new_take_profit'))
            reason = decision.get('reason', '')

            if new_sl is not None:
                self.position_manager.update_position(stop_loss=new_sl)
                self._log_event("ADJUST_STOP", symbol, position.direction,
                                position.volume, new_sl, reason)
                logger.info(f"止损更新为 {new_sl}")
                changed = True
            if new_tp is not None:
                self.position_manager.update_position(take_profit=new_tp)
                self._log_event("ADJUST_PROFIT", symbol, position.direction,
                                position.volume, new_tp, reason)
                logger.info(f"止盈更新为 {new_tp}")
                changed = True
            if changed:
                self.notifier.send(
                    f"⚙️ 日间调整: 止损{new_sl if new_sl else '不变'}, "
                    f"止盈{new_tp if new_tp else '不变'}, 理由:{reason}"
                )

        # 2. 条件单处理
        cond = decision.get('conditional_entry')
        action = decision.get('action', 'WAIT')
        confidence = decision.get('confidence', 0)

        action_dir = 'LONG' if action == 'BUY' else ('SHORT' if action == 'SELL' else None)

        if cond and action != 'WAIT' and confidence >= trading_config.min_confidence:
            cond_order = ConditionalOrder(
                trigger_type=cond.get('trigger_type', 'PRICE_ABOVE'),
                trigger_price=conv(cond.get('trigger_price', 0)),
                limit_price=conv(cond.get('limit_price', 0)),
                stop_loss=conv(cond.get('stop_loss', 0)),
                take_profit=conv(cond.get('take_profit', 0)),
                action=action,
                volume=cond.get('volume', 1),
                reason=decision.get('reason', ''),
            )
            self.position_manager.set_conditional_order(cond_order)
            logger.info(f"更新条件单(已转期货价): {cond_order.trigger_type} {cond_order.trigger_price}")
            self.notifier.send(
                f"📌 新条件单: {action} {cond_order.volume}手, "
                f"触发方式:{cond_order.trigger_type}@{cond_order.trigger_price:.2f}, "
                f"止损:{cond_order.stop_loss:.2f}, 止盈:{cond_order.take_profit:.2f}"
            )
            return

        if cond is None and self.position_manager.get_conditional_order() is not None:
            logger.info("AI未提供新条件单，清除旧条件单")
            self.notifier.send("📌 条件单已清除（AI未提供新条件单）")
            self.position_manager.clear_conditional_order()

        # 3. 即时入场
        if action == 'WAIT' or confidence < trading_config.min_confidence:
            return

        max_lots = self.risk_manager.get_max_lots(im_quote, self.market_data.api.get_account())
        volume = decision.get('volume', 1)

        # 计算系统期望手数
        expected_volume = self.risk_manager.confidence_to_volume(confidence, max_lots)

        if volume > max_lots:
            volume = max_lots
            logger.warning(f"AI请求手数超过最大，调整为{max_lots}")

        if expected_volume > 0 and volume < expected_volume:
            logger.warning(f"AI 输出手数({volume})低于系统期望({expected_volume})，但仍以 AI 为准")
            self.notifier.send(
                f"⚠️ AI 手数保守：信心{confidence}，max_lots={max_lots}，"
                f"AI 给出{volume}手，系统期望{expected_volume}手"
            )

        # 4. 同向加仓
        if position.direction and action_dir and position.direction == action_dir:
            self._add_position(action, action_dir, volume, max_lots,
                               decision, im_quote, conv, symbol, order_executor)
            return

        # 5. 反向持仓先平仓
        if position.direction and action_dir and position.direction != action_dir:
            logger.warning("存在反向持仓，先平仓再开新仓")
            order_executor.close_position("反向开仓前平仓")

        # 6. 开新仓
        if not self.position_manager.get_position().direction:
            self._open_new_position(action, volume, decision, im_quote,
                                    conv, symbol, order_executor, max_lots)

    def _add_position(self, action, action_dir, volume, max_lots,
                      decision, im_quote, conv, symbol, order_executor):
        """同向加仓"""
        position = self.position_manager.get_position()
        available_lots = max_lots - position.volume
        if available_lots <= 0:
            logger.warning("资金不足以加仓")
            self.notifier.send("⚠️ 加仓信号出现，但资金不足无法加仓")
            return

        if volume > available_lots:
            volume = available_lots
            logger.warning(f"加仓手数调整为最大可加: {available_lots}")

        limit_price = conv(decision.get('limit_price', 0))
        if limit_price <= 0:
            if action == 'BUY':
                limit_price = im_quote.ask_price1 if im_quote.ask_price1 > 0 else im_quote.last_price
            else:
                limit_price = im_quote.bid_price1 if im_quote.bid_price1 > 0 else im_quote.last_price

        avg_price = order_executor.execute_order_safe(
            symbol=symbol, direction='BUY' if action == 'BUY' else 'SELL',
            offset='OPEN', volume=volume, limit_price=limit_price
        )

        if avg_price is not None:
            new_vol = position.volume + volume
            new_avg = (position.entry_price * position.volume + avg_price * volume) / new_vol
            self.position_manager.update_position(volume=new_vol, entry_price=new_avg,
                                                  last_ai_decision=decision.get('reason', ''))
            account = self.market_data.api.get_account()
            balance = account.balance + account.position_profit if account else 0
            self._log_event("ADD", symbol, action_dir, volume, avg_price,
                            balance_after=balance, ai_reason=decision.get('reason', ''))
            self.notifier.send(
                f"IM同向加仓: {action_dir} {volume}手 @ {avg_price:.2f}, "
                f"总持仓{new_vol}手, 均价{new_avg:.2f}"
            )

            # 加仓后应用 adjust_existing
            adjust = decision.get('adjust_existing')
            if adjust:
                new_sl = conv(adjust.get('new_stop_loss'))
                new_tp = conv(adjust.get('new_take_profit'))
                if new_sl is not None or new_tp is not None:
                    updates = {}
                    if new_sl is not None:
                        updates['stop_loss'] = new_sl
                    if new_tp is not None:
                        updates['take_profit'] = new_tp
                    if updates:
                        self.position_manager.update_position(**updates)
                        logger.info("加仓后应用止损/止盈调整")
        else:
            logger.error("同向加仓失败")
            self.notifier.send(f"⚠️ IM同向加仓失败: {action_dir} {volume}手")

    def _open_new_position(self, action, volume, decision, im_quote,
                           conv, symbol, order_executor, max_lots):
        """开新仓"""
        limit_price = conv(decision.get('limit_price', 0))
        if limit_price <= 0:
            if action == 'BUY':
                limit_price = im_quote.ask_price1 if im_quote.ask_price1 > 0 else im_quote.last_price
            else:
                limit_price = im_quote.bid_price1 if im_quote.bid_price1 > 0 else im_quote.last_price

        # 有效性检查
        stop_loss = conv(decision.get('stop_loss', 0))
        take_profit = conv(decision.get('take_profit', 0))
        if not stop_loss or not take_profit or stop_loss <= 0 or take_profit <= 0:
            logger.error("AI 为立即单提供了无效的止损/止盈，拒绝开仓")
            self.notifier.send(
                f"⚠️ AI 决策异常：立即单缺少止损/止盈，"
                f"action={action}, sl={stop_loss}, tp={take_profit}"
            )
            return

        volume = min(volume, max_lots)
        avg_price = order_executor.execute_order_safe(
            symbol=symbol, direction='BUY' if action == 'BUY' else 'SELL',
            offset='OPEN', volume=volume, limit_price=limit_price
        )

        if avg_price is not None:
            self.position_manager.update_position(
                direction="LONG" if action == "BUY" else "SHORT",
                volume=volume, entry_price=avg_price,
                stop_loss=stop_loss, take_profit=take_profit,
                last_ai_decision=decision.get('reason', '')
            )
            account = self.market_data.api.get_account()
            balance = account.balance + account.position_profit if account else 0
            self._log_event("OPEN", symbol, "LONG" if action == "BUY" else "SHORT",
                            volume, avg_price, balance_after=balance,
                            ai_reason=decision.get('reason', ''))
            logger.info(f"开仓成功: {action} {volume}手 @ {avg_price:.2f}")
            self.notifier.send(f"IM开仓: {action} {volume}手 @ {avg_price:.2f}")
        else:
            logger.error(f"开仓失败，信号丢失")
            self.notifier.send(f"IM开仓失败: {action} {volume}手 限价{limit_price:.2f}")

    def check_conditional_order(self, im_quote, order_executor, symbol):
        """检查条件单是否触发"""
        cond = self.position_manager.get_conditional_order()
        if not cond or order_executor.emergency_mode:
            return False
        if not self.market_data.is_trading_time():
            return False

        price = im_quote.last_price
        triggered = False
        if cond.trigger_type == 'PRICE_ABOVE' and price >= cond.trigger_price:
            triggered = True
        elif cond.trigger_type == 'PRICE_BELOW' and price <= cond.trigger_price:
            triggered = True

        if not triggered:
            return False

        logger.info(f"条件单触发！类型:{cond.trigger_type}, "
                    f"触发价:{cond.trigger_price}, 现价:{price}")

        # 先清除条件单（防止重复触发）
        self.position_manager.clear_conditional_order()

        # 执行开仓/加仓
        cond_action = cond.action
        cond_dir = "LONG" if cond_action == "BUY" else "SHORT"
        position = self.position_manager.get_position()

        # 反向持仓先平仓
        if position.direction and position.direction != cond_dir:
            logger.warning("存在反向持仓，先平仓再开新仓")
            order_executor.close_position("条件单开仓前平反向仓位")

        # 同向加仓
        if self.position_manager.get_position().direction == cond_dir:
            self._conditional_add(cond, im_quote, order_executor, symbol)
            return True

        # 开新仓
        self._conditional_open(cond, im_quote, order_executor, symbol)
        return True

    def _conditional_add(self, cond, im_quote, order_executor, symbol):
        """条件单加仓"""
        position = self.position_manager.get_position()
        max_lots = self.risk_manager.get_max_lots(
            im_quote, self.market_data.api.get_account())
        volume = min(cond.volume, max_lots)
        available_lots = max_lots - position.volume
        if available_lots <= 0:
            logger.warning("资金不足，条件单加仓失败")
            self.notifier.send("⚠️ 条件单触发但资金不足无法加仓")
            return
        if volume > available_lots:
            volume = available_lots

        limit_price = cond.limit_price
        if limit_price <= 0:
            if cond.action == 'BUY':
                limit_price = im_quote.ask_price1 if im_quote.ask_price1 > 0 else im_quote.last_price
            else:
                limit_price = im_quote.bid_price1 if im_quote.bid_price1 > 0 else im_quote.last_price

        avg_price = order_executor.execute_order_safe(
            symbol=symbol, direction='BUY' if cond.action == 'BUY' else 'SELL',
            offset='OPEN', volume=volume, limit_price=limit_price
        )

        if avg_price is not None:
            new_vol = position.volume + volume
            new_avg = (position.entry_price * position.volume + avg_price * volume) / new_vol
            self.position_manager.update_position(
                volume=new_vol, entry_price=new_avg,
                last_ai_decision=f"条件单加仓: {cond.reason}"
            )
            account = self.market_data.api.get_account()
            balance = account.balance + account.position_profit if account else 0
            self._log_event("ADD", symbol, "LONG" if cond.action == "BUY" else "SHORT",
                            volume, avg_price, balance_after=balance, ai_reason=cond.reason)
            self.notifier.send(
                f"条件单同向加仓: {cond.action} {volume}手 @ {avg_price:.2f}, "
                f"总持仓{new_vol}手"
            )
        else:
            logger.error("条件单触发后加仓失败！")
            self.notifier.send(f"⚠️ 条件单触发但加仓失败: {cond.action} {volume}手")
            # 修复：加仓失败时恢复条件单
            self.position_manager.set_conditional_order(cond)
            logger.warning("条件单已恢复，等待下次触发")

    def _conditional_open(self, cond, im_quote, order_executor, symbol):
        """条件单开新仓"""
        limit_price = cond.limit_price
        if limit_price <= 0:
            if cond.action == 'BUY':
                limit_price = im_quote.ask_price1 if im_quote.ask_price1 > 0 else im_quote.last_price
            else:
                limit_price = im_quote.bid_price1 if im_quote.bid_price1 > 0 else im_quote.last_price

        max_lots = self.risk_manager.get_max_lots(
            im_quote, self.market_data.api.get_account())
        volume = min(cond.volume, max_lots)

        avg_price = order_executor.execute_order_safe(
            symbol=symbol, direction='BUY' if cond.action == 'BUY' else 'SELL',
            offset='OPEN', volume=volume, limit_price=limit_price
        )

        if avg_price is not None:
            self.position_manager.update_position(
                direction="LONG" if cond.action == 'BUY' else "SHORT",
                volume=volume, entry_price=avg_price,
                stop_loss=cond.stop_loss, take_profit=cond.take_profit,
                last_ai_decision=f"条件单触发: {cond.reason}"
            )
            account = self.market_data.api.get_account()
            balance = account.balance + account.position_profit if account else 0
            self._log_event("OPEN", symbol, "LONG" if cond.action == 'BUY' else "SHORT",
                            volume, avg_price, balance_after=balance, ai_reason=cond.reason)
            self.notifier.send(
                f"条件单入场: {cond.action} {volume}手 @ {avg_price:.2f}, "
                f"止损{cond.stop_loss:.2f}"
            )
        else:
            logger.error("条件单触发后开仓失败！")
            self.notifier.send(f"⚠️ 条件单触发但开仓失败: {cond.action} {volume}手, 请手动处理")
            # 修复：开仓失败时恢复条件单
            self.position_manager.set_conditional_order(cond)
            logger.warning("条件单已恢复，等待下次触发")

    @staticmethod
    def _log_event(event_type, symbol, direction, volume, price=0,
                   pnl=0, balance_after=0, ai_reason=""):
        """记录交易日志（通过全局 logger，实际由 TradeLogger 处理）"""
        # 这里只是记录到 logging，实际 CSV 由 TradeLogger 处理
        logger.debug(f"TradeEvent: {event_type} {symbol} {direction} {volume} "
                     f"@{price:.2f} pnl={pnl:.2f}")
