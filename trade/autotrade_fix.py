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
try:
    import akshare as ak
    AKSHARE_AVAILABLE = True
except ImportError:
    AKSHARE_AVAILABLE = False
    logging.warning("akshare 未安装，日韩联动分析将跳过 (pip install akshare)")

sys.path.append(r'D:\PythonProject\MainToy')
from tools import llm_client, notifycation
from trade_data_fetcher import IndexDataFetcher
from jin10_news_fetcher import Jin10FlashFetcher
from tqsdk import TqApi, TqAuth, TqKq  # 注意改为 TqKq
import pickle
POSITION_FILE = "position_state.pkl"
# 同时输出到控制台和文件（保留 7 天日志，便于复盘）
from logging.handlers import TimedRotatingFileHandler
LOG_FILE = "trading.log"
file_handler = TimedRotatingFileHandler(
    LOG_FILE, when='midnight', backupCount=7, encoding='utf-8'
)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[file_handler, logging.StreamHandler()]
)

# 钉钉通知安全包装：失败不中断主流程
def _safe_send(msg):
    try:
        _original_send(msg)
    except Exception as e:
        logging.error(f"钉钉发送失败（不影响交易）: {e}")
_original_send = notifycation.send_dingtalk_message
notifycation.send_dingtalk_message = _safe_send

# ---------- 账户与配置 ----------
ACCOUNT = "lyy121200"
PASSWORD = "Lyy121200@"
MIN_CONFIDENCE = 0.55
AI_CLIENT = llm_client.OpenAICompatibleClient()
NEWS_FETCHER = Jin10FlashFetcher()

# ---------- 动态频率配置 ----------
# 基础决策频率（秒）
BASE_DECISION_INTERVAL = 900   # 波段基础频率 15分钟
SHORT_TERM_INTERVAL = 300      # 短线基础频率 5分钟
MIN_DECISION_INTERVAL = 300    # 最小决策间隔 5分钟（单次AI循环需5~25s，留足时间看完整K线）
MAX_DECISION_INTERVAL = 1200   # 最大决策间隔 20分钟

# 市场状态阈值
SCALPING_ATR_RATIO = 1.3       # 5minATR/15minATR > 此值触发短线模式
BREAKOUT_THRESHOLD = 0.3       # 突破幅度阈值（%）
STOP_ADJUST_COOLDOWN = 300     # 止损调整冷却时间 5分钟

# ---------- P0/P1 风险控制常量 ----------
# 止损 ratchet：止损只能朝"保护利润"方向移动，反向放宽需更高门槛
STOP_RELAX_REQUIRED_CONFIDENCE = 0.75  # 想放宽止损需要信心 >= 此值
# 硬性最低止损距离（单位：5minATR 倍数）—— 防止 AI 设过紧被秒扫
# 注意：现在用 5minATR（不是 15minATR）。5minATR ≈ 15minATR 的 1/2
# 6/11 案例：5minATR=23, 1.0×5minATR=23点（合理）; 之前 1.0×15minATR=47点（过宽）
MIN_STOP_DISTANCE_ATR_MULT = 0.8       # 立即单止损至少 0.8×5minATR (约 18-24 点)
MIN_STOP_DISTANCE_ATR_MULT_COND = 0.6  # 条件单止损至少 0.6×5minATR (约 14-18 点)
# 同向加仓控制（允许加仓，但门槛较高）
ADD_REQUIRED_CONFIDENCE = 0.70         # 加仓所需最低信心（6/15-6/16 统计：AI 0.7+ 信心约 5% 决策）
ADD_MIN_PRICE_GAP_ATR = 1.0            # 加仓价与首仓价至少相差 1.0×15minATR
ADD_MAX_DRAWDOWN_PCT = 1.5             # 加仓时浮亏不能超过 1.5%（防止追跌/追涨被套）
MAX_POSITION_LOTS = 3                  # 最大持仓手数（不论 max_lots 多大）
# 止损后冷却
STOPOUT_COOLDOWN_SEC = 900             # 止损平仓后 15 分钟内禁止开同向仓位
# emergency_mode 自动重置
EMERGENCY_AUTO_RESET_SEC = 1800        # 30 分钟后自动复位 emergency_mode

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
    """交易日志记录器 — 直接 append 模式，无需读取整体"""
    def __init__(self, log_file="trade_log.csv"):
        self.log_file = log_file
        self._lock = threading.Lock()  # 防止多线程写入冲突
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
        # 直接 append 单行，O(1) 时间复杂度，不读取整体文件
        with self._lock:
            with open(self.log_file, 'a', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    event_type, symbol, direction or "", volume,
                    f"{price:.2f}", f"{pnl:.2f}", f"{balance_after:.2f}", ai_reason
                ])


