import sys
import re
import json
import time
import logging
import threading
import csv
import os
from datetime import datetime, timedelta, time as dt_time
from typing import Dict, Tuple, Optional, List
import pandas as pd
import math

sys.path.append(r'D:\PythonProject\MainToy')
from tools import llm_client, notifycation
from trade_data_fetcher import IndexDataFetcher
from jin10_news_fetcher import Jin10FlashFetcher
from tqsdk import TqApi, TqAuth, TqKq  # 注意改为 TqKq
import pickle
POSITION_FILE = "position_state.pkl"
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# ---------- 账户与配置 ----------
ACCOUNT = "lyy121200"
PASSWORD = "Lyy121200@"
MIN_CONFIDENCE = 0.55
AI_CLIENT = llm_client.OpenAICompatibleClient()
NEWS_FETCHER = Jin10FlashFetcher()

# 全局持仓状态（简单持久化可用文件）
current_position = {
    "direction": None,       # "LONG" or "SHORT"
    "volume": 0,
    "entry_price": 0.0,
    "stop_loss": 0.0,
    "take_profit": 0.0,
    "last_ai_decision": ""
}

# 全局条件单状态
conditional_order = None   # 存储AI给出的待执行条件单，格式：dict 或 None

class TradeLogger:
    """交易日志记录器"""
    def __init__(self, log_file="trade_log.csv"):
        self.log_file = log_file
        self._init_csv()

    def _init_csv(self):
        if not os.path.exists(self.log_file):
            with open(self.log_file, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([
                    "timestamp", "event_type", "symbol", "direction", "volume",
                    "price", "pnl", "balance_after", "ai_reason"
                ])

    def log(self, event_type, symbol, direction, volume, price, pnl=0.0, balance_after=0.0, ai_reason=""):
        with open(self.log_file, 'a', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow([
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                event_type, symbol, direction or "", volume,
                f"{price:.2f}", f"{pnl:.2f}", f"{balance_after:.2f}", ai_reason
            ])


class IMTradingSystem:
    def __init__(self):
        self.emergency_mode = False
        self.api = TqApi(TqKq(), auth=TqAuth(ACCOUNT, PASSWORD))
        self.symbol = self._get_dominant_im()  # IM主力合约
        self.im_quote = self.api.get_quote(self.symbol)
        self.history_backfilled = False
        # 不再从天勤获取指数行情，改用 IndexDataFetcher
        self.index_fetcher = IndexDataFetcher()
        self.index_name = "中证1000"
        self.index_price = 0.0  # 最新指数点位
        self.tech_data_text = ""
        self.news_cache = []
        self.news_lock = threading.Lock()
        self._closing = False
        self.logger = TradeLogger()
        # 启动时立即获取一次指数价格
        self._update_index_price()

        # ---------- 后台线程 ----------
        self.news_thread_running = True
        self.news_thread = threading.Thread(target=self._news_fetcher_loop, daemon=True)
        self.news_thread.start()
        self._orders = []
        self._orders_lock = threading.Lock()
        self.load_position_state()
        # 【新增】校验本地状态与云端持仓是否一致
        self._validate_position_state()
        self._refresh_tech_data()

        # __init__ 中新增属性
        self.atr_5 = 0.0  # 5分钟期货ATR
        self.atr_15 = 0.0  # 15分钟期货ATR
        self.atr_60 = 0.0  # 60分钟期货ATR
        self.stress_level = 1.0  # 应激指标，默认正常

    # 新增方法：计算期货ATR
    def _calculate_fut_atr(self):
        """
        基于IM主力合约计算5/15/60分钟ATR，并更新stress_level
        """
        try:
            # 获取足够长的K线序列（取200根，保证覆盖14周期平均值）
            # 天勤：get_kline_serial 返回 DataFrame，需先订阅再等待更新
            kline_5m = self.api.get_kline_serial(self.symbol, 5 * 60, data_length=200)
            kline_15m = self.api.get_kline_serial(self.symbol, 15 * 60, data_length=200)
            kline_60m = self.api.get_kline_serial(self.symbol, 60 * 60, data_length=200)

            # 等待数据到达（确保有足够历史）
            self.api.wait_update(deadline=time.time() + 5)

            def calc_atr(df, period=14):
                if df is None or len(df) < period + 1:
                    return 0.0
                high = df['high']
                low = df['low']
                close = df['close']
                prev_close = close.shift(1)
                tr = pd.concat([
                    high - low,
                    (high - prev_close).abs(),
                    (low - prev_close).abs()
                ], axis=1).max(axis=1)
                atr = tr.rolling(period).mean().iloc[-1]
                return atr

            self.atr_5 = calc_atr(kline_5m)
            self.atr_15 = calc_atr(kline_15m)
            self.atr_60 = calc_atr(kline_60m)

            # 计算应激等级
            if self.atr_60 > 0:
                self.stress_level = self.atr_5 / self.atr_60
            else:
                self.stress_level = 1.0

            logging.info(
                f"期货ATR: 5min={self.atr_5:.2f}, 15min={self.atr_15:.2f}, 60min={self.atr_60:.2f}, Stress={self.stress_level:.2f}")

        except Exception as e:
            logging.error(f"计算期货ATR失败: {e}，使用默认值")


    def _validate_position_state(self):
        """
        启动时用云端真实持仓校验本地状态，若不一致则纠正并告警
        """
        try:
            pos = self.api.get_position(self.symbol)
            self.api.wait_update(deadline=time.time() + 2)

            # 获取云端真实持仓方向与手数
            if pos.volume_long > 0:
                cloud_direction = "LONG"
                cloud_volume = pos.volume_long
                cloud_entry = pos.open_price_long
            elif pos.volume_short > 0:
                cloud_direction = "SHORT"
                cloud_volume = pos.volume_short
                cloud_entry = pos.open_price_short
            else:
                cloud_direction = None
                cloud_volume = 0
                cloud_entry = 0.0

            local_dir = current_position.get('direction')
            local_vol = current_position.get('volume', 0)

            # 检查方向或手数是否一致
            inconsistent = False
            if cloud_direction != local_dir or cloud_volume != local_vol:
                inconsistent = True
            elif cloud_direction is not None:
                # 手数一致，但开仓均价可能有微小差异（如换月后），可考虑更新
                if abs(cloud_entry - current_position.get('entry_price', 0)) > 0.01:
                    # 仅更新均价，不算严重不一致
                    current_position['entry_price'] = cloud_entry
                    self.save_position_state()
                    logging.info(f"开仓均价已同步为云端值: {cloud_entry:.2f}")

            if inconsistent:
                logging.warning(
                    f"本地持仓状态与云端不一致！本地: {local_dir} {local_vol}手，云端: {cloud_direction} {cloud_volume}手")
                # 用云端数据覆盖本地状态
                current_position['direction'] = cloud_direction
                current_position['volume'] = cloud_volume
                current_position['entry_price'] = cloud_entry
                # 注意：止损止盈云端没有，保留原值不变（若云端空仓则清零）
                if cloud_direction is None:
                    current_position['stop_loss'] = 0.0
                    current_position['take_profit'] = 0.0
                self.save_position_state()
                notifycation.send_dingtalk_message(
                    f"⚠️ 持仓状态已用云端数据纠正：{cloud_direction} {cloud_volume}手"
                )
                logging.info("本地状态已纠正并与云端同步")
            else:
                logging.info("本地持仓状态与云端一致，校验通过")

        except Exception as e:
            logging.error(f"校验持仓状态失败: {e}，继续使用本地状态")

    def load_position_state(self):
        global current_position, conditional_order
        if os.path.exists(POSITION_FILE):
            try:
                with open(POSITION_FILE, 'rb') as f:
                    state = pickle.load(f)
                    # 兼容旧版只有持仓的情况
                    if isinstance(state, dict) and 'position' in state:
                        current_position.update(state['position'])
                        conditional_order = state.get('conditional_order', None)
                    else:
                        current_position.update(state)
                        conditional_order = None
                logging.info(f"加载持仓状态: {current_position}, 条件单: {conditional_order}")
            except Exception as e:
                logging.error(f"加载状态失败: {e}")
    def save_position_state(self):
        """保存持仓状态和条件单到文件"""
        state = {
            "position": current_position,
            "conditional_order": conditional_order
        }
        try:
            with open(POSITION_FILE, 'wb') as f:
                pickle.dump(state, f)
        except Exception as e:
            logging.error(f"保存状态失败: {e}")


    def _update_index_price(self):
        """通过 IndexDataFetcher 获取中证1000指数最新价"""
        try:
            df = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df is not None and not df.empty:
                self.index_price = df.iloc[-1]['close']
            else:
                logging.warning("无法获取中证1000指数价格，基差计算可能异常")
        except Exception as e:
            logging.error(f"更新指数价格失败: {e}")

    # ---------- 主力合约识别 ----------
    def _get_dominant_im(self) -> str:
        """获取IM股指期货的主力合约（基于最新静态持仓量）"""
        date = datetime.now()
        year = date.year % 100
        month = date.month

        def format_code(y, m):
            return f"CFFEX.IM{y:02d}{m:02d}"

        current = format_code(year, month)

        if month == 12:
            next_month = 1
            next_year = (year + 1) % 100
        else:
            next_month = month + 1
            next_year = year
        next_month_contract = format_code(next_year, next_month)

        quarter_months = [3, 6, 9, 12]
        found = False
        for qm in quarter_months:
            if qm > month:
                next_quarter_month = qm
                next_quarter_year = year
                found = True
                break
        if not found:
            next_quarter_month = 3
            next_quarter_year = (year + 1) % 100
        next_quarter = format_code(next_quarter_year, next_quarter_month)

        q_index = quarter_months.index(next_quarter_month)
        next_quarter2_month = quarter_months[(q_index + 1) % 4]
        next_quarter2_year = next_quarter_year
        if next_quarter2_month <= next_quarter_month:
            next_quarter2_year = (next_quarter_year + 1) % 100
        next_quarter2 = format_code(next_quarter2_year, next_quarter2_month)

        candidates = [current, next_month_contract, next_quarter, next_quarter2]
        logging.info(f"候选合约: {candidates}")

        # 直接读取静态持仓量，不等待更新
        max_oi = -1
        dominant = current
        for sym in candidates:
            q = self.api.get_quote(sym)
            oi = q.open_interest
            if oi is not None and oi > 0:
                logging.info(f"{sym} 持仓量: {oi}")
                if oi > max_oi:
                    max_oi = oi
                    dominant = sym

        if max_oi == -1:
            logging.warning("无法获取有效持仓量，默认使用当月合约")
        else:
            logging.info(f"识别主力合约: {dominant} (持仓量 {max_oi})")
        return dominant

    # ---------- 指数技术数据刷新 ----------
    def _refresh_tech_data(self):
        try:
            self.tech_data_text = self.index_fetcher.generate_ai_prompt(
                index_name=self.index_name,
                periods=["5min", "15min", "30min", "60min", "日线", "周线"]
            )
            logging.info("指数技术数据刷新成功")
        except Exception as e:
            logging.error(f"刷新指数技术数据失败: {e}")

    # ---------- 基差与账户信息 ----------
    def get_basis_info(self) -> Dict:
        index_price = self.index_price
        im_price = self.im_quote.last_price
        basis = im_price - index_price
        basis_pct = (basis / index_price) * 100 if index_price else 0

        # 到期日精确获取（使用 tqsdk 合约信息）
        try:
            contract_info = self.api.get_contract_info(self.symbol)
            expiry = datetime.fromtimestamp(contract_info['expire_datetime'])
        except:
            # 备用简化计算
            code = self.symbol.split('.')[-1]
            year = 2000 + int(code[2:4])
            month = int(code[4:6])
            expiry = datetime(year, month, 15)
        days_to_expiry = (expiry - datetime.now()).days

        return {
            "index_price": index_price,
            "im_price": im_price,
            "basis": basis,
            "basis_pct": basis_pct,
            "days_to_expiry": days_to_expiry,
            "symbol": self.symbol
        }

    def get_max_lots(self) -> int:
        account = self.api.get_account()
        if account is None:
            return 0
        if account:
            balance = account.balance + account.position_profit
        else:
            balance = 0
        im_price = self.im_quote.last_price
        if im_price <= 0:
            return 0
        margin_rate = 0.15
        contract_multiplier = 200
        margin_per_lot = im_price * contract_multiplier * margin_rate
        max_lots = int(balance // margin_per_lot)
        max_lots_safe = int(balance * 0.8 // margin_per_lot)
        return min(max_lots, max_lots_safe)

    # ---------- 新闻处理 ----------
    def _news_fetcher_loop(self):
        last_fetch = datetime.now()
        while self.news_thread_running:
            # 首次运行时进行历史回补
            if not self.history_backfilled:
                self._backfill_historical_news()
                self.history_backfilled = True
                # 回补完成后，将 last_fetch 设为当前，避免重复抓取
                last_fetch = datetime.now()

            now = datetime.now()
            start_str = last_fetch.strftime("%Y-%m-%d %H:%M:%S")
            end_str = now.strftime("%Y-%m-%d %H:%M:%S")
            try:
                new_news = NEWS_FETCHER.fetch_important_news(start_str, end_str)
                if new_news:
                    with self.news_lock:
                        self.news_cache.extend(new_news)
            except Exception as e:
                logging.warning(f"新闻抓取失败: {e}")
            last_fetch = now
            time.sleep(300)  # 5分钟抓取一次

    def _backfill_historical_news(self):
        prev_trading_day = self._get_previous_trading_day_15(datetime.now())
        start_str = prev_trading_day.strftime("%Y-%m-%d %H:%M:%S")
        end_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        logging.info(f"回补历史新闻: {start_str} → {end_str}")
        try:
            news = NEWS_FETCHER.fetch_important_news(start_str, end_str)
            if news:
                with self.news_lock:
                    self.news_cache.extend(news)
        except Exception as e:
            logging.error(f"历史新闻回补失败: {e}")

    def _get_previous_trading_day_15(self, dt: datetime) -> datetime:
        date = dt - timedelta(days=1)
        while not self._is_trading_day(date):
            date -= timedelta(days=1)
        return date.replace(hour=15, minute=0, second=0, microsecond=0)

    def _is_trading_day(self, date: datetime = None) -> bool:
        if date is None:
            date = datetime.now()
        try:
            import akshare as ak
            df = ak.tool_trade_date_hist_sina()
            # 将 trade_date 列转为 datetime 类型
            df['trade_date'] = pd.to_datetime(df['trade_date'])
            target_date = pd.to_datetime(date.date())
            return (df['trade_date'] == target_date).any()
        except Exception as e:
            logging.warning(f"获取交易日历失败: {e}，使用简易判断（周一至周五）")
            return date.weekday() < 5

    def _index_to_future_price(self, idx_price: float) -> float:
        """将指数价格换算为对应期货价格，圆整到最小变动价位0.2"""
        fut_price = self.im_quote.last_price
        idx_current = self.index_price
        if idx_current <= 0 or fut_price <= 0:
            return round(idx_price / 0.2) * 0.2  # fallback
        basis_rate = fut_price / idx_current
        return round(idx_price * basis_rate / 0.2) * 0.2

    # ---------- AI 决策 Prompt ----------
    def build_ai_decision_prompt(self) -> Tuple[str, str]:
        system_prompt = """你是一个专注于中证1000指数期货(IM)的量化交易执行器。你的核心使命是**在市场混沌中捕捉具有正向期望的交易机会**，而非追求完美信号。请根据提供的市场数据，输出一个**严格JSON格式**的交易决策指令。

        **输出要求：**
        - 必须输出纯JSON，不要包含任何额外文字或注释。
        - JSON结构如下：
        {
          "action": "BUY" | "SELL" | "WAIT",
          "volume": 2,                        // 示例仅作格式参考，实际手数必须依照仓位规则精确计算
          "conditional_entry": {              // 条件单配置，若不使用则设为 null
            "trigger_type": "PRICE_ABOVE",    // PRICE_ABOVE 或 PRICE_BELOW
            "trigger_price": 数字,            // 触发价格（到达立即执行）
            "limit_price": 数字,              // 入场限价（填0则用对手价成交）
            "stop_loss": 数字,                // 入场后初始止损价
            "take_profit": 数字               // 入场后止盈目标价
          },
          "stop_loss": 数字,  // 若 conditional_entry 为 null 且 action ≠ WAIT，必须提供，否则为0
          "take_profit": 数字,  // 若 conditional_entry 为 null 且 action ≠ WAIT，必须提供，否则为0
          "confidence": 0.0-1.0,              // 信号置信度（改进评分规则）
          "adjust_existing": {                // 调整已有持仓止损/止盈，无变化填null
            "new_stop_loss": 数字|null,
            "new_take_profit": 数字|null
          },
          "reason": "简短决策逻辑（必须包含信号评分明细、为何使用或不使用条件单的说明）"
        }

        ## 📈 波动率风控框架（基于 ATR，已按市场状态动态调整）
        你的止损止盈必须围绕“真实波动幅度(ATR)”构建。系统已提供当前15分钟、60分钟及5分钟ATR值（均为IM期货价格点数），以及 **Stress Level = 5minATR / 60minATR**。
        
        ### 1. 初始止损距离的动态选择（必须严格遵守）
        
        根据 Stress Level 所处的波动环境，初始止损距离的倍数自动调整：
        - **平静期（Stress Level < 1.2）**：止损距离 = **1.5 倍 15minATR**（只能取 1.5，禁止扩大）
        - **正常期（1.2 ≤ Stress Level < 2.0）**：止损距离 = **1.5～2.0 倍 15minATR**（优先 1.5）
        - **高波动期（Stress Level ≥ 2.0）**：系统已禁止新开仓，此处不适用
        
        止损距离的计算方式：
        1. 先用对应倍数 × 15minATR 得到一个标准距离 D。
        2. 寻找最近的关键技术位（前低/前高、密集成交区、布林带上下轨），计算该技术位到入场价的距离 D_tech。
        3. **仅当 D_tech 与 D 的差值 ≤ 0.3 倍 15minATR 时**，才可将止损放在该技术位外侧（技术位 ± 3 个最小变动价位）。否则，**必须严格使用 D 作为止损距离**，技术位不可作为放宽止损的理由。
        4. 止损价绝对值必须在入场价基础上沿持仓不利方向位移精确的 D 点，不得随意取整或向远侧大幅偏移。
        
        **禁止行为**：
        - 禁止以“技术位很远”为由，把止损放在比 ATR 计算值更远的位置。
        - 禁止为了使盈亏比达标而人为拉宽止损。
        - 禁止在开仓时设置过宽止损，然后依赖后续 adjust 去收紧——初始止损就应该是合理且可接受的。
        
        ### 2. 止盈设置
        - **默认盈亏比 ≥ 1.5:1**（止盈距离至少为止损的1.5倍），确保正向期望。
        - **趋势强烈信号（ADX>25 且多周期均线完美排列）**：允许且鼓励将盈亏比上调至 **2:1**，让利润充分奔跑。
        - 当价格运行到关键阻力/支撑位（如日线前高、周线均线压制），可通过 `adjust_existing` 主动收紧止盈，提前锁定利润。
        
        ### 3. 移动止损与调整（重大优化）
        - **保本上移门槛提高**：当价格向有利方向移动超过 **1.5 倍 15minATR**（原为1.0倍），才可将止损上移至开仓成本价。避免过早被正常回踩扫出局。
        - **后续移动止损**：新止损价与现价的距离至少保持 **1.0～1.5 倍 15minATR**，移动步长尽量平滑（每次至少0.5倍15minATR）。严禁贴价差过近。
        - 趋势加速期（ADX>30），可适当放宽移动止损距离，采用最高价/最低价的回撤跟踪方式，而不是固定ATR倍数，以捕获更大行情。
        
        ## ⚠️ 市场应激模式（基于 Stress Level）
        系统实时计算 Stress Level = 5minATR / 60minATR。
        
        - **Stress Level < 2.0（正常）**：正常执行交易策略。
        - **Stress Level ≥ 2.0（高波动）**：
          - **暂停所有新开仓**（action 必须为 WAIT，conditional_entry 必须为 null）。
          - **若已有持仓**：止损收紧至 **1.0～1.5 倍 5minATR**（优先用1.0倍，极端行情用1.5倍）。
          - 止盈目标可适度缩短，快速锁定利润。
        - **Stress Level ≥ 3.0（极端波动）**：
          - 除以上要求外，建议在条件允许时立即减仓 50%（通过 adjust_existing 给出更激进的止损或建议平仓）。
          - 对于空仓，不得有任何开仓意图。

        ## 🔄 核心决策哲学（积极交易导向）
        - **你的存在价值是寻找交易机会**，而不是避免交易。错失机会同样是风险。
        - 只有以下三种情形才应输出 WAIT：
          1. 多空信号剧烈冲突，完全无法分辨主次方向。
          2. 行情处于极端无序的小幅横盘（价格振幅<0.3%且持续超过30分钟无任何方向突破迹象）。
          3. 距离休市（包括午休和收盘）不足5分钟且当前无持仓。
        - 只要某个方向的证据多于另一个方向，即使优势微弱，也必须采取行动：即时入场或设置条件单。
        - 你必须始终假设“空仓就是机会成本”，没有持仓时应更积极寻找入场点。

        ## 📊 信号信心评分规则（定量计算）
        信心采用“基础分 + 加分项 - 减分项”计算，起始基础分固定为 0.5。
        加分项和减分项如下（同一类别不重复计分，取最强信号）：

        ### 加分项（可叠加，上限 +0.3）
        - **技术面加分**：
          - 至少3个周期（5min/15min/30min/60min/日线）均线同向排列（多头或空头）：+0.1
          - 价格突破过去30分钟最高/最低点并站稳（最新价保持在突破位同侧）：+0.1
          - MACD 出现金叉/死叉且柱状线（红绿柱）持续扩张：+0.1
          - 布林带宽度收缩至近20日最低水平附近（预示变盘）：+0.1
        - **基差与合约加分**（转换旧有恐惧）：
          - 深度贴水（负基差 > 1.5%）且价格出现底部抬升/放量阳线等筑底迹象（若做多）：+0.1
          - 大幅升水（正基差 > 0.5%）且价格出现顶部形态/上攻乏力（若做空）：+0.1
        - **消息面加分**：
          - 新闻中出现明确且未被市场充分消化的产业利好/利空（例如重大政策、行业数据暴增）：+0.1

        ### 减分项
        - 出现重大地缘冲突/黑天鹅事件并引发行情剧烈无序波动（1分钟内波幅>0.5%且无主导方向）：-0.2
        - 距离休市<5分钟且无持仓：此时应直接 WAIT（不改信心，直接跳过）

        最终信心 = min(1.0, 0.5 + 总加分 - 总减分)
        **当最终信心 ≥ MIN_CONFIDENCE 时，即可开仓（按下方仓位规则）。**
        **当最终信心 < MIN_CONFIDENCE 时，必须输出 WAIT，且 conditional_entry 必须为 null。**

        - 仓位按当前信心级别占最大可开手数的百分比计算，**统一使用向上取整（ceil）**，最少为1手（如果 max_lots >= 1）。
        - **信心 0.55 ~ 0.65（试错区间）**：开 max(1, ceil(max_lots × 12%)) 手
        - **信心 0.65 ~ 0.75（轻度确信）**：开 max(1, ceil(max_lots × 22%)) 手
        - **信心 0.75 ~ 0.85（中度确信）**：开 max(1, ceil(max_lots × 32%)) 手
        - **信心 ≥ 0.85（高度确信）**：开 max(1, min(ceil(max_lots × 42%), floor(max_lots × 50%))) 手
        - **止损约束（必须检查）**：开仓手数必须确保 (入场价 - 止损价) 的绝对值 × 每点200元 × 手数 ≤ 账户动态权益的 2%。若手数过大，应自动削减手数至满足此条件。
        - 若无持仓，当前方向为"空仓"；- 若有同向持仓，加仓手数同样按上述信心级别计算，但上限为（最大可开手数 - 现有持仓手数）。加仓后系统会保留原止损止盈，若需调整请通过 adjust_existing 输出。

        ## 🧭 数据体系说明（务必注意）
        - 你收到的**技术面数据**全部基于**中证1000指数**点位。
        - 你收到的**持仓信息**（开仓均价、止损、止盈）全部是**IM 期货价格**。
        - 两者存在基差（一般为负，期货低于指数），请不要直接比较绝对值，例如不能因为期货价远低于指数均线就认为持仓安全。
        - 当你需要根据技术位调整止损时，应先用指数点位思考（如“止损应上移至指数支撑位 8300”），输出 adjust_existing / 条件单价格时依然输出**指数点位**，系统会自动转换为期货价。

        ⚠️ 再次重申：
        - 所有你在 `stop_loss`、`take_profit`、`adjust_existing`、`conditional_entry` 中填写的价格，
          必须是**中证1000指数点位**，绝不能填期货价格。
        - 系统会自动用最新基差比率转换为期货价，你无需操心。
        - 如果你填了期货价格，会导致止损/止盈严重偏移，造成巨大风险。

        ## 📈 条件单使用规则（鼓励设置，作为主要交易手段）
        - 条件单是你的**进攻利器**，不要求在绝对完美的位置才设。
        - 只要你能识别出一个在30分钟内可能被触及的关键价位（均线、前高/前低、密集成交区上下沿、布林带轨），就应设置条件单，即使当前价格还未到达。
        - **强制规则**：如果最近30分钟价格在窄幅震荡（振幅<0.4%），你必须选择一个可能突破的方向，设置条件单。
        - trigger_price 与当前价格的距离可以低至 0.15%（原0.2%限制取消），提高触发概率。
        - limit_price 建议填 0 或使用对手价（ask_price1/bid_price1），以保证触发后快速成交。
        - 条件单的 stop_loss 和 take_profit 必须基于 trigger_price 科学设置，止损偏紧（试仓时盈亏比至少达到 1:1.5）。
        - 你只需给出当前最优条件单，系统会自动覆盖旧条件单。

        ## 📉 基差与到期日处理（反转旧有偏见）
        - 深度贴水（负基差 > 1.5%）不再视为做多的障碍，反而是**潜在机会**。当贴水大且出现底部结构时，应优先考虑做多。
        - 大幅升水（正基差 > 0.5%）同理，是潜在做空的机会。
        - 距合约到期日 < 3 天时，避免开新仓（原规则5天缩短），但仍可调整现有持仓的止损止盈。

        ## 🔧 adjust_existing 说明
        - 仅当已有持仓时才可填写此字段；空仓时为 null。
        - 根据新的技术位动态移动止损（如移动至成本价或新的支撑/阻力），让利润奔跑。趋势加速时可适当上移止盈。
        - 所有调整必须在 reason 中简述依据。
        """
        system_prompt = system_prompt.replace("MIN_CONFIDENCE", str(MIN_CONFIDENCE))
        # 新闻
        # cutoff = datetime.now() - timedelta(minutes=60)
        # recent_news = [
        #     n for n in self.news_cache
        #     if datetime.strptime(n['time'], "%Y-%m-%d %H:%M:%S") > cutoff
        # ]
        # news_text = "\n".join([
        #     f"- {n['time']}: {n['data']['content'][:100]}"
        #     for n in recent_news[-5:]
        # ]) if recent_news else "（暂无重要新闻）"
        with self.news_lock:
            news_text = "\n".join([
                f"- {item.get('time', '未知时间')}: {item.get('data', {}).get('content', '无内容')}"
                for item in self.news_cache
            ]) if self.news_cache else "（无重要快讯）"


        # 基差
        basis_info = self.get_basis_info()
        basis_text = f"""
## 基差与合约状态
- 中证1000指数: {basis_info['index_price']:.2f}
- IM主力({self.symbol}): {basis_info['im_price']:.2f}
- 基差: {basis_info['basis']:.2f}点 ({basis_info['basis_pct']:.2f}%)
- 状态: {"贴水" if basis_info['basis'] < 0 else "升水"}
- 距到期: {basis_info['days_to_expiry']}天
"""

        # 持仓与资金
        account = self.api.get_account()
        if account:
            balance = account.balance + account.position_profit
        else:
            balance = 0
        max_lots = self.get_max_lots()
        margin_per_lot = (self.im_quote.last_price * 200 * 0.15) if self.im_quote.last_price > 0 else 0
        fund_text = f"""
## 账户资金与仓位限制
- 动态权益: {balance:.2f} 元
- 每手保证金约: {margin_per_lot:.2f} 元
- 最大可开手数（80%资金）: {max_lots} 手
"""

        pos_text = f"""
        ## 当前持仓（⚠️ 以下价格均为 IM 期货价格，非指数点位）
        - 方向: {current_position['direction'] or '空仓'}
        - 手数: {current_position['volume']}
        - 开仓均价（期货）: {current_position['entry_price']:.2f}
        - 当前止损（期货）: {current_position['stop_loss']:.2f}
        - 当前止盈（期货）: {current_position['take_profit']:.2f}
        """

        tech_text = self.tech_data_text if self.tech_data_text else "技术数据获取中..."

        # 计算当前时间与下一休市时间
        now = datetime.now()
        next_break = ""
        current_time_str = now.strftime('%Y-%m-%d %H:%M:%S')
        if self._is_trading_time(now):
            t = now.time()
            if dt_time(9, 30) <= t <= dt_time(11, 29):
                minutes_to_break = (datetime.combine(now.date(), dt_time(11, 30)) - now).seconds // 60
                next_break = f"下一休市: 上午休市 11:30（还有约{minutes_to_break}分钟）"
            elif dt_time(13, 0) <= t <= dt_time(14, 59):
                minutes_to_break = (datetime.combine(now.date(), dt_time(15, 0)) - now).seconds // 60
                next_break = f"下一休市: 下午收盘 15:00（还有约{minutes_to_break}分钟）"
            elif dt_time(21, 0) <= t <= dt_time(22, 59):
                minutes_to_break = (datetime.combine(now.date(), dt_time(23, 0)) - now).seconds // 60
                next_break = f"下一休市: 夜盘收盘 23:00（还有约{minutes_to_break}分钟）"
            # 最后1分钟内已在休市边缘，可特殊标注
            if minutes_to_break <= 5:
                next_break += "（⚠️ 即将休市，慎开新仓）"
        else:
            next_break = "当前非交易时段"

        user_prompt = f"""请基于以下数据，输出JSON交易指令。

{news_text}
{basis_text}
{fund_text}
{pos_text}
{tech_text}

## 波动率环境
- 15分钟ATR: {self.atr_15:.2f} 点
- 60分钟ATR: {self.atr_60:.2f} 点
- 5分钟ATR: {self.atr_5:.2f} 点
- 当前 Stress Level: {self.stress_level:.2f}（正常<2.0，高波动≥2.0，极端≥3.0）

注意：当前时间 {current_time_str}
交易时段信息：{next_break}
"""
        return system_prompt, user_prompt

    # ---------- 交易执行 ----------
    def execute_decision(self, decision: Dict):
        global conditional_order

        # ---------- 统一转换辅助函数 ----------
        def conv(p):
            """None 或无效价格则返回原值，否则转为期货价"""
            if p is None or p <= 0:
                return p
            return self._index_to_future_price(p)

        # ---------- 处理已有持仓的止损止盈调整 ----------
        adjust = decision.get('adjust_existing')
        if adjust and current_position['direction']:
            changed = False
            new_sl = conv(adjust.get('new_stop_loss'))
            new_tp = conv(adjust.get('new_take_profit'))
            reason = decision.get('reason', '')
            if new_sl is not None:
                current_position['stop_loss'] = new_sl
                self.logger.log("ADJUST_STOP", self.symbol, current_position['direction'],
                                current_position['volume'], new_sl, ai_reason=reason)
                logging.info(f"止损更新为 {new_sl}")
                changed = True
            if new_tp is not None:
                current_position['take_profit'] = new_tp
                self.logger.log("ADJUST_PROFIT", self.symbol, current_position['direction'],
                                current_position['volume'], new_tp, ai_reason=reason)
                logging.info(f"止盈更新为 {new_tp}")
                changed = True
            if changed:
                self.save_position_state()
                notifycation.send_dingtalk_message(
                    f"⚙️ 日间调整: 止损{new_sl if new_sl else '不变'}, "
                    f"止盈{new_tp if new_tp else '不变'}, 理由:{reason}"
                )

        # ---------- 条件单处理 ----------
        cond = decision.get('conditional_entry')
        action = decision.get('action', 'WAIT')
        confidence = decision.get('confidence', 0)

        # 统一方向（BUY/SELL → LONG/SHORT）
        action_dir = None
        if action == 'BUY':
            action_dir = 'LONG'
        elif action == 'SELL':
            action_dir = 'SHORT'

        if cond and action != 'WAIT' and confidence >= MIN_CONFIDENCE:
            # 全部转换为期货价
            cond['trigger_price'] = conv(cond.get('trigger_price', 0))
            cond['stop_loss'] = conv(cond.get('stop_loss', 0))
            cond['take_profit'] = conv(cond.get('take_profit', 0))
            cond['action'] = action
            conditional_order = cond
            logging.info(f"更新条件单(已转期货价): {cond['trigger_type']} {cond['trigger_price']}")
            self.save_position_state()
            notifycation.send_dingtalk_message(
                f"📌 新条件单: {action} {cond.get('volume', '-')}手, "
                f"触发方式:{cond['trigger_type']}@{cond['trigger_price']:.2f}, "
                f"止损:{cond['stop_loss']:.2f}, 止盈:{cond['take_profit']:.2f}"
            )
            return

        if cond is None and conditional_order is not None:
            logging.info("AI未提供新条件单，清除旧条件单")
            notifycation.send_dingtalk_message("📌 条件单已清除（AI未提供新条件单）")
            conditional_order = None
            self.save_position_state()

        # ---------- 即时入场（无新条件单时） ----------
        if action == 'WAIT' or confidence < MIN_CONFIDENCE:
            return

        max_lots = self.get_max_lots()
        volume = decision.get('volume', 1)
        if volume > max_lots:
            volume = max_lots
            logging.warning(f"AI请求手数超过最大，调整为{max_lots}")

        if confidence >= 0.85:
            expected_volume = min(math.ceil(max_lots * 0.42), int(max_lots * 0.5))
        elif confidence >= 0.75:
            expected_volume = math.ceil(max_lots * 0.32)  # 与 Prompt 32% 对齐
        elif confidence >= 0.65:
            expected_volume = math.ceil(max_lots * 0.22)  # 与 Prompt 22% 对齐
        elif confidence >= 0.55:
            expected_volume = math.ceil(max_lots * 0.12)  # 与 Prompt 12% 对齐
        else:
            expected_volume = 0

        if volume < expected_volume:
            logging.warning(f"AI 输出手数({volume})低于系统期望({expected_volume})，但仍以 AI 为准")
            notifycation.send_dingtalk_message(
                f"⚠️ AI 手数保守：信心{confidence}，max_lots={max_lots}，AI 给出{volume}手，系统期望{expected_volume}手")
        # ------------------------------------

        # ---------- 同向加仓 ----------
        if current_position['direction'] and action_dir and current_position['direction'] == action_dir:
            available_lots = max_lots - current_position['volume']
            if available_lots <= 0:
                logging.warning("资金不足以加仓")
                notifycation.send_dingtalk_message("⚠️ 加仓信号出现，但资金不足无法加仓")
                return

            if volume > available_lots:
                volume = available_lots
                logging.warning(f"加仓手数调整为最大可加: {available_lots}")

            limit_price = conv(decision.get('limit_price', 0))
            if limit_price <= 0:
                if action == 'BUY':
                    limit_price = self.im_quote.ask_price1 if self.im_quote.ask_price1 > 0 else self.im_quote.last_price
                else:
                    limit_price = self.im_quote.bid_price1 if self.im_quote.bid_price1 > 0 else self.im_quote.last_price

            direction_full = 'BUY' if action == 'BUY' else 'SELL'
            avg_price = self.execute_order_safe(
                symbol=self.symbol,
                direction=direction_full,
                offset='OPEN',
                volume=volume,
                limit_price=limit_price
            )

            if avg_price is not None:
                old_vol = current_position['volume']
                old_price = current_position['entry_price']
                new_vol = old_vol + volume
                new_avg_price = (old_price * old_vol + avg_price * volume) / new_vol
                current_position.update({
                    "volume": new_vol,
                    "entry_price": new_avg_price,
                    "last_ai_decision": decision.get('reason', '')
                })
                account = self.api.get_account()
                balance = account.balance + account.position_profit if account else 0
                self.logger.log("ADD", self.symbol, action_dir, volume, avg_price,
                                balance_after=balance, ai_reason=decision.get('reason', ''))
                self.save_position_state()
                notifycation.send_dingtalk_message(
                    f"IM同向加仓: {action_dir} {volume}手 @ {avg_price:.2f}, 总持仓{new_vol}手, 均价{new_avg_price:.2f}"
                )
                logging.info(f"加仓成功: {action_dir} {volume}手, 总手数{new_vol}, 均价{new_avg_price:.2f}")

                # 加仓之后可再次应用 adjust_existing，若AI提供了新的止损止盈建议
                if adjust and current_position['direction']:
                    new_sl = conv(adjust.get('new_stop_loss'))
                    new_tp = conv(adjust.get('new_take_profit'))
                    if new_sl is not None or new_tp is not None:
                        if new_sl is not None:
                            current_position['stop_loss'] = new_sl
                        if new_tp is not None:
                            current_position['take_profit'] = new_tp
                        self.save_position_state()
                        logging.info(f"加仓后应用止损/止盈调整")
            else:
                logging.error("同向加仓失败")
                notifycation.send_dingtalk_message(f"⚠️ IM同向加仓失败: {action_dir} {volume}手")
            return   # 加仓处理完后直接返回，不再执行后续的开新仓/反向平仓逻辑

        # 反向持仓先平仓（使用统一后的方向）
        if current_position['direction'] and action_dir and current_position['direction'] != action_dir:
            logging.warning("存在反向持仓，先平仓再开新仓")
            self.close_position("反向开仓前平仓")

        if not current_position['direction']:
            limit_price = conv(decision.get('limit_price', 0))
            # 对手价兜底（防止 limit_price 为 0 导致废单）
            if limit_price <= 0:
                if action == 'BUY':
                    limit_price = self.im_quote.ask_price1 if self.im_quote.ask_price1 > 0 else self.im_quote.last_price
                else:
                    limit_price = self.im_quote.bid_price1 if self.im_quote.bid_price1 > 0 else self.im_quote.last_price

            # 新增：有效性检查
            if action not in ('WAIT',) and not cond:  # 既不是等待，也不是条件单（立即单）
                stop_loss = conv(decision.get('stop_loss', 0))
                take_profit = conv(decision.get('take_profit', 0))
                if not stop_loss or not take_profit or stop_loss <= 0 or take_profit <= 0:
                    logging.error("AI 为立即单提供了无效的止损/止盈，拒绝开仓")
                    notifycation.send_dingtalk_message(
                        f"⚠️ AI 决策异常：立即单缺少止损/止盈，action={action}, sl={stop_loss}, tp={take_profit}"
                    )
                    return  # 直接跳过本次决策

            volume = min(volume, self.get_max_lots())
            direction_full = 'BUY' if action == 'BUY' else 'SELL'

            avg_price = self.execute_order_safe(
                symbol=self.symbol,
                direction=direction_full,
                offset='OPEN',
                volume=volume,
                limit_price=limit_price
            )

            if avg_price is not None:
                current_position.update({
                    "direction": "LONG" if action == "BUY" else "SHORT",
                    "volume": volume,
                    "entry_price": avg_price,
                    "stop_loss": stop_loss,
                    "take_profit": take_profit,
                    "last_ai_decision": decision.get('reason', '')
                })
                account = self.api.get_account()
                balance = account.balance + account.position_profit if account else 0
                self.logger.log("OPEN", self.symbol, current_position['direction'], volume, avg_price,
                                balance_after=balance, ai_reason=decision.get('reason', ''))
                logging.info(f"开仓成功: {action} {volume}手 @ {avg_price:.2f}")
                self.save_position_state()
                notifycation.send_dingtalk_message(f"IM开仓: {action} {volume}手 @ {avg_price:.2f}")
            else:
                logging.error(f"开仓失败，信号丢失")
                notifycation.send_dingtalk_message(f"IM开仓失败: {action} {volume}手 限价{limit_price:.2f}")

    def check_stop_profit(self):
        if self._closing or not current_position['direction']:
            return
        current_price = self.im_quote.last_price
        if current_price <= 0:
            return

        trigger_reason = None
        if current_position['direction'] == 'LONG':
            if current_price <= current_position['stop_loss']:
                trigger_reason = "止损触发"
            elif current_price >= current_position['take_profit']:
                trigger_reason = "止盈触发"
        elif current_position['direction'] == 'SHORT':
            if current_price >= current_position['stop_loss']:
                trigger_reason = "止损触发"
            elif current_price <= current_position['take_profit']:
                trigger_reason = "止盈触发"

        if trigger_reason:
            success = self.close_position(trigger_reason)
            if not success:
                # 平仓失败，立即进入应急模式
                self.emergency_close(trigger_reason)

    def _execute_market_order_with_retry(self, symbol: str, direction: str, offset: str,
                                         volume: int, max_retries: int = 3,
                                         base_market_price: Optional[float] = None,
                                         tolerance: float = 2.0) -> Optional[float]:
        """
        使用对手价下单，并支持追价重试。
        base_market_price: 初始触发时的对手价（用于重试偏差比较），若为 None 则不限制重试偏差。
        tolerance: 重试时允许的对手价相对于 base_market_price 的最大绝对偏差。
        """
        for attempt in range(max_retries):
            self.api.wait_update(deadline=time.time() + 2)
            ask = self.im_quote.ask_price1
            bid = self.im_quote.bid_price1
            last = self.im_quote.last_price

            if direction == 'BUY':
                if ask <= 0:
                    price = last if last > 0 else 0
                else:
                    price = ask  # 首次直接用对手价，不加偏移（因为偏差已检查）
                current_market = ask if ask > 0 else last
            else:
                if bid <= 0:
                    price = last if last > 0 else 0
                else:
                    price = bid
                current_market = bid if bid > 0 else last

            if price <= 0:
                logging.error("无法获取有效对手价，放弃下单")
                return None

            # 如果提供了基准价，检查当前对手价与基准价的偏差（仅在重试时检查？也可以在第一次检查，但第一次已在外部检查过）
            if base_market_price is not None and attempt > 0:
                deviation = abs(current_market - base_market_price)
                if deviation > tolerance:
                    logging.warning(f"重试时对手价偏离过大({deviation:.2f}>{tolerance:.2f})，停止追单")
                    notifycation.send_dingtalk_message(f"⚠️ 追单中止：对手价偏差 {deviation:.2f} 点")
                    break

            logging.info(f"第{attempt + 1}次尝试下单: {direction} {volume}手 @ {price:.2f}")
            avg_price = self.execute_order_safe(symbol, direction, offset, volume, price, timeout=5)
            if avg_price is not None:
                return avg_price

        return None

    def execute_order_safe(self, symbol: str, direction: str, offset: str,
                           volume: int, limit_price: float, timeout: int = 30) -> Optional[float]:
        try:
            order = self.api.insert_order(symbol, direction, offset, volume, limit_price)
            with self._orders_lock:
                self._orders.append(order)
            self.api.wait_update(deadline=time.time() + 2)
            start_time = time.time()
            while True:
                self.api.wait_update(deadline=time.time() + 2)
                if order.is_error or order.status == "REJECTED":
                    logging.error(f"订单失败: {order.last_msg}")
                    self.logger.log("FAILED", symbol, direction, volume, 0,
                                    ai_reason=f"下单失败: {order.last_msg}")
                    with self._orders_lock:
                        if order in self._orders:
                            self._orders.remove(order)
                    return None
                if order.status == "FINISHED":
                    with self._orders_lock:
                        if order in self._orders:
                            self._orders.remove(order)
                    if order.volume_left == 0:
                        return order.trade_price
                    else:
                        logging.warning(f"订单未完全成交: {order.volume_left}手未成交")
                        return None
                if time.time() - start_time > timeout:
                    logging.error("等待成交超时，尝试撤单")
                    self.api.cancel_order(order)
                    self.api.wait_update(deadline=time.time() + 2)
                    with self._orders_lock:
                        if order in self._orders:
                            self._orders.remove(order)
                    return None
        except Exception as e:
            logging.error(f"下单异常: {e}")
            return None

    def cancel_all_orders(self):
        """撤销所有未成交订单"""
        with self._orders_lock:
            alive_orders = [o for o in self._orders if o.status == "ALIVE"]
        if not alive_orders:
            logging.info("没有需要撤销的活跃订单")
            return
        for order in alive_orders:
            logging.info(f"撤销订单 {order.order_id} ...")
            self.api.cancel_order(order)
        self.api.wait_update(deadline=time.time() + 2)
        with self._orders_lock:
            # 清理已撤销的订单
            self._orders = [o for o in self._orders if o.status == "ALIVE"]
        logging.info(f"已撤销 {len(alive_orders)} 个订单")
    def close_position(self, reason: str, is_emergency: bool = False) -> bool:
        # 防止并发平仓
        if self._closing:
            logging.warning("已有平仓操作正在进行，跳过本次平仓请求")
            return False
        self._closing = True
        """
        平仓操作，返回是否成功。
        若 is_emergency 为 True，表示应急模式，会持续重试直到成功。
        """
        try:
            pos = self.api.get_position(self.symbol)
            if pos.volume_long == 0 and pos.volume_short == 0:
                logging.info("当前无持仓，无需平仓")
                return True

            if pos.volume_long > 0:
                volume = pos.volume_long
                direction_close = 'SELL'
                direction_full = 'LONG'
            elif pos.volume_short > 0:
                volume = pos.volume_short
                direction_close = 'BUY'
                direction_full = 'SHORT'
            else:
                return True

            # ---------- 对手价优化 ----------
            # 获取盘口价格（可能需要先 wait_update 确保盘口数据是最新的）
            self.api.wait_update(deadline=time.time() + 2)
            ask_price = self.im_quote.ask_price1
            bid_price = self.im_quote.bid_price1
            last_price = self.im_quote.last_price

            if direction_full == 'LONG':
                # 卖出平多，最优对手价为买一价
                market_price = bid_price if bid_price > 0 else last_price
            else:
                # 买入平空，最优对手价为卖一价
                market_price = ask_price if ask_price > 0 else last_price

            # 应急模式强制使用对手价；正常模式也优先使用对手价，但若 AI 要求限价则可保留（这里简化处理）
            if is_emergency or market_price > 0:
                limit_price = market_price
                logging.info(f"使用对手价平仓: {limit_price:.2f}")
            else:
                limit_price = last_price if last_price > 0 else 0

            avg_price = self.execute_order_safe(
                symbol=self.symbol,
                direction=direction_close,
                offset='CLOSE',
                volume=volume,
                limit_price=limit_price
            )
            # ---------- 后续处理不变 ----------
            if avg_price is not None:
                # 平仓成功
                entry = current_position['entry_price']
                pnl = (avg_price - entry) * volume * 200 if direction_full == "LONG" else (entry - avg_price) * volume * 200
                account = self.api.get_account()
                if account:
                    balance = account.balance + account.position_profit
                else:
                    balance = 0
                self.logger.log("CLOSE", self.symbol, direction_full, volume, avg_price,
                                pnl=pnl, balance_after=balance, ai_reason=reason)
                logging.info(f"平仓成功: {reason}, 盈亏: {pnl:.2f}")
                self.save_position_state()
                notifycation.send_dingtalk_message(f"IM平仓成功: {reason}, 盈亏: {pnl:.2f}")
                current_position.update({"direction": None, "volume": 0, "entry_price": 0.0})
                return True
            else:
                # 平仓失败
                logging.error(f"平仓失败！当前持仓: {direction_full} {volume}手")
                notifycation.send_dingtalk_message(
                    f"⚠️ 紧急：IM平仓失败！{reason}，持仓 {direction_full} {volume}手，请立即处理！")
                if is_emergency:
                    # 应急模式：短暂等待后递归重试
                    time.sleep(3)
                    return self.close_position(reason, is_emergency=True)
                return False
        finally:
            self._closing = False

    def emergency_close(self, reason: str):
        """
        应急平仓入口：持续尝试直到成功，期间暂停主策略
        """
        logging.critical("启动应急平仓模式...")
        notifycation.send_dingtalk_message(f"🚨 应急平仓启动：{reason}")

        # 设置应急标志，暂停 AI 决策
        self.emergency_mode = True

        while True:
            success = self.close_position(reason + " (应急)", is_emergency=True)
            if success:
                break
            # 若 close_position 本身不递归，则在此处重试
            time.sleep(3)

        self.emergency_mode = False

        logging.info("应急平仓完成，恢复正常运行")
        notifycation.send_dingtalk_message("应急平仓完成，系统恢复")

    # ---------- 换月自动化 ----------
    def rollover_if_needed(self):
        basis_info = self.get_basis_info()
        if basis_info['days_to_expiry'] > 2:
            return
        pos = self.api.get_position(self.symbol)
        if pos.volume_long == 0 and pos.volume_short == 0:
            return
        new_symbol = self._get_next_dominant_im()
        if not new_symbol or new_symbol == self.symbol:
            return
        logging.info(f"开始换月：{self.symbol} → {new_symbol}")

        old_direction = "LONG" if pos.volume_long > 0 else "SHORT"
        old_volume = pos.volume_long if old_direction == "LONG" else pos.volume_short
        old_stop_loss = current_position['stop_loss']
        old_take_profit = current_position['take_profit']

        # 平旧仓
        success = self.close_position("换月平仓")
        if not success:
            logging.error("换月平仓失败，终止换月操作")
            notifycation.send_dingtalk_message("⚠️ 换月平仓失败，请手动处理")
            return
        self.api.wait_update(deadline=time.time() + 2)

        # 计算基差偏移
        old_quote = self.api.get_quote(self.symbol)
        new_quote = self.api.get_quote(new_symbol)
        old_index = self.index_price
        new_index = old_index
        old_basis = old_quote.last_price - old_index if old_quote.last_price else 0
        new_basis = new_quote.last_price - new_index if new_quote.last_price else 0
        basis_shift = new_basis - old_basis

        # 新开仓限价（使用对手价提高成交率）
        if old_direction == "LONG":
            limit_price = new_quote.ask_price1 if new_quote.ask_price1 > 0 else new_quote.last_price
        else:
            limit_price = new_quote.bid_price1 if new_quote.bid_price1 > 0 else new_quote.last_price

        new_stop_loss = old_stop_loss + basis_shift
        new_take_profit = old_take_profit + basis_shift

        # 使用安全下单函数开仓
        avg_price = self.execute_order_safe(
            symbol=new_symbol,
            direction='BUY' if old_direction == 'LONG' else 'SELL',
            offset='OPEN',
            volume=old_volume,
            limit_price=limit_price,
            timeout=30
        )

        if avg_price is not None:
            # 开仓成功
            current_position.update({
                "direction": old_direction,
                "volume": old_volume,
                "entry_price": avg_price,
                "stop_loss": new_stop_loss,
                "take_profit": new_take_profit,
                "last_ai_decision": f"换月从 {self.symbol} 迁移"
            })
            self.symbol = new_symbol
            self.im_quote = self.api.get_quote(new_symbol)
            account = self.api.get_account()
            if account:
                balance = account.balance + account.position_profit
            else:
                balance = 0
            self.logger.log("OPEN", new_symbol, old_direction, old_volume, avg_price,
                            balance_after=balance, ai_reason="换月开仓")
            logging.info(f"换月完成: {old_direction} {old_volume}手 @ {avg_price:.2f}")
            self.save_position_state()
            notifycation.send_dingtalk_message(f"IM换月完成: {old_direction} {old_volume}手，新合约 {new_symbol}")
        else:
            # 开仓失败
            logging.error("换月开仓失败，账户处于空仓状态！")
            notifycation.send_dingtalk_message(
                f"🚨 紧急：IM换月开仓失败！原持仓 {old_direction} {old_volume}手已平，新合约 {new_symbol} 开仓失败，请立即手动处理！")
            # 进入应急模式，暂停后续自动交易
            self.emergency_mode = True

    def _get_next_dominant_im(self) -> str:
        code = self.symbol.split('.')[-1]
        year = 2000 + int(code[2:4])
        month = int(code[4:6])
        if month == 12:
            next_year = year + 1
            next_month = 1
        else:
            next_year = year
            next_month = month + 1
        return f"CFFEX.IM{next_year % 100:02d}{next_month:02d}"

    def _evaluate_overnight_holding(self):
        if not current_position['direction']:
            return

        # 在 _evaluate_overnight_holding 开头加
        # 需要记录开仓时间，但这你目前没有。可简单用 last_ai_decision 时间代替。
        # 更简单的：如果今日换日时间14:30之后才有的持仓，就强制保留。
        now = datetime.now()
        if now.time() >= dt_time(14, 30) and current_position['direction']:
            logging.info("尾盘新开仓，强制保留过夜")
            return

        self._refresh_tech_data()
        self._calculate_fut_atr()
        with self.news_lock:
            news_text = "\n".join([
                f"- {item.get('time', '未知时间')}: {item.get('data', {}).get('content', '无内容')}"
                for item in self.news_cache
            ]) if self.news_cache else "（无重要快讯）"

        # 计算浮动盈亏
        pos = self.api.get_position(self.symbol)
        if current_position['direction'] == 'LONG':
            unreal_pnl = (self.im_quote.last_price - current_position['entry_price']) * current_position['volume'] * 200
        else:
            unreal_pnl = (current_position['entry_price'] - self.im_quote.last_price) * current_position['volume'] * 200

        sys_prompt = """你是一个期货持仓过夜风险评估专家。你的默认立场是**趋势未完，持仓应延续**，只在出现明确不利变化时才平仓。

        **输出要求：**
        - 纯JSON：{"action": "HOLD" | "CLOSE", "reason": "简短理由"}
        - 如果决定 CLOSE，必须指出至少一条客观触发条件被满足；否则必须 HOLD。

        **决策规则（按优先级）：**
        1. **强制CLOSE条件**（满足任一即平仓）：
           - 市场出现重大黑天鹅事件（如战争爆发、交易所紧急停牌等），且该事件直接冲击你的持仓方向。
           - 你的止损或止盈已被触及（但系统已在实时监控，这里仅作为最后一道确认）。
           - 持仓方向的技术结构已明确反转：例如做多时，30分钟K线收盘跌破前低且成交量放大；做空时反之。

        2. **强烈建议CLOSE条件**（满足时应重点考虑，但非必须）：
           - 距休市<5分钟，且浮动亏损已达到账户权益的1%以上，且无明确趋势保护。
           - 重要隔夜新闻（如央行决议、重磅数据）即将公布，且方向不可预测。

        3. **如果以上条件均不满足，你必须 HOLD**，哪怕市场暂时小幅不利于你。

        **持有信心加分项（帮助你在理由中解释为何持有）：**
        - 持仓方向与至少3个周期的均线排列方向一致：+1级信心
        - 价格在开仓后已脱离成本区（盈利>0.3%）且回调未破关键均线：+1级
        - 隔夜风险可控（如无重大事件、VIX稳定、外围市场平静）：+1级

        请在reason中简述当前处于哪一类决策，并提及是否满足上述条件。
        """
        user_prompt = f"""请基于以下信息决定是否持仓过夜：

    ## 当前持仓（价格均为 IM 期货价格）
    - 方向: {current_position['direction']}
    - 手数: {current_position['volume']}
    - 开仓均价（期货）: {current_position['entry_price']:.2f}
    - 当前价格（期货）: {self.im_quote.last_price:.2f}
    - 浮动盈亏: {unreal_pnl:.2f} 元
    - 当前止损（期货）: {current_position['stop_loss']:.2f}
    - 当前止盈（期货）: {current_position['take_profit']:.2f}
    - 开仓理由: {current_position.get('last_ai_decision', '无记录')}

    ## 市场数据
    {self.tech_data_text}

    ## 重要新闻
    {news_text}

    注意：当前时间 {datetime.now().strftime('%H:%M:%S')}，即将收盘。请决策。
    """
        try:
            response = AI_CLIENT.chat(messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt}
            ])
            decision = json.loads(response)
            if decision.get('action') == 'CLOSE':
                self.close_position(f"收盘前平仓（AI建议不过夜，理由：{decision.get('reason')}）")
            else:
                logging.info(f"AI建议持仓过夜，理由：{decision.get('reason')}")
        except Exception as e:
            logging.error(f"过夜评估失败: {e}，默认保留持仓")

    def _is_near_close(self) -> bool:
        """判断当前是否临近休市/收盘（最后5分钟）"""
        now = datetime.now().time()
        # 上午收盘前：11:25-11:30
        if dt_time(11, 25) <= now <= dt_time(11, 30):
            return True
        # 下午收盘前：14:55-15:00
        if dt_time(14, 55) <= now <= dt_time(15, 0):
            return True
        return False

    def _get_yesterday_index_close(self) -> Optional[float]:
        """获取昨日中证1000指数收盘价"""
        try:
            df = self.index_fetcher.get_kline_data(self.index_name, "日线")
            if df is not None and len(df) >= 2:
                return df.iloc[-2]['close']  # 倒数第二根为昨日（因今日K线可能尚未形成）
            else:
                logging.warning("无法获取昨日指数收盘价")
                return None
        except Exception as e:
            logging.error(f"获取昨日指数收盘价失败: {e}")
            return None

    def _post_open_analysis(self):
        """
        开盘后持仓分析（9:25执行）。
        仅当有持仓时调用AI评估是否调整止盈止损。
        若AI建议调整，则更新持仓并保存。
        """
        if not current_position['direction']:
            logging.info("当前空仓，跳过开盘后持仓分析")
            return

        # 刷新数据
        self._update_index_price()  # 今日开盘价
        self._refresh_tech_data()
        self._calculate_fut_atr()
        # 获取昨日收盘基差
        yesterday_index_close = self._get_yesterday_index_close()
        yesterday_im_close = self.im_quote.last_price  # 昨收（期货未开盘时为昨收）

        basis_info = ""
        if yesterday_index_close is not None and yesterday_im_close > 0:
            yesterday_basis = yesterday_im_close - yesterday_index_close
            yesterday_basis_pct = (yesterday_basis / yesterday_index_close) * 100
            basis_info = f"""
    ## 昨日收盘基差（参考）
    - 昨日期货收盘: {yesterday_im_close:.2f}
    - 昨日指数收盘: {yesterday_index_close:.2f}
    - 昨日基差: {yesterday_basis:.2f}点 ({yesterday_basis_pct:.2f}%)
    - 状态: {"贴水" if yesterday_basis < 0 else "升水"}
    """

        sys_prompt = """你是一个风险控制专家。当前为开盘后（9:25），指数已产生开盘价，但期货尚未开盘。
    用户持有IM期货隔夜仓位。请根据指数开盘价、隔夜新闻、技术面数据以及昨日收盘基差，判断是否需要调整现有持仓的止损价或止盈价。
    输出严格JSON格式：
    {
      "adjust_stop_loss": 数字|null,
      "adjust_take_profit": 数字|null,
      "reason": "简短理由"
    }
    如果无需调整，对应字段设为null。"""

        pos_desc = (f"{current_position['direction']} {current_position['volume']}手，"
                    f"开仓均价{current_position['entry_price']:.2f}，"
                    f"当前止损{current_position['stop_loss']:.2f}，止盈{current_position['take_profit']:.2f}")
        with self.news_lock:
            news_all = "\n".join([
                f"- {item.get('time', '未知时间')}: {item.get('data', {}).get('content', '无内容')}"
                for item in self.news_cache
            ]) if self.news_cache else "（无重要快讯）"
        user_prompt = f"""
    ## 指数开盘状态
    - 中证1000指数今日开盘价：{self.index_price:.2f}
    {basis_info}

    ## 当前持仓
    {pos_desc}

    ## 隔夜重要新闻摘要
    {news_all}

    ## 指数技术面数据（包含今日开盘信息）
    {self.tech_data_text}

    请判断是否需要调整止盈/止损。
    """

        try:
            response = AI_CLIENT.chat(messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt}
            ])
            json_match = re.search(r'\{.*\}', response, re.DOTALL)
            if not json_match:
                logging.warning("开盘后分析未返回有效JSON")
                return
            decision = json.loads(json_match.group())

            new_sl = decision.get('adjust_stop_loss')
            new_tp = decision.get('adjust_take_profit')
            changed = False
            if new_sl is not None and new_sl != current_position['stop_loss']:
                current_position['stop_loss'] = new_sl
                self.logger.log("ADJUST_STOP", self.symbol, current_position['direction'],
                                current_position['volume'], new_sl, ai_reason=decision.get('reason', ''))
                logging.info(f"开盘后止损调整为 {new_sl}")
                changed = True
            if new_tp is not None and new_tp != current_position['take_profit']:
                current_position['take_profit'] = new_tp
                self.logger.log("ADJUST_PROFIT", self.symbol, current_position['direction'],
                                current_position['volume'], new_tp, ai_reason=decision.get('reason', ''))
                logging.info(f"开盘后止盈调整为 {new_tp}")
                changed = True
            if changed:
                self.save_position_state()
                notifycation.send_dingtalk_message(
                    f"IM开盘后调整: 止损{new_sl if new_sl else '不变'}, 止盈{new_tp if new_tp else '不变'}, 理由:{decision.get('reason')}")
            else:
                logging.info("开盘后分析：无需调整止盈止损")
        except Exception as e:
            logging.error(f"开盘后分析失败: {e}")

    def check_conditional_order(self):
        """实时检查条件单是否触发，若触发则执行开仓（带滑点保护和重试）"""
        global conditional_order
        if not conditional_order or self.emergency_mode:
            return
        if not self._is_trading_time():
            return

        price = self.im_quote.last_price
        cond = conditional_order
        trigger_type = cond.get('trigger_type')
        trigger_price = cond.get('trigger_price')  # 已在 execute_decision 中转为期货价

        # 1. 检查触发条件
        triggered = False
        if trigger_type == 'PRICE_ABOVE' and price >= trigger_price:
            triggered = True
        elif trigger_type == 'PRICE_BELOW' and price <= trigger_price:
            triggered = True

        if not triggered:
            return

        logging.info(f"条件单触发！类型:{trigger_type}, 触发价:{trigger_price}, 现价:{price}")

        # 2. 立即获取当前对手价（买一 / 卖一），用于偏差检查
        self.api.wait_update(deadline=time.time() + 2)
        cond_action = cond['action']  # "BUY" or "SELL"
        if cond_action == 'BUY':
            market_price = self.im_quote.ask_price1
        else:
            market_price = self.im_quote.bid_price1
        if market_price <= 0:
            market_price = price  # 兜底

        # 3. 偏差检查：对手价与触发价之差不能超过 price_tolerance
        price_tolerance = 3.0  # 0.4 点 = 2 个 IM 最小变动价位，可按需调整
        deviation = abs(market_price - trigger_price)
        if deviation > price_tolerance:
            logging.warning(
                f"条件单触发后滑点过大：对手价 {market_price}, 触发价 {trigger_price}, 偏差 {deviation:.2f} > {price_tolerance}"
            )
            notifycation.send_dingtalk_message(
                f"⚠️ 条件单触发但滑点过大（偏差{deviation:.2f}），已放弃执行：{cond_action} {cond.get('volume', '-')}手"
            )
            conditional_order = None
            self.save_position_state()
            return

        # 4. 清除条件单，防止重复触发
        conditional_order = None
        self.save_position_state()

        cond_dir = "LONG" if cond_action == "BUY" else "SHORT"

        # 5. 反向持仓先平仓
        if current_position['direction'] and current_position['direction'] != cond_dir:
            logging.warning("存在反向持仓，条件单开仓前先平仓")
            self.close_position("条件单开仓前平反向仓位")

        # 6. 同向持仓 → 加仓（使用对手价 + 重试）
        if current_position['direction'] == cond_dir:
            volume = min(cond.get('volume', 1), self.get_max_lots())
            available_lots = self.get_max_lots() - current_position['volume']
            if available_lots <= 0:
                logging.warning("资金不足，条件单加仓失败")
                notifycation.send_dingtalk_message("⚠️ 条件单触发但资金不足无法加仓")
                return
            if volume > available_lots:
                volume = available_lots

            avg_price = self._execute_market_order_with_retry(
                symbol=self.symbol,
                direction='BUY' if cond_action == 'BUY' else 'SELL',
                offset='OPEN',
                volume=volume,
                base_market_price=market_price,  # 初次触发时的对手价，用于重试偏差控制
                tolerance=price_tolerance
            )

            if avg_price is not None:
                old_vol = current_position['volume']
                old_price = current_position['entry_price']
                new_vol = old_vol + volume
                new_avg_price = (old_price * old_vol + avg_price * volume) / new_vol
                current_position.update({
                    "volume": new_vol,
                    "entry_price": new_avg_price,
                    "last_ai_decision": f"条件单加仓: {cond.get('reason', '')}"
                })
                account = self.api.get_account()
                balance = account.balance + account.position_profit if account else 0
                self.logger.log("ADD", self.symbol, cond_dir, volume, avg_price,
                                balance_after=balance, ai_reason=cond.get('reason', ''))
                self.save_position_state()
                notifycation.send_dingtalk_message(
                    f"条件单同向加仓: {cond_action} {volume}手 @ {avg_price:.2f}, 总持仓{new_vol}手"
                )
                logging.info(f"条件单加仓成功: {cond_action} {volume}手, 总{new_vol}手, 均价{new_avg_price:.2f}")
            else:
                logging.error("条件单触发后加仓失败！")
                notifycation.send_dingtalk_message(f"⚠️ 条件单触发但加仓失败: {cond_action} {volume}手")
            return

        # 7. 新开仓（使用对手价 + 重试）
        volume = min(cond.get('volume', 1), self.get_max_lots())
        avg_price = self._execute_market_order_with_retry(
            symbol=self.symbol,
            direction='BUY' if cond_action == 'BUY' else 'SELL',
            offset='OPEN',
            volume=volume,
            base_market_price=market_price,
            tolerance=price_tolerance
        )

        if avg_price is not None:
            current_position.update({
                "direction": "LONG" if cond_action == 'BUY' else "SHORT",
                "volume": volume,
                "entry_price": avg_price,
                "stop_loss": cond['stop_loss'],
                "take_profit": cond['take_profit'],
                "last_ai_decision": f"条件单触发: {cond.get('reason', '')}"
            })
            account = self.api.get_account()
            balance = account.balance + account.position_profit if account else 0
            self.logger.log("OPEN", self.symbol, current_position['direction'], volume, avg_price,
                            balance_after=balance, ai_reason=cond.get('reason', ''))
            self.save_position_state()
            notifycation.send_dingtalk_message(
                f"条件单入场: {cond_action} {volume}手 @ {avg_price:.2f}, 止损{cond['stop_loss']:.2f}"
            )
            logging.info(f"条件单开仓成功: {cond_action} {volume}手 @ {avg_price:.2f}")
        else:
            logging.error("条件单触发后开仓失败！")
            notifycation.send_dingtalk_message(
                f"⚠️ 条件单触发但开仓失败: {cond_action} {volume}手, 请手动处理"
            )

    def save_ai_decision(self, decision: dict):
        """将 AI 原始决策 JSON 追加到 ai_decisions.jsonl"""
        import json
        log_file = "ai_decisions.jsonl"
        record = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "decision": decision
        }
        try:
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record, ensure_ascii=False) + '\n')
        except Exception as e:
            logging.error(f"保存 AI 决策失败: {e}")

    def _is_trading_time(self, now: datetime = None) -> bool:
        """判断当前是否在IM期货交易时段内（日盘+夜盘）"""
        if now is None:
            now = datetime.now()
        if now.weekday() >= 5:
            return False
        t = now.time()
        return (
            (dt_time(9, 30) <= t <= dt_time(11, 30)) or
            (dt_time(13, 0) <= t <= dt_time(15, 0)) or
            (dt_time(21, 0) <= t <= dt_time(23, 0))
        )

    # ---------- 主循环 ----------
    def run(self):
        logging.info("IM AI交易系统启动（指数数据驱动）...")
        self.cancel_all_orders()
        last_decision_time = datetime.now() - timedelta(minutes=15)
        now = datetime.now()
        if self._is_trading_day(now):
            target = now.replace(hour=9, minute=25, second=0, microsecond=0)
            if now < target:
                wait_sec = (target - now).total_seconds()
                logging.info(f"等待 {wait_sec:.0f} 秒至 9:26 执行开盘后分析...")
                time.sleep(wait_sec)
                # 执行前刷新指数价格（此时指数已有开盘价）
                self._update_index_price()
                self._post_open_analysis()
            elif now.time() >= dt_time(9, 26):
                # 如果启动时间晚于 9:25，立即执行
                self._update_index_price()
                self._post_open_analysis()


        # ------------------------------------------------
        try:
            while True:
                # 应急模式跳过正常逻辑
                # 交易时段正常等待，非交易时段1秒超时防止卡死
                if self._is_trading_time():
                    self.api.wait_update()  # 等待行情推送
                else:
                    self.api.wait_update(deadline=time.time() + 1)  # 1秒后超时返回
                now = datetime.now()
                if self.emergency_mode:
                    self.check_stop_profit()
                    time.sleep(1)
                    continue

                # 1. 高频止损止盈检查
                # 条件单检查（每tick）
                self.check_conditional_order()
                self.check_stop_profit()

                # 收盘前过夜评估（交易日14:55执行一次）
                if self._is_trading_day(now) and now.hour == 14 and now.minute >= 55:
                    self._evaluate_overnight_holding()
                    last_decision_time = now

                # 每15分钟触发AI决策
                if (now - last_decision_time).total_seconds() >= 900:
                    if self._is_near_close():
                        logging.info("临近收盘，跳过本次AI决策以避免无效报单")
                        last_decision_time = now  # 更新时间戳，防止反复跳过
                    elif self._is_trading_time(now):  # ✅ 新增交易时段判断
                        last_decision_time = now
                        self._update_index_price()
                        logging.info("触发15分钟AI决策...")
                        self._refresh_tech_data()
                        self._calculate_fut_atr()
                        sys_prompt, user_prompt = self.build_ai_decision_prompt()
                        try:
                            response = AI_CLIENT.chat(messages=[
                                {"role": "system", "content": sys_prompt},
                                {"role": "user", "content": user_prompt}
                            ])
                            # 尝试提取JSON
                            json_match = re.search(r'\{.*\}', response, re.DOTALL)
                            if json_match:
                                decision = json.loads(json_match.group())
                                self.save_ai_decision(decision)  # ← 新增这一行
                                self.execute_decision(decision)
                            else:
                                logging.warning("AI返回无有效JSON")
                        except Exception as e:
                            logging.error(f"AI决策失败: {e}")
                    else:
                        # 非交易时段，仅更新时间戳，避免频繁无效判断
                        last_decision_time = now
                        logging.debug("非交易时段，跳过AI决策")

                self.rollover_if_needed()


        except KeyboardInterrupt:
            logging.info("收到退出信号")
        finally:
            self.stop()

    def stop(self):
        self.cancel_all_orders()
        self.news_thread_running = False
        if hasattr(self, 'api'):
            self.api.close()
        self.save_position_state()
        logging.info("系统已安全退出")


if __name__ == "__main__":
    system = IMTradingSystem()
    system.run()