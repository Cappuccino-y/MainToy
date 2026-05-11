import baostock as bs
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from typing import Dict, Optional, List
import time
import requests
import re
import logging
import os
try:
    import yfinance as yf
    YFINANCE_AVAILABLE = True
except ImportError:
    YFINANCE_AVAILABLE = False
    print("警告：yfinance 未安装，亚洲指数功能不可用。安装命令: pip install yfinance")


class IndexDataFetcher:
    """基于 ETF 替代的指数多周期数据获取器，支持点位换算与智能周期适配"""

    # 使用主流 ETF 替代指数（ETF 代码可在 Baostock 查询分钟线）
    ETF_MAP = {
        "中证1000": {
            "etf_code": "sh.512100",  # 南方中证1000ETF
            "index_code": "sh.000852",  # 真实的指数代码，仅用于换算
        },
        "上证指数": {
            "etf_code": "sh.510210",  # 上证综指ETF
            "index_code": "sh.000001",
        },
        # 可自行添加更多 ETF 映射
    }

    # 周期参数：频率代码 + 估算的起始日期偏移天数
    PERIOD_CONFIG = {
        "5min": {"freq": "5", "days_back": 5},
        "15min": {"freq": "15", "days_back": 7},
        "30min": {"freq": "30", "days_back": 15},
        "60min": {"freq": "60", "days_back": 30},
        "日线": {"freq": "d", "days_back": 180},
        "周线": {"freq": "w", "days_back": 365 * 2},
    }

    def __init__(self):
        self.logged_in = False
        self._login()
        self._conversion_factors = {}  # 缓存换算乘数

    def _login(self):
        lg = bs.login()
        if lg.error_code == '0':
            self.logged_in = True
            print("Baostock登录成功")
        else:
            print(f"登录失败: {lg.error_msg}")

    def logout(self):
        if self.logged_in:
            bs.logout()
            self.logged_in = False

    def _get_conversion_factor(self, index_name: str) -> float:
        """获取 ETF 到真实指数的换算乘数"""
        if index_name in self._conversion_factors:
            return self._conversion_factors[index_name]

        etf_code = self.ETF_MAP[index_name]["etf_code"]
        index_code = self.ETF_MAP[index_name]["index_code"]

        # 获取最近一个交易日的 ETF 收盘价
        end_date = datetime.now().strftime("%Y-%m-%d")
        start_date = (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d")

        rs_etf = bs.query_history_k_data_plus(
            etf_code, "date,close", start_date=start_date, end_date=end_date,
            frequency="d", adjustflag="3"
        )
        etf_close = None
        while (rs_etf.error_code == '0') & rs_etf.next():
            etf_close = float(rs_etf.get_row_data()[1])

        # 获取对应日期的真实指数收盘价
        rs_idx = bs.query_history_k_data_plus(
            index_code, "date,close", start_date=start_date, end_date=end_date,
            frequency="d", adjustflag="3"
        )
        idx_close = None
        while (rs_idx.error_code == '0') & rs_idx.next():
            idx_close = float(rs_idx.get_row_data()[1])

        if etf_close and idx_close and etf_close > 0:
            factor = idx_close / etf_close
            self._conversion_factors[index_name] = factor
            print(f"[换算] {index_name} 乘数: {factor:.4f} (ETF={etf_close:.3f}, 指数={idx_close:.2f})")
            return factor
        else:
            print(f"警告：无法计算换算乘数，使用默认值 1000")
            return 1000.0  # 默认近似值

    def _get_conversion_factor(self, index_name: str, trade_date: Optional[str] = None) -> float:
        """
        获取指定日期的 ETF 到指数的换算乘数。
        若未指定日期，则取最近一个交易日的因子（兼容旧调用方式）。
        """
        if index_name not in self.ETF_MAP:
            print(f"未配置 ETF 映射: {index_name}")
            return 1000.0

        etf_code = self.ETF_MAP[index_name]["etf_code"]
        index_code = self.ETF_MAP[index_name]["index_code"]

        # 如果未指定日期，则使用最近一个交易日
        if trade_date is None:
            trade_date = datetime.now().strftime("%Y-%m-%d")

        # 构建缓存 key
        cache_key = f"{index_name}_{trade_date}"
        if cache_key in self._conversion_factors:
            return self._conversion_factors[cache_key]

        # 查询 ETF 当日收盘价
        rs_etf = bs.query_history_k_data_plus(
            etf_code, "date,close",
            start_date=trade_date, end_date=trade_date,
            frequency="d", adjustflag="3"
        )
        etf_close = None
        while (rs_etf.error_code == '0') & rs_etf.next():
            etf_close = float(rs_etf.get_row_data()[1])
            break

        # 查询指数当日收盘价
        rs_idx = bs.query_history_k_data_plus(
            index_code, "date,close",
            start_date=trade_date, end_date=trade_date,
            frequency="d", adjustflag="3"
        )
        idx_close = None
        while (rs_idx.error_code == '0') & rs_idx.next():
            idx_close = float(rs_idx.get_row_data()[1])
            break

        if etf_close and idx_close and etf_close > 0:
            factor = idx_close / etf_close
            self._conversion_factors[cache_key] = factor
            print(f"[日校准] {index_name} {trade_date}: 因子={factor:.4f} (ETF={etf_close:.3f}, 指数={idx_close:.2f})")
            return factor
        else:
            # 若当日数据不可用（比如当天尚未收盘），尝试回退到最近一个有效因子
            print(f"警告：{trade_date} 无有效日线数据，尝试使用最近可用因子")
            # 向前回溯最多 10 天
            for i in range(1, 11):
                prev_date = (datetime.strptime(trade_date, "%Y-%m-%d") - timedelta(days=i)).strftime("%Y-%m-%d")
                prev_key = f"{index_name}_{prev_date}"
                if prev_key in self._conversion_factors:
                    return self._conversion_factors[prev_key]
                # 否则尝试查询该日数据
                rs_etf2 = bs.query_history_k_data_plus(
                    etf_code, "close", start_date=prev_date, end_date=prev_date,
                    frequency="d", adjustflag="3"
                )
                etf_close2 = None
                while (rs_etf2.error_code == '0') & rs_etf2.next():
                    etf_close2 = float(rs_etf2.get_row_data()[0])
                    break
                rs_idx2 = bs.query_history_k_data_plus(
                    index_code, "close", start_date=prev_date, end_date=prev_date,
                    frequency="d", adjustflag="3"
                )
                idx_close2 = None
                while (rs_idx2.error_code == '0') & rs_idx2.next():
                    idx_close2 = float(rs_idx2.get_row_data()[0])
                    break
                if etf_close2 and idx_close2 and etf_close2 > 0:
                    factor = idx_close2 / etf_close2
                    self._conversion_factors[prev_key] = factor
                    print(f"[日校准回溯] 使用 {prev_date} 因子: {factor:.4f}")
                    return factor
            return 1000.0  # 最终保底

    def _convert_etf_to_index(self, df: pd.DataFrame, index_name: str) -> pd.DataFrame:
        """将 ETF 价格列乘以对应日期的换算系数，还原为指数点位"""
        df = df.copy()

        # 确保有 date 列（Baostock 返回的分钟线有 date 字段，格式 YYYY-MM-DD）
        if 'date' not in df.columns:
            # 如果没有 date 列，尝试从 datetime 提取
            if 'datetime' in df.columns:
                df['date'] = df['datetime'].dt.strftime("%Y-%m-%d")
            else:
                print("警告：数据中无日期信息，将使用最近一个固定因子")
                factor = self._get_conversion_factor(index_name)
                for col in ['open', 'high', 'low', 'close']:
                    if col in df.columns:
                        df[col] = df[col] * factor
                return df

        # 获取所有唯一日期
        unique_dates = df['date'].unique()
        date_factor_map = {}
        for d in unique_dates:
            date_factor_map[d] = self._get_conversion_factor(index_name, trade_date=d)

        # 按日期应用因子
        price_cols = ['open', 'high', 'low', 'close']
        for col in price_cols:
            if col in df.columns:
                df[col] = df.apply(lambda row: row[col] * date_factor_map.get(row['date'], 1000.0), axis=1)

        # 均线列也需换算（如果已有）
        ma_cols = [c for c in df.columns if c.startswith('MA')]
        for col in ma_cols:
            df[col] = df.apply(lambda row: row[col] * date_factor_map.get(row['date'], 1000.0), axis=1)

        return df

    def get_kline_data(self, index_name: str, frequency: str) -> Optional[pd.DataFrame]:
        """获取指定周期的K线数据（ETF替代）并换算为指数点位"""
        if index_name not in self.ETF_MAP:
            print(f"未配置 ETF 映射: {index_name}")
            return None

        config = self.PERIOD_CONFIG.get(frequency)
        if not config:
            print(f"不支持的周期: {frequency}")
            return None

        etf_code = self.ETF_MAP[index_name]["etf_code"]
        freq = config["freq"]
        days_back = config["days_back"]

        end_date = datetime.now().strftime("%Y-%m-%d")
        start_date = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")

        # 构建查询字段
        if frequency in ["5min", "15min", "30min", "60min"]:
            fields = "date,time,code,open,high,low,close,volume,amount,adjustflag"
        else:
            fields = "date,code,open,high,low,close,volume,amount,adjustflag"

        rs = bs.query_history_k_data_plus(
            code=etf_code, fields=fields, start_date=start_date, end_date=end_date,
            frequency=freq, adjustflag="3"
        )
        if rs.error_code != '0':
            print(f"查询失败: {rs.error_msg}")
            return None

        data_list = []
        while (rs.error_code == '0') & rs.next():
            data_list.append(rs.get_row_data())
        if not data_list:
            print(f"未获取到 {frequency} 数据")
            return None

        df = pd.DataFrame(data_list, columns=rs.fields)
        numeric_cols = ['open', 'high', 'low', 'close', 'volume', 'amount']
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors='coerce')

        # ---------- 修复时间解析 ----------
        if 'time' in df.columns and frequency in ["5min", "15min", "30min", "60min"]:
            # Baostock 分钟线 time 格式: YYYYMMDDHHMMSSmmm
            df['datetime'] = pd.to_datetime(df['time'], format='%Y%m%d%H%M%S%f', errors='coerce')
        # ---------------------------------

        # 换算为指数点位
        df = self._convert_etf_to_index(df, index_name)

        print(f"成功获取 {index_name}(ETF) {frequency} 数据，共 {len(df)} 条")
        return df

    def calculate_ma(self, df: pd.DataFrame, periods: List[int] = [5, 10, 20, 60]) -> pd.DataFrame:
        df = df.copy()
        for period in periods:
            df[f'MA{period}'] = df['close'].rolling(window=period).mean()
        return df

    def calculate_volume_ma(self, df: pd.DataFrame, period: int = 5) -> pd.DataFrame:
        df = df.copy()
        df[f'Volume_MA{period}'] = df['volume'].rolling(window=period).mean()
        return df

    def get_volume_ratio(self, df: pd.DataFrame, short_period: int = 5) -> pd.DataFrame:
        df = df.copy()
        df['Volume_MA'] = df['volume'].rolling(window=short_period).mean().shift(1)
        df['Volume_Ratio'] = df['volume'] / df['Volume_MA']
        return df

    def analyze_trend(self, df: pd.DataFrame) -> Dict[str, str]:
        if df.empty:
            return {}

        latest = df.iloc[-1]
        prev = df.iloc[-2] if len(df) > 1 else None
        analysis = {}

        # 涨跌分析
        if prev is not None:
            change_pct = (latest['close'] - prev['close']) / prev['close'] * 100
            analysis['change_pct'] = f"{change_pct:.2f}%"
            analysis['trend'] = "上涨" if change_pct > 0 else "下跌"

        # ========== 新增：开盘跳空缺口检测 ==========
        if prev is not None:
            prev_close = prev['close']
            gap_pct = (latest['open'] - prev_close) / prev_close * 100
            if abs(gap_pct) > 0.3:  # 阈值可自行调整
                analysis['gap'] = f"{'高开' if gap_pct > 0 else '低开'}{abs(gap_pct):.2f}%"
        # ========================================

        # 均线位置分析
        ma_columns = [col for col in df.columns if col.startswith('MA')]
        for ma in ma_columns:
            if pd.notna(latest[ma]):
                if latest['close'] > latest[ma]:
                    analysis[f'{ma}_position'] = "站上"
                elif latest['close'] < latest[ma]:
                    analysis[f'{ma}_position'] = "跌破"
                else:
                    analysis[f'{ma}_position'] = "持平"

        # 均线排列分析（多头/空头）
        ma_values = []
        for ma in sorted(ma_columns, key=lambda x: int(x[2:])):
            if pd.notna(latest[ma]):
                ma_values.append((ma, latest[ma]))
        if len(ma_values) >= 3:
            ma_names = [m[0] for m in ma_values]
            ma_nums = [m[1] for m in ma_values]
            if all(ma_nums[i] < ma_nums[i + 1] for i in range(len(ma_nums) - 1)):
                analysis['ma_arrangement'] = "多头排列（均线向上发散）"
            elif all(ma_nums[i] > ma_nums[i + 1] for i in range(len(ma_nums) - 1)):
                analysis['ma_arrangement'] = "空头排列（均线向下发散）"
            else:
                analysis['ma_arrangement'] = "均线缠绕（方向不明）"

        # 量能分析
        if 'Volume_Ratio' in df.columns and pd.notna(latest['Volume_Ratio']):
            ratio = latest['Volume_Ratio']
            if ratio > 1.5:
                analysis['volume_status'] = f"放量（量比{ratio:.2f}）"
            elif ratio < 0.5:
                analysis['volume_status'] = f"缩量（量比{ratio:.2f}）"
            else:
                analysis['volume_status'] = f"量能正常（量比{ratio:.2f}）"

        return analysis

    def get_multi_period_data(self, index_name: str, periods: List[str] = None) -> Dict[str, pd.DataFrame]:
        if periods is None:
            periods = ["5min","15min", "日线", "周线"]
        result = {}
        for period in periods:
            df = self.get_kline_data(index_name, period)
            if df is not None:
                df = self.calculate_ma(df)
                df = self.calculate_volume_ma(df)
                df = self.get_volume_ratio(df)
                result[period] = df
        return result

    def _format_recent_candles(self, df: pd.DataFrame, period: str) -> str:
        """根据周期智能调整展示的 K 线数量，生成 Markdown 表格"""
        # 周期与展示根数映射
        n_map = {
            "5min": 48,  # 一天
            "15min": 32,  # 两天
            "30min": 20,
            "60min": 12,
            "日线": 15,
            "周线": 10,
        }
        n = n_map.get(period, 10)  # 默认 10 根

        if df.empty or len(df) < n:
            n = len(df)
        recent = df.tail(n).copy()

        lines = []
        lines.append(f"\n**最近 {n} 根 {period} K 线**")
        lines.append("| 时间 | 开盘 | 最高 | 最低 | 收盘 | 成交量 | 涨跌幅 |")
        lines.append("|------|------|------|------|------|--------|--------|")

        for _, row in recent.iterrows():
            if 'datetime' in row and pd.notna(row['datetime']):
                if period in ["5min", "15min", "30min", "60min"]:
                    time_str = row['datetime'].strftime('%H:%M')
                else:
                    time_str = row['datetime'].strftime('%m-%d')
            else:
                time_str = str(row.get('date', ''))

            change_pct = (row['close'] - row['open']) / row['open'] * 100 if row['open'] != 0 else 0
            volume_str = f"{row['volume'] / 1e6:.1f}M" if row['volume'] > 1e6 else f"{row['volume']:.0f}"

            lines.append(
                f"| {time_str} | {row['open']:.2f} | {row['high']:.2f} | {row['low']:.2f} | {row['close']:.2f} | {volume_str} | {change_pct:+.2f}% |")

        return "\n".join(lines)

    def generate_ai_prompt(self, index_name: str = "中证1000", periods: List[str] = None) -> str:
        data_dict = self.get_multi_period_data(index_name, periods)
        if not data_dict:
            return "数据获取失败"

        prompt_parts = []

        # ========== 插入亚洲指数完整 5 分钟 K 线表格 + 最新涨跌幅 ==========
        asian_snapshot = self.get_asian_indices_5min_bars()
        if asian_snapshot:
            current_hour = datetime.now().hour
            if 8 <= current_hour < 12:
                title = "日韩早盘 5 分钟走势参考"
            elif 12 <= current_hour < 14:
                title = "日韩午盘 5 分钟走势参考"
            else:
                title = "日韩盘面 5 分钟走势参考"

            prompt_parts.append(f"## {title}")

            indices_data = asian_snapshot.get("indices", {})
            for key, name in [("nikkei225", "日经225"), ("kospi", "韩国KOSPI")]:
                idx_info = indices_data.get(key, {})
                if not idx_info:
                    prompt_parts.append(f"### {name}\n数据获取失败\n")
                    continue

                bars = idx_info.get("5min_bars", [])
                prev_close = idx_info.get("prev_close", 0)
                if not bars:
                    prompt_parts.append(f"### {name}\n暂无5分钟K线数据\n")
                    continue

                # 提取最新数据用于快照描述
                last_bar = bars[-1]
                latest_price = last_bar['close']
                latest_change_pct = last_bar['change_pct_from_prev_close']
                change_symbol = '+' if latest_change_pct >= 0 else ''
                direction = "上涨" if latest_change_pct > 0 else "下跌" if latest_change_pct < 0 else "持平"

                prompt_parts.append(f"**{name}** 前收盘 {prev_close:.2f}，")
                prompt_parts.append(f"最新 {latest_price:.2f}，")
                prompt_parts.append(f"较前收 {direction} {change_symbol}{latest_change_pct:.2f}%\n")

                prompt_parts.append(f"**当日全部 {len(bars)} 根 5 分钟 K 线**")
                prompt_parts.append("| 时间 | 开盘 | 最高 | 最低 | 收盘 | 成交量 | 涨跌幅(较前收) |")
                prompt_parts.append("|------|------|------|------|------|--------|----------------|")

                for bar in bars:
                    # 提取 HH:MM 部分
                    time_str = bar['time'][-8:-3]  # 假设格式为 "YYYY-MM-DD HH:MM:SS"
                    o = bar['open']
                    h = bar['high']
                    l = bar['low']
                    c = bar['close']
                    vol = bar.get('volume', 0)
                    chg_pct = bar['change_pct_from_prev_close']

                    # 格式化成交量（可选）
                    if vol >= 1_000_000:
                        vol_str = f"{vol / 1_000_000:.1f}M"
                    elif vol >= 1_000:
                        vol_str = f"{vol / 1_000:.1f}K"
                    else:
                        vol_str = str(vol)

                    # 涨跌幅带符号显示
                    chg_str = f"{'+' if chg_pct >= 0 else ''}{chg_pct:.2f}%"

                    prompt_parts.append(
                        f"| {time_str} | {o:.2f} | {h:.2f} | {l:.2f} | {c:.2f} | {vol_str} | {chg_str} |"
                    )

                prompt_parts.append("")  # 空行分隔不同指数

            prompt_parts.append("")
        # =====================================

        prompt_parts.append(f"# {index_name} 多周期技术面分析数据 (基于ETF近似还原)")
        prompt_parts.append(f"数据更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
        prompt_parts.append("")
        for period, df in data_dict.items():
            if df.empty:
                continue
            latest = df.iloc[-1]
            analysis = self.analyze_trend(df)
            prompt_parts.append(f"## {period}周期")
            if period in ["5min", "15min", "30min", "60min"]:
                time_str = latest['datetime'].strftime('%Y-%m-%d %H:%M') if 'datetime' in df.columns else latest['date']
                prompt_parts.append(f"- 最新K线时间：{time_str}")
            else:
                prompt_parts.append(f"- 最新K线日期：{latest['date']}")
            prompt_parts.append(
                f"- 开盘：{latest['open']:.2f}，最高：{latest['high']:.2f}，最低：{latest['low']:.2f}，收盘：{latest['close']:.2f}")
            prompt_parts.append(f"- 涨跌幅：{analysis.get('change_pct', 'N/A')}")
            prompt_parts.append(f"- 成交量：{latest['volume']:.0f}，量比：{analysis.get('volume_status', 'N/A')}")
            ma_info = []
            for col in df.columns:
                if col.startswith('MA') and pd.notna(latest[col]):
                    ma_info.append(f"{col}={latest[col]:.2f}")
            if ma_info:
                prompt_parts.append(f"- 均线：{', '.join(ma_info)}")
            prompt_parts.append(f"- 均线排列：{analysis.get('ma_arrangement', 'N/A')}")
            for key, value in analysis.items():
                if key.endswith('_position'):
                    prompt_parts.append(f"- {key.replace('_position', '')}：{value}")
            prompt_parts.append("")
            # 在 generate_ai_prompt 的周期循环内部
            prompt_parts.append(f"## {period}周期")
            # ... 原有的摘要信息 ...
            # 添加表格
            prompt_parts.append(self._format_recent_candles(df, period))
            prompt_parts.append("")  # 空行分隔

        # prompt_parts.append("## 分析任务")
        # prompt_parts.append("请根据以上多周期技术面数据（结合均线位置、量能变化、趋势形态），")
        # prompt_parts.append(f"对{index_name}今日可能走势进行专业分析，给出以下内容：")
        # prompt_parts.append("1. 当前多周期趋势判断（短期、中期、长期）")
        # prompt_parts.append("2. 关键支撑位和压力位（基于均线和近期高低点）")
        # prompt_parts.append("3. 今日可能的走势情景分析（含概率评估）")
        # prompt_parts.append("4. 需要关注的风险点")
        # prompt_parts.append("\n（注：数据由对应ETF价格换算而来，可能与真实指数存在微小跟踪误差）")
        return "\n".join(prompt_parts)

    def get_daily_snapshot(self, index_name: str = "中证1000") -> dict:
        """获取日线快照数据，用于快速填充到 prompt 中"""
        df = self.get_kline_data(index_name, "日线")
        if df is None or df.empty:
            return {}
        df = self.calculate_ma(df)
        df = self.calculate_volume_ma(df)
        df = self.get_volume_ratio(df)
        latest = df.iloc[-1]
        analysis = self.analyze_trend(df)
        return {
            'latest_price': f"{latest['close']:.2f}",
            'change_pct': analysis.get('change_pct', 'N/A'),
            'ma5': f"{latest['MA5']:.2f}" if pd.notna(latest.get('MA5')) else 'N/A',
            'ma20': f"{latest['MA20']:.2f}" if pd.notna(latest.get('MA20')) else 'N/A',
            'volume_ratio': analysis.get('volume_status', 'N/A'),
            'date': latest['date']
        }

    def get_asian_indices_5min_bars(self) -> Dict[str, dict]:
        result = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "indices": {}
        }

        proxy_url = os.environ.get("HTTPS_PROXY", os.environ.get("HTTP_PROXY", "http://127.0.0.1:7890"))
        proxies = {"http": proxy_url, "https": proxy_url}

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json",
            "Referer": "https://finance.yahoo.com/",
        }

        index_map = {"nikkei225": "^N225", "kospi": "^KS11"}

        for key, symbol in index_map.items():
            try:
                # 请求 5 分钟 K 线，范围 1 天
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=5m&range=1d"
                resp = requests.get(url, headers=headers, proxies=proxies, timeout=10)
                if resp.status_code != 200:
                    logging.warning(f"获取 {key} 5min 数据失败，HTTP {resp.status_code}")
                    continue

                data = resp.json()
                chart_result = data.get("chart", {}).get("result", [])
                if not chart_result:
                    continue
                result_data = chart_result[0]

                meta = result_data.get("meta", {})
                prev_close = meta.get("previousClose")
                if prev_close is None or prev_close == 0:
                    logging.warning(f"{key} 无法获取前日收盘价")
                    continue

                # 获取时间戳和 indicators 中的 OHLCV
                timestamps = result_data.get("timestamp", [])
                indicators = result_data.get("indicators", {})
                quote = indicators.get("quote", [{}])[0]

                opens = quote.get("open", [])
                highs = quote.get("high", [])
                lows = quote.get("low", [])
                closes = quote.get("close", [])
                volumes = quote.get("volume", [])

                # 组装 5 分钟 K 线列表
                bars = []
                for i, ts in enumerate(timestamps):
                    # 跳过缺少关键数据的点
                    if i >= len(opens) or i >= len(highs) or i >= len(lows) or i >= len(closes):
                        break
                    o = opens[i]
                    h = highs[i]
                    l = lows[i]
                    c = closes[i]
                    if o is None or h is None or l is None or c is None:
                        continue

                    change_pct = (c - prev_close) / prev_close * 100

                    bars.append({
                        "time": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
                        "open": round(o, 2),
                        "high": round(h, 2),
                        "low": round(l, 2),
                        "close": round(c, 2),
                        "volume": int(volumes[i]) if i < len(volumes) and volumes[i] is not None else 0,
                        "change_pct_from_prev_close": round(change_pct, 2)
                    })

                result["indices"][key] = {
                    "symbol": symbol,
                    "prev_close": round(prev_close, 2),
                    "5min_bars": bars,
                    "bar_count": len(bars)
                }

                logging.info(f"[亚洲指数 5min] {key}: 获取 {len(bars)} 根 K 线，前收盘 {prev_close:.2f}")

            except Exception as e:
                logging.warning(f"获取 {key} 5min 数据失败: {e}")

        return result

    def get_asian_indices_snapshot_old(self) -> Dict[str, dict]:
        """
        使用 yfinance 获取亚洲主要指数实时快照（日经225、韩国KOSPI）。
        用于A股开盘前（8:50左右）了解日韩市场的情绪。
        """
        if not YFINANCE_AVAILABLE:
            print("错误：yfinance 未安装，无法获取亚洲指数快照。")
            return {}

        result = {"timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

        # yfinance 使用的 Ticker 代码
        index_map = {
            "nikkei225": "^N225",  # 日经225
            "kospi": "^KS11"  # 韩国KOSPI
        }

        for key, ticker_code in index_map.items():
            try:
                ticker = yf.Ticker(ticker_code)
                # fast_info 提供快速访问的最新数据
                fast_info = ticker.fast_info
                # info 提供更全面的字典数据
                info = ticker.info

                # 提取所需字段
                result[key] = {
                    "price": float(fast_info.last_price) if fast_info.last_price else 0,
                    "change_pct": float(info.get('regularMarketChangePercent', 0)),
                    "open": float(info.get('regularMarketOpen', 0)),
                    "high": float(info.get('regularMarketDayHigh', 0)),
                    "low": float(info.get('regularMarketDayLow', 0)),
                    "prev_close": float(info.get('regularMarketPreviousClose', 0)),
                    "source": "yfinance"
                }

                print(f"[亚洲指数] {key}: 最新价 {result[key]['price']:.2f}  "
                      f"涨跌幅 {result[key]['change_pct']:+.2f}%")
                time.sleep(0.5)  # 避免连续请求触发限流
            except Exception as e:
                print(f"获取 {key} 数据失败: {e}")

        return result

    def get_asian_indices_snapshot(self) -> Dict[str, dict]:
        result = {"timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

        proxy_url = os.environ.get("HTTPS_PROXY", os.environ.get("HTTP_PROXY", "http://127.0.0.1:7890"))
        proxies = {"http": proxy_url, "https": proxy_url}

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://finance.yahoo.com/",
        }

        index_map = {"nikkei225": "^N225", "kospi": "^KS11"}

        for key, symbol in index_map.items():
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1m&range=1d"
                resp = requests.get(url, headers=headers, proxies=proxies, timeout=10)
                if resp.status_code != 200:
                    logging.warning(f"获取 {key} 失败，HTTP {resp.status_code}")
                    continue

                data = resp.json()
                chart_result = data.get("chart", {}).get("result", [])
                if not chart_result:
                    continue
                result_data = chart_result[0]

                meta = result_data.get("meta", {})
                price = meta.get("regularMarketPrice")
                prev_close = meta.get("previousClose")
                # 尝试从 meta 获取开盘价，若为0则从 indicators 中提取
                open_price = meta.get("regularMarketOpen", 0)

                if price is None:
                    logging.warning(f"{key} 数据缺失")
                    continue

                # 如果 meta 中的开盘价为 0，尝试从 quote 数据中获取第一个有效开盘价
                if open_price == 0:
                    indicators = result_data.get("indicators", {})
                    quote_list = indicators.get("quote", [])
                    if quote_list:
                        opens = quote_list[0].get("open", [])
                        for o in opens:
                            if o is not None and o > 0:
                                open_price = o
                                break

                change_pct = ((price - prev_close) / prev_close * 100) if prev_close and prev_close != 0 else 0.0

                result[key] = {
                    "price": price,
                    "change_pct": change_pct,
                    "open": open_price if open_price else 0,
                    "prev_close": prev_close if prev_close else 0,
                    "source": "yahoo_chart_api"
                }

                logging.info(f"[亚洲指数] {key}: 最新价 {price:.2f} 开盘价 {open_price:.2f} 涨跌幅 {change_pct:+.2f}%")

            except Exception as e:
                logging.warning(f"获取 {key} 数据失败: {e}")

        return result

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.logout()

if __name__ == "__main__":
    with IndexDataFetcher() as bd:
        prompt = bd.generate_ai_prompt()
        print(prompt)