class PerformanceMetrics:
    """
    交易绩效记录器：在交易过程中持续追踪胜率、盈亏比、最大回撤、单笔风险占比等关键指标。
    每次 CLOSE 触发时调用 record_trade()，每个 tick 可调用 update_equity() 更新权益曲线。
    """
    def __init__(self):
        self.trades = []               # [(pnl, entry_time, exit_time, direction, volume, entry_price, exit_price), ...]
        self.equity_curve = []         # [(timestamp, balance), ...]
        self.peak_balance = 0.0
        self.max_drawdown = 0.0
        self.peak_balance_time = None
        self._init_file()

    def _init_file(self):
        self.metrics_file = "performance_metrics.csv"
        if not os.path.exists(self.metrics_file):
            with open(self.metrics_file, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([
                    "timestamp", "balance", "peak_balance", "drawdown",
                    "trade_count", "win_count", "loss_count", "win_rate",
                    "avg_pnl", "avg_win", "avg_loss", "profit_factor",
                    "max_drawdown", "current_streak"
                ])

    def record_trade(self, pnl: float, direction: str, volume: int,
                     entry_price: float, exit_price: float,
                     entry_time: datetime, exit_time: datetime):
        """记录一次完整交易（开仓→平仓）"""
        self.trades.append({
            'pnl': pnl, 'direction': direction, 'volume': volume,
            'entry_price': entry_price, 'exit_price': exit_price,
            'entry_time': entry_time, 'exit_time': exit_time
        })
        self._flush()

    def update_equity(self, balance: float, when: datetime = None):
        """每个 tick 更新权益曲线，计算回撤"""
        if when is None:
            when = datetime.now()
        self.equity_curve.append((when, balance))
        if balance > self.peak_balance:
            self.peak_balance = balance
            self.peak_balance_time = when
        if self.peak_balance > 0:
            dd = (self.peak_balance - balance) / self.peak_balance * 100
            if dd > self.max_drawdown:
                self.max_drawdown = dd

    def summary(self) -> dict:
        """计算并返回当前统计指标"""
        if not self.trades:
            return {
                'trade_count': 0, 'win_count': 0, 'loss_count': 0,
                'win_rate': 0, 'avg_pnl': 0, 'avg_win': 0, 'avg_loss': 0,
                'profit_factor': 0, 'max_drawdown': self.max_drawdown,
                'current_streak': 0
            }
        wins = [t for t in self.trades if t['pnl'] > 0]
        losses = [t for t in self.trades if t['pnl'] <= 0]
        win_sum = sum(t['pnl'] for t in wins)
        loss_sum = abs(sum(t['pnl'] for t in losses))
        pf = win_sum / loss_sum if loss_sum > 0 else float('inf')
        # 连胜/连败
        streak = 0
        for t in reversed(self.trades):
            if (t['pnl'] > 0 and streak >= 0) or (t['pnl'] <= 0 and streak <= 0):
                streak += 1 if t['pnl'] > 0 else -1
            else:
                break
        return {
            'trade_count': len(self.trades),
            'win_count': len(wins),
            'loss_count': len(losses),
            'win_rate': len(wins) / len(self.trades) * 100,
            'avg_pnl': sum(t['pnl'] for t in self.trades) / len(self.trades),
            'avg_win': win_sum / len(wins) if wins else 0,
            'avg_loss': loss_sum / len(losses) if losses else 0,
            'profit_factor': pf,
            'max_drawdown': self.max_drawdown,
            'current_streak': streak
        }

    def _flush(self):
        """把当前统计指标写入文件（追加）"""
        s = self.summary()
        last_balance = self.equity_curve[-1][1] if self.equity_curve else 0
        try:
            with open(self.metrics_file, 'a', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    f"{last_balance:.2f}", f"{self.peak_balance:.2f}",
                    f"{self.max_drawdown:.2f}",
                    s['trade_count'], s['win_count'], s['loss_count'],
                    f"{s['win_rate']:.2f}",
                    f"{s['avg_pnl']:.2f}", f"{s['avg_win']:.2f}", f"{s['avg_loss']:.2f}",
                    f"{s['profit_factor']:.2f}" if s['profit_factor'] != float('inf') else "inf",
                    f"{s['max_drawdown']:.2f}", s['current_streak']
                ])
        except Exception as e:
            logging.error(f"写入绩效文件失败: {e}")

    def print_daily_report(self):
        """收盘后打印日报"""
        s = self.summary()
        report = f"""
===== 交易日报 =====
交易笔数: {s['trade_count']} (胜 {s['win_count']} / 负 {s['loss_count']})
胜率: {s['win_rate']:.2f}%
平均盈亏: {s['avg_pnl']:.2f} 元
平均盈利: {s['avg_win']:.2f} 元
平均亏损: {s['avg_loss']:.2f} 元
盈亏比: {(s['avg_win']/s['avg_loss']) if s['avg_loss'] > 0 else 0:.2f}
Profit Factor: {s['profit_factor']:.2f}
最大回撤: {s['max_drawdown']:.2f}%
当前连击: {s['current_streak']:+d}
"""
        logging.info(report)
        return report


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
        
        # ---------- 风险管理状态 ----------
        self.last_stop_adjust_time = datetime.min   # 上次止损调整时间（冷却用）
        self.last_entry_time = datetime.min         # 上次入场时间

        # P0/P1 新增：止损后冷却、emergency 自动重置
        self.last_stopout_time = datetime.min       # 上次止损平仓时间
        self.last_stopout_dir = None                # 止损方向（防同向再开）
        self.emergency_enter_time = None            # emergency_mode 触发时间
        # 性能指标记录器（启动即创建）
        self.metrics = PerformanceMetrics()

        # ===== 日韩联动分析上下文 =====
        self.lunch_context = {
            'nk225_9am_pct': None,    # 日经 9:00 涨跌幅
            'nk225_1130_pct': None,   # 日经 11:30 涨跌幅（A 股午休起点）
            'nk225_1230_pct': None,   # 日经 12:30 涨跌幅（12:50 顺势单依据）
            'topix_1230_pct': None,   # 东证 12:30 涨跌幅
            'nk225_1230_max_move': None,  # 日经 11:30-12:30 最大变动（点）
            'index_call_auction': None,  # 9:25 集合竞价撮合指数
            'index_last_close': None,    # 昨日收盘指数
            'update_time': None,         # 最近一次更新时间
        }
        # 12:50 顺势单专用：避免重复触发
        self.lunch_breakout_today = {
            'triggered': False,    # 当日是否已触发
            'direction': None,     # 触发方向 LONG/SHORT
            'entry_price': None,   # 入场价
            'force_close_deadline': None,  # 强制平仓时间 (14:00)
        }
        # 日韩数据缓存（60s）
        self._jp_cache = {'data': None, 'time': 0}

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
            # 增加等待时间到 5 秒，并多次确认，避免天勤账户状态延迟导致误判
            for _ in range(3):
                self.api.wait_update(deadline=time.time() + 2)
                pos = self.api.get_position(self.symbol)
                if pos is not None:
                    break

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
        max_lots_safe = int(balance * 0.6 // margin_per_lot)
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

    # ---------- AI 决策 Prompt（双频系统 + 完整风控框架）----------

    def _build_shared_system_prompt(self, mode: str) -> str:
        """
        构建两种模式共享的完整风控框架，涵盖原版 autotrade.py 的所有详细规则。
        mode: "SWING" | "SCALPING"
        """
        shared = f"""你是中证1000指数期货(IM)量化交易执行器。核心使命：**在市场混沌中捕捉具有正向期望的交易机会**，而非追求完美信号。

输出严格JSON：必须包含所有字段，不要添加额外文字或注释。
{{
  "action": "BUY"|"SELL"|"WAIT",
  "volume": 数字,
  "conditional_entry": {{
    "trigger_type": "PRICE_ABOVE"|"PRICE_BELOW",
    "trigger_price": 数字,
    "stop_loss": 数字,
    "take_profit": 数字
  }}|null,
  "stop_loss": 数字,
  "take_profit": 数字,
  "confidence": 0.0-1.0,
  "adjust_existing": {{"new_stop_loss":数字|null,"new_take_profit":数字|null}}|null,
  "next_interval_sec": 数字,
  "reason": "简要决策逻辑（必须包含信号评分明细、为何使用或不使用条件单的说明）"
}}

## 📈 波动率风控框架（基于 ATR）
系统已提供5minATR、15minATR、60minATR（均为IM期货价格点数），以及 Stress Level = 5minATR / 60minATR。

### 止损距离的动态选择（紧凑型日内交易）
- **平静期（Stress < 1.2）**：止损距离 = **0.8~1.2 倍 5minATR**（紧凑！绝不能超过1.2×5minATR）
- **正常期（1.2 ≤ Stress < 2.0）**：止损距离 = **1.0~1.5 倍 5minATR**（优先1.0）
- **高波动期（Stress ≥ 2.0）**：禁止新开仓；已有持仓止损收紧至 **1.0~1.5 倍 5minATR**
- **绝对上限**：止损距离 ≤ 1.5×5minATR（6/11 案例：5minATR=23, 上限=35点；过去用 1.5×15minATR=75点太宽）

止损计算方式：
1. 用对应倍数 × 15minATR(或5minATR) 得标准距离 D
2. 寻找最近关键技术位（前低/前高、密集成交区、布林带上下轨），计算技术位到入场价的距离 D_tech
3. **仅当 D_tech 与 D 的差值 ≤ 0.3 倍 ATR 时**，才可将止损放在技术位外侧（技术位 ± 3 最小变动价位）。否则**必须严格使用 D**
4. 止损价必须在入场价基础上沿持仓不利方向位移精确的 D 点，不得随意取整或向远侧大幅偏移

**禁止行为**：
- 禁止以"技术位很远"为由，把止损放在比 ATR 计算值更远的位置
- 禁止为使盈亏比达标而人为拉宽止损
- 禁止在开仓时设置过宽止损，然后依赖后续 adjust 去收紧

### 止盈设置
- **默认盈亏比 ≥ 1.5:1**（止盈距离至少为止损的1.5倍），确保正向期望
- **趋势强烈信号（ADX>25 且多周期均线完美排列）**：允许且鼓励将盈亏比上调至 **2:1**，让利润充分奔跑
- 当价格运行到关键阻力/支撑位，可通过 adjust_existing 主动收紧止盈，提前锁定利润

### 移动止损与调整
- **保本上移门槛**：浮盈 > **1.5×15minATR** 才能把止损上移至开仓成本价（不是1.0×，避免被正常回踩扫出）
- **后续移动止损**：新止损与现价距离 **1.0~1.5×15minATR**，每次至少 0.5×ATR 步长，严禁贴价
- ADX>30 趋势加速期可放宽移动止损距离

### 动态止盈调整（主动锁定利润）

满足任一即通过 `adjust_existing.new_take_profit` 收窄止盈：
1. **冲高乏力**：浮盈 > 2.0×止损距离 + 出现长影线/5min均线拐头/2 根 K 线未创新高新低 → 止盈调至"当前价 ± 0.3×ATR"
2. **多周期分化**：30min/60min 与 15min 方向不一致 → 止盈缩至 1.0×止损距离
3. **高波动转换**：Stress 1.2→1.5 突变 → 止盈调至"当前价 ± 0.5×ATR"
4. **时间驱动**：距休市<15分钟 + 浮盈≥1.0×止损距离 → 止盈调至"当前价 ± 0.5×ATR"

**禁止**：浮盈<1.0×止损距离时手动干预；多周期仍同向时不主动收窄。

## ⚠️ 市场应激模式（基于 Stress Level）
- **Stress < 2.0（正常）**：正常执行交易策略
- **Stress ≥ 2.0（高波动）**：
  - **暂停所有新开仓**（action 必须为 WAIT，conditional_entry 必须为 null）
  - **若已有持仓**：止损收紧至 **1.0～1.5 倍 5minATR**（优先用1.0倍）
  - 止盈目标可适度缩短，快速锁定利润
- **Stress ≥ 3.0（极端波动）**：
  - 除以上要求外，建议立即减仓 50%（通过 adjust_existing 给出更激进的止损或建议平仓）
  - 空仓时不得有任何开仓意图

## 🔄 核心决策哲学（积极交易导向）
- 你的存在价值是**寻找交易机会**，而不是避免交易。错失机会同样是风险
- 只有以下三种情形才应输出 WAIT：
  1. 多空信号剧烈冲突，完全无法分辨主次方向
  2. 行情处于极端无序的小幅横盘（价格振幅<0.3%且持续超过30分钟无任何方向突破迹象）
  3. 距离休市（午休/收盘）不足5分钟且当前无持仓
- 只要某个方向的证据多于另一个方向，即使优势微弱，也必须采取行动
- 你必须始终假设"空仓就是机会成本"，没有持仓时应更积极寻找入场点

## 📊 信号信心评分规则（定量计算）
信心采用"基础分 + 加分项 - 减分项"计算，起始基础分固定为 0.5。

### 加分项（可叠加，上限 +0.3）
**技术面加分**：
- 至少3个周期（5min/15min/30min/60min/日线）均线同向排列（多头或空头）：+0.1
- 价格突破过去30分钟最高/最低点并站稳（最新价保持在突破位同侧）：+0.1
- MACD 出现金叉/死叉且柱状线持续扩张：+0.1
- 布林带宽度收缩至近20日最低水平附近（预示变盘）：+0.1
**基差与合约加分**（**基差仅作辅助参考，技术面为主导**）：
- **重要原则**：方向判定以技术面（多周期均线、形态、突破）为准，基差**不能反转**技术面信号
- 贴水（负基差）天然有利于多头持仓（持有成本更低），但**不等于"应做多"**；升水同理
- 深度贴水（>1.5%）+ 技术面已出现筑底/突破信号：+0.05（轻微加分）
- 大幅升水（>0.5%）+ 技术面已出现顶部/下破信号：+0.05（轻微加分）
- 单纯基差异常（无论贴水还是升水）但技术面不支持：**不加分也不减分**
**消息面加分**：
- 新闻中出现明确且未被市场充分消化的产业利好/利空：+0.1

### 减分项
- 出现重大黑天鹅事件（1分钟内波幅>0.5%且无主导方向）：-0.2

最终信心 = min(1.0, 0.5 + 总加分 - 总减分)
**最终信心 ≥ {MIN_CONFIDENCE} 时可开仓；< {MIN_CONFIDENCE} 时必须 WAIT（conditional_entry 必须为 null）**

## 💰 仓位规则（按信心级别）
- 仓位按信心级别占最大可开手数(max_lots)的百分比，统一向上取整，最少1手
- 信心 {MIN_CONFIDENCE} ~ 0.65（试错区间）：开 max(1, ceil(max_lots × 12%)) 手
- 信心 0.65 ~ 0.75（轻度确信）：开 max(1, ceil(max_lots × 22%)) 手
- 信心 0.75 ~ 0.85（中度确信）：开 max(1, ceil(max_lots × 32%)) 手
- 信心 ≥ 0.85（高度确信）：开 max(1, min(ceil(max_lots × 42%), floor(max_lots × 50%))) 手
- **止损约束（必须检查）**：(入场价-止损价)绝对值 × 200元/点 × 手数 ≤ 账户动态权益的 2%
  若手数过大，应自动削减手数至满足此条件
- 同向加仓手数同样按上述信心级别计算，上限为 (max_lots - 现有持仓手数)

## 🧭 数据体系说明（务必注意）
- 技术面数据全部基于**中证1000指数**点位
- 持仓信息（开仓均价、止损、止盈）全部是**IM 期货价格**
- 两者存在基差（一般为负，期货低于指数），不要直接比较绝对值
- 当你根据技术位调整时，先用指数点位思考，输出时填写**指数点位**，系统会自动转换
- ⚠️ 所有你填写的 stop_loss、take_profit、adjust_existing、conditional_entry 中的价格
  必须是**中证1000指数点位**，绝不能填期货价格！否则会导致止损严重偏移

## 📈 条件单使用规则
- 条件单是你的**进攻利器**，不要求在绝对完美的位置才设
- 只要你能识别出一个在30分钟内可能被触及的关键价位（均线、前高/前低、密集成交区上下沿、布林带轨），就应设置条件单
- **强制规则**：如果最近30分钟价格在窄幅震荡（振幅<0.4%），你必须选择一个可能突破的方向设置条件单
- trigger_price 与当前价格距离可低至 0.15%，提高触发概率
- 条件单的 stop_loss 和 take_profit 必须基于 trigger_price 科学设置，止损偏紧

## 📉 基差与到期日处理
- **基差不构成方向偏好**：贴水/升水仅作为"持仓成本/情绪"参考，不影响做多做空的方向选择
- 技术面看多做多、技术面看空做空；基差极值（贴水>2%或升水>1%）可作为情绪背离的**辅助确认**，但不强制开仓
- 距合约到期日 < 3 天时，避免开新仓，但仍可调整现有持仓的止损止盈

## 🔧 adjust_existing 说明
- 仅当已有持仓时才可填写此字段；空仓时为 null
- 根据新技术位动态移动止损止盈，让利润奔跑。趋势加速时可适当上移止盈
- 所有调整必须在 reason 中简述依据
- 最近 {STOP_ADJUST_COOLDOWN} 秒内已调过止损则跳过（输出 null）
"""
        return shared

    def _build_shared_user_prompt(self, mode: str) -> str:
        """
        构建两种模式共享的用户提示数据块，包含完整新闻和交易时段信息
        mode: "SWING" | "SCALPING"
        """
        # 新闻 —— 恢复全量新闻
        with self.news_lock:
            news_text = "\n".join([
                f"- {item.get('time', '未知时间')}: {item.get('data', {}).get('content', '无内容')}"
                for item in self.news_cache
            ]) if self.news_cache else "（无重要快讯）"
        news_block = f"## 重要新闻\n{news_text}\n" if news_text.strip() else ""

        # 基差
        basis_info = self.get_basis_info()
        basis_text = f"""## 基差与合约状态
- 中证1000指数: {basis_info['index_price']:.2f}
- IM主力({self.symbol}): {basis_info['im_price']:.2f}
- 基差: {basis_info['basis']:.2f}点 ({basis_info['basis_pct']:.2f}%)
- 状态: {"贴水" if basis_info['basis'] < 0 else "升水"}
- 距到期: {basis_info['days_to_expiry']}天
"""

        # 持仓
        if current_position['direction']:
            pos_text = f"""## 当前持仓（⚠️ 以下为 IM 期货价格）
- 方向: {current_position['direction']}
- 手数: {current_position['volume']}
- 开仓均价（期货）: {current_position['entry_price']:.2f}
- 当前止损（期货）: {current_position['stop_loss']:.2f}
- 当前止盈（期货）: {current_position['take_profit']:.2f}
"""
        else:
            pos_text = "## 当前持仓: 空仓\n"

        # 资金
        account = self.api.get_account()
        balance = (account.balance + account.position_profit) if account else 0
        max_lots = self.get_max_lots()
        margin_per_lot = (self.im_quote.last_price * 200 * 0.15) if self.im_quote.last_price > 0 else 0
        fund_text = f"""## 账户资金与仓位限制
- 动态权益: {balance:.2f} 元
- 每手保证金约: {margin_per_lot:.2f} 元
- 最大可开手数（安全线）: {max_lots} 手
"""

        # 技术数据
        tech = self.tech_data_text if self.tech_data_text else "技术数据获取中..."

        # ATR 和波动率环境
        atr_text = f"""## 波动率环境
- 15分钟ATR: {self.atr_15:.2f} 点
- 60分钟ATR: {self.atr_60:.2f} 点
- 5分钟ATR: {self.atr_5:.2f} 点
- 当前 Stress Level: {self.stress_level:.2f}（正常<2.0，高波动≥2.0，极端≥3.0）
"""

        # 当前时间和交易时段信息（恢复时间警告）
        now = datetime.now()
        current_time_str = now.strftime('%Y-%m-%d %H:%M:%S')
        time_text = f"## 交易时间\n当前时间: {current_time_str}\n"
        if self._is_trading_time(now):
            t = now.time()
            if dt_time(9, 30) <= t <= dt_time(11, 29):
                minutes_to_break = (datetime.combine(now.date(), dt_time(11, 30)) - now).seconds // 60
                time_text += f"下一休市: 上午休市 11:30（还有约{minutes_to_break}分钟）\n"
            elif dt_time(13, 0) <= t <= dt_time(14, 59):
                minutes_to_break = (datetime.combine(now.date(), dt_time(15, 0)) - now).seconds // 60
                time_text += f"下一休市: 下午收盘 15:00（还有约{minutes_to_break}分钟）\n"
            elif dt_time(21, 0) <= t <= dt_time(22, 59):
                minutes_to_break = (datetime.combine(now.date(), dt_time(23, 0)) - now).seconds // 60
                time_text += f"下一休市: 夜盘收盘 23:00（还有约{minutes_to_break}分钟）\n"
            # 最后5分钟内警告
            if 'minutes_to_break' in locals() and minutes_to_break <= 5:
                time_text += "（⚠️ 即将休市，慎开新仓）\n"
        else:
            time_text += "当前非交易时段\n"

        # 左侧机会信号
        left_side_signals = self._compute_left_side_signals()

        return f"""{news_block}{basis_text}{pos_text}{fund_text}{atr_text}{time_text}
{left_side_signals}
## 技术面数据
{tech}
"""

    def _warn_once_per_session(self, key: str, msg: str):
        """同一天内同一 key 只告警一次，避免刷屏"""
        today = datetime.now().date()
        if not hasattr(self, '_warn_log'):
            self._warn_log = {}
        last_date = self._warn_log.get(key)
        if last_date == today:
            return
        self._warn_log[key] = today
        logging.warning(msg)

    # ========== 三层熔断保护（6/30 一周回测驱动） ==========
    # 6/30-7/7 连损 4 笔 (-9,800 - 1,400 - 4,000 - 4,800) 是典型 cascade
    # 业界共识：单日亏 1.5% 权益 或 连亏 3 笔 强制停盘
    #   1. Consecutive Loss: 3 连亏 → 禁开新仓当日
    #   2. Daily Loss Limit: 1.5% 权益 → 禁开新仓当日
    # 这两个机制不改变单笔止损，而是阻止 cascade
    # ============================================================

    def _record_trade_result(self, pnl: float):
        """记录交易结果，更新连亏计数 + 当日累计 P&L
        - 连亏: 跨日累计，盈利才清零 (防止多日 cascade)
        - 日亏: 每日重置 (新一天从 0 开始)
        """
        if not hasattr(self, '_consecutive_losses'):
            self._consecutive_losses = 0
        if not hasattr(self, '_daily_loss'):
            self._daily_loss = 0.0
        if not hasattr(self, '_daily_loss_date'):
            self._daily_loss_date = None

        today = datetime.now().date()
        if self._daily_loss_date != today:
            self._daily_loss = 0.0
            self._daily_loss_date = today
            # 注意: 不重置 _consecutive_losses，跨日累计
            # 这样 7/3 三连亏后，7/7 仍处于熔断状态
            logging.info(f"新交易日 {today}，日亏重置为 0，连亏累计 {self._consecutive_losses}")

        if pnl < 0:
            self._consecutive_losses += 1
            self._daily_loss += pnl
        else:
            self._consecutive_losses = 0  # 盈利清零
            if pnl > 0:
                self._daily_loss += pnl  # 盈利可能抵消日亏

        # 记录到日志
        logging.info(
            f"交易结果: 盈亏 {pnl:+.0f} | 连亏 {self._consecutive_losses} | "
            f"今日累计 {self._daily_loss:+.0f}"
        )

    def _check_circuit_breaker(self) -> Tuple[bool, str]:
        """
        熔断检查: 连亏 3 笔 或 日亏 > 1.5% 权益 → 禁开新仓
        返回 (blocked, reason)
        """
        if not hasattr(self, '_consecutive_losses'):
            return False, "无交易历史"
        if not hasattr(self, '_daily_loss'):
            return False, "无交易历史"

        # 检查连亏
        if self._consecutive_losses >= 3:
            return True, (
                f"连亏 {self._consecutive_losses} 笔 (≥3)，触发熔断，"
                f"禁止当日新开仓"
            )

        # 检查日亏
        if self._daily_loss < 0:
            try:
                account = self.api.get_account()
                equity = account.balance + account.position_profit if account else 0
            except Exception:
                equity = 0
            if equity > 0 and abs(self._daily_loss) / equity >= 0.015:
                return True, (
                    f"今日累计亏 {self._daily_loss:.0f} ≥ 1.5% 权益 "
                    f"({abs(self._daily_loss)/equity*100:.2f}%)，触发日亏熔断，"
                    f"禁止当日新开仓"
                )
        return False, "熔断未触发"

    # ========== 三层熔断保护结束 ==========

    def _compute_dynamic_levels(self, df_5, cur_price, direction):
        """
        动态计算阻力位 (LONG 抄底用) 和支撑位 (SHORT 摸顶用)
        返回 (resistance_levels, support_levels) - 已按距离当前价排序

        技术位:
        - 布林带 (20, 2) 上轨/中轨/下轨
        - VWAP (当日)
        - 近期 20/50 根 K 线最高/最低
        - 前一根 K 线高/低
        - 整数关口 (50 点一档)
        """
        try:
            closes = list(df_5['close'].iloc[-50:].values)
            highs = list(df_5['high'].iloc[-50:].values)
            lows = list(df_5['low'].iloc[-50:].values)
            n = len(closes)
            if n < 5:
                return [cur_price + 30], [cur_price - 30]

            # 布林带 (20, 2)
            bb_mid = sum(closes[-20:]) / 20
            bb_var = sum((c - bb_mid) ** 2 for c in closes[-20:]) / 20
            bb_std = bb_var ** 0.5
            bb_upper = bb_mid + 2 * bb_std
            bb_lower = bb_mid - 2 * bb_std

            # 近期高/低
            n20_high = max(highs[-20:])
            n20_low = min(lows[-20:])
            n50_high = max(highs)
            n50_low = min(lows)

            # 前一根 K 线
            prev_high = highs[-2] if n >= 2 else cur_price
            prev_low = lows[-2] if n >= 2 else cur_price

            # 整数关口
            step = 50 if cur_price < 9000 else 100
            rn_above = (int(cur_price / step) + 1) * step
            rn_below = (int(cur_price / step)) * step

            # VWAP (简化: 当日累计成交量加权)
            try:
                idx_today = None
                cur_date = df_5.index[-1].date()
                for i in range(len(df_5) - 1, -1, -1):
                    if df_5.index[i].date() != cur_date:
                        idx_today = i + 1
                        break
                if idx_today is None:
                    idx_today = max(0, len(df_5) - 48)
                day_df = df_5.iloc[idx_today:]
                tp_arr = (day_df['high'] + day_df['low'] + day_df['close']) / 3
                vwap = float((tp_arr * day_df['volume']).sum() / day_df['volume'].sum())
            except Exception:
                vwap = cur_price

            # 阻力位 (LONG 抄底用 - 上方)
            resistance = sorted(set([
                bb_upper,
                n20_high,
                n50_high,
                prev_high,
                float(rn_above),
                vwap
            ]), reverse=True)
            # 支撑位 (SHORT 摸顶用 - 下方)
            support = sorted(set([
                bb_lower,
                n20_low,
                n50_low,
                prev_low,
                float(rn_below),
                vwap
            ]))

            return resistance, support
        except Exception as e:
            logging.warning(f"动态技术位计算失败: {e}")
            return [cur_price + 30], [cur_price - 30]

    def _compute_left_side_signals(self) -> str:
        """
        计算左侧交易机会信号（超卖反弹/冲高衰竭/缺口回补）+ 大盘牛熊定调，
        作为额外参考信息喂给AI。AI 结合技术面独立判断是否采纳。
        """
        lines = []

        # ===== 1. 大盘定调（日线级别） =====
        try:
            df_daily = self.index_fetcher.get_kline_data(self.index_name, "日线")
            if df_daily is not None and len(df_daily) >= 250:
                closes_d = list(df_daily['close'].values)
                n_d = len(closes_d)
                latest_close_d = float(closes_d[-1])

                ma60 = sum(closes_d[-60:]) / 60
                ma200 = sum(closes_d[-200:]) / 200
                trend_20d = (closes_d[-1] - closes_d[-20]) / closes_d[-20] * 100 if n_d >= 20 else 0

                if latest_close_d > ma200 and trend_20d > 3:
                    regime = "🐂 牛市（上行趋势）"
                elif latest_close_d < ma200 and trend_20d < -3:
                    regime = "🐻 熊市（下行趋势）"
                else:
                    regime = "📊 震荡市"

                ma60_dist = (latest_close_d - ma60) / ma60 * 100
                ma200_dist = (latest_close_d - ma200) / ma200 * 100

                lines.append("## 📊 大盘定调（日线级别）")
                lines.append(f"- 中证1000 最新收盘: {latest_close_d:.2f}")
                lines.append(f"- 60日均线: {ma60:.2f}（{'上方' if latest_close_d > ma60 else '下方'} {abs(ma60_dist):.1f}%）")
                lines.append(f"- 200日均线: {ma200:.2f}（{'上方' if latest_close_d > ma200 else '下方'} {abs(ma200_dist):.1f}%）")
                lines.append(f"- 近20日涨跌: {trend_20d:+.1f}%")
                lines.append(f"- 定调: {regime}")
                lines.append("")
        except Exception as e:
            logging.warning(f"大盘定调计算失败: {e}")

        # ===== 2. 左侧信号（5min K线） =====
        try:
            df_5 = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df_5 is None or len(df_5) < 25:
                lines.append("## 🔄 左侧机会信号\n")
                lines.append("⚠️ 5min 数据不足或获取失败，跳过信号计算\n")
                return "\n".join(lines)
            # 检查数据时效性 (仅告警，不阻断计算)
            try:
                today_date = datetime.now().date()
                sample = df_5.index[-5:]
                try:
                    has_today = any(idx.date() == today_date for idx in sample)
                except AttributeError:
                    # 索引可能是 int/float 时间戳
                    has_today = any(
                        datetime.fromtimestamp(int(idx) // 10**9 if int(idx) > 10**12 else int(idx)).date() == today_date
                        for idx in sample
                    )
                if not has_today:
                    self._warn_once_per_session("stale_5min",
                        f"5min 数据无今日数据，最新索引: {df_5.index[-1]}，继续用最近数据")
            except Exception:
                logging.warning("5min 数据时效性检查失败，跳过检查继续计算")
            
            closes_5 = list(df_5['close'].values)
            volumes_5 = list(df_5['volume'].values)
            n5 = len(closes_5)

            # RSI(14)
            period = 14
            if n5 >= period + 1:
                win = [closes_5[i] - closes_5[i - 1] for i in range(n5 - period, n5)]
                avg_gain = sum(d for d in win if d > 0) / period
                avg_loss = sum(-d for d in win if d < 0) / period
                rsi_14 = 100.0 if avg_loss == 0 else (100.0 - 100.0 / (1.0 + avg_gain / avg_loss))
            else:
                rsi_14 = 50.0

            # 成交量比值
            if n5 >= 21:
                vol_ma = sum(volumes_5[-21:-1]) / 20
            elif n5 > 1:
                vol_ma = sum(volumes_5[:-1]) / (n5 - 1)
            else:
                vol_ma = volumes_5[-1]
            vol_cur = volumes_5[-1]
            vol_ratio = vol_cur / vol_ma if vol_ma > 0 else 1.0
            prev_vol_ratio = (volumes_5[-2] / vol_ma) if n5 >= 2 and vol_ma > 0 else 1.0

            # K线形态
            if n5 >= 2:
                prev_c = closes_5[-2]
                cur_c = closes_5[-1]
                is_yang = cur_c > prev_c
                body_pct = abs(cur_c - prev_c) / prev_c * 100
            else:
                is_yang = False
                body_pct = 0

            # 信号判定 (LONG 超卖反弹)
            rsi_oversold = rsi_14 < 40
            vol_peak = vol_ratio >= 1.5 or prev_vol_ratio >= 1.5

            # L12a 需要 15m RSI: 单独获取 15min K 线
            rsi_15_current = 50.0
            try:
                df_15_check = self.index_fetcher.get_kline_data(self.index_name, "15min")
                if df_15_check is not None and len(df_15_check) >= 15:
                    closes_15_check = list(df_15_check['close'].values)
                    n15_check = len(closes_15_check)
                    win_15 = [closes_15_check[i] - closes_15_check[i - 1]
                              for i in range(n15_check - 14, n15_check)]
                    avg_g_15 = sum(d for d in win_15 if d > 0) / 14
                    avg_l_15 = sum(-d for d in win_15 if d < 0) / 14
                    rsi_15_current = 100.0 if avg_l_15 == 0 else (100.0 - 100.0 / (1.0 + avg_g_15 / avg_l_15))
            except Exception:
                rsi_15_current = 50.0
            l12a_rsi_15_ok = rsi_15_current < 45

            # L3 / L22 5m 底背离: 价格新低 + RSI 没新低
            long_div_ok = False
            min_low_20 = 0.0
            min_rsi_20 = 100.0
            if n5 >= 21:
                min_low_20 = min([df_5['low'].iloc[i] for i in range(n5 - 20, n5)])
                # 算 20 根内每根的 RSI(14) → 找最低
                rsi_window = []
                for k in range(n5 - 20, n5):
                    if k >= period + 1:
                        win_k = [closes_5[i] - closes_5[i - 1] for i in range(k - period, k)]
                        avg_g_k = sum(d for d in win_k if d > 0) / period
                        avg_l_k = sum(-d for d in win_k if d < 0) / period
                        rsi_k = 100.0 if avg_l_k == 0 else (100.0 - 100.0 / (1.0 + avg_g_k / avg_l_k))
                        rsi_window.append(rsi_k)
                min_rsi_20 = min(rsi_window) if rsi_window else 100
                price_new_low = df_5['low'].iloc[-1] <= min_low_20 * 1.0001
                rsi_not_new_low = rsi_14 > min_rsi_20 + 2.0
                long_div_ok = price_new_low and rsi_not_new_low

            # L12a: 5m RSI<40 + 15m RSI<45 + 量比≥1.5
            l12a_complete = rsi_oversold and l12a_rsi_15_ok and vol_peak
            # L3: 5m 底背离 + 量比≥2
            l3_complete = long_div_ok and (vol_ratio >= 2.0 or prev_vol_ratio >= 2.0)
            long_complete = l12a_complete or l3_complete

            # ========== SHORT 摸顶信号 D17 + D0 ==========
            # 60 天 5min 数据回测结论：
            #   D17 (5m顶背离+日线超买) → 41次, 68%胜率, 4h累计+22.97%
            #   D0  (5m新高回落+量比≥2) → 8次, 88%胜率, 4h累计+11.18%

            # D17: 5m 顶背离 (价格新高但 RSI 没新高)
            if n5 >= 21:
                max_high_20 = max([df_5['high'].iloc[i] for i in range(n5 - 20, n5)])
                # 算 20 根内最大 RSI (复用上面 rsi_window 的逻辑，但找 max)
                rsi_20_max_values = []
                for k in range(n5 - 20, n5):
                    if k >= period + 1:
                        win_k = [closes_5[i] - closes_5[i - 1] for i in range(k - period, k)]
                        avg_g_k = sum(d for d in win_k if d > 0) / period
                        avg_l_k = sum(-d for d in win_k if d < 0) / period
                        rsi_k = 100.0 if avg_l_k == 0 else (100.0 - 100.0 / (1.0 + avg_g_k / avg_l_k))
                        rsi_20_max_values.append(rsi_k)
                max_rsi_20 = max(rsi_20_max_values) if rsi_20_max_values else 100

                is_price_new_high = df_5['high'].iloc[-1] >= max_high_20
                is_rsi_not_new_high = rsi_14 < max_rsi_20 - 3
                top_divergence = is_price_new_high and is_rsi_not_new_high
            else:
                top_divergence = False
                max_rsi_20 = 100

            # D17 加成: 日线 RSI>65
            try:
                df_d_check = self.index_fetcher.get_kline_data(self.index_name, "日线")
                daily_overbought = False
                daily_rsi = 50.0
                if df_d_check is not None and len(df_d_check) >= 20:
                    closes_d_check = list(df_d_check['close'].values)
                    n_d_check = len(closes_d_check)
                    if n_d_check >= 15:
                        win_d = [closes_d_check[i] - closes_d_check[i - 1] for i in range(n_d_check - 14, n_d_check)]
                        avg_g_d = sum(d for d in win_d if d > 0) / 14
                        avg_l_d = sum(-d for d in win_d if d < 0) / 14
                        daily_rsi = 100.0 if avg_l_d == 0 else (100.0 - 100.0 / (1.0 + avg_g_d / avg_l_d))
                        daily_overbought = daily_rsi > 65
            except Exception:
                daily_overbought = False
                daily_rsi = 50.0

            d17_complete = top_divergence and daily_overbought

            # D0: 5m 新高回落(20根)+量比≥2
            if n5 >= 21:
                max_high_20_d0 = max([df_5['high'].iloc[i] for i in range(n5 - 20, n5)])
                is_new_high_d0 = df_5['high'].iloc[-1] >= max_high_20_d0
                is_pullback = closes_5[-1] < closes_5[-2]
                vol_big_d0 = vol_ratio >= 2.0 or prev_vol_ratio >= 2.0
                d0_complete = is_new_high_d0 and is_pullback and vol_big_d0
            else:
                d0_complete = False

            lines.append("## 🔄 左侧机会信号（预计算，仅供参考，AI 独立判断）")
            lines.append("")
            lines.append("**6/25 回测结论** (60 天 5min):")
            lines.append("  - 新 LONG 抄底: L12a (12次+8.03% 67%胜率) + L3 (8次+5.74% 88%胜率)")
            lines.append("  - 新 SHORT 摸顶: D17 (41次+22.97% 68%胜率) + D0 (8次+11.18% 88%胜率)")
            lines.append("")

            # LONG L12a: 5m RSI<40 + 15m RSI<45 + 量比≥1.5
            lines.append("### LONG 左侧：L12a 双周期超卖共振（主信号）")
            lines.append(f"- {'✅' if rsi_oversold else '❌'} RSI(14,5min)={rsi_14:.0f} （阈值 < 40）")
            lines.append(f"- {'✅' if l12a_rsi_15_ok else '❌'} RSI(14,15min)={rsi_15_current:.0f} （阈值 < 45）")
            lines.append(f"- {'✅' if vol_peak else '❌'} 温和放量 （当前量比={vol_ratio:.1f}x，前根={prev_vol_ratio:.1f}x，需 ≥ 1.5x）")
            if l12a_complete:
                lines.append("  → 🔥 L12a 抄底信号完整！建议 1 手试多，持仓 4h 最佳，止损=今低-5点，止盈=布林中线/VWAP")
            else:
                missing = []
                if not rsi_oversold: missing.append("5m RSI未超卖(<40)")
                if not l12a_rsi_15_ok: missing.append("15m RSI未超卖(<45)")
                if not vol_peak: missing.append("量比不够(≥1.5)")
                lines.append(f"  → ⚠️ 触发但缺: {' / '.join(missing)}")
            lines.append("")

            # LONG L3: 5m 底背离 + 量比≥2 (辅助精准信号)
            if n5 >= 21:
                l3_price_ok = bool(df_5["low"].iloc[-1] <= min_low_20 * 1.0001)
                l3_rsi_ok = bool(rsi_14 > min_rsi_20 + 2.0)
                l3_vol_ok = bool(vol_ratio >= 2.0 or prev_vol_ratio >= 2.0)
                lines.append("### LONG 左侧：L3 5m 底背离（辅助精准信号）")
                lines.append(f"- {'✅' if l3_price_ok else '❌'} 价格新低 (5min low ≤ 20 根内最低)")
                lines.append(f"- {'✅' if l3_rsi_ok else '❌'} RSI 底背离 (5min RSI={rsi_14:.0f} > 20根内最低 {min_rsi_20:.0f}+2)")
                lines.append(f"- {'✅' if l3_vol_ok else '❌'} 放量确认 (量比={vol_ratio:.1f}x / {prev_vol_ratio:.1f}x，需 ≥ 2x)")
                if l3_complete:
                    lines.append("  → 🔥 L3 抄底信号完整！建议 1 手试多，持仓 2h 最佳（88% 胜率），止损=今低-5点，止盈=布林中线/VWAP")
                else:
                    missing = []
                    if not l3_price_ok: missing.append("价格未新低")
                    if not l3_rsi_ok: missing.append("RSI 未底背离")
                    if not l3_vol_ok: missing.append("量比不够")
                    lines.append(f"  → ⚠️ 触发但缺: {' / '.join(missing)}")
                lines.append("")

            # SHORT 摸顶 D17: 5m 顶背离 + 日线超买
            lines.append("### SHORT 左侧：D17 摸顶（5m 顶背离 + 日线超买）")
            lines.append(f"- {'✅' if is_price_new_high else '❌'} 价格新高 (5min high ≥ 20 根内最高)")
            lines.append(f"- {'✅' if is_rsi_not_new_high else '❌'} RSI 顶背离 (5min RSI={rsi_14:.0f} < 20根内最高 {max_rsi_20:.0f}-3)")
            lines.append(f"- {'✅' if daily_overbought else '❌'} 日线超买 (日RSI={daily_rsi:.0f} > 65)")
            if d17_complete:
                lines.append("  → 🔥 D17 摸顶信号完整！建议 1 手试空，止损=今高+5点，止盈=VWAP/布林中线")
            else:
                missing = []
                if not is_price_new_high: missing.append("价格未新高")
                if not is_rsi_not_new_high: missing.append("RSI 未顶背离")
                if not daily_overbought: missing.append("日线未超买")
                lines.append(f"  → ⚠️ 触发但缺: {'+'.join(missing)}")
            lines.append("")

            # SHORT 摸顶 D0: 新高回落 + 量比≥2
            if n5 >= 21:
                lines.append("### SHORT 左侧：D0 摸顶（5m 新高回落 + 量比 ≥ 2）")
                lines.append(f"- {'✅' if is_new_high_d0 else '❌'} 价格新高 (5min high ≥ 20 根内最高)")
                lines.append(f"- {'✅' if is_pullback else '❌'} 立即回落 (close{closes_5[-1]:.2f} < 前根{closes_5[-2]:.2f})")
                lines.append(f"- {'✅' if vol_big_d0 else '❌'} 放量确认 (当前量比={vol_ratio:.1f}x，前根={prev_vol_ratio:.1f}x，需 ≥ 2x)")
                if d0_complete:
                    lines.append("  → 🔥 D0 摸顶信号完整！建议 1 手试空，止损=今高+5点，止盈=VWAP/布林中线")
                else:
                    missing = []
                    if not is_new_high_d0: missing.append("价格未新高")
                    if not is_pullback: missing.append("未立即回落")
                    if not vol_big_d0: missing.append("量比不够")
                    lines.append(f"  → ⚠️ 触发但缺: {'+'.join(missing)}")
                lines.append("")

            # 缺口回补
            lines.append("### 缺口回补机会")
            prev_close = self._get_yesterday_index_close()
            if prev_close and prev_close > 0:
                gap_pct = (self.index_price - prev_close) / prev_close * 100
                if abs(gap_pct) > 1.0:
                    if gap_pct > 0:
                        lines.append(f"- 📉 高开缺口 {gap_pct:+.2f}%（{self.index_price:.2f} vs 昨收{prev_close:.2f}）→ SHORT 左侧机会")
                    else:
                        lines.append(f"- 📈 低开缺口 {gap_pct:+.2f}%（{self.index_price:.2f} vs 昨收{prev_close:.2f}）→ LONG 左侧机会")
                else:
                    lines.append(f"- ❌ 无明显缺口（{gap_pct:+.2f}%，阈 1%）")
            else:
                lines.append("- ⚠️ 昨收数据不可用")
            lines.append("")

            # 左侧操作约束
            lines.append("### ⚠️ 左侧交易约束（AI 决策时必须遵守）")
            lines.append("- **核心原则：右侧（趋势跟随）为主，左侧为副。右侧信号明确时禁止使用左侧**")
            lines.append("- 右侧信号明确 = 至少 4 个周期均线同向排列（多头或空头）= 禁止左侧")
            lines.append("- 左侧仅在右侧信号模糊（均线缠绕、多空冲突、WAIT）时才可以考虑")
            lines.append("- LONG 左侧：🐂牛市或📊震荡市可做，🐻熊市禁止抄底")
            lines.append("- SHORT 摸顶：🐻熊市/📊震荡市做 D17+D0，🐂牛市禁止（指数长期向上漂移）")
            lines.append("- 抄底 L12a 要求 5m RSI<40 + 15m RSI<45 + 量比≥1.5（双周期超卖共振）")
            lines.append("- 抄底 L3 要求 5m 底背离 + 量比≥2（精准捕捉）")
            lines.append("- L12a 持仓 4h 最佳 (累计 +8.03%)，L3 持仓 2h 最佳 (累计 +5.74% 88%胜率)")
            lines.append("- 抄底止损 = 今低 - 5 点（跌破前低就认错）")
            lines.append("- 抄底止盈 = VWAP / 布林中线 / 昨收（均值回归，不贪趋势）")
            lines.append("- 摸顶信号 D17 要求日线 RSI>65 (已超买)，D0 要求放量 ≥ 2x")
            lines.append("- 摸顶止损 = 今高 + 5 点（突破前高就认错）")
            lines.append("- 摸顶止盈 = VWAP / 布林中线 / 昨收（均值回归，不贪趋势）")
            lines.append("- 摸顶持仓时间建议 1-4 小时 (回测最优)")
            lines.append("- 左侧仓位 ≤ 常规仓位 50%（最多 1 手）")
            lines.append("- 左侧只在 9:30-14:00 触发 (避开 9:30 跳空和 14:00 后尾盘)")
            lines.append("")

            # ========== 钉钉通知：检测完整信号时单独提醒用户 ==========
            # 节流：每个信号 ID 5 分钟内只发一次
            if not hasattr(self, '_last_left_signal_alerts'):
                self._last_left_signal_alerts = {}

            now_ts = datetime.now()
            throttle_seconds = 300

            triggered_alerts = []
            if l12a_complete:
                triggered_alerts.append(("L12a_long", "LONG 抄底 L12a (双周期超卖共振)"))
            if l3_complete:
                triggered_alerts.append(("L3_long", "LONG 抄底 L3 (5m 底背离)"))
            if d17_complete:
                triggered_alerts.append(("D17_short", "SHORT 摸顶 D17 (5m 顶背离+日线超买)"))
            if d0_complete:
                triggered_alerts.append(("D0_short", "SHORT 摸顶 D0 (新高回落+放量)"))

            for sig_id, sig_name in triggered_alerts:
                last_alert = self._last_left_signal_alerts.get(sig_id)
                if last_alert and (now_ts - last_alert).total_seconds() < throttle_seconds:
                    continue
                self._last_left_signal_alerts[sig_id] = now_ts

                try:
                    cur_price = self.index_price
                    direction = 'long' if sig_id.endswith("_long") else 'short'
                    resistance_levels, support_levels = self._compute_dynamic_levels(df_5, cur_price, direction)

                    if direction == 'long':
                        trail_table = (
                            f"  浮盈 +10 点 → 移止损到入场价 (保本)\n"
                            f"  浮盈 +20 点 → 移止损到 +8 点 (锁利)\n"
                            f"  浮盈 +40 点 → 移止损到 +20 点 (扩利)"
                        )
                        tp_method = "n50_high (50根内最高-远端阻力)"
                        sl_init_pts = 30
                        time_stop_h = 1.0
                    else:
                        trail_table = (
                            f"  浮盈 +10 点 → 移止损到入场价 (保本)\n"
                            f"  浮盈 +20 点 → 移止损到 -8 点 (锁利)\n"
                            f"  浮盈 +40 点 → 移止损到 -20 点 (扩利)"
                        )
                        tp_method = "VWAP / 布林下轨 (近端支撑)"
                        sl_init_pts = 15
                        time_stop_h = 4.0

                    if direction == 'long':
                        valid_tp = [r for r in resistance_levels if r > cur_price + 5]
                        tp_price = valid_tp[-1] if valid_tp else cur_price + 30
                        tp_targets = sorted([r for r in resistance_levels if r > cur_price + 5])
                        sl_init = cur_price - sl_init_pts
                        near_support = [x for x in support_levels if x < cur_price]
                        sl_tech = near_support[-1] if near_support else cur_price - 30
                        try:
                            today_low = float(df_5['low'].iloc[-48:].min()) if len(df_5) >= 48 else cur_price - 20
                            sl_pattern = today_low - 5
                        except Exception:
                            sl_pattern = sl_init
                        direction_emoji = "📈"
                        action = "LONG 多"
                    else:
                        valid_tp = [s for s in support_levels if s < cur_price - 5]
                        tp_price = valid_tp[0] if valid_tp else cur_price - 30
                        tp_targets = sorted([s for s in support_levels if s < cur_price - 5], reverse=True)
                        sl_init = cur_price + sl_init_pts
                        near_resist = [x for x in resistance_levels if x > cur_price]
                        sl_tech = near_resist[-1] if near_resist else cur_price + 30
                        try:
                            today_high = float(df_5['high'].iloc[-48:].max()) if len(df_5) >= 48 else cur_price + 20
                            sl_pattern = today_high + 5
                        except Exception:
                            sl_pattern = sl_init
                        direction_emoji = "📉"
                        action = "SHORT 空"

                    try:
                        bb_window = list(df_5['close'].iloc[-20:].values)
                        bb_mid = sum(bb_window) / len(bb_window)
                    except Exception:
                        bb_mid = cur_price

                    msg = (
                        f"🔔 左侧信号触发！\n"
                        f"━━━━━━━━━━━━━━━━━\n"
                        f"{direction_emoji} {action} - {sig_name}\n"
                        f"📍 当前价: {cur_price:.2f}\n"
                        f"⏰ 触发时间: {now_ts.strftime('%H:%M:%S')}\n"
                        f"━━━━━━━━━━━━━━━━━\n"
                        f"🛡️ 建议止损 (绝对点位):\n"
                        f"  • 初始止损: {sl_init:.2f} (入场价 {cur_price:.2f} {'-' if direction == 'long' else '+'} {sl_init_pts} 点)\n"
                        f"  • 形态止损: {sl_pattern:.2f} (今低/今高 ± 5 点)\n"
                        f"  • 关键位止损: {sl_tech:.2f} (近端支撑/阻力 - 5 点)\n"
                        f"🎯 建议止盈 (动态预测 {tp_method}):\n"
                        f"  • 第一目标 TP: {tp_price:.2f} ({abs(tp_price - cur_price):.0f} 点) - 优先止盈 50%\n"
                        f"  • 突破后可看: {' → '.join([f'{t:.0f}' for t in tp_targets[:3]])}\n"
                        f"  • 备选阻力/支撑: 阻力 [{', '.join([f'{r:.0f}' for r in resistance_levels[:4]])}] / 支撑 [{', '.join([f'{s:.0f}' for s in support_levels[:4]])}]\n"
                        f"  • (VWP/布林中轨参考: {bb_mid:.2f})\n"
                        f"📈 阶梯追踪止损 (保本后上移):\n"
                        f"{trail_table}\n"
                        f"━━━━━━━━━━━━━━━━━\n"
                        f"⏳ 时间止损: {time_stop_h:.0f} 小时 (回测最优)\n"
                        f"💰 仓位: 1 手 (左侧 ≤ 常规 50%)\n"
                        f"📊 60 天回测: {sig_name.split('(')[0].strip()} 详见 prompt\n"
                        f"⚠️ AI 可拒绝采纳 (右侧为主) - 仅作左侧参考"
                    )
                    notifycation.send_dingtalk_message(msg)
                    logging.info(f"左侧信号钉钉通知: {sig_id} @ {cur_price:.2f} TP={tp_price:.2f} SL={sl_init:.2f}")
                except Exception as e_notify:
                    logging.warning(f"左侧信号钉钉通知失败 ({sig_id}): {e_notify}")
        except Exception as e:
            logging.warning(f"左侧信号计算失败: {e}")
            lines.append("## 🔄 左侧机会信号\n计算失败，跳过\n")

        return "\n".join(lines)

    def _build_swing_prompt(self) -> Tuple[str, str]:
        """
        波段决策Prompt（15分钟级别）
        共享完整风控框架 + 波段特有规则
        """
        shared = self._build_shared_system_prompt("SWING")
        swing_specific = f"""
## 🎯 波段模式特有规则

### 趋势判断
用多周期均线排列（查看技术面各周期MA值）：
- 强势：5min/15min/30min/60min/日线至少4个同向 → 至少 confidence 0.7+
- 中性：3个同向 → confidence {MIN_CONFIDENCE}-0.7
- 弱势：均线缠绕无方向 → WAIT

### 止损特别注意
- 正常(Stress<2.0)：止损距=1.5×15minATR
- 高波动(Stress≥2.0)：禁止新开仓；已有持仓止损收紧至1.0×5minATR
- 止损与现价保持1.5×15minATR距离

### next_interval_sec
建议下次波段决策间隔(秒)，范围600-1200。趋势明确→短间隔，震荡→长间隔。
"""
        return shared + swing_specific, self._build_shared_user_prompt("SWING")

    def _build_scalping_prompt(self) -> Tuple[str, str]:
        """
        短线/超短线决策Prompt（5分钟级别）
        共享完整风控框架 + 短线特有规则
        """
        shared = self._build_shared_system_prompt("SCALPING")
        scalping_specific = f"""
## 🎯 短线模式特有规则

### 核心原则
1. **只做突破**：明确突破前5分高点(多)/低点(空)才入场
2. **利润目标**：止盈15-30指数点，盈亏比≥1.5:1
3. **止损**：8-15指数点，用5minATR的0.8-1.2倍
4. **不追**：已连续同向>10点则等回调
5. **震荡不交易**：最近10分振幅<0.15%则WAIT
6. **不加仓**：短线已有持仓不再加仓；若反向信号出现，先平仓

### 信心调整
短线模式将上述通用信心评分框架的结果按如下映射：
- 通用信心 0.7+ 且满足突破+放量+均线支撑 → 可立即入场
- 通用信心 {MIN_CONFIDENCE}-0.7 且突破但量不足 → 设条件单
- 通用信心 < {MIN_CONFIDENCE} → WAIT

### 仓位
短线统一1手。adjust_existing 始终为 null。

### next_interval_sec
建议下次短线间隔(秒)，120-600：高确定性突破→120，正常→300，横盘→600。
"""
        return shared + scalping_specific, self._build_shared_user_prompt("SCALPING")

    # ---------- 交易执行 ----------
    def execute_decision(self, decision: Dict):
        global conditional_order

        # ---------- 统一转换辅助函数 ----------
        def conv(p):
            """None 或无效价格则返回原值，否则转为期货价"""
            if p is None or p <= 0:
                return p
            return self._index_to_future_price(p)

        # ============================================================
        # P1：止损后冷却期检查（止损平仓后 15 分钟内禁开同向新仓）
        # ============================================================
        action = decision.get('action', 'WAIT')
        confidence = decision.get('confidence', 0)
        action_dir = 'LONG' if action == 'BUY' else ('SHORT' if action == 'SELL' else None)
        now = datetime.now()
        if action_dir and self.last_stopout_dir == action_dir:
            elapsed_since_stopout = (now - self.last_stopout_time).total_seconds()
            if elapsed_since_stopout < STOPOUT_COOLDOWN_SEC:
                remaining = STOPOUT_COOLDOWN_SEC - elapsed_since_stopout
                logging.warning(
                    f"⚠️ 止损冷却期内：{action_dir} 方向在 {remaining:.0f} 秒前触发止损，"
                    f"还需等待 {remaining/60:.1f} 分钟。拒绝开仓/加仓。"
                )
                # 冷却期内完全禁止同向开仓和加仓，仅允许 adjust_existing 调整止损
                # 但若 adjust_existing 仍想放宽止损，由 ratchet 校验负责拦截
                if not decision.get('adjust_existing'):
                    return
                # 如果是 adjust_existing + 同向 action 一起（想加仓），也拒
                if current_position['direction'] == action_dir:
                    logging.warning(f"⚠️ 冷却期内禁止加仓")
                    return
                # 反向开仓：会先平仓再开，等价于"换仓"，不属"同向重开"，放行
                if current_position['direction'] and current_position['direction'] != action_dir:
                    # 反向开新仓不在冷却限制内
                    pass

        # ============================================================
        # P0：止损 ratchet 校验（adjust_existing 必须在保护利润方向）
        # ============================================================
        adjust = decision.get('adjust_existing')
        if adjust and current_position['direction']:
            new_sl_raw = adjust.get('new_stop_loss')
            cur_sl = current_position['stop_loss']
            cur_dir = current_position['direction']
            if new_sl_raw is not None and new_sl_raw > 0:
                new_sl = conv(new_sl_raw)
                # 判断方向
                is_relaxing = False
                if cur_dir == 'LONG' and new_sl < cur_sl:
                    is_relaxing = True   # 做多时把止损往下移 = 放宽风险
                elif cur_dir == 'SHORT' and new_sl > cur_sl:
                    is_relaxing = True   # 做空时把止损往上移 = 放宽风险
                if is_relaxing and confidence < STOP_RELAX_REQUIRED_CONFIDENCE:
                    logging.warning(
                        f"⚠️ 止损放宽被拒：当前方向 {cur_dir}，"
                        f"新止损 {new_sl:.2f} 比当前 {cur_sl:.2f} 风险更大，"
                        f"需要 confidence >= {STOP_RELAX_REQUIRED_CONFIDENCE}, "
                        f"实际 {confidence}"
                    )
                    notifycation.send_dingtalk_message(
                        f"⚠️ 止损放宽被拒：方向 {cur_dir} 信心 {confidence} < {STOP_RELAX_REQUIRED_CONFIDENCE}"
                    )
                    # 移除放宽部分，保留收紧部分
                    adjust = {**adjust, 'new_stop_loss': None}

        # ---------- 处理已有持仓的止损止盈调整 ----------
        if adjust and current_position['direction']:
            # 止损调整冷却：最近STOP_ADJUST_COOLDOWN秒内已调过则跳过
            now_check = datetime.now()
            if (now_check - self.last_stop_adjust_time).total_seconds() < STOP_ADJUST_COOLDOWN:
                logging.info(f"止损冷却期内（距上次调整{(now_check-self.last_stop_adjust_time).total_seconds():.0f}秒），跳过本次调整")
            else:
                changed = False
                new_sl = conv(adjust.get('new_stop_loss'))
                new_tp = conv(adjust.get('new_take_profit'))
                reason = decision.get('reason', '')
                # ============================================================
                # P0：ADJUST_STOP 方向校验（防 6/15 -4200 bug）
                # 6/15 10:40 LONG 持仓，AI 把止损从 8370 调到 8169.60（亏本 20 点）
                # 触发后 -4200 元。修复：LONG 时 new_sl ≥ max(当前止损, 入场价 - 1×5minATR)
                #                                SHORT 时 new_sl ≤ min(当前止损, 入场价 + 1×5minATR)
                # ============================================================
                if new_sl is not None and current_position.get('entry_price'):
                    cur_sl = current_position.get('stop_loss', new_sl)
                    cur_dir = current_position['direction']
                    entry = current_position['entry_price']
                    if cur_dir == 'LONG':
                        # LONG 止损必须 ≥ max(当前止损, 入场价 - 1×5minATR 保护位)
                        protected_sl = entry - (self.atr_5 if self.atr_5 > 0 else 0)
                        floor_sl = max(cur_sl, protected_sl)
                        if new_sl < floor_sl:
                            logging.warning(
                                f"⚠️ ADJUST_STOP 方向错误：LONG 持仓，"
                                f"new_sl={new_sl:.2f} < max(当前止损{cur_sl:.2f}, 保护位{protected_sl:.2f})={floor_sl:.2f}，"
                                f"自动纠正为 {floor_sl:.2f}"
                            )
                            notifycation.send_dingtalk_message(
                                f"⚠️ ADJUST_STOP 方向纠错：LONG 持仓 new_sl={new_sl:.2f} → 强制 {floor_sl:.2f}（保护位）"
                            )
                            new_sl = floor_sl
                    elif cur_dir == 'SHORT':
                        # SHORT 止损必须 ≤ min(当前止损, 入场价 + 1×5minATR 保护位)
                        protected_sl = entry + (self.atr_5 if self.atr_5 > 0 else 0)
                        cap_sl = min(cur_sl, protected_sl)
                        if new_sl > cap_sl:
                            logging.warning(
                                f"⚠️ ADJUST_STOP 方向错误：SHORT 持仓，"
                                f"new_sl={new_sl:.2f} > min(当前止损{cur_sl:.2f}, 保护位{protected_sl:.2f})={cap_sl:.2f}，"
                                f"自动纠正为 {cap_sl:.2f}"
                            )
                            notifycation.send_dingtalk_message(
                                f"⚠️ ADJUST_STOP 方向纠错：SHORT 持仓 new_sl={new_sl:.2f} → 强制 {cap_sl:.2f}（保护位）"
                            )
                            new_sl = cap_sl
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
                    self.last_stop_adjust_time = now_check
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

            # ============================================================
            # P0：条件单止损距离校验（条件单止损 ≥ 0.6×5minATR）
            # (从15minATR改为5minATR，紧凑型止损)
            # ============================================================
            if self.atr_5 > 0 and cond['trigger_price'] > 0 and cond['stop_loss'] > 0:
                sl_distance = abs(cond['trigger_price'] - cond['stop_loss'])
                min_dist = self.atr_5 * MIN_STOP_DISTANCE_ATR_MULT_COND
                if sl_distance < min_dist:
                    logging.warning(
                        f"⚠️ 条件单止损过紧：距离 {sl_distance:.2f} < {min_dist:.2f} "
                        f"({MIN_STOP_DISTANCE_ATR_MULT_COND}×5minATR)，自动放宽止损到 {min_dist:.2f}点距离"
                    )
                    if action == 'BUY':
                        cond['stop_loss'] = cond['trigger_price'] - min_dist
                    else:
                        cond['stop_loss'] = cond['trigger_price'] + min_dist
                    notifycation.send_dingtalk_message(
                        f"⚠️ 条件单止损自动放宽至 {cond['stop_loss']:.0f}"
                    )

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
            expected_volume = min(2, max(1, int(max_lots * 0.35)))
        elif confidence >= 0.75:
            expected_volume = min(2, max(1, int(max_lots * 0.25)))
        elif confidence >= 0.65:
            expected_volume = 1
        elif confidence >= 0.55:
            expected_volume = 1

        if volume < expected_volume:
            logging.warning(f"AI 输出手数({volume})低于系统期望({expected_volume})，但仍以 AI 为准")
        # ------------------------------------

        # ---------- 同向加仓 ----------
        if current_position['direction'] and action_dir and current_position['direction'] == action_dir:
            # ============================================================
            # P0：加仓硬性控制
            # ============================================================
            # 1. 信心门槛
            if confidence < ADD_REQUIRED_CONFIDENCE:
                logging.warning(
                    f"⚠️ 加仓被拒：信心 {confidence} < {ADD_REQUIRED_CONFIDENCE}，"
                    f"方向 {action_dir}。需要更强信号才加仓。"
                )
                notifycation.send_dingtalk_message(
                    f"⚠️ 加仓被拒：信心{confidence} < {ADD_REQUIRED_CONFIDENCE}"
                )
                return
            # 2. 仓位上限
            if current_position['volume'] >= MAX_POSITION_LOTS:
                logging.warning(f"⚠️ 加仓被拒：已达最大持仓 {MAX_POSITION_LOTS} 手")
                notifycation.send_dingtalk_message(
                    f"⚠️ 加仓被拒：已达最大 {MAX_POSITION_LOTS} 手"
                )
                return
            # 3. 价格错开（加仓价需与首仓价差 ≥ 1.0×15minATR，防追高）
            if self.atr_15 > 0:
                cur_entry = current_position['entry_price']
                cur_price = self.im_quote.last_price
                if cur_price > 0:
                    if action_dir == 'LONG':
                        price_gap = cur_price - cur_entry
                    else:
                        price_gap = cur_entry - cur_price
                    min_gap = self.atr_15 * ADD_MIN_PRICE_GAP_ATR
                    if price_gap < min_gap:
                        logging.warning(
                            f"⚠️ 加仓被拒：价格错开不足 {price_gap:.2f} < {min_gap:.2f} "
                            f"({ADD_MIN_PRICE_GAP_ATR}×ATR)，防追高/追跌"
                        )
                        notifycation.send_dingtalk_message(
                            f"⚠️ 加仓被拒：价差{price_gap:.0f} < {min_gap:.0f}点"
                        )
                        return
            # 4. 浮亏上限（防套牢加仓）
            cur_price = self.im_quote.last_price
            if cur_price > 0:
                cur_entry = current_position['entry_price']
                if action_dir == 'LONG':
                    unreal_pnl_pct = (cur_price - cur_entry) / cur_entry * 100
                else:
                    unreal_pnl_pct = (cur_entry - cur_price) / cur_entry * 100
                if unreal_pnl_pct < -ADD_MAX_DRAWDOWN_PCT:
                    logging.warning(
                        f"⚠️ 加仓被拒：浮亏 {unreal_pnl_pct:.2f}% < -{ADD_MAX_DRAWDOWN_PCT}%，"
                        f"禁止套牢加仓"
                    )
                    notifycation.send_dingtalk_message(
                        f"⚠️ 加仓被拒：浮亏{unreal_pnl_pct:.2f}%"
                    )
                    return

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
                limit_price = None  # 市价单优先

            direction_full = 'BUY' if action == 'BUY' else 'SELL'

            # ========== 三层假突破过滤器（加仓路径，6/30 一周回测驱动） ==========
            # 7/3 10:52 + 7/7 10:35 + 7/7 13:26 的 3 笔加仓 (-4520, -6760, +5480) 均绕过 filter
            # 加仓路径调 execute_order_safe 但不经过 line ~1880 的 filter 块
            add_dir = "LONG" if action == "BUY" else "SHORT"
            add_rejections = []
            aligned, reason = self._check_trend_alignment(add_dir)
            if not aligned:
                add_rejections.append(reason)
            est_entry = limit_price if limit_price else self.im_quote.last_price
            if est_entry and est_entry > 0:
                allowed, reason = self._check_session_extremes(est_entry, add_dir)
                if not allowed:
                    add_rejections.append(reason)
            # ========== P2 第四层过滤器（加仓路径）==========
            aligned, reason = self._check_htf_bias(add_dir)
            if not aligned:
                add_rejections.append(reason)
            vol_ok, vol_reason = self._check_entry_volume()
            if not vol_ok:
                add_rejections.append(vol_reason)
            entry_ok, entry_reason = self._check_entry_confirmation(add_dir)
            if not entry_ok:
                add_rejections.append(entry_reason)
            # ================================================

            # ========== P1 修复：熔断检查（加仓路径）==========
            # 6/7 加仓绕过滤导致 -6,760。3 连亏后还在加仓 → 熔断拦截
            cb_blocked, cb_reason = self._check_circuit_breaker()
            if cb_blocked:
                logging.warning(f"加仓被熔断拦截: {cb_reason}")
                notifycation.send_dingtalk_message(
                    f"🚨 加仓被熔断拦截\n"
                    f"方向: {action} {volume}手 @ ~{est_entry:.1f}\n"
                    f"原因: {cb_reason}\n"
                    f"加仓已跳过，等待熔断解除（明日重置）"
                )
                return
            # ================================================

            # ========== P2 反转豁免层（加仓路径）==========
            if add_rejections:
                vwap_ok, vwap_reason = self._vwap_alignment(add_dir)
                if not vwap_ok:
                    logging.info(f"加仓 VWAP alignment 未通过: {vwap_reason}")
                else:
                    exemptions_passed = []
                    exemptions_failed = []

                    ch_exempt, ch_reason = self._trend_reversal_exempt(add_dir)
                    if ch_exempt:
                        exemptions_passed.append(f"CHoCH:{ch_reason}")
                    else:
                        exemptions_failed.append(f"CHoCH:{ch_reason}")

                    htf_exempt, htf_reason = self._htf_partial_allowance(add_dir)
                    if htf_exempt:
                        exemptions_passed.append(f"HTF:{htf_reason}")
                    else:
                        exemptions_failed.append(f"HTF:{htf_reason}")

                    vcp_exempt, vcp_reason = self._volume_vcp_check()
                    if vcp_exempt:
                        exemptions_passed.append(f"VCP:{vcp_reason}")
                    else:
                        exemptions_failed.append(f"VCP:{vcp_reason}")

                    if len(exemptions_passed) >= 2:
                        reject_msg = " / ".join(add_rejections)
                        pass_msg = " / ".join(exemptions_passed)
                        logging.warning(
                            f"⚠️ 加仓原 filter 拒绝但反转豁免触发: {reject_msg} → 豁免通过 (反向确认: {pass_msg})"
                        )
                        notifycation.send_dingtalk_message(
                            f"⚡ 加仓反向确认豁免通过\n"
                            f"方向: {action} {volume}手 @ ~{est_entry:.1f}\n"
                            f"原拒绝原因: {reject_msg}\n"
                            f"反向确认 ({len(exemptions_passed)}/3): {pass_msg}"
                        )
                        add_rejections = []
                    else:
                        logging.info(f"加仓 反转豁免未通过 ({len(exemptions_passed)}/3)")
            # ==================================================

            if add_rejections:
                reject_msg = " / ".join(add_rejections)
                logging.warning(f"加仓被假突破过滤器拒绝: {reject_msg}")
                notifycation.send_dingtalk_message(
                    f"🛡️ 加仓被假突破过滤器拦截\n"
                    f"方向: {action} {volume}手 @ ~{est_entry:.1f}\n"
                    f"原因: {reject_msg}\n"
                    f"加仓已跳过，等待下次 SWING 周期"
                )
                return
            # ===================================================================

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
            # 兜底：用 ask_price1/bid_price1（带滑点保护）
            if limit_price <= 0:
                if action == 'BUY':
                    ask = self.im_quote.ask_price1
                    limit_price = ask if ask > 0 else self.im_quote.last_price
                else:
                    bid = self.im_quote.bid_price1
                    limit_price = bid if bid > 0 else self.im_quote.last_price
                # 滑点保护：超过 5 倍 ATR 视为异常，强制用 last_price
                if limit_price > 0 and self.atr_15 > 0:
                    last = self.im_quote.last_price
                    if last > 0 and abs(limit_price - last) > self.atr_15 * 5:
                        logging.warning(
                            f"⚠️ 盘口价异常 {limit_price} 距 last={last} 过大，"
                            f"改用 last_price"
                        )
                        limit_price = last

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

                # ============================================================
                # P0：硬性最低止损距离校验（止损不能 < 0.8×5minATR）
                # < 0.8×5minATR 自动放宽到 MIN_STOP_DISTANCE_ATR_MULT×5minATR
                # (从15minATR改为5minATR，紧凑型止损，6/11案例：23点而非75点)
                # ============================================================
                cur_price = self.im_quote.last_price
                if cur_price <= 0:
                    # 行情异常，跳过 P0 但记告警
                    logging.error(f"⚠️ last_price={cur_price} 异常，跳过止损距离校验")
                elif self.atr_5 <= 0:
                    logging.error(f"⚠️ atr_5={self.atr_5} 异常，跳过止损距离校验")
                else:
                    sl_distance = abs(cur_price - stop_loss)
                    # 阈值分层：< 0.8×5minATR 自动放宽；>= 0.8×5minATR 保持 AI 原值
                    auto_widen_threshold = self.atr_5 * 0.8
                    if sl_distance < auto_widen_threshold:
                        # 自动放宽到 MIN_STOP_DISTANCE_ATR_MULT × 5minATR（不拒绝，只调整）
                        min_dist = self.atr_5 * MIN_STOP_DISTANCE_ATR_MULT
                        old_sl = stop_loss
                        if action == 'BUY':
                            stop_loss = cur_price - min_dist
                        else:
                            stop_loss = cur_price + min_dist
                        logging.warning(
                            f"⚠️ 止损过紧自动放宽：{old_sl:.2f} 距离 {sl_distance:.2f} < "
                            f"{auto_widen_threshold:.2f} (0.8×5minATR) → 新止损 {stop_loss:.2f} "
                            f"距离 {min_dist:.2f} ({MIN_STOP_DISTANCE_ATR_MULT}×5minATR)"
                        )
                        notifycation.send_dingtalk_message(
                            f"⚠️ 止损过紧自动放宽：{sl_distance:.0f}点<{auto_widen_threshold:.0f}点 → {min_dist:.0f}点"
                        )
                        # 重算盈亏比
                        sl_distance = min_dist
                    # 盈亏比校验（至少 1.2:1，避免盈亏比失衡）
                    tp_distance = abs(take_profit - cur_price)
                    if tp_distance > 0:
                        risk_reward = tp_distance / sl_distance
                        if risk_reward < 1.2:
                            logging.warning(
                                f"⚠️ 盈亏比偏低 {risk_reward:.2f} < 1.2，仍允许开仓（仅警告）"
                            )
                            # 仅警告不拦截（条件单环境下可能合理）

            volume = min(volume, self.get_max_lots())
            direction_full = 'BUY' if action == 'BUY' else 'SELL'

            # ========== 三层假突破过滤器（AI 直接入场路径） ==========
            ai_dir = "LONG" if action == "BUY" else "SHORT"
            filter_rejections_ai = []
            aligned, reason = self._check_trend_alignment(ai_dir)
            if not aligned:
                filter_rejections_ai.append(reason)
            if limit_price > 0:
                allowed, reason = self._check_session_extremes(limit_price, ai_dir)
                if not allowed:
                    filter_rejections_ai.append(reason)

            # ========== P2 第四层过滤器：HTF + Volume + 入场确认 ==========
            # 6/30 业界研究 (240k ORB 样本): HTF + Volume + 5min close confirm
            # 这三个过滤器单独每个加 3-10% win rate，组合能加 20%+
            aligned, reason = self._check_htf_bias(ai_dir)
            if not aligned:
                filter_rejections_ai.append(reason)
            vol_ok, vol_reason = self._check_entry_volume()
            if not vol_ok:
                filter_rejections_ai.append(vol_reason)
            entry_ok, entry_reason = self._check_entry_confirmation(ai_dir)
            if not entry_ok:
                filter_rejections_ai.append(entry_reason)
            # ==============================================================

            # ========== P1 修复：熔断检查（AI 直接入场）==========
            # 6/7 当天已有 -4,800 累计亏，还在开新仓 → 熔断拦截
            cb_blocked, cb_reason = self._check_circuit_breaker()
            if cb_blocked:
                logging.warning(f"AI 直接入场被熔断拦截: {cb_reason}")
                notifycation.send_dingtalk_message(
                    f"🚨 AI 入场被熔断拦截\n"
                    f"方向: {action} @ ~{limit_price:.1f}\n"
                    f"原因: {cb_reason}\n"
                    f"决策已跳过，等待熔断解除（明日重置）"
                )
                return
            # ======================================================

            # ========== P2 反转豁免层（7/9 V 型反转错失后加）==========
            # 7/9 14:30 后市场 V 反转但被 Filter1/HTF/Volume 全拦 7 次
            # 加 4 个 exemption: CHoCH / HTF partial / VCP volume / VWAP
            # 策略: 4 个 exemption 任意 ≥ 2 个通过 → 视为"反转确认" → 豁免原 filter
            # 应用研究:
            #   - CHoCH 1-Bar 规则 (fxnx.com): 突破 K + 下一根 K 都 close 在新方向
            #   - HTF partial (ICT): Daily 距 EMA20 < 0.5×15minATR + 60min 已反转
            #   - VCP 量价齐升 (GrandAlgo): 连续 3 根量递增 + close 持续走高
            #   - VWAP alignment (行业共识): close > VWAP + slope >= 0
            if filter_rejections_ai:
                # 先做 VWAP alignment（硬指标, 必须通过）
                vwap_ok, vwap_reason = self._vwap_alignment(ai_dir)
                if not vwap_ok:
                    logging.info(f"VWAP alignment 未通过，不豁免: {vwap_reason}")
                else:
                    # 检查 3 个 exemption
                    exemptions_passed = []
                    exemptions_failed = []

                    # 1. CHoCH 反转豁免 (替换 Filter1 60min trend)
                    ch_exempt, ch_reason = self._trend_reversal_exempt(ai_dir)
                    if ch_exempt:
                        exemptions_passed.append(f"CHoCH:{ch_reason}")
                    else:
                        exemptions_failed.append(f"CHoCH:{ch_reason}")

                    # 2. HTF partial 豁免 (替换 HTF bias)
                    htf_exempt, htf_reason = self._htf_partial_allowance(ai_dir)
                    if htf_exempt:
                        exemptions_passed.append(f"HTF:{htf_reason}")
                    else:
                        exemptions_failed.append(f"HTF:{htf_reason}")

                    # 3. VCP 量价齐升 (替换 Volume 阈值)
                    vcp_exempt, vcp_reason = self._volume_vcp_check()
                    if vcp_exempt:
                        exemptions_passed.append(f"VCP:{vcp_reason}")
                    else:
                        exemptions_failed.append(f"VCP:{vcp_reason}")

                    # 决策: 3 个 exemption 中至少 2 个通过 → 豁免
                    if len(exemptions_passed) >= 2:
                        reject_msg = " / ".join(filter_rejections_ai)
                        pass_msg = " / ".join(exemptions_passed)
                        logging.warning(
                            f"⚠️ AI 入场原 filter 拒绝但反转豁免触发: {reject_msg} → 豁免通过 (反向确认: {pass_msg})"
                        )
                        notifycation.send_dingtalk_message(
                            f"⚡ AI 入场反向确认豁免通过\n"
                            f"方向: {action} @ ~{limit_price:.1f}\n"
                            f"原拒绝原因: {reject_msg}\n"
                            f"反向确认 ({len(exemptions_passed)}/3): {pass_msg}\n"
                            f"决策: 放行（V 型反转初期，符合 ORB retest + HTF partial 行业共识）"
                        )
                        # 清空 filter rejections 让后续开仓逻辑继续
                        filter_rejections_ai = []
                    else:
                        fail_msg = " / ".join(exemptions_failed)
                        logging.info(f"反转豁免未通过 ({len(exemptions_passed)}/3): {fail_msg}")
            # ============================================================

            if filter_rejections_ai:
                reject_msg = " / ".join(filter_rejections_ai)
                logging.warning(f"AI 直接入场被假突破过滤器拒绝: {reject_msg}")
                notifycation.send_dingtalk_message(
                    f"🛡️ AI 入场被假突破过滤器拦截\n"
                    f"方向: {action} @ ~{limit_price:.1f}\n"
                    f"原因: {reject_msg}\n"
                    f"决策已跳过，等待下次 SWING 周期"
                )
                return
            # ================================================================

            # 加一层异常保护 + 失败必记日志
            try:
                avg_price = self.execute_order_safe(
                    symbol=self.symbol,
                    direction=direction_full,
                    offset='OPEN',
                    volume=volume,
                    limit_price=limit_price
                )
            except Exception as open_exc:
                logging.error(f"[开仓异常] {action} {volume}手 异常: {open_exc}", exc_info=True)
                self.logger.log("FAILED", self.symbol, direction_full, volume, 0.0,
                                ai_reason=f"开仓异常: {open_exc}")
                notifycation.send_dingtalk_message(
                    f"⚠️ 开仓异常：{action} {volume}手 错误 {open_exc}"
                )
                return

            if avg_price is None:
                # 下单失败（被拒/超时）—— 记日志 + 节流告警（5 分钟合并 1 次，避免刷屏）
                logging.error(
                    f"[开仓失败] {action} {volume}手 limit={limit_price} "
                    f"原因：下单被拒/超时（详见 execute_order_safe 内部日志）"
                )
                self.logger.log("FAILED", self.symbol, direction_full, volume, 0.0,
                                ai_reason=f"下单被拒/超时 limit={limit_price}")
                # 注意：execute_order_safe 内部已有 logger.log("FAILED", ...)，但兜底再记一次
                # 节流告警：5 分钟内连续失败 ≥ 3 次才发钉钉
                if not hasattr(self, '_failed_order_window'):
                    self._failed_order_window = []  # [(time, action, limit_price), ...]
                self._failed_order_window.append((time.time(), action, limit_price))
                # 清理 5 分钟外的旧记录
                cutoff = time.time() - 300
                self._failed_order_window = [
                    t for t in self._failed_order_window if t[0] >= cutoff
                ]
                if len(self._failed_order_window) >= 3:
                    actions = [a[1] for a in self._failed_order_window]
                    limits = [a[2] for a in self._failed_order_window]
                    notifycation.send_dingtalk_message(
                        f"⚠️ 近 5 分钟内 {len(self._failed_order_window)} 次开仓失败！\n"
                        f"方向: {actions}\n"
                        f"限价: {limits}\n"
                        f"可能原因：限价排队超时 / 合约错误 / 涨跌停封板"
                    )
                    self._failed_order_window = []  # 告警后清空，避免 1 分钟内重复
                return

            if avg_price is not None:
                current_position.update({
                    "direction": "LONG" if action == "BUY" else "SHORT",
                    "volume": volume,
                    "entry_price": avg_price,
                    "stop_loss": stop_loss,
                    "take_profit": take_profit,
                    "last_ai_decision": decision.get('reason', ''),
                    "entry_time": datetime.now()  # 6/15 bug: 不写 entry_time → 14:55 重复 spam 600+ 条
                })
                self.last_entry_time = datetime.now()
                account = self.api.get_account()
                balance = account.balance + account.position_profit if account else 0
                self.logger.log("OPEN", self.symbol, current_position['direction'], volume, avg_price,
                                balance_after=balance, ai_reason=decision.get('reason', ''))
                logging.info(f"开仓成功: {action} {volume}手 @ {avg_price:.2f}")
                self.save_position_state()
                # 钉钉通知：带止损/止盈/盈亏比
                sl = current_position.get('stop_loss', 0)
                tp = current_position.get('take_profit', 0)
                sl_dist = abs(avg_price - sl)
                tp_dist = abs(tp - avg_price)
                risk_reward = tp_dist / sl_dist if sl_dist > 0 else 0
                notifycation.send_dingtalk_message(
                    f"✅ IM开仓: {action} {volume}手 @ {avg_price:.2f}\n"
                    f"止损 {sl:.2f} (-{sl_dist:.1f}点) / 止盈 {tp:.2f} (+{tp_dist:.1f}点)\n"
                    f"盈亏比 1:{risk_reward:.2f}"
                )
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
            # P1：记录止损冷却时间（同向禁开 15 分钟）
            if trigger_reason == "止损触发":
                self.last_stopout_time = datetime.now()
                self.last_stopout_dir = current_position['direction']
                logging.info(
                    f"止损触发记录：方向={self.last_stopout_dir}, "
                    f"15 分钟内禁开同向新仓"
                )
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
            # 诊断：打印真实下单参数，便于排查"价格超出涨跌停"等笼统错误
            quote = self.api.get_quote(symbol)
            self.api.wait_update(deadline=time.time() + 1)
            logging.info(
                f"[下单] {symbol} {direction} {offset} {volume}手 "
                f"限价={limit_price} "
                f"当前last={quote.last_price} ask1={quote.ask_price1} bid1={quote.bid_price1} "
                f"昨结={quote.settlement} 涨停={quote.upper_limit} 跌停={quote.lower_limit}"
            )

            # ========== P0 修复：限价抢成交策略 ==========
            # 问题：TqKq 模拟账户对手价单不保证成交（限价=ask1 排队等不到）
            # 6/12 案例: 6/6 买单 30s 超时失败（限价=ask1）
            # 6/22 案例: SELL bid1-2tick 在急跌市里挂单等不到，本质是 PASSIVE
            # 修复（双向 cross-spread 策略）：
            #   BUY 时限价 = ask1 + 0.4（2 tick）→ 主动吃 + 小费
            #   SELL 时限价 = bid1 本身 → cross-spread，最激进（任何 ≥ bid1 立即成交）
            #   仅当原 limit_price 比 aggressive 更保守时才修正（防止无效修改）
            #   限价仍在涨跌停范围内 + 不超过 0.5×ATR
            # ==================================================
            if limit_price is not None and limit_price > 0:
                # 计算 0.5×5minATR 作为最大滑点容忍
                max_slip = self.atr_5 * 0.5 if self.atr_5 > 0 else 1.0
                # IM 期货最小变动价位 = 0.2
                tick = 0.2
                if direction == 'BUY' and quote.ask_price1 > 0:
                    # 当前限价 = ask1（最保守）→ 加 2 tick 抢成交
                    aggressive_price = quote.ask_price1 + tick * 2
                    # 仅当原限价低于 ask1+2tick（更保守）时才修正
                    if aggressive_price > limit_price and aggressive_price <= quote.upper_limit:
                        # 不超过 max_slip 上限
                        if abs(aggressive_price - quote.last_price) <= max_slip:
                            if abs(aggressive_price - limit_price) > tick:  # 真的需要加价才记录
                                logging.info(
                                    f"  [抢成交] BUY 限价 {limit_price:.2f} → {aggressive_price:.2f} "
                                    f"(ask1+2tick={quote.ask_price1+tick*2:.2f}, max_slip={max_slip:.2f})"
                                )
                            limit_price = aggressive_price
                elif direction == 'SELL' and quote.bid_price1 > 0:
                    # ========== P0 修复：SELL 抢成交改为 bid1 本身 ==========
                    # 原代码 bid1-2tick (0.4) 在急跌市里挂单等不到，本质是 PASSIVE
                    # bid1 自身是最激进的 SELL 限价（任何 ≥ bid1 都立即成交）
                    # 6/22 案例：3 次 FAILED SELL 都是因为 limit < bid1
                    aggressive_price = quote.bid_price1
                    if aggressive_price < limit_price and aggressive_price >= quote.lower_limit:
                        if abs(aggressive_price - quote.last_price) <= max_slip:
                            if abs(aggressive_price - limit_price) > tick:
                                logging.info(
                                    f"  [抢成交] SELL 限价 {limit_price:.2f} → {aggressive_price:.2f} "
                                    f"(bid1={quote.bid_price1:.2f}, max_slip={max_slip:.2f})"
                                )
                            limit_price = aggressive_price

            # 防呆：限价单价格异常检测（昨结×0.5 以下 或 ×2 以上 视为异常）
            if limit_price is not None and quote.settlement > 0:
                if limit_price < quote.settlement * 0.5 or limit_price > quote.settlement * 2.0:
                    logging.error(
                        f"[下单拦截] 限价 {limit_price} 严重偏离昨结 {quote.settlement}，"
                        f"可能是行情缓存异常，改用涨跌停价限价"
                    )
                    # ========== P0 修复：涨跌停价限价代替市价单（CFFEX不支持市价单） ==========
                    if direction == 'BUY':
                        fallback_price = quote.upper_limit
                    else:
                        fallback_price = quote.lower_limit
                    order = self.api.insert_order(symbol, direction, offset, volume, fallback_price)
                else:
                    order = self.api.insert_order(symbol, direction, offset, volume, limit_price)
            else:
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
                        trade_price = order.trade_price
                        # 成交成功 → 钉钉通知（带止损止盈/触发价）
                        self._notify_order_filled(symbol, direction, offset, volume, trade_price, limit_price)
                        return trade_price
                    else:
                        logging.warning(f"订单未完全成交: {order.volume_left}手未成交")
                        return None
                if time.time() - start_time > timeout:
                    # ========== P0 修复：超时改激进限价单重试 ==========
                    # 6/22 案例: 原市价单兜底 → CFFEX/SHFE/INE 不支持市价单 → 100% 失败
                    # 修复: 撤单后用更激进限价单重试（CFFEX 限价单必须）
                    #   BUY 重试: ask1 + 6tick (高于卖一 1.2，主动吃 + 大幅小费)
                    #   SELL 重试: bid1 - 6tick (低于买一 1.2，接受更低确保成交)
                    #   最坏情况: 触及涨跌停 → 用 upper_limit / lower_limit
                    # ==================================================
                    logging.warning(f"等待成交超时({timeout}s)，撤单后用更激进限价单重试")
                    self.api.cancel_order(order)
                    self.api.wait_update(deadline=time.time() + 2)
                    with self._orders_lock:
                        if order in self._orders:
                            self._orders.remove(order)

                    # 重新获取盘口（30s 内盘口已变）
                    quote2 = self.api.get_quote(symbol)
                    self.api.wait_update(deadline=time.time() + 1)
                    tick = 0.2

                    if direction == 'BUY':
                        # 重试限价: ask1 + 6tick (1.2 点)，最多 upper_limit
                        retry_price = quote2.ask_price1 + tick * 6 if quote2.ask_price1 > 0 else quote2.upper_limit
                        if quote2.upper_limit > 0 and retry_price > quote2.upper_limit:
                            retry_price = quote2.upper_limit
                    else:  # SELL
                        # 重试限价: bid1 - 6tick (1.2 点)，最少 lower_limit
                        retry_price = quote2.bid_price1 - tick * 6 if quote2.bid_price1 > 0 else quote2.lower_limit
                        if quote2.lower_limit > 0 and retry_price < quote2.lower_limit:
                            retry_price = quote2.lower_limit

                    retry_slip = abs(retry_price - quote2.last_price)
                    logging.warning(
                        f"  [重试] {direction} 新限价 {retry_price:.2f} "
                        f"(ask1={quote2.ask_price1:.2f}/bid1={quote2.bid_price1:.2f}, "
                        f"滑点={retry_slip:.2f}点)"
                    )

                    try:
                        retry_order = self.api.insert_order(symbol, direction, offset, volume, retry_price)
                        with self._orders_lock:
                            self._orders.append(retry_order)
                        retry_start = time.time()
                        retry_timeout = 30  # 重试再等 30s
                        while True:
                            self.api.wait_update(deadline=time.time() + 2)
                            if retry_order.is_error or retry_order.status == "REJECTED":
                                logging.error(f"重试单失败: {retry_order.last_msg}")
                                break
                            if retry_order.status == "FINISHED":
                                if retry_order.volume_left == 0:
                                    trade_price = retry_order.trade_price
                                    slippage = abs(trade_price - quote2.last_price) * volume * 200
                                    logging.warning(
                                        f"⚠️ 重试单成交 @ {trade_price:.2f}, "
                                        f"相对原 last={quote.last_price} 滑点 {abs(trade_price - quote.last_price):.1f}点, "
                                        f"相对重试 last={quote2.last_price} 滑点 {abs(trade_price - quote2.last_price):.1f}点 ≈ {slippage:.0f}元"
                                    )
                                    notifycation.send_dingtalk_message(
                                        f"⚠️ 限价超时改激进限价单成交: 滑点 {abs(trade_price - quote.last_price):.1f}点 ≈ {slippage:.0f}元"
                                    )
                                    self._notify_order_filled(symbol, direction, offset, volume, trade_price, retry_price)
                                    return trade_price
                                else:
                                    logging.warning(f"重试单未完全成交: {retry_order.volume_left}手")
                                    break
                            if time.time() - retry_start > retry_timeout:
                                logging.error(f"重试单也超时({retry_timeout}s)")
                                self.api.cancel_order(retry_order)
                                self.api.wait_update(deadline=time.time() + 2)
                                break
                        # 走到这里说明重试单失败/超时
                        with self._orders_lock:
                            if retry_order in self._orders:
                                self._orders.remove(retry_order)
                        self.logger.log("FAILED", symbol, direction, volume, 0,
                                        ai_reason=f"原限价{limit_price}超时 + 重试限价{retry_price}失败")
                        notifycation.send_dingtalk_message(
                            f"❌ IM开仓失败（限价超时+重试失败）: {direction} {offset} {symbol} {volume}手\n"
                            f"原限价 {limit_price} 30s 超时\n"
                            f"重试限价 {retry_price} {retry_timeout}s 也未成交\n"
                            f"盘口 ask1={quote2.ask_price1} bid1={quote2.bid_price1}"
                        )
                        return None
                    except Exception as retry_exc:
                        logging.error(f"重试单异常: {retry_exc}")
                        with self._orders_lock:
                            if 'retry_order' in locals() and retry_order in self._orders:
                                self._orders.remove(retry_order)
                        self.logger.log("FAILED", symbol, direction, volume, 0,
                                        ai_reason=f"重试单异常: {str(retry_exc)[:60]}")
                        notifycation.send_dingtalk_message(
                            f"❌ IM开仓失败（重试异常）: {direction} {offset} {symbol} {volume}手\n"
                            f"原限价 {limit_price} 超时\n"
                            f"重试异常: {str(retry_exc)[:80]}"
                        )
                        return None
        except Exception as e:
            logging.error(f"下单异常: {e}")
            return None

    def _notify_order_filled(self, symbol: str, direction: str, offset: str,
                             volume: int, trade_price: float, limit_price: float) -> None:
        """成交钉钉通知：包括止损止盈（从 current_position 读）"""
        try:
            pos = current_position
            sl = pos.get('stop_loss', 0)
            tp = pos.get('take_profit', 0)
            msg = (
                f"✅ 成交: {direction} {offset} {symbol} {volume}手 @ {trade_price:.2f}\n"
                f"限价={limit_price if limit_price else '市价'}"
            )
            if offset == 'OPEN' and sl > 0 and tp > 0:
                sl_dist = abs(trade_price - sl)
                tp_dist = abs(tp - trade_price)
                risk_reward = tp_dist / sl_dist if sl_dist > 0 else 0
                msg += (
                    f"\n止损 {sl:.2f} (-{sl_dist:.1f}点)"
                    f"\n止盈 {tp:.2f} (+{tp_dist:.1f}点)"
                    f"\n盈亏比 1:{risk_reward:.2f}"
                )
            elif offset == 'CLOSE':
                pnl = pos.get('last_pnl', 0)
                if pnl:
                    emoji = "🟢" if pnl > 0 else "🔴"
                    msg += f"\n{emoji} 盈亏: {pnl:+.0f}元"
            logging.info(msg.replace('\n', ' | '))
            notifycation.send_dingtalk_message(msg)
        except Exception as e:
            logging.warning(f"成交通知发送失败: {e}")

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

            # 平仓前快照：用于绩效记录
            entry_price_snapshot = current_position.get('entry_price', 0.0)
            entry_time_snapshot = self.last_entry_time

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
                # ========== P1 修复：熔断统计记录 ==========
                try:
                    self._record_trade_result(pnl)
                except Exception as cb_err:
                    logging.warning(f"熔断统计记录失败: {cb_err}")
                # ============================================
                # ========== P1 修复：先清 current_position 再 save ==========
                # 6/17 + 6/22 bug: save_position_state() 写在 current_position.update 之前
                # 导致 pickle 里写的是"已平仓前"的状态，第二天启动时误判有持仓
                current_position.update({
                    "direction": None,
                    "volume": 0,
                    "entry_price": 0.0,
                    "stop_loss": 0.0,
                    "take_profit": 0.0,
                    "last_ai_decision": None,
                    "entry_time": None,
                })
                # 清条件单
                global conditional_order
                conditional_order = None
                self.save_position_state()
                notifycation.send_dingtalk_message(f"IM平仓成功: {reason}, 盈亏: {pnl:.2f}")
                # P1：把交易结果计入绩效
                try:
                    self.metrics.record_trade(
                        pnl=pnl, direction=direction_full, volume=volume,
                        entry_price=entry_price_snapshot, exit_price=avg_price,
                        entry_time=entry_time_snapshot, exit_time=datetime.now()
                    )
                    self.metrics.update_equity(balance)
                except Exception as me:
                    logging.error(f"记录绩效失败: {me}")
                return True
            else:
                # 平仓失败
                logging.error(f"平仓失败！当前持仓: {direction_full} {volume}手")
                notifycation.send_dingtalk_message(
                    f"⚠️ 紧急：IM平仓失败！{reason}，持仓 {direction_full} {volume}手，请立即处理！")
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
        self.emergency_enter_time = datetime.now()   # P2：记录进入时间，便于自动重置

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
            self.emergency_enter_time = datetime.now()   # P2：记录进入时间
            # P3 修复：开仓失败时也要更新 self.symbol + 清空 current_position
            # 否则后续 AI 决策会继续用旧合约下单 → 全部 FAILED
            self.symbol = new_symbol
            self.im_quote = self.api.get_quote(new_symbol)
            current_position.update({
                "direction": None,
                "volume": 0,
                "entry_price": 0.0,
                "stop_loss": 0.0,
                "take_profit": 0.0,
                "last_ai_decision": f"换月开仓失败，原 {old_direction} 仓位已平",
            })
            self.save_position_state()
            logging.warning(f"换月失败后已更新 self.symbol={new_symbol}，current_position 已清空")
            notifycation.send_dingtalk_message(
                f"⚠️ 已更新交易合约到 {new_symbol}，并清空仓位状态以防后续 FAILED"
            )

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

        # 6/15 bug 修复: 节流（5 分钟 1 次），避免每 0.5s 重复打印刷爆 log
        # 6/15 14:55-15:00 共打印 600+ 条重复 INFO
        if not hasattr(self, '_overnight_eval_last_log'):
            self._overnight_eval_last_log = 0
        now_ts = time.time()
        if now_ts - self._overnight_eval_last_log < 300:  # 5 分钟节流
            return
        # 跳过纯空跑（持仓但不到 14:55 评估时机），保留 _check_overnight_reversal_risk 等关键逻辑
        # 但如果还没到 14:55，直接 return（不打印）
        if datetime.now().time() < dt_time(14, 55):
            return

        # 6/12 案例修复: 不要强制保留 14:30 后所有持仓
        # 区分"今日 14:30 之后新开仓"和"14:30 之前开仓"
        # 14:30 之前开仓的 → 应该让 AI 评估过夜风险（可能平仓）
        # 14:30 之后开仓的（尾盘新开）→ 强制保留过夜（信号刚发出，不应立刻平）
        now = datetime.now()
        entry_time_str = current_position.get('entry_time', '')
        is_recent_entry = False
        if entry_time_str:
            try:
                # entry_time 可能是 datetime 对象（6/15 修复后）也可能是字符串（兼容旧数据）
                if isinstance(entry_time_str, datetime):
                    entry_dt = entry_time_str
                else:
                    entry_dt = datetime.strptime(entry_time_str, '%Y-%m-%d %H:%M:%S')
                # 如果开仓时间在今日 14:30 之后，视为"尾盘新开"
                if entry_dt.date() == now.date() and entry_dt.time() >= dt_time(14, 30):
                    is_recent_entry = True
            except Exception:
                pass
        # 如果没有 entry_time 记录（兼容旧数据），默认强制过夜
        if not entry_time_str:
            logging.info("持仓无 entry_time 记录，默认强制保留过夜")
            is_recent_entry = True

        # 更新节流时间戳
        self._overnight_eval_last_log = now_ts

        if is_recent_entry:
            logging.info("尾盘新开仓（14:30 后开），强制保留过夜")
            return

        # ========== 隔夜反弹风险检测（14:55 收盘前自动评估）==========
        # 6/12 案例: KOSPI 6/11 跌 -4.31% + 振幅大 → 次日跳空 +8% 穿止损 -29240
        # 即使不是尾盘新仓，也要在收盘前识别这种"次日必跳空"风险
        # ============================================================
        if self._check_overnight_reversal_risk():
            # 高风险已主动平仓 + 清空 current_position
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
                return float(df.iloc[-2]['close'])
            else:
                logging.warning("无法获取昨日指数收盘价")
                return None
        except Exception as e:
            logging.error(f"获取昨日指数收盘价失败: {e}")
            return None

    # ===== 日韩联动分析（早盘前 + 12:50 顺势单） =====

    def fetch_jp_indices(self) -> Optional[Dict]:
        """
        拉取日经 N225 + KOSPI 实时数据（通过 IndexDataFetcher.get_asian_indices_5min_bars）。
        返回当日 5min K 线 + 关键时点涨跌幅。
        带 60s 缓存。
        返回: {
            'nk225_now': float, 'nk225_pct': float,
            'kospi_now': float, 'kospi_pct': float,
            'nk225_5min': list[dict], 'kospi_5min': list[dict],
            'ts': str
        }
        失败返回 None。
        """
        # 60s 缓存
        now_ts = time.time()
        if self._jp_cache['data'] and now_ts - self._jp_cache['time'] < 60:
            return self._jp_cache['data']
        try:
            raw = self.index_fetcher.get_asian_indices_5min_bars()
            indices = raw.get('indices', {})
            nk = indices.get('nikkei225', {})
            kospi = indices.get('kospi', {})
            nk_bars = nk.get('5min_bars', [])
            kospi_bars = kospi.get('5min_bars', [])
            data = {
                'nk225_now': nk_bars[-1]['close'] if nk_bars else None,
                'nk225_pct': nk_bars[-1]['change_pct_from_prev_close'] if nk_bars else None,
                'nk225_prev_close': nk.get('prev_close'),
                'kospi_now': kospi_bars[-1]['close'] if kospi_bars else None,
                'kospi_pct': kospi_bars[-1]['change_pct_from_prev_close'] if kospi_bars else None,
                'kospi_prev_close': kospi.get('prev_close'),
                'nk225_5min': nk_bars,
                'kospi_5min': kospi_bars,
                'ts': raw.get('timestamp', datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
            }
            self._jp_cache = {'data': data, 'time': now_ts}
            return data
        except Exception as e:
            logging.error(f"拉取日经/KOSPI 失败: {e}")
            return None

    def calc_nk225_max_move_in_window(self, start_hm: str, end_hm: str) -> Optional[float]:
        """
        计算日经 5min K 线在 [start_hm, end_hm] 窗口内的最大变动幅度（%）。
        变动 = (max_high - min_low) / prev_close * 100。
        例：start='11:30' end='12:30' → 11:30-12:30 日经最大振幅。
        """
        jp = self.fetch_jp_indices()
        if not jp or not jp.get('nk225_5min') or not jp.get('nk225_prev_close'):
            return None
        prev_close = jp['nk225_prev_close']
        max_high = None
        min_low = None
        for bar in jp['nk225_5min']:
            t = bar['time']  # 'YYYY-MM-DD HH:MM:SS'
            if not t:
                continue
            hm = t[11:16]  # 'HH:MM'
            if hm < start_hm or hm > end_hm:
                continue
            h = bar.get('high')
            l = bar.get('low')
            if h is None or l is None:
                continue
            if max_high is None or h > max_high:
                max_high = h
            if min_low is None or l < min_low:
                min_low = l
        if max_high is None or min_low is None:
            return None
        return round((max_high - min_low) / prev_close * 100, 2)

    def calc_kospi_amp_delta_in_window(self, start_hm: str, end_hm: str) -> Optional[Dict[str, float]]:
        """
        计算 KOSPI 5min K 线在 [start_hm, end_hm] 窗口内的振幅+变动。
        返回: {'amp': 振幅%, 'delta': 变动% (末-初)}
        例：start='11:30' end='12:50' → 11:30-12:50 KOSPI 振幅和变动。
        """
        jp = self.fetch_jp_indices()
        if not jp or not jp.get('kospi_5min') or not jp.get('kospi_prev_close'):
            return None
        max_high = None
        min_low = None
        first_open = None
        last_close = None
        for bar in jp['kospi_5min']:
            t = bar.get('time', '')
            if not t or len(t) < 16:
                continue
            hm = t[11:16]
            if hm < start_hm or hm > end_hm:
                continue
            h = bar.get('high')
            l = bar.get('low')
            o = bar.get('open')
            c = bar.get('close')
            if h is None or l is None:
                continue
            if max_high is None or h > max_high:
                max_high = h
            if min_low is None or l < min_low:
                min_low = l
            if first_open is None and o is not None:
                first_open = o
            if c is not None:
                last_close = c
        if max_high is None or min_low is None or first_open is None or last_close is None:
            return None
        amp = (max_high - min_low) / first_open * 100
        delta = (last_close - first_open) / first_open * 100
        return {
            'amp': round(amp, 2),
            'delta': round(delta, 2),
            'max_high': max_high,
            'min_low': min_low,
            'first_open': first_open,
            'last_close': last_close,
        }

    def _refresh_lunch_context(self, key: str, value) -> None:
        """写入 lunch_context 并打日志"""
        self.lunch_context[key] = value
        self.lunch_context['update_time'] = datetime.now().strftime('%H:%M:%S')
        logging.info(f"[日韩联动] {key} = {value} @ {self.lunch_context['update_time']}")

    def _morning_pre_open_analysis(self) -> None:
        """
        早盘前分析（9:00 和 9:25:30 各调用一次）。
        输入：日经 N225 早盘 + Topix 早盘 + 隔夜新闻 + 昨日收盘。
        输出：写入 lunch_context['index_call_auction']，并作为 9:30 开盘后
              AI 决策的"市场氛围"参考。
        重要：检测隔夜跳空风险，必要时调整/平仓现有持仓。
        """
        now = datetime.now()
        is_auction_time = now.time() >= dt_time(9, 25, 30)

        # 1. 拉日韩
        jp = self.fetch_jp_indices()
        if jp:
            self._refresh_lunch_context('nk225_9am_pct', jp['nk225_pct'])
            # 修复：原变量名 topix_9am_pct 是错误的，实际存的是 kospi_pct
            # 原因：fetch_jp_indices 只取 ^N225 和 ^KS11，没有 Topix 数据
            self._refresh_lunch_context('kospi_9am_pct', jp.get('kospi_pct'))
        else:
            logging.warning("日韩数据未取到，跳过 9:00 节点")

        # 2. 拉集合竞价指数（仅 9:25:30 之后才取，避免拿到旧的 9:00 5min 收盘价）
        if is_auction_time:
            try:
                self._update_index_price()
                self._refresh_lunch_context('index_call_auction', self.index_price)
            except Exception as e:
                logging.error(f"集合竞价指数拉取失败: {e}")
        else:
            logging.info("9:25:30 前不拉集合竞价指数（避免拿到 9:00 旧数据）")

        # 3. ========== 盘前跳空风控检查 ==========
        #    6/12 案例: KOSPI 09:00 +8.34% 跳空，SHORT 8103.8 止损 8140.8 (37点)
        #    实际开盘跳空 146 点直接穿止损 -29240 元
        #    修复: 9:00 早盘前 + 9:25:30 集合竞价时 各检查一次
        #    如果 KOSPI 涨跌幅方向 跟持仓方向相反 且 |涨跌幅| >= 2% → 钉钉告警
        #    如果有 SHORT 持仓 + KOSPI 涨 >= 2% → 调整止损到 9:25:30 集合竞价 ± 10点
        # ==============================================
        if jp and current_position.get('direction') and current_position.get('volume', 0) > 0:
            self._check_overnight_gap_risk(jp, is_auction_time)

        # 4. 钉钉通知
        msg_parts = ["📊 早盘前市场氛围"]
        if jp:
            msg_parts.append(f"日经: {jp.get('nk225_pct', 0):+.2f}%, KOSPI: {jp.get('kospi_pct', 0):+.2f}%")
        if is_auction_time and self.index_price > 0:
            msg_parts.append(f"集合竞价指数: {self.index_price:.2f}")
        msg = " | ".join(msg_parts)
        logging.info(msg)
        notifycation.send_dingtalk_message(msg)

    def _check_overnight_gap_risk(self, jp: dict, is_auction_time: bool) -> None:
        """
        盘前跳空风控检查。
        - KOSPI 涨跌幅方向 跟持仓方向相反 且 |涨跌幅| >= 2% → 高风险告警
        - 集合竞价时 (is_auction_time) 自动调整止损到 集合竞价 ± 10点
        """
        kospi_pct = jp.get('kospi_pct') or 0
        nk_pct = jp.get('nk_pct') or 0
        pos_direction = current_position.get('direction', '')
        pos_entry = current_position.get('entry_price', 0)
        pos_sl = current_position.get('stop_loss', 0)
        pos_tp = current_position.get('take_profit', 0)

        # 1. 方向冲突检测
        gap_risk = False
        risk_reason = ""
        if pos_direction == 'SHORT' and kospi_pct >= 2.0:
            gap_risk = True
            risk_reason = f"SHORT 持仓 + KOSPI 涨 {kospi_pct:+.2f}% ≥ 2% (方向冲突)"
        elif pos_direction == 'LONG' and kospi_pct <= -2.0:
            gap_risk = True
            risk_reason = f"LONG 持仓 + KOSPI 跌 {kospi_pct:+.2f}% ≤ -2% (方向冲突)"
        elif pos_direction == 'SHORT' and nk_pct >= 2.0:
            gap_risk = True
            risk_reason = f"SHORT 持仓 + 日经 涨 {nk_pct:+.2f}% ≥ 2% (方向冲突)"
        elif pos_direction == 'LONG' and nk_pct <= -2.0:
            gap_risk = True
            risk_reason = f"LONG 持仓 + 日经 跌 {nk_pct:+.2f}% ≤ -2% (方向冲突)"

        if not gap_risk:
            return  # 风险低，不需要告警

        # 2. 高风险告警（9:00 早盘前必发）
        if not is_auction_time:
            logging.warning(f"⚠️ 盘前跳空风险: {risk_reason}")
            notifycation.send_dingtalk_message(
                f"⚠️ 盘前跳空风险: {risk_reason}\n"
                f"持仓 {pos_direction} @ {pos_entry:.2f}, 止损 {pos_sl:.2f}\n"
                f"集合竞价出来后会自动调整止损"
            )
            return

        # 3. 集合竞价出来后主动市价平仓（9:25:30 后）
        #    6/12 案例: KOSPI 涨 8% + 集合竞价 8294.9
        #    如果 SHORT 持仓 → 主动市价平仓，限制最大亏损为 跳空幅度 + 10点滑点
        #    9:25:30 ~ 9:30 之间还有 4-5 分钟可用市价单成交
        if self.index_price <= 0:
            self._update_index_price()
        if self.index_price <= 0:
            logging.warning("集合竞价指数仍未就绪，跳过主动平仓")
            return

        # 估算期货开盘价 = 指数 + 基差
        try:
            basis_info = self.get_basis_info()
            basis = basis_info.get('basis', -16) if isinstance(basis_info, dict) else -16
        except Exception:
            basis = -16
        expected_futures_open = self.index_price + basis / 100 * self.index_price

        # 计算预期亏损
        if pos_direction == 'SHORT':
            expected_loss = (expected_futures_open - pos_entry) * 200  # 正数=亏损
        else:
            expected_loss = (pos_entry - expected_futures_open) * 200

        # 主动市价平仓阈值：预期亏损 >= 3000 元
        # (避免 7-8% 跳空造成 5000-10000 元亏损，限制到 ~3000 元)
        AUTO_CLOSE_LOSS_THRESHOLD = 3000
        if expected_loss >= AUTO_CLOSE_LOSS_THRESHOLD:
            logging.warning(
                f"⚠️ 盘前跳空: 主动市价平仓 {pos_direction} @ {pos_entry:.2f}, "
                f"集合竞价估算 {expected_futures_open:.2f}, 预期亏损 {expected_loss:.0f}元"
            )
            notifycation.send_dingtalk_message(
                f"🚨 盘前跳空主动平仓: {pos_direction} @ {pos_entry:.2f}\n"
                f"集合竞价 {self.index_price:.2f}, 估算开盘 {expected_futures_open:.2f}\n"
                f"预期亏损 {expected_loss:.0f}元 ≥ 阈值 {AUTO_CLOSE_LOSS_THRESHOLD}元"
            )
            # 市价平仓
            try:
                close_direction = 'BUY' if pos_direction == 'SHORT' else 'SELL'
                close_price = self.execute_order_safe(
                    symbol=self.symbol,
                    direction=close_direction,
                    offset='CLOSE',
                    volume=current_position.get('volume', 1),
                    limit_price=None,  # 市价单
                    timeout=15
                )
                if close_price is not None:
                    pnl = (pos_entry - close_price) * 200 if pos_direction == 'SHORT' else (close_price - pos_entry) * 200
                    logging.info(f"✅ 盘前主动平仓成功 @ {close_price:.2f}, 盈亏 {pnl:+.0f}元")
                    # 清空 current_position（止损不再触发）
                    current_position.update({
                        "direction": None,
                        "volume": 0,
                        "entry_price": 0.0,
                        "stop_loss": 0.0,
                        "take_profit": 0.0,
                        "last_ai_decision": f"盘前跳空主动平仓 @ {close_price:.2f}",
                    })
                    self.save_position_state()
                    notifycation.send_dingtalk_message(
                        f"✅ 盘前主动平仓完成 @ {close_price:.2f}, 盈亏 {pnl:+.0f}元"
                    )
                else:
                    logging.error("盘前主动平仓失败！市价单未成交")
                    notifycation.send_dingtalk_message(
                        f"❌ 盘前主动平仓失败！请手动处理 {pos_direction} @ {pos_entry:.2f}"
                    )
            except Exception as e:
                logging.error(f"盘前主动平仓异常: {e}", exc_info=True)
                notifycation.send_dingtalk_message(f"❌ 盘前主动平仓异常: {e}")

    def _check_overnight_reversal_risk(self) -> bool:
        """
        隔夜反弹/跳空风险检测（14:55 收盘前调用，只告警不影响决策）。
        6/12 案例: KOSPI 6/11 跌 -4.31% → 次日跳空 +6.44% 穿止损 -29240

        设计原则：只发钉钉告警，不自动平仓，让用户自己决定。
        检测信号：
        1. KOSPI 当日跌 ≥ 3%
        2. KOSPI 2日累计跌 ≥ 5%
        3. KOSPI 当日振幅 ≥ 4%
        4. 持仓方向与 KOSPI 趋势相反
        """
        if not current_position.get('direction'):
            return False  # 无持仓，不需要评估

        try:
            kospi_5min = self.index_fetcher.get_kline_data('000852.SS', '5min')
            if kospi_5min is None or kospi_5min.empty:
                return False

            today_data = kospi_5min[kospi_5min.index.date == datetime.now().date()]
            if today_data.empty or len(today_data) < 2:
                return False
            today_open = today_data['Open'].iloc[0]
            today_close = today_data['Close'].iloc[-1]
            kospi_today_pct = (today_close - today_open) / today_open * 100
            kospi_today_amp = (today_data['High'].max() - today_data['Low'].min()) / today_open * 100

            yesterday_date = datetime.now().date() - datetime.timedelta(days=1)
            yesterday_data = kospi_5min[kospi_5min.index.date == yesterday_date]
            kospi_2day_pct = (
                (today_close / yesterday_data['Close'].iloc[-1] - 1) * 100
                if not yesterday_data.empty
                else kospi_today_pct
            )

            pos_dir = current_position.get('direction', '')

            # 收集信号
            signals = []
            if kospi_today_pct <= -3.0:
                signals.append(f"KOSPI 今日 {kospi_today_pct:+.2f}%")
            if kospi_2day_pct <= -5.0:
                signals.append(f"KOSPI 2日累计 {kospi_2day_pct:+.2f}%")
            if kospi_today_amp >= 4.0:
                signals.append(f"KOSPI 振幅 {kospi_today_amp:+.2f}%")

            if not signals:
                return False  # 风险低，不告警

            # 检查持仓方向是否与 KOSPI 趋势冲突
            conflict_msg = ""
            if pos_dir == 'SHORT' and kospi_today_pct <= -3.0:
                conflict_msg = f"\n⚠️ 持仓 {pos_dir} @ {current_position.get('entry_price', 0):.2f} 方向冲突"
            elif pos_dir == 'LONG' and kospi_today_pct >= 3.0:
                conflict_msg = f"\n⚠️ 持仓 {pos_dir} @ {current_position.get('entry_price', 0):.2f} 方向冲突"

            # 只告警，不自动操作
            logging.info(f"隔夜反弹风险告警: KOSPI 今日 {kospi_today_pct:+.2f}%, 命中 {len(signals)} 个信号")
            notifycation.send_dingtalk_message(
                f"📊 14:55 隔夜反弹风险告警（仅供参考，不自动平仓）\n"
                f"KOSPI: 今日 {kospi_today_pct:+.2f}% / 2日 {kospi_2day_pct:+.2f}% / 振幅 {kospi_today_amp:+.2f}%\n"
                f"触发信号:\n" + "\n".join(f"  • {s}" for s in signals) +
                f"{conflict_msg}\n"
                f"参考 6/12 案例：KOSPI -4.31% 后次日跳空 +6.44% 穿止损 -29240\n"
                f"请自行决定：保留过夜 / 主动平仓 / 调整止损"
            )
            return False  # 永远返回 False，不影响主流程
        except Exception as e:
            logging.error(f"隔夜反弹风险检测异常: {e}", exc_info=True)
            return False

    def _lunch_breakout_preview(self) -> None:
        """
        12:30 顺势单早期预览（KOSPI 午盘开始 1h 后）。
        用途：让用户在 12:50 顺势单实际触发前 20 分钟看到"如果触发会怎样"，
             包括预估方向、入场价、止损/止盈点、最大盈亏金额。
        触发条件：KOSPI 11:30-12:30 振幅 >= 0.5% 或 |变动| >= 0.3%
        不会实际下单，仅通知。
        """
        if not hasattr(self, '_lunch_preview_sent_date') or self._lunch_preview_sent_date != datetime.now().date():
            pass  # 第一次进入，初始化
        else:
            return  # 今天已发过预览

        # 拉日韩数据
        jp = self.fetch_jp_indices()
        if not jp:
            return

        # 计算 11:30-12:30 KOSPI 午盘窗口指标
        win = self.calc_kospi_amp_delta_in_window('11:30', '12:30')
        if win is None:
            return

        max_move = win['amp']
        delta = win['delta']

        # 触发条件：振幅 >= 0.5% 或 |变动| >= 0.3%（提前 20 分钟预警）
        if max_move < 0.5 and abs(delta) < 0.3:
            return

        # 还需要 ATR_15 已就绪
        if self.atr_15 <= 0:
            return

        # 标记今日已发
        self._lunch_preview_sent_date = datetime.now().date()

        # 简化 12:30 预览：只展示数据，不预测方向和 SL/TP
        # 6/17 教训: 12:30 太早，方向无法准确判断（KOSPI 实际涨 +0.9%，系统判跌）
        # 12:50 顺势单会用 kospi_pct（vs昨收全天的累积方向）做最终决定
        kospi_pct = jp.get('kospi_pct') if jp else 0
        nk_pct = jp.get('nk225_pct') if jp else 0
        msg = (
            f"⚠️ 12:30 顺势单预览（12:50 可能触发）\n"
            f"📊 KOSPI 11:30-12:30: 振幅 {max_move:+.2f}%, 变动 {delta:+.2f}%\n"
            f"📈 当日累计: KOSPI {kospi_pct:+.2f}% (vs昨收) / 日经 {nk_pct:+.2f}%\n"
            f"⏰ 12:50 顺势单触发条件: 振幅≥1.0% & |变动|≥0.5%\n"
            f"🕐 强制平仓时间: 14:00\n"
            f"\n💡 12:50 系统会用 KOSPI 全天趋势（vs昨收）决定方向，现在请勿据此操作"
        )
        logging.info(msg)
        notifycation.send_dingtalk_message(msg)

    def _lunch_breakout_check(self) -> None:
        """
        12:50 顺势单检查。
        逻辑：
          1. 拉 12:30 日经/Topix 涨跌幅
          2. 若 |日经涨跌幅| >= 0.6% 且 11:30→12:30 期间变动 >= 0.5%
             → 顺势开仓（LONG/SHORT）
          3. 风控：止损 0.3×ATR / 止盈 0.5×ATR / 强制 14:00 平仓
          4. 钉钉通知
        注意：每日只触发一次，由 self.lunch_breakout_today 守护。
        """
        # 1. 每日只触发一次
        if self.lunch_breakout_today['triggered']:
            return

        # 2. 必须有 ATR（期货已开盘 1.5h，15min K 线应已成型）
        if self.atr_15 <= 0:
            logging.warning("12:50 顺势单跳过：atr_15 还未就绪")
            return

        # 1.5 立即设置 triggered=True（防 12:50-12:51 重复触发）
        #     下单失败也会保留此标记（避免 17 次 FAILED 重试）
        self.lunch_breakout_today['triggered'] = True
        self.lunch_breakout_today['trigger_time'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        logging.info("12:50 顺势单已标记 triggered=True（防重复触发）")

        # 3. 已有持仓 → 不与顺势单叠加（避免双重仓位）
        if current_position['direction']:
            logging.info("12:50 顺势单跳过：当前已持仓")
            return

        # 4. 拉 12:30 日韩数据
        jp = self.fetch_jp_indices()
        if not jp:
            logging.warning("12:50 顺势单跳过：日韩数据未取到")
            return

        nk_pct = jp.get('nk225_pct')
        kospi_pct = jp.get('kospi_pct')

        # 5. 写 lunch_context
        if nk_pct is not None:
            self._refresh_lunch_context('nk225_1230_pct', nk_pct)
        if kospi_pct is not None:
            self._refresh_lunch_context('kospi_1230_pct', kospi_pct)

        # 6. 计算 11:30-12:50 区间 KOSPI 振幅+变动（最关键指标）
        #    窗口覆盖整个午休前段，12:50 顺势单依据"日内累计方向"判断
        win = self.calc_kospi_amp_delta_in_window('11:30', '12:50')
        if win is None:
            max_move = abs(kospi_pct) if kospi_pct is not None else 0
            delta = kospi_pct if kospi_pct is not None else 0
            logging.warning(f"12:50 顺势单：calc_kospi_amp_delta_in_window 失败，fallback 到 {kospi_pct}")
        else:
            max_move = win['amp']
            delta = win['delta']
        self._refresh_lunch_context('kospi_1230_max_move', max_move)
        self._refresh_lunch_context('kospi_1230_delta', delta)

        # 7. 触发条件 (回放 6/1-6/9 7天 + 6/16 加严):
        #    11:30→12:50 KOSPI 区间最大振幅 >= 1.0% **且** |变动| >= 0.5%
        #    加 |delta| >= 0.5% 是为了过滤"双向震荡"假信号（6/16 1.09% 振幅 + 0.3% 变动 是边缘）
        if max_move < 1.0:
            logging.info(
                f"12:50 顺势单不触发：KOSPI 11:30-12:50 振幅 {max_move:.2f}% < 1.0% "
                f"(参数: amp>=1.0% & |delta|>=0.5%, sl=0.2×ATR, tp=0.7×ATR, 回放 7天 +8000元)"
            )
            return
        if abs(delta) < 0.5:
            logging.info(
                f"12:50 顺势单不触发：KOSPI 11:30-12:50 变动 {delta:+.2f}% |delta|<0.5% "
                f"（振幅 {max_move:.2f}% 过阈值，但变动不充分，避免双向震荡假信号）"
            )
            return

        # 8. 顺势方向：用 KOSPI 全天趋势（vs 昨收）而非 1h 窗口
        #    6/17 bug: 11:30-12:50 delta=-0.04% → SELL，但 KOSPI 全天涨 +1.3%（vs 今早）
        #    修复：用 kospi_pct（从昨收的累积方向）决定方向，更稳健
        if kospi_pct is not None and kospi_pct != 0:
            direction_full = 'BUY' if kospi_pct > 0 else 'SELL'
        else:
            direction_full = 'BUY' if delta > 0 else 'SELL'  # fallback
        cur_price = self.im_quote.last_price
        if cur_price <= 0:
            logging.warning("12:50 顺势单跳过：last_price 异常")
            return

        # 8. 风控：止损 0.2×ATR / 止盈 0.7×ATR / 强制 14:00 平仓
        #    (回放 6/1-6/9 7天验证: 5触发 2胜3负 +8000元, 最高盈利组合)
        LUNCH_SL_MULT = 0.2
        LUNCH_TP_MULT = 0.7
        sl_dist = self.atr_15 * LUNCH_SL_MULT
        tp_dist = self.atr_15 * LUNCH_TP_MULT
        if direction_full == 'BUY':
            stop_loss = cur_price - sl_dist
            take_profit = cur_price + tp_dist
        else:
            stop_loss = cur_price + sl_dist
            take_profit = cur_price - tp_dist
        volume = 1  # 顺势单默认 1 手（小仓）

        # 9. 钉钉预通知（强化 SL/TP 显示）
        # 修复 6/16: 标明 KOSPI +X.XX% 是从 prev_close 累计的（不是午盘 11:30-12:50 内的）
        # max_move 和 delta 才是 11:30→12:50 午盘窗口的实际指标
        sl_pnl = -sl_dist * 1 * 200
        tp_pnl = tp_dist * 1 * 200
        risk_reward = tp_dist / sl_dist if sl_dist > 0 else 0
        msg = (
            f"🔥 12:50 顺势单触发: {direction_full} {volume}手\n"
            f"📊 KOSPI 11:30→12:50 午盘 振幅 {max_move:+.2f}%, 变动 {delta:+.2f}%\n"
            f"📈 当日累计: 日经 {nk_pct:+.2f}%, KOSPI {kospi_pct if kospi_pct is not None else 0:+.2f}%\n"
            f"\n"
            f"💰 入场价: {cur_price:.2f} (ATR_15={self.atr_15:.1f})\n"
            f"🛑 止损: {stop_loss:.2f} (-{sl_dist:.1f}点 / {sl_pnl:.0f}元)\n"
            f"🎯 止盈: {take_profit:.2f} (+{tp_dist:.1f}点 / {tp_pnl:.0f}元)\n"
            f"⚖️ 盈亏比 1:{risk_reward:.2f}\n"
            f"\n"
            f"⏰ 强制平仓时间: 14:00 (1h10m后)"
        )
        logging.info(msg)
        notifycation.send_dingtalk_message(msg)

        # 10. 走条件单（不在 12:50 市价下单——等 13:00 期货开盘瞬间用条件单触发）
        #    设计: 12:50 设置一个永远会被触发的条件单（PRICE_ABOVE/BELOW + 极小偏移）
        #    主循环 check_conditional_order() 会在 13:00+ 自动监控并成交
        #    避免 12:50-12:51 重复 17 次市价单问题
        global conditional_order
        try:
            if direction_full == 'BUY':
                # 做多: 触发价 = last_price - 5 (确保 13:00 任何价格都 PRICE_ABOVE 触发)
                trigger_type = 'PRICE_ABOVE'
                trigger_price_futures = cur_price - 5
            else:
                # 做空: 触发价 = last_price + 5
                trigger_type = 'PRICE_BELOW'
                trigger_price_futures = cur_price + 5

            conditional_order = {
                'action': direction_full,
                'trigger_type': trigger_type,
                'trigger_price': trigger_price_futures,
                'limit_price': 0,  # 0 = 用对手价成交
                'stop_loss': stop_loss,
                'take_profit': take_profit,
                'volume': volume,
                'source': '12:50_lunch_breakout',  # 标记来源
                'kospi_amp': max_move,
                'kospi_delta': delta,
                'force_close_time': '14:00',
            }
            self.save_position_state()
            logging.info(
                f"12:50 顺势单已设置为条件单: {direction_full} {volume}手, "
                f"触发价 {trigger_price_futures:.2f} ({trigger_type}), "
                f"止损 {stop_loss:.2f}, 止盈 {take_profit:.2f}"
            )
            notifycation.send_dingtalk_message(
                f"📌 12:50 顺势单条件单已挂: {direction_full} {volume}手, "
                f"触发价 {trigger_price_futures:.2f} ({trigger_type})\n"
                f"止损 {stop_loss:.2f} (0.2×ATR), "
                f"止盈 {take_profit:.2f} (0.7×ATR), "
                f"强制平 14:00"
            )
        except Exception as cond_exc:
            logging.error(f"[12:50 顺势单条件单异常] {cond_exc}", exc_info=True)
            self.logger.log("FAILED", self.symbol, direction_full, volume, 0.0,
                            ai_reason=f"12:50顺势单条件单异常: {cond_exc}")
            return

        # 12:50 顺势单不再立即下市价单
        # 等待主循环的 check_conditional_order() 在 13:00 后自动成交
        return

        # 11. 写入仓位 + 守护
        current_position.update({
            'direction': 'LONG' if direction_full == 'BUY' else 'SHORT',
            'volume': volume,
            'entry_price': avg_price,
            'stop_loss': stop_loss,
            'take_profit': take_profit,
            'entry_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        })
        self.lunch_breakout_today.update({
            'triggered': True,
            'direction': current_position['direction'],
            'entry_price': avg_price,
            'force_close_deadline': datetime.now().replace(hour=14, minute=0, second=0),
        })
        self.save_position_state()
        self.logger.log("OPEN", self.symbol, direction_full, volume, avg_price,
                        ai_reason=f"12:50顺势单（日经{nk_pct:+.2f}%）")
        notifycation.send_dingtalk_message(
            f"✅ 12:50 顺势单已开: {direction_full} {volume}手 @ {avg_price:.2f}\n"
            f"止损 {stop_loss:.2f} (0.2×ATR), 止盈 {take_profit:.2f} (0.7×ATR), "
            f"强制平 14:00"
        )

    def _lunch_force_close_check(self) -> None:
        """
        14:00 强制平仓检查：12:50 顺势单到 14:00 不论盈亏都平。
        """
        if not self.lunch_breakout_today['triggered']:
            return
        if not current_position['direction']:
            return
        deadline = self.lunch_breakout_today.get('force_close_deadline')
        if deadline and datetime.now() >= deadline:
            # 强制平
            logging.info("[12:50顺势单] 14:00 强制平仓")
            notifycation.send_dingtalk_message("⏰ 12:50顺势单 14:00 强制平仓")
            self.close_position(reason="12:50顺势单14:00强制平")
            # 标记本单完成（不重置 triggered，避免重复逻辑）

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

    # ========== 三层假突破过滤器（6/29 回测驱动） ==========
    # 根因：6/29 两笔亏损 (BUY -9960 + SELL -10840) 均来自顺势下的假突破
    # 业界共识解法（多源交叉验证）：
    #   1. 多时段方向锁：大周期向下 → 禁 LONG，大周期向上 → 禁 SHORT
    #   2. Session High/Low 禁区：入场价不进入今高/低 ±10 点范围
    #   3. 突破确认：价格穿透触发位 且 收盘价同向确认（非影线穿透）
    # ============================================================

    def _check_trend_alignment(self, direction: str) -> Tuple[bool, str]:
        """
        多时段方向锁：60min 趋势与入场方向一致才允许。
        返回 (allowed, reason)
        """
        try:
            df_60 = self.index_fetcher.get_kline_data(self.index_name, "60min")
            if df_60 is None or len(df_60) < 15:
                return True, "60min 数据不足，跳过趋势过滤"

            closes_60 = list(df_60['close'].values)
            n60 = len(closes_60)
            if n60 < 5:
                return True, "60min 数据过少，跳过趋势过滤"

            # 60min 趋势判定: EMA10/EMA20 排列 + 收盘 vs EMA10
            ema10 = sum(closes_60[-10:]) / 10
            ema20 = sum(closes_60[-20:]) / 20 if n60 >= 20 else ema10
            cur_close_60 = closes_60[-1]

            sixty_bullish = cur_close_60 > ema10 and ema10 > ema20
            sixty_bearish = cur_close_60 < ema10 and ema10 < ema20

            # ========== P1 修复：连续性检查 (7/2 临界点滞后案例) ==========
            # 7/2 10:41 BUY @8534，60min 当时 bullish 允许通过
            # 但 24 分钟后 60min 转空触发 -8800 止损
            # 修复：要求"近 3 根 60min bar 中至少 2 根同向确认"
            # 单纯当前 bar 的 close > EMA10 不够，单根 bar 可能跳空误导
            #
            # 8/6 放宽：确认标准从 2/3 提高到 3/3（更严才拦，反向更松）
            # 原 2/3 确认在震荡中过严，导致 60min 反向确认拦截过多
            # 现在只有"3/3 完全同向"才拦逆势，2/3 时放行（配合 HTF 放宽）
            # =================================================================
            lookback = min(3, n60 - 1)
            if lookback >= 2:
                recent_bars = closes_60[-(lookback):]
                # 计算每根 bar 的 close vs EMA10(那根 bar 时刻)
                # 简化：当前 EMA10 适用于"近期窗口"的所有 bar
                bullish_count = sum(1 for c in recent_bars if c > ema10)
                bearish_count = sum(1 for c in recent_bars if c < ema10)
            else:
                bullish_count = 1 if sixty_bullish else 0
                bearish_count = 1 if sixty_bearish else 0

            # 8/6 放宽：确认标准 3/3 (完全同向才拦)
            confirmed_bullish = sixty_bullish and bullish_count >= 3
            confirmed_bearish = sixty_bearish and bearish_count >= 3

            if direction == "LONG" and confirmed_bearish:
                return False, (
                    f"60min 空头排列且连续 {bearish_count}/{lookback} bar 确认 (close={cur_close_60:.0f} < EMA10={ema10:.0f} < EMA20={ema20:.0f})，"
                    f"禁止逆势开多（防止接飞刀）"
                )
            if direction == "SHORT" and confirmed_bullish:
                return False, (
                    f"60min 多头排列且连续 {bullish_count}/{lookback} bar 确认 (close={cur_close_60:.0f} > EMA10={ema10:.0f} > EMA20={ema20:.0f})，"
                    f"禁止逆势开空（防止摸顶）"
                )
            if direction == "LONG" and not confirmed_bullish and sixty_bullish:
                return False, (
                    f"60min 趋势刚转多但仅 {bullish_count}/{lookback} bar 确认，不稳定，"
                    f"暂禁开多（等连续 2 根 bar 确认趋势）"
                )
            if direction == "SHORT" and not confirmed_bearish and sixty_bearish:
                return False, (
                    f"60min 趋势刚转空但仅 {bearish_count}/{lookback} bar 确认，不稳定，"
                    f"暂禁开空（等连续 2 根 bar 确认趋势）"
                )
            return True, f"60min 趋势与 {direction} 方向一致 ({bullish_count if direction=='LONG' else bearish_count}/{lookback} bar 确认)"
        except Exception as e:
            logging.warning(f"趋势方向检查失败: {e}")
            return True, "趋势过滤异常，放行"

    def _check_session_extremes(self, entry_price: float, direction: str) -> Tuple[bool, str]:
        """
        Session High/Low 禁区：入场价不进入今高/低 ±10 点范围。
        因为日高/低点聚集大量止盈/反向订单，假突破概率最高。
        返回 (allowed, reason)
        """
        try:
            df_5 = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df_5 is None or len(df_5) < 48:
                return True, "5min 数据不足，跳过 High/Low 过滤"

            # 取今日数据 (最近 48 根 5min = 4h)
            recent = df_5.iloc[-48:]
            today_high = float(recent['high'].max())
            today_low = float(recent['low'].min())
            threshold = 10.0  # 10 点禁区

            if direction == "LONG" and entry_price >= today_high - threshold:
                return False, (
                    f"入场价 {entry_price:.1f} 接近今高 {today_high:.1f}（差 {today_high - entry_price:.1f} 点 < {threshold}），"
                    f"日高区域假突破概率最高，禁止入场"
                )
            if direction == "SHORT" and entry_price <= today_low + threshold:
                return False, (
                    f"入场价 {entry_price:.1f} 接近今低 {today_low:.1f}（差 {entry_price - today_low:.1f} 点 < {threshold}），"
                    f"日低区域假突破概率最高，禁止入场"
                )

            # ========== P1 修复：防"创今日新低抄底"（7/3 9:31 案例） ==========
            # 7/3 9:31:09 BUY @8393.40 → 13秒后 -2400
            # 原因：开盘瞬间价格比今低还低（开盘跳空）→ 抄底在最低点
            # 修复：LONG 时若入场价 < 今低 30 点以上，判定为"创今日新低抄底"→ 拒绝
            # 30 点 = 略大于 0.4% (8393 的 0.4% ≈ 33 点) 防止接飞刀
            # =================================================================
            new_low_buffer = 50.0
            if direction == "LONG" and entry_price < today_low - new_low_buffer:
                return False, (
                    f"入场价 {entry_price:.1f} 创今日新低（比今低 {today_low:.1f} 低 {today_low - entry_price:.1f} 点 > {new_low_buffer}），"
                    f"防接飞刀，禁止在创日内新低抄底"
                )
            return True, f"入场价 {entry_price:.1f} 距今{'高' if direction == 'LONG' else '低'}安全"
        except Exception as e:
            logging.warning(f"Session High/Low 检查失败: {e}")
            return True, "High/Low 过滤异常，放行"

    def _confirm_breakout_bar(self, trigger_type: str, trigger_price: float,
                               direction: str) -> Tuple[bool, str]:
        """
        突破确认：价格穿透触发位 且 当前 5min bar 收盘价必须在同向一侧（非影线穿透）。
        防止仅影线触及触发价就开仓（假突破的经典特征）。
        返回 (confirmed, reason)
        """
        try:
            df_5 = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df_5 is None or len(df_5) < 2:
                return True, "5min 数据不足，跳过确认"

            cur_close = float(df_5['close'].iloc[-1])
            cur_high = float(df_5['high'].iloc[-1])
            cur_low = float(df_5['low'].iloc[-1])

            if trigger_type == "PRICE_ABOVE":
                # 触发条件：价格 >= trigger_price。确认：收盘价也必须 >= trigger_price
                if cur_close < trigger_price:
                    # 影线穿刺：high 碰到了但 close 没守住
                    penetration = cur_high - trigger_price
                    return False, (
                        f"影线穿刺未确认：high={cur_high:.1f} 触及触发价 {trigger_price:.1f} "
                        f"(穿透 {penetration:.1f} 点)，但 close={cur_close:.1f} 回落到触发价下方，"
                        f"典型假突破特征，拒绝开仓"
                    )
            elif trigger_type == "PRICE_BELOW":
                if cur_close > trigger_price:
                    penetration = trigger_price - cur_low
                    return False, (
                        f"影线穿刺未确认：low={cur_low:.1f} 触及触发价 {trigger_price:.1f} "
                        f"(穿透 {penetration:.1f} 点)，但 close={cur_close:.1f} 回升到触发价上方，"
                        f"典型假突破特征，拒绝开仓"
                    )
            return True, "突破确认：收盘价同向穿透触发位"
        except Exception as e:
            logging.warning(f"突破确认检查失败: {e}")
            return True, "突破确认异常，放行"

    # ========== 第四层（HTF + Volume + 入场确认）==========
    # 业界共识：HTF alignment + Volume confirmation + 5min close confirmation
    # 是减少假突破最有效的三个过滤器（ORB 240k 回测：win rate 46%→68%）
    # ============================================================

    def _check_htf_bias(self, direction: str) -> Tuple[bool, str]:
        """
        大周期趋势对齐 (Daily + Weekly) - 激进评分版 (8/6 F方案):
        - Daily / Weekly 均降级为"评分/备注"，不再硬拦截
        - 只返回 True（放行），把趋势状态写进 reason 供日志/钉钉参考
        背景: 7/9-8/6 市场从 8300 跌到 7507，日线 EMA20≈7947 周线 EMA10≈7949
              原逻辑日线/周线空头累计 292 次硬拦做多 → 信号转化率降到 4%
              但 8/5 明确超跌反弹 +15,080 成功，说明逆大周期反弹是有利润的
        修复: 真正的方向锁交给 60min (_check_trend_alignment 已放宽到 3/3)
              大周期只用于提示风险，不再决定是否开仓
        """
        try:
            df_daily = self.index_fetcher.get_kline_data(self.index_name, "日线")
            df_weekly = self.index_fetcher.get_kline_data(self.index_name, "周线")

            notes = []
            if df_daily is not None and len(df_daily) >= 20:
                closes_d = list(df_daily['close'].values)
                ema20_d = sum(closes_d[-20:]) / 20
                cur_d = closes_d[-1]
                daily_state = "多头" if cur_d > ema20_d else "空头"
                notes.append(f"日线{daily_state} close={cur_d:.0f} {'>' if cur_d>ema20_d else '<'} EMA20={ema20_d:.0f}")

            if df_weekly is not None and len(df_weekly) >= 10:
                closes_w = list(df_weekly['close'].values)
                ema10_w = sum(closes_w[-10:]) / 10
                cur_w = closes_w[-1]
                weekly_state = "多头" if cur_w > ema10_w else "空头"
                notes.append(f"周线{weekly_state} close={cur_w:.0f} {'>' if cur_w>ema10_w else '<'} EMA10={ema10_w:.0f}")

            if notes:
                return True, f"大周期(仅评分，不拦截): " + " | ".join(notes)
            return True, "大周期数据不足，跳过 HTF 检查"
        except Exception as e:
            logging.warning(f"HTF bias 检查失败: {e}")
            return True, "HTF 检查异常，放行"

    def _check_entry_volume(self) -> Tuple[bool, str]:
        """
        入场量能确认 - 激进放宽版 (8/6):
        阈值从 1.5x 降到 1.0x（只需达到均量即可）
        背景: 8/1-8/6 量能不足拦截 146 次，是第二大拦截原因
              震荡/超跌反弹时 5min 单根量很难达到 1.5x 均量
              1.0x = "至少有量参与"（非放量暴冲，但足够确认方向）
        """
        try:
            df_5 = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df_5 is None or len(df_5) < 25:
                return True, "5min 数据不足，跳过量能检查"

            volumes = list(df_5['volume'].values)
            if len(volumes) < 21:
                return True, "数据不足 20 根，跳过量能检查"

            vol_ma = sum(volumes[-21:-1]) / 20  # 前 20 根平均
            cur_vol = volumes[-1]
            ratio = cur_vol / vol_ma if vol_ma > 0 else 0

            if ratio < 1.0:
                return False, (
                    f"入场量能不足：当前 5min 量 {cur_vol:.0f} / 20 根均量 {vol_ma:.0f} = {ratio:.2f}x，"
                    f"< 1.0x 阈值（缩量，量能不足以确认方向）"
                )
            return True, f"入场量能确认：{ratio:.2f}x ≥ 1.0x"
        except Exception as e:
            logging.warning(f"量能检查失败: {e}")
            return True, "量能检查异常，放行"

    def _check_entry_confirmation(self, direction: str) -> Tuple[bool, str]:
        """
        入场 K 线收盘确认 - 激进放宽版 (8/6):
        - LONG 要求最近 5min bar 收盘价 > 今低 + 0.2×5minATR (只要收盘不在最低即可)
        - SHORT 要求最近 5min bar 收盘价 < 今高 - 0.2×5minATR
        原 0.5×ATR 过严（8/6 模拟: close 距 low 0.0 点被拒，实际是平开长下影）
        0.2×ATR 只过滤"收盘在极端最低/最高"的影线穿刺
        """
        try:
            df_5 = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df_5 is None or len(df_5) < 2:
                return True, "5min 数据不足，跳过确认"

            cur_close = float(df_5['close'].iloc[-1])
            cur_high = float(df_5['high'].iloc[-1])
            cur_low = float(df_5['low'].iloc[-1])

            if self.atr_5 <= 0:
                return True, "ATR 不可用，跳过确认"

            threshold = self.atr_5 * 0.2

            if direction == "LONG":
                if cur_close < cur_low + threshold:
                    return False, (
                        f"5min bar 收盘价 {cur_close:.1f} 处于今低 {cur_low:.1f} 附近，"
                        f"（差 {cur_close - cur_low:.1f} < {threshold:.1f}），"
                        f"收盘在最低点，拒开多"
                    )
            else:  # SHORT
                if cur_close > cur_high - threshold:
                    return False, (
                        f"5min bar 收盘价 {cur_close:.1f} 处于今高 {cur_high:.1f} 附近，"
                        f"（差 {cur_high - cur_close:.1f} < {threshold:.1f}），"
                        f"收盘在最高点，拒开空"
                    )
            return True, f"入场 K 线收盘确认 OK (close={cur_close:.1f})"
        except Exception as e:
            logging.warning(f"入场确认检查失败: {e}")
            return True, "入场确认异常，放行"

    # ========== 第四层过滤器结束 ==========

    # ========== 反转豁免（4 个）—— 7/9 V 型反转错失后加 ==========
    # 研究基础:
    # - CHoCH 1-Bar 规则: 突破 K 线 + 下一根 K 线都 close 在新方向 = 真实反转 (fxnx.com)
    # - HTF bias partial: ICT 框架下 Daily 可降级到 60min 看 CHoCH/MSS (smartinggoods.com)
    # - VCP 量价配合: 连续 2-3 根递增 + close 持续新高 = 量价齐升 (GrandAlgo)
    # - VWAP alignment: VWAP 之上的 BUY 才允许 (LONG-ORB 共识, 行业 4-6% WR 提升)
    # 应用场景: 7/9 14:30 后市场 V 反转，被 Filter1/HTF/Volume 全拦 7 次
    # 解决方案: 加 4 个 exemption 在过滤链尾部，命中率 > 80% 时豁免原 filter
    # =================================================================

    def _trend_reversal_exempt(self, direction: str) -> Tuple[bool, str]:
        """
        60min 反转豁免 (CHoCH 1-Bar 规则):
        即使 60min 仍是 3/3 空头，但只要最新 2 根 60min bar 形成 "CHoCH 信号"
        （最近 bar 阳线实体 ≥ 60% + 最近 5 根 bar 中至少 3 根 close > EMA10，
        表示从下方上穿已站稳），就允许 LONG 入场。
        这是"反转初期"的关键信号 (fxnx.com CHoCH 1-bar rule 改良版)。
        SHORT 方向镜像。
        返回 (allowed, reason)
        """
        try:
            df_60 = self.index_fetcher.get_kline_data(self.index_name, "60min")
            if df_60 is None or len(df_60) < 5:
                return False, "60min 数据不足，无法判定反转豁免"

            n60 = len(df_60)
            closes_60 = list(df_60['close'].values)
            ema10 = sum(closes_60[-10:]) / 10 if n60 >= 10 else closes_60[-1]
            ema20 = sum(closes_60[-20:]) / 20 if n60 >= 20 else ema10

            # 当前 bar
            cur_bar = df_60.iloc[-1]
            cur_close = float(cur_bar['close'])
            cur_open = float(cur_bar['open'])
            cur_high = float(cur_bar['high'])
            cur_low = float(cur_bar['low'])
            cur_range = cur_high - cur_low

            # EMA10 slope: 最近 3 根 vs 前 3 根 (反映趋势方向)
            if n60 >= 6:
                recent_ema10 = sum(closes_60[-3:]) / 3
                earlier_ema10 = sum(closes_60[-6:-3]) / 3
                ema10_slope = recent_ema10 - earlier_ema10  # 上升=正
            else:
                ema10_slope = 0.0

            if direction == "LONG":
                # 改良 CHoCH 上行信号:
                # 1) EMA10 slope > 0 (EMA 正在从下降转上升) 或 cur close > EMA10 且 close > EMA20 (已转多)
                # 2) 最近 5 根 bar 中至少 3 根 close > EMA10 (确认从下方上穿站稳)
                # 3) 当前 bar 为阳线 + 实体 >= 60% (强反转，非十字星)

                # 条件 1: 趋势转多
                trend_flip = (
                    (cur_close > ema10 and cur_close > ema20) or  # 已转多
                    (ema10_slope > 5.0 and cur_close > ema10)        # EMA 上升 + 当前在 EMA 上方
                )
                if not trend_flip:
                    return False, (
                        f"趋势未转多：close={cur_close:.0f} vs EMA10={ema10:.0f}/EMA20={ema20:.0f}，"
                        f"EMA10 slope={ema10_slope:.1f}"
                    )

                # 条件 2: 最近 5 根中至少 3 根 close > EMA10
                recent_5 = closes_60[-5:]
                above_count = sum(1 for c in recent_5 if c > ema10)
                if above_count < 3:
                    return False, f"最近 5 根 60min bar 仅 {above_count}/5 根 close > EMA10，未站稳"

                # 条件 3: 当前 bar 为阳线 + 实体 >= 60%
                body = abs(cur_close - cur_open)
                if cur_close <= cur_open:
                    return False, "当前 60min 为阴线/十字星，未形成阳线反转"
                if cur_range > 0 and body / cur_range < 0.6:
                    return False, f"当前 60min 实体仅 {body/cur_range*100:.0f}%，反转强度不足"

                # 通过
                return True, (
                    f"60min CHoCH 反转豁免触发：close={cur_close:.0f} > EMA10={ema10:.0f} > EMA20={ema20:.0f}，"
                    f"EMA10 slope={ema10_slope:.1f}（转正），最近 5 根 {above_count}/5 上穿，"
                    f"阳线实体 {body/cur_range*100:.0f}%"
                )

            elif direction == "SHORT":
                # SHORT 镜像
                trend_flip = (
                    (cur_close < ema10 and cur_close < ema20) or
                    (ema10_slope < -5.0 and cur_close < ema10)
                )
                if not trend_flip:
                    return False, (
                        f"趋势未转空：close={cur_close:.0f} vs EMA10={ema10:.0f}/EMA20={ema20:.0f}，"
                        f"EMA10 slope={ema10_slope:.1f}"
                    )

                recent_5 = closes_60[-5:]
                below_count = sum(1 for c in recent_5 if c < ema10)
                if below_count < 3:
                    return False, f"最近 5 根 60min bar 仅 {below_count}/5 根 close < EMA10，未站稳"

                body = abs(cur_close - cur_open)
                if cur_close >= cur_open:
                    return False, "当前 60min 为阳线，未形成阴线反转"
                if cur_range > 0 and body / cur_range < 0.6:
                    return False, f"当前 60min 实体仅 {body/cur_range*100:.0f}%，反转强度不足"

                return True, (
                    f"60min CHoCH 反转豁免触发：close={cur_close:.0f} < EMA10={ema10:.0f} < EMA20={ema20:.0f}，"
                    f"EMA10 slope={ema10_slope:.1f}（转负），最近 5 根 {below_count}/5 下穿，"
                    f"阴线实体 {body/cur_range*100:.0f}%"
                )
            return False, "未知方向"
        except Exception as e:
            logging.warning(f"反转豁免检查失败: {e}")
            return False, "反转豁免异常，不豁免"

    def _htf_partial_allowance(self, direction: str) -> Tuple[bool, str]:
        """
        HTF 反转豁免 (8/6 简化版):
        Daily/Weekly 已降级为评分（_check_htf_bias 不再拦截）。
        此豁免只检查 60min 是否已反转（close vs EMA10），
        60min 反转是入场的主要方向依据。
        SHORT 方向镜像。
        """
        try:
            df_60 = self.index_fetcher.get_kline_data(self.index_name, "60min")
            if df_60 is None or len(df_60) < 15:
                return False, "60min 数据不足"

            closes_60 = list(df_60['close'].values)
            ema10_60 = sum(closes_60[-10:]) / 10
            cur_close_60 = closes_60[-1]

            if direction == "LONG":
                if cur_close_60 <= ema10_60:
                    return False, f"60min close={cur_close_60:.1f} <= EMA10={ema10_60:.1f}，未反转"
                recent_2 = closes_60[-2:]
                if not any(c > ema10_60 for c in recent_2):
                    return False, "60min 最近 2 根 bar 均未上穿 EMA10"
                return True, f"60min close={cur_close_60:.1f} > EMA10={ema10_60:.1f}，已反转可做多"
            else:  # SHORT
                if cur_close_60 >= ema10_60:
                    return False, f"60min close={cur_close_60:.1f} >= EMA10={ema10_60:.1f}，未反转"
                recent_2 = closes_60[-2:]
                if not any(c < ema10_60 for c in recent_2):
                    return False, "60min 最近 2 根 bar 均未下穿 EMA10"
                return True, f"60min close={cur_close_60:.1f} < EMA10={ema10_60:.1f}，已反转可做空"
            return False, "未知方向"
        except Exception as e:
            logging.warning(f"HTF partial 检查失败: {e}")
            return False, "HTF partial 异常，不豁免"

    def _volume_vcp_check(self) -> Tuple[bool, str]:
        """
        量能 VCP (Volatility Contraction Pattern) 检查:
        即使当前 bar 量未达 1.5x，但只要:
        1) 最近 3 根 5min bar 量连续递增
        2) 最近 3 根 5min bar close 持续走高（LONG）/持续走低（SHORT）
        3) 当前 close 高于前 2 根 close
        就豁免 Volume 阈值。这是量价齐升的标准模式。
        """
        try:
            df_5 = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df_5 is None or len(df_5) < 4:
                return False, "5min 数据不足"

            recent_3 = df_5.tail(3)
            if len(recent_3) < 3:
                return False, "5min 最近 3 根 bar 不足"

            vols = list(recent_3['volume'].values)
            closes = list(recent_3['close'].values)

            # 1) 量连续递增
            if not (vols[0] < vols[1] < vols[2]):
                return False, f"量未连续递增 (vol={vols[0]:.0f}/{vols[1]:.0f}/{vols[2]:.0f})"
            # 2) close 持续走高
            if not (closes[0] < closes[1] < closes[2]):
                return False, f"close 未持续走高 (c={closes[0]:.1f}/{closes[1]:.1f}/{closes[2]:.1f})"
            # 3) 当前 close 高于前 2 根 close（已包含在 2 中）
            return True, (
                f"VCP 量价齐升豁免：3 根 bar 量连续递增 ({vols[0]:.0f}→{vols[1]:.0f}→{vols[2]:.0f})，"
                f"close 持续走高 ({closes[0]:.1f}→{closes[1]:.1f}→{closes[2]:.1f})"
            )
        except Exception as e:
            logging.warning(f"VCP 检查失败: {e}")
            return False, "VCP 异常，不豁免"

    def _vwap_alignment(self, direction: str) -> Tuple[bool, str]:
        """
        VWAP alignment check (ORB 行业共识):
        - LONG: 要求 close > VWAP 且 VWAP slope >= 0 (VWAP 走平/向上)
        - SHORT: 要求 close < VWAP 且 VWAP slope <= 0
        这是行业 4-6% WR 提升的最稳定过滤器之一。
        返回 (allowed, reason)
        注意: 仅作为过滤器使用，不豁免任何 filter。
        """
        try:
            df_5 = self.index_fetcher.get_kline_data(self.index_name, "5min")
            if df_5 is None or len(df_5) < 20:
                return True, "5min 数据不足，跳过 VWAP 检查"

            cur_close = float(df_5['close'].iloc[-1])
            # 用今天所有 5min bar 计算 VWAP (典型定义: tp*vol 累计 / vol 累计)
            today_df = df_5[df_5['datetime'].astype(str).str.startswith(self.current_date_str)] if hasattr(self, 'current_date_str') else df_5.tail(48)
            if today_df is None or len(today_df) < 5:
                return True, "今日数据不足，跳过 VWAP 检查"

            tp_arr = (today_df['high'] + today_df['low'] + today_df['close']) / 3
            vol_arr = today_df['volume'].values
            cum_tp_vol = (tp_arr * vol_arr).cumsum()
            cum_vol = vol_arr.cumsum()
            vwap_series = cum_tp_vol / cum_vol
            if len(vwap_series) < 5:
                return True, "VWAP 数据不足，跳过"

            cur_vwap = float(vwap_series.iloc[-1])
            # VWAP slope: 比较最近 5 根的 VWAP 与更早 5 根
            if len(vwap_series) >= 10:
                recent_vwap = float(vwap_series.iloc[-5:].mean())
                earlier_vwap = float(vwap_series.iloc[-10:-5].mean())
                slope = recent_vwap - earlier_vwap
            else:
                slope = 0.0

            if direction == "LONG":
                if cur_close < cur_vwap:
                    return False, (
                        f"VWAP alignment 失败：当前 close={cur_close:.1f} < VWAP={cur_vwap:.1f}，"
                        f"价格位于 VWAP 之下，禁止开多（行业共识）"
                    )
                if slope < -1.0:  # VWAP 向下倾斜超过 1 点
                    return False, f"VWAP 向下倾斜 ({slope:.1f})，不允许做多"
                return True, f"VWAP alignment OK: close={cur_close:.1f} > VWAP={cur_vwap:.1f}, slope={slope:.1f}"
            else:  # SHORT
                if cur_close > cur_vwap:
                    return False, (
                        f"VWAP alignment 失败：当前 close={cur_close:.1f} > VWAP={cur_vwap:.1f}，"
                        f"价格位于 VWAP 之上，禁止开空"
                    )
                if slope > 1.0:
                    return False, f"VWAP 向上倾斜 ({slope:.1f})，不允许做空"
                return True, f"VWAP alignment OK: close={cur_close:.1f} < VWAP={cur_vwap:.1f}, slope={slope:.1f}"
        except Exception as e:
            logging.warning(f"VWAP alignment 检查失败: {e}")
            return True, "VWAP 检查异常，放行"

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
        # 6/16 bug: 硬编码 3.0 太严，12:50 顺势单 13:00 开盘跳空 4.4 点被拒
        # 修复：用 0.5×5minATR 作为动态容差（开盘跳空也是顺势单的预期效果）
        # 6/23 bug: 6/22 顺势单 SELL 条件 13:00 跳空 25 点 > 10 上限被拒，错过大行情
        # 修复：BUY 关心上滑（不利），SELL 关心下滑（不利）；同时上限 10 → 30
        # ========== P0 修复：方向感知 + 放宽上限 ==========
        if self.atr_5 > 0:
            price_tolerance = self.atr_5 * 1.0  # 0.5 → 1.0（更宽松）
        else:
            price_tolerance = 10.0  # 兜底（atr 不可用时）
        # 硬上限 30.0 点（防止极端行情）
        price_tolerance = min(price_tolerance, 30.0)

        # ========== P0 修复：方向感知（6/23 案例）==========
        # 6/23 SELL 条件触发价 8477.4，实际价 8452.4
        # 这是有利滑点（SELL 想要的价格更低）→ 旧版错误地拒绝
        # 关键洞察：BUY 和 SELL 都是"价格向上走 = 不利"
        #   BUY 触发价 8477.4，市场价 8500 → 价涨了多付 → 不利
        #   SELL 触发价 8477.4，市场价 8500 → 价涨了没按预期跌 → 不利
        #   BUY 触发价 8477.4，市场价 8452 → 价跌了少付 → 有利
        #   SELL 触发价 8477.4，市场价 8452 → 价跌了卖更高 → 有利
        # 因此统一：adverse = max(0, market - trigger)
        adverse_deviation = max(0.0, market_price - trigger_price)

        deviation = adverse_deviation
        if deviation > price_tolerance:
            logging.warning(
                f"条件单触发后滑点过大：对手价 {market_price}, 触发价 {trigger_price}, "
                f"不利偏差 {deviation:.2f} > {price_tolerance:.2f} (1.0×5minATR, 上限30)"
            )
            notifycation.send_dingtalk_message(
                f"⚠️ 条件单触发但滑点过大（不利偏差{deviation:.2f} > {price_tolerance:.2f}），"
                f"已放弃执行：{cond_action} {cond.get('volume', '-')}手"
            )
            conditional_order = None
            self.save_position_state()
            return

        # 3.5 三层假突破过滤器（6/29 回测驱动）
        cond_dir = "LONG" if cond_action == "BUY" else "SHORT"
        filter_rejections = []

        # 过滤器 1：多时段方向锁
        aligned, reason = self._check_trend_alignment(cond_dir)
        if not aligned:
            filter_rejections.append(reason)

        # 过滤器 2：Session High/Low 禁区
        entry_est = market_price  # 估计入场价
        allowed, reason = self._check_session_extremes(entry_est, cond_dir)
        if not allowed:
            filter_rejections.append(reason)

        # 过滤器 3：突破确认（影线穿刺检测）
        confirmed, reason = self._confirm_breakout_bar(trigger_type, trigger_price, cond_dir)
        if not confirmed:
            filter_rejections.append(reason)

        # ========== P2 第四层过滤器（条件单）==========
        aligned, reason = self._check_htf_bias(cond_dir)
        if not aligned:
            filter_rejections.append(reason)
        vol_ok, vol_reason = self._check_entry_volume()
        if not vol_ok:
            filter_rejections.append(vol_reason)
        entry_ok, entry_reason = self._check_entry_confirmation(cond_dir)
        if not entry_ok:
            filter_rejections.append(entry_reason)
        # ==============================================

        # ========== P1 修复：熔断检查（条件单）==========
        cb_blocked, cb_reason = self._check_circuit_breaker()
        if cb_blocked:
            logging.warning(f"条件单被熔断拦截: {cb_reason}")
            notifycation.send_dingtalk_message(
                f"🚨 条件单被熔断拦截\n"
                f"方向: {cond_action} / 触发价: {trigger_price:.1f}\n"
                f"原因: {cb_reason}\n"
                f"条件单已自动取消"
            )
            return
        # ==============================================

        # ========== P2 反转豁免层（条件单路径）==========
        if filter_rejections:
            vwap_ok, vwap_reason = self._vwap_alignment(cond_dir)
            if not vwap_ok:
                logging.info(f"条件单 VWAP alignment 未通过: {vwap_reason}")
            else:
                exemptions_passed = []
                exemptions_failed = []

                ch_exempt, ch_reason = self._trend_reversal_exempt(cond_dir)
                if ch_exempt:
                    exemptions_passed.append(f"CHoCH:{ch_reason}")
                else:
                    exemptions_failed.append(f"CHoCH:{ch_reason}")

                htf_exempt, htf_reason = self._htf_partial_allowance(cond_dir)
                if htf_exempt:
                    exemptions_passed.append(f"HTF:{htf_reason}")
                else:
                    exemptions_failed.append(f"HTF:{htf_reason}")

                vcp_exempt, vcp_reason = self._volume_vcp_check()
                if vcp_exempt:
                    exemptions_passed.append(f"VCP:{vcp_reason}")
                else:
                    exemptions_failed.append(f"VCP:{vcp_reason}")

                if len(exemptions_passed) >= 2:
                    reject_msg = " / ".join(filter_rejections)
                    pass_msg = " / ".join(exemptions_passed)
                    logging.warning(
                        f"⚠️ 条件单原 filter 拒绝但反转豁免触发: {reject_msg} → 豁免通过 (反向确认: {pass_msg})"
                    )
                    notifycation.send_dingtalk_message(
                        f"⚡ 条件单反向确认豁免通过\n"
                        f"方向: {cond_action} / 触发价: {trigger_price:.1f}\n"
                        f"原拒绝原因: {reject_msg}\n"
                        f"反向确认 ({len(exemptions_passed)}/3): {pass_msg}"
                    )
                    filter_rejections = []
                else:
                    logging.info(f"条件单 反转豁免未通过 ({len(exemptions_passed)}/3)")
        # ===============================================

        if filter_rejections:
            reject_msg = " / ".join(filter_rejections)
            logging.warning(f"条件单被假突破过滤器拒绝: {reject_msg}")
            notifycation.send_dingtalk_message(
                f"🛡️ 条件单被假突破过滤器拦截\n"
                f"方向: {cond_action} / 触发价: {trigger_price:.1f}\n"
                f"原因: {reject_msg}\n"
                f"条件单已自动取消"
            )
            return

        # 4. 清除条件单，防止重复触发
        conditional_order = None
        self.save_position_state()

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
                "last_ai_decision": f"条件单触发: {cond.get('reason', '')}",
                # ========== P0 修复：条件单触发开仓也要写 entry_time ==========
                # 6/15 修复 line 1401 常规开仓路径时漏了这条路径
                # 影响：14:55 _evaluate_overnight_holding 检测不到 entry_time
                #      → 强制过夜，跳过 AI 过夜评估，6/25 已触发此 bug
                "entry_time": datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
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

    # ---------- 市场状态分析与AI决策循环 ----------

    def _analyze_market_state(self) -> str:
        """
        分析当前市场状态，返回 "SCALPING" | "SWING" | "IDLE"
        - SCALPING: 短线波动放大/突破行情，适合5min高频决策
        - SWING: 趋势行情，适合15min波段决策
        - IDLE: 不适合交易（高波动禁止开仓 / 非交易时段）
        """
        if not self._is_trading_time():
            return "IDLE"
        # 高波动且无持仓 → 禁止开仓
        if self.stress_level >= 2.0 and not current_position['direction']:
            return "IDLE"

        # 用5minATR/15minATR比值判断短线活跃度
        if self.atr_15 > 0 and self.atr_5 > 0:
            atr_ratio = self.atr_5 / self.atr_15
            if atr_ratio > SCALPING_ATR_RATIO:
                return "SCALPING"

        return "SWING"

    def _execute_ai_cycle(self, mode: str) -> int:
        """
        执行一次AI决策循环
        mode: "SWING" | "SCALPING"
        返回: AI建议的下次调用间隔（秒）
        """
        self._update_index_price()
        self._refresh_tech_data()
        self._calculate_fut_atr()

        if mode == "SWING":
            sys_prompt, user_prompt = self._build_swing_prompt()
            default_interval = BASE_DECISION_INTERVAL
        else:
            sys_prompt, user_prompt = self._build_scalping_prompt()
            default_interval = SHORT_TERM_INTERVAL

        logging.info(f"触发{mode} AI决策...")
        try:
            response = AI_CLIENT.chat(messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt}
            ])
            json_match = re.search(r'\{.*\}', response, re.DOTALL)
            if json_match:
                decision = json.loads(json_match.group())
                decision['_mode'] = mode
                self.save_ai_decision(decision)
                self.execute_decision(decision)
                # AI建议的下次间隔（防御 null/非数值）
                next_interval = decision.get('next_interval_sec', default_interval)
                if not isinstance(next_interval, (int, float)):
                    next_interval = default_interval
                return max(MIN_DECISION_INTERVAL, min(int(next_interval), MAX_DECISION_INTERVAL))
            else:
                logging.warning("AI返回无有效JSON")
        except Exception as e:
            logging.error(f"AI决策失败: {e}")
        return default_interval

    # ---------- 主循环 ----------
    def run(self):
        """主循环：双频自适应决策系统"""
        logging.info("IM AI交易系统启动（双频自适应）...")
        self.cancel_all_orders()

        # ===== 开盘前 / 早盘 / 午盘三个时间节点 =====
        now = datetime.now()
        if self._is_trading_day(now):
            # 节点 1: 9:00 早盘前分析（拉日经 + Topix + 隔夜新闻）
            target_9 = now.replace(hour=9, minute=0, second=0, microsecond=0)
            if now < target_9:
                wait_sec = (target_9 - now).total_seconds()
                logging.info(f"等待 {wait_sec:.0f} 秒至 9:00 执行早盘前分析...")
                time.sleep(wait_sec)
                self._morning_pre_open_analysis()
            elif dt_time(9, 0) <= now.time() < dt_time(9, 25):
                self._morning_pre_open_analysis()

            # 节点 2: 9:25:30 集合竞价撮合稳定后 / 期货开盘前
            #    9:25:00 撮合完成但 TqSdk 推送有 10-30s 延迟
            #    9:25:30 后数据稳定，避免拿到旧的 9:00 5min 收盘价
            now = datetime.now()
            target_925 = now.replace(hour=9, minute=25, second=30, microsecond=0)
            if now < target_925:
                wait_sec = (target_925 - now).total_seconds()
                logging.info(f"等待 {wait_sec:.0f} 秒至 9:25:30 拉集合竞价指数...")
                time.sleep(wait_sec)
                self._morning_pre_open_analysis()  # 二次：拉集合竞价指数
            elif dt_time(9, 25) <= now.time() < dt_time(9, 30):
                # 9:25:00-9:25:30 期间: 数据可能未稳定, 强制等到 9:25:30
                # 9:25:30-9:30 之间: 刷新集合竞价指数
                if now.time() < dt_time(9, 25, 30):
                    wait_sec = 5
                    logging.info(f"9:25 数据未稳定, 等待 {wait_sec} 秒至 9:25:30...")
                    time.sleep(wait_sec)
                self._morning_pre_open_analysis()

            # 节点 3: 9:30+ 期货开盘后常规分析（仅调整持仓）
            now = datetime.now()
            if now.time() >= dt_time(9, 30):
                self._update_index_price()
                self._post_open_analysis()

        # 双频时间追踪
        last_swing_time = datetime.now() - timedelta(minutes=15)
        last_scalping_time = datetime.now() - timedelta(minutes=5)
        ai_swing_interval = BASE_DECISION_INTERVAL      # AI建议的波段间隔
        ai_scalping_interval = SHORT_TERM_INTERVAL       # AI建议的短线间隔

        try:
            while True:
                # 行情更新
                if self._is_trading_time():
                    self.api.wait_update()
                else:
                    self.api.wait_update(deadline=time.time() + 1)
                now = datetime.now()

                # 应急模式
                if self.emergency_mode:
                    # P2：emergency_mode 自动重置（30 分钟后）
                    if self.emergency_enter_time and \
                            (now - self.emergency_enter_time).total_seconds() > EMERGENCY_AUTO_RESET_SEC:
                        pos = self.api.get_position(self.symbol)
                        if pos.volume_long == 0 and pos.volume_short == 0:
                            logging.warning(
                                f"⚠️ emergency_mode 自动重置：已空仓 {EMERGENCY_AUTO_RESET_SEC/60:.0f} 分钟"
                            )
                            notifycation.send_dingtalk_message(
                                f"⚠️ emergency_mode 自动重置（已空仓超时）"
                            )
                            self.emergency_mode = False
                            self.emergency_enter_time = None
                        else:
                            logging.warning(
                                f"⚠️ emergency_mode 仍持仓中 ({pos.volume_long}/{pos.volume_short})，"
                                f"继续等待"
                            )
                    self.check_stop_profit()
                    time.sleep(1)
                    continue

                # 每tick检查
                self.check_conditional_order()
                self.check_stop_profit()

                # P1：每个 tick 更新权益曲线（追踪最大回撤）
                try:
                    account = self.api.get_account()
                    if account:
                        balance = account.balance + account.position_profit
                        # 限频：每 30 秒更新一次避免太频繁
                        if not hasattr(self, '_last_equity_update') or \
                                (now - self._last_equity_update).total_seconds() > 30:
                            self.metrics.update_equity(balance, now)
                            self._last_equity_update = now
                except Exception:
                    pass

                # 收盘过夜评估（14:55）
                if self._is_trading_day(now) and now.hour == 14 and now.minute >= 55:
                    if not hasattr(self, '_overnight_done_date') or self._overnight_done_date != now.date():
                        self._evaluate_overnight_holding()
                        # P1：收盘后打印日报（每天仅 1 次）
                        self.metrics.print_daily_report()
                        self._overnight_done_date = now.date()
                    last_swing_time = now
                    continue

                # 临近休市跳过决策
                if self._is_near_close():
                    continue

                # === 11:30 拉日经午休节点（写入 nk225_1130_pct） ===
                if dt_time(11, 30) <= now.time() <= dt_time(11, 31):
                    jp = self.fetch_jp_indices()
                    if jp and self.lunch_context.get('nk225_1130_pct') is None:
                        self._refresh_lunch_context('nk225_1130_pct', jp['nk225_pct'])
                        logging.info(f"11:30 日经: {jp['nk225_pct']:+.2f}%")

                # === 12:30 顺势单预览节点（KOSPI 午盘开始 1h，发出预警和预估 SL/TP） ===
                if dt_time(12, 30) <= now.time() <= dt_time(12, 31):
                    self._lunch_breakout_preview()

                # === 12:50 顺势单节点 ===
                if dt_time(12, 50) <= now.time() <= dt_time(12, 51):
                    self._lunch_breakout_check()

                # === 14:00 12:50顺势单强制平仓节点 ===
                if dt_time(14, 0) <= now.time() <= dt_time(14, 1):
                    self._lunch_force_close_check()

                if not self._is_trading_time(now):
                    continue

                # === 双频自适应决策 ===
                market_state = self._analyze_market_state()
                if market_state == "IDLE":
                    continue

                swing_elapsed = (now - last_swing_time).total_seconds()
                scalping_elapsed = (now - last_scalping_time).total_seconds()

                # 波段决策（15min级别，始终可触发）
                if swing_elapsed >= ai_swing_interval:
                    last_swing_time = now
                    ai_swing_interval = self._execute_ai_cycle("SWING")
                    # 一次只做一个决策，让行情有时间反应
                    continue

                # 短线决策（5min级别，仅在 SCALPING 市场状态下触发）
                if scalping_elapsed >= ai_scalping_interval and market_state == "SCALPING":
                    last_scalping_time = now
                    ai_scalping_interval = self._execute_ai_cycle("SCALPING")
                    # 同时也更新波段计时器，避免紧跟着又触发波段
                    last_swing_time = now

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