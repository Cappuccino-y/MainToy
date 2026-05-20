import os

# 启用东方财富反爬补丁 (ENABLE_EASTMONEY_PATCH)
# 必须在 import efinance 之前启用
os.environ['no_proxy'] = 'push2his.eastmoney.com,push2.eastmoney.com,fund.eastmoney.com,anonflow2.eastmoney.com'

# 添加 trade 目录到 Python 路径以导入 eastmoney_patch
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'trade'))
from eastmoney_patch import enable_eastmoney_patch
enable_eastmoney_patch()

import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from typing import Dict, Optional, List
import time
import requests
import logging
import json

try:
    import efinance as ef
    EFINANCE_AVAILABLE = True
except ImportError:
    EFINANCE_AVAILABLE = False
    print("错误：efinance 未安装，请执行: pip install efinance")

try:
    import yfinance as yf
    YFINANCE_AVAILABLE = True
except ImportError:
    YFINANCE_AVAILABLE = False
    print("警告：yfinance 未安装，亚洲指数功能不可用。安装命令: pip install yfinance")


class CachedIndexDataFetcher:
    """带本地缓存的指数多周期数据获取器
    
    特性：
    - 本地CSV缓存：避免每次都全量在线获取
    - 增量更新：从上次最后时间戳往后获取新数据
    - 多周期独立缓存：每个周期单独存储
    - 自动合并：新数据与缓存数据自动去重合并
    """

    # 指数名称映射
    INDEX_NAME_MAP = {
        "中证1000": "中证1000",
        "上证指数": "上证指数",
    }

    # 周期配置：efinance 的 klt 参数值
    PERIOD_CONFIG = {
        "5min": {"klt": 5, "days_back": 5},
        "15min": {"klt": 15, "days_back": 7},
        "30min": {"klt": 30, "days_back": 15},
        "60min": {"klt": 60, "days_back": 30},
        "日线": {"klt": 101, "days_back": 180},
        "周线": {"klt": 102, "days_back": 365 * 2},
    }

    def __init__(self, cache_dir: str = None):
        """初始化缓存获取器
        
        Args:
            cache_dir: 缓存目录路径，默认为当前目录下的 cache_data
        """
        if not EFINANCE_AVAILABLE:
            raise ImportError("efinance 未安装，无法使用本类")
        
        # 设置缓存目录
        if cache_dir is None:
            cache_dir = os.path.join(os.path.dirname(__file__), 'cache_data')
        self.cache_dir = cache_dir
        os.makedirs(self.cache_dir, exist_ok=True)
        
        # 缓存元数据文件（记录最后更新时间）
        self.meta_file = os.path.join(self.cache_dir, 'cache_meta.json')
        self._cache_meta = self._load_cache_meta()
        
        self._cache = {}  # 内存缓存

    def _load_cache_meta(self) -> dict:
        """加载缓存元数据"""
        if os.path.exists(self.meta_file):
            try:
                with open(self.meta_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logging.warning(f"加载缓存元数据失败: {e}")
        return {}

    def _save_cache_meta(self):
        """保存缓存元数据"""
        try:
            with open(self.meta_file, 'w', encoding='utf-8') as f:
                json.dump(self._cache_meta, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logging.warning(f"保存缓存元数据失败: {e}")

    def _get_cache_path(self, index_name: str, frequency: str) -> str:
        """获取缓存文件路径"""
        # 文件名格式: {index_name}_{frequency}.csv
        safe_name = index_name.replace("/", "_").replace("\\", "_")
        return os.path.join(self.cache_dir, f"{safe_name}_{frequency}.csv")

    def _get_cached_data(self, index_name: str, frequency: str) -> Optional[pd.DataFrame]:
        """从本地缓存读取数据"""
        cache_path = self._get_cache_path(index_name, frequency)
        if not os.path.exists(cache_path):
            return None
        
        try:
            df = pd.read_csv(cache_path, parse_dates=['datetime'])
            print(f"[缓存] 读取 {index_name} {frequency} 缓存数据，共 {len(df)} 条")
            return df
        except Exception as e:
            logging.warning(f"读取缓存失败: {e}")
            return None

    def _save_to_cache(self, index_name: str, frequency: str, df: pd.DataFrame):
        """保存数据到本地缓存"""
        cache_path = self._get_cache_path(index_name, frequency)
        try:
            # 保存为CSV，不包含index
            df.to_csv(cache_path, index=False)
            
            # 更新元数据
            meta_key = f"{index_name}_{frequency}"
            self._cache_meta[meta_key] = {
                "last_update": datetime.now().isoformat(),
                "last_datetime": df['datetime'].max().isoformat(),
                "total_rows": len(df)
            }
            self._save_cache_meta()
            
            print(f"[缓存] 保存 {index_name} {frequency} 数据到本地，共 {len(df)} 条")
        except Exception as e:
            logging.warning(f"保存缓存失败: {e}")

    def _get_last_cached_datetime(self, index_name: str, frequency: str) -> Optional[datetime]:
        """获取缓存中最后一条数据的时间戳"""
        meta_key = f"{index_name}_{frequency}"
        meta = self._cache_meta.get(meta_key, {})
        last_dt_str = meta.get("last_datetime")
        if last_dt_str:
            try:
                return datetime.fromisoformat(last_dt_str)
            except Exception:
                pass
        return None

    def _get_kline_efinance(self, index_name: str, frequency: str, 
                           start_date: str = None, end_date: str = None) -> Optional[pd.DataFrame]:
        """使用 efinance 获取指定指数的K线数据
        
        Args:
            index_name: 指数名称
            frequency: 周期
            start_date: 开始日期，格式 YYYYMMDD，默认根据周期配置
            end_date: 结束日期，格式 YYYYMMDD，默认今天
        """
        if index_name not in self.INDEX_NAME_MAP:
            print(f"未配置的指数名称: {index_name}")
            return None

        config = self.PERIOD_CONFIG.get(frequency)
        if not config:
            print(f"不支持的周期: {frequency}")
            return None

        klt = config["klt"]
        days_back = config["days_back"]

        if end_date is None:
            end_date = datetime.now().strftime("%Y%m%d")
        if start_date is None:
            start_date = (datetime.now() - timedelta(days=days_back)).strftime("%Y%m%d")

        try:
            # 直接使用指数中文名称获取数据
            df = ef.stock.get_quote_history(
                stock_codes=index_name,
                klt=klt,
                beg=start_date,
                end=end_date
            )

            if df is None or df.empty:
                print(f"[efinance] 未返回 {index_name} {frequency} 数据")
                return None

            # 列名统一映射
            column_map = {
                "日期": "datetime",
                "开盘": "open",
                "最高": "high",
                "最低": "low",
                "收盘": "close",
                "成交量": "volume",
                "成交额": "amount",
                "换手率": "turnover_rate",
            }
            df.rename(columns=column_map, inplace=True)

            # 保留需要的列
            needed_cols = ['datetime', 'open', 'high', 'low', 'close', 'volume', 'amount', 'turnover_rate']
            df = df[[c for c in needed_cols if c in df.columns]]

            # 转换数据类型
            for col in ['open', 'high', 'low', 'close', 'volume', 'amount', 'turnover_rate']:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors='coerce')

            # 时间列处理
            df['datetime'] = pd.to_datetime(df['datetime'])
            df['date'] = df['datetime'].dt.strftime('%Y-%m-%d')

            # 按时间排序
            df.sort_values('datetime', inplace=True)
            df.reset_index(drop=True, inplace=True)

            print(f"[efinance] 获取 {index_name} {frequency} 数据，共 {len(df)} 条")
            return df

        except Exception as e:
            print(f"[efinance] 获取 {index_name} {frequency} 失败: {e}")
            return None

    def _is_trading_time(self) -> bool:
        """判断当前是否为A股交易时间"""
        now = datetime.now()
        # 周末不交易
        if now.weekday() >= 5:
            return False
        # 交易时段：9:30-11:30, 13:00-15:00
        time_str = now.strftime("%H:%M")
        if "09:30" <= time_str <= "11:30" or "13:00" <= time_str <= "15:00":
            return True
        return False

    def _is_cache_fresh(self, index_name: str, frequency: str) -> bool:
        """判断缓存是否已经是最新的，无需更新
        
        规则：
        - 非交易时间：缓存包含今天数据即为最新
        - 交易时间：分钟线需要检查是否在交易时段内，日线收盘后即为最新
        """
        last_dt = self._get_last_cached_datetime(index_name, frequency)
        if last_dt is None:
            return False
        
        now = datetime.now()
        today = now.date()
        last_date = last_dt.date() if hasattr(last_dt, 'date') else last_dt
        
        # 缓存数据不是今天的，需要更新
        if last_date < today:
            return False
        
        # 缓存数据是今天的
        if frequency in ["5min", "15min", "30min", "60min"]:
            # 分钟线：如果当前不在交易时间，且缓存包含今天数据，则为最新
            if not self._is_trading_time():
                return True
            # 交易时间中，检查缓存最后时间是否接近当前时间（5分钟内）
            if (now - last_dt).total_seconds() < 300:
                return True
            return False
        elif frequency == "日线":
            # 日线：15:00后即为最新
            if now.hour >= 15:
                return True
            return False
        elif frequency == "周线":
            # 周线：缓存包含本周数据即为最新
            # 计算本周一
            week_start = today - timedelta(days=today.weekday())
            if last_date >= week_start:
                return True
            return False
        
        return False

    def get_kline_data(self, index_name: str, frequency: str, 
                      use_cache: bool = True, force_refresh: bool = False) -> Optional[pd.DataFrame]:
        """统一入口，获取指定周期的K线数据（带缓存）
        
        Args:
            index_name: 指数名称
            frequency: 周期
            use_cache: 是否使用缓存（默认True）
            force_refresh: 是否强制刷新（忽略缓存，默认False）
        """
        if not use_cache or force_refresh:
            # 不使用缓存，直接获取
            df = self._get_kline_efinance(index_name, frequency)
            if df is not None:
                self._save_to_cache(index_name, frequency, df)
            return df

        # 尝试从缓存读取
        cached_df = self._get_cached_data(index_name, frequency)
        
        if cached_df is None:
            # 无缓存，全量获取
            print(f"[缓存] 无 {index_name} {frequency} 缓存，全量获取")
            df = self._get_kline_efinance(index_name, frequency)
            if df is not None:
                self._save_to_cache(index_name, frequency, df)
            return df

        # 有缓存，检查是否已是最新
        if self._is_cache_fresh(index_name, frequency):
            print(f"[缓存] {index_name} {frequency} 缓存已是最新，直接使用")
            return cached_df

        # 缓存不是最新，增量更新
        last_dt = self._get_last_cached_datetime(index_name, frequency)
        if last_dt is None:
            # 元数据缺失，全量获取
            print(f"[缓存] 元数据缺失，全量获取 {index_name} {frequency}")
            df = self._get_kline_efinance(index_name, frequency)
            if df is not None:
                self._save_to_cache(index_name, frequency, df)
            return df

        # 计算增量获取的起始日期
        # 根据周期决定往前多取几天（防止遗漏）
        config = self.PERIOD_CONFIG.get(frequency, {})
        if "min" in frequency:
            # 分钟线：从最后时间往前1天
            incremental_start = last_dt - timedelta(days=1)
        elif frequency == "日线":
            # 日线：从最后日期往前3天
            incremental_start = last_dt - timedelta(days=3)
        else:
            # 周线：从最后日期往前7天
            incremental_start = last_dt - timedelta(days=7)

        start_date = incremental_start.strftime("%Y%m%d")
        end_date = datetime.now().strftime("%Y%m%d")

        print(f"[缓存] 增量获取 {index_name} {frequency}，从 {start_date} 开始")
        new_df = self._get_kline_efinance(index_name, frequency, start_date, end_date)

        if new_df is None or new_df.empty:
            print(f"[缓存] 无新数据，返回缓存")
            return cached_df

        # 合并缓存和新数据，去重
        merged_df = pd.concat([cached_df, new_df], ignore_index=True)
        merged_df = merged_df.drop_duplicates(subset=['datetime'], keep='last')
        merged_df.sort_values('datetime', inplace=True)
        merged_df.reset_index(drop=True, inplace=True)

        print(f"[缓存] 合并后 {index_name} {frequency} 共 {len(merged_df)} 条")
        
        # 保存合并后的数据
        self._save_to_cache(index_name, frequency, merged_df)
        
        return merged_df

    # ==================== 技术指标计算（保持不变）====================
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

    def analyze_trend(self, df: pd.DataFrame, period: str = "日线") -> Dict[str, str]:
        """技术面综合分析"""
        if df.empty or len(df) < 2:
            return {}

        latest = df.iloc[-1]
        prev = df.iloc[-2]
        analysis = {}

        # ==================== 跨周期敏感度配置 ====================
        if period in ["5min", "15min", "30min", "60min"]:
            gap_threshold = 0.15
            vol_high = 1.3
            vol_low = 0.7
            ma_spread_threshold = 1.0
            price_move_threshold = 0.15
        elif period == "日线":
            gap_threshold = 0.3
            vol_high = 1.5
            vol_low = 0.5
            ma_spread_threshold = 2.0
            price_move_threshold = 0.5
        else:  # 周线
            gap_threshold = 0.5
            vol_high = 1.5
            vol_low = 0.5
            ma_spread_threshold = 3.0
            price_move_threshold = 1.0

        # ==================== 1. 基础涨跌 ====================
        change_pct = (latest['close'] - prev['close']) / prev['close'] * 100
        analysis['change_pct'] = f"{change_pct:+.2f}%"
        analysis['trend'] = "上涨" if change_pct > 0 else "下跌"

        # ==================== 2. 跳空缺口检测 ====================
        gap_pct = (latest['open'] - prev['close']) / prev['close'] * 100
        if abs(gap_pct) > gap_threshold:
            analysis['gap'] = f"{'高开' if gap_pct > 0 else '低开'}{abs(gap_pct):.2f}%"

        # ==================== 3. 均线位置分析 ====================
        ma_columns = [col for col in df.columns if col.startswith('MA')]
        for ma in ma_columns:
            if pd.notna(latest[ma]):
                if latest['close'] > latest[ma]:
                    analysis[f'{ma}_position'] = "站上"
                elif latest['close'] < latest[ma]:
                    analysis[f'{ma}_position'] = "跌破"
                else:
                    analysis[f'{ma}_position'] = "持平"

        # ==================== 4. 均线排列与发散/收敛 ====================
        ma_values = [(ma, latest[ma]) for ma in sorted(ma_columns, key=lambda x: int(x[2:])) if pd.notna(latest[ma])]

        if len(ma_values) >= 3:
            ma_nums = [v for _, v in ma_values]
            if all(ma_nums[i] > ma_nums[i + 1] for i in range(len(ma_nums) - 1)):
                analysis['ma_arrangement'] = "多头排列"
            elif all(ma_nums[i] < ma_nums[i + 1] for i in range(len(ma_nums) - 1)):
                analysis['ma_arrangement'] = "空头排列"
            else:
                analysis['ma_arrangement'] = "均线缠绕"
        else:
            analysis['ma_arrangement'] = "数据不足"

        # 均线发散/收敛程度
        if len(ma_values) >= 2:
            ma_short = ma_values[0][1]
            ma_long = ma_values[-1][1]
            spread_pct = (ma_short - ma_long) / ma_long * 100

            if abs(spread_pct) < ma_spread_threshold * 0.5:
                analysis['ma_spread'] = "极度粘合"
            elif abs(spread_pct) < ma_spread_threshold:
                analysis['ma_spread'] = "粘合"
            elif spread_pct > ma_spread_threshold * 1.5:
                analysis['ma_spread'] = "多头大幅发散"
            elif spread_pct < -ma_spread_threshold * 1.5:
                analysis['ma_spread'] = "空头大幅发散"
            elif spread_pct > ma_spread_threshold:
                analysis['ma_spread'] = "多头发散"
            elif spread_pct < -ma_spread_threshold:
                analysis['ma_spread'] = "空头发散"
            else:
                analysis['ma_spread'] = "正常"
        else:
            analysis['ma_spread'] = "数据不足"

        # ==================== 5. 量能分析 ====================
        if 'Volume_Ratio' in df.columns and pd.notna(latest['Volume_Ratio']):
            ratio = latest['Volume_Ratio']
            if ratio > vol_high:
                analysis['volume_status'] = f"放量（量比{ratio:.2f}）"
            elif ratio < vol_low:
                analysis['volume_status'] = f"缩量（量比{ratio:.2f}）"
            else:
                analysis['volume_status'] = f"量能正常（量比{ratio:.2f}）"

        # ==================== 6. 量价配合关系 ====================
        if 'Volume_Ratio' in df.columns and pd.notna(latest['Volume_Ratio']):
            ratio = latest['Volume_Ratio']
            if ratio > vol_high and change_pct > price_move_threshold:
                analysis['volume_price'] = "放量上涨（健康）"
            elif ratio > vol_high and change_pct < -price_move_threshold:
                analysis['volume_price'] = "放量下跌（警惕）"
            elif ratio < vol_low and change_pct > price_move_threshold:
                analysis['volume_price'] = "缩量上涨（背离）"
            elif ratio < vol_low and change_pct < -price_move_threshold:
                analysis['volume_price'] = "缩量下跌（阴跌/惜售）"
            else:
                analysis['volume_price'] = "量价常态"

        # ==================== 7. 换手率分析 ====================
        if 'turnover_rate' in df.columns and pd.notna(latest['turnover_rate']):
            turnover = latest['turnover_rate']
            avg_turnover = df['turnover_rate'].tail(20).mean() if len(df) >= 20 else turnover
            if turnover > avg_turnover * 1.5:
                analysis['turnover_status'] = f"高换手（{turnover:.2f}%，高于均值）"
            elif turnover < avg_turnover * 0.5:
                analysis['turnover_status'] = f"低换手（{turnover:.2f}%，低于均值）"
            else:
                analysis['turnover_status'] = f"换手正常（{turnover:.2f}%）"

        return analysis

    def get_multi_period_data(self, index_name: str, periods: List[str] = None, 
                             use_cache: bool = True) -> Dict[str, pd.DataFrame]:
        """获取多周期数据（带缓存）"""
        if periods is None:
            periods = ["5min", "15min", "30min", "日线", "周线"]

        ma_periods_map = {
            "5min": [5, 10, 20],
            "15min": [5, 10, 20],
            "30min": [5, 10, 20, 60],
            "60min": [5, 10, 20, 60],
            "日线": [5, 10, 20, 60, 120],
            "周线": [5, 10, 20, 60],
        }

        result = {}
        for period in periods:
            df = self.get_kline_data(index_name, period, use_cache=use_cache)
            if df is not None:
                ma_periods = ma_periods_map.get(period, [5, 10, 20, 60])
                df = self.calculate_ma(df, periods=ma_periods)
                df = self.calculate_volume_ma(df)
                df = self.get_volume_ratio(df)
                result[period] = df
        return result

    def _format_recent_candles(self, df: pd.DataFrame, period: str) -> str:
        n_map = {"5min": 48, "15min": 32, "30min": 20, "60min": 12, "日线": 15, "周线": 10}
        n = n_map.get(period, 10)
        if df.empty or len(df) < n:
            n = len(df)
        recent = df.tail(n).copy()

        lines = [
            f"\n**最近 {n} 根 {period} K 线**",
            "| 时间 | 开盘 | 最高 | 最低 | 收盘 | 成交量 | 涨跌幅 | 换手率 |",
            "|------|------|------|------|------|--------|--------|--------|"
        ]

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

            if 'turnover_rate' in row and pd.notna(row['turnover_rate']):
                turnover_str = f"{row['turnover_rate']:.2f}%"
            else:
                turnover_str = "-"

            lines.append(
                f"| {time_str} | {row['open']:.2f} | {row['high']:.2f} | {row['low']:.2f} | "
                f"{row['close']:.2f} | {volume_str} | {change_pct:+.2f}% | {turnover_str} |"
            )

        return "\n".join(lines)

    def generate_ai_prompt(self, index_name: str = "中证1000", periods: List[str] = None, 
                          use_cache: bool = True) -> str:
        """生成AI分析提示（带缓存）"""
        data_dict = self.get_multi_period_data(index_name, periods, use_cache=use_cache)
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
                    time_str = bar['time'][-8:-3]
                    o = bar['open']
                    h = bar['high']
                    l = bar['low']
                    c = bar['close']
                    vol = bar.get('volume', 0)
                    chg_pct = bar['change_pct_from_prev_close']

                    if vol >= 1_000_000:
                        vol_str = f"{vol / 1_000_000:.1f}M"
                    elif vol >= 1_000:
                        vol_str = f"{vol / 1_000:.1f}K"
                    else:
                        vol_str = str(vol)

                    chg_str = f"{'+' if chg_pct >= 0 else ''}{chg_pct:.2f}%"

                    prompt_parts.append(
                        f"| {time_str} | {o:.2f} | {h:.2f} | {l:.2f} | {c:.2f} | {vol_str} | {chg_str} |"
                    )

                prompt_parts.append("")

            prompt_parts.append("")

        prompt_parts.append(f"# {index_name} 多周期技术面分析数据")
        prompt_parts.append(f"数据更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n")

        for period, df in data_dict.items():
            if df.empty:
                continue
            latest = df.iloc[-1]
            analysis = self.analyze_trend(df)
            prompt_parts.append(f"## {period}周期")
            time_key = 'datetime' if 'datetime' in df.columns else 'date'
            time_val = latest[time_key]
            if hasattr(time_val, 'strftime'):
                time_str = time_val.strftime('%Y-%m-%d %H:%M') if period in ["5min","15min","30min","60min"] else time_val.strftime('%Y-%m-%d')
            else:
                time_str = str(time_val)
            prompt_parts.append(f"- 最新K线时间：{time_str}")
            prompt_parts.append(f"- 开:{latest['open']:.2f} 高:{latest['high']:.2f} 低:{latest['low']:.2f} 收:{latest['close']:.2f}")
            turnover_info = analysis.get('turnover_status', 'N/A')
            prompt_parts.append(
                f"- 涨跌幅：{analysis.get('change_pct', 'N/A')} 量比：{analysis.get('volume_status', 'N/A')} 换手率：{turnover_info}")
            ma_info = [f"{col}={latest[col]:.2f}" for col in df.columns if col.startswith('MA') and pd.notna(latest[col])]
            if ma_info:
                prompt_parts.append(f"- 均线：{', '.join(ma_info)}")
            prompt_parts.append(f"- 均线排列：{analysis.get('ma_arrangement', 'N/A')}")

            ma_position_items = []
            for col in df.columns:
                if col.startswith('MA') and f'{col}_position' in analysis:
                    ma_position_items.append(f"{col}:{analysis[f'{col}_position']}")
            if ma_position_items:
                prompt_parts.append(f"- 均线位置：{', '.join(ma_position_items)}")

            prompt_parts.append(f"- 均线发散：{analysis.get('ma_spread', 'N/A')}")

            if 'volume_price' in analysis:
                prompt_parts.append(f"- 量价配合：{analysis['volume_price']}")

            if 'gap' in analysis:
                prompt_parts.append(f"- 跳空缺口：{analysis['gap']}")

            prompt_parts.append(self._format_recent_candles(df, period))
            prompt_parts.append("")
        return "\n".join(prompt_parts)

    def get_daily_snapshot(self, index_name: str = "中证1000", use_cache: bool = True) -> dict:
        """获取日线快照（带缓存）"""
        df = self.get_kline_data(index_name, "日线", use_cache=use_cache)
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
            'ma5': f"{latest['MA5']:.2f}" if 'MA5' in latest and pd.notna(latest['MA5']) else 'N/A',
            'ma20': f"{latest['MA20']:.2f}" if 'MA20' in latest and pd.notna(latest['MA20']) else 'N/A',
            'volume_ratio': analysis.get('volume_status', 'N/A'),
            'date': latest['date']
        }

    def clear_cache(self, index_name: str = None, frequency: str = None):
        """清除缓存
        
        Args:
            index_name: 指数名称，None表示清除所有
            frequency: 周期，None表示清除该指数所有周期
        """
        if index_name is None:
            # 清除所有缓存
            for f in os.listdir(self.cache_dir):
                if f.endswith('.csv') or f == 'cache_meta.json':
                    os.remove(os.path.join(self.cache_dir, f))
            self._cache_meta = {}
            print("[缓存] 已清除所有缓存")
        elif frequency is None:
            # 清除指定指数的所有周期
            for f in os.listdir(self.cache_dir):
                if f.startswith(index_name) and f.endswith('.csv'):
                    os.remove(os.path.join(self.cache_dir, f))
            # 清除元数据
            keys_to_remove = [k for k in self._cache_meta if k.startswith(index_name)]
            for k in keys_to_remove:
                del self._cache_meta[k]
            self._save_cache_meta()
            print(f"[缓存] 已清除 {index_name} 所有周期缓存")
        else:
            # 清除指定指数和周期
            cache_path = self._get_cache_path(index_name, frequency)
            if os.path.exists(cache_path):
                os.remove(cache_path)
            meta_key = f"{index_name}_{frequency}"
            if meta_key in self._cache_meta:
                del self._cache_meta[meta_key]
                self._save_cache_meta()
            print(f"[缓存] 已清除 {index_name} {frequency} 缓存")

    def get_cache_info(self) -> dict:
        """获取缓存信息"""
        info = {
            "cache_dir": self.cache_dir,
            "cached_indices": {}
        }
        for key, meta in self._cache_meta.items():
            info["cached_indices"][key] = {
                "last_update": meta.get("last_update"),
                "last_datetime": meta.get("last_datetime"),
                "total_rows": meta.get("total_rows")
            }
        return info

    # ==================== 亚洲指数相关（保留原有实现）====================
    def get_asian_indices_5min_bars(self) -> Dict[str, dict]:
        result = {"timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "indices": {}}
        proxy_url = os.environ.get("HTTPS_PROXY", os.environ.get("HTTP_PROXY"))
        if proxy_url:
            proxies = {"http": proxy_url, "https": proxy_url}
        else:
            proxies = None
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json", "Referer": "https://finance.yahoo.com/"}
        index_map = {"nikkei225": "^N225", "kospi": "^KS11"}
        for key, symbol in index_map.items():
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=5m&range=1d"
                resp = requests.get(url, headers=headers, proxies=proxies, timeout=10)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                chart_result = data.get("chart", {}).get("result", [])
                if not chart_result:
                    continue
                result_data = chart_result[0]
                meta = result_data.get("meta", {})
                prev_close = meta.get("previousClose")
                if prev_close is None or prev_close == 0:
                    continue
                timestamps = result_data.get("timestamp", [])
                indicators = result_data.get("indicators", {})
                quote = indicators.get("quote", [{}])[0]
                opens = quote.get("open", [])
                highs = quote.get("high", [])
                lows = quote.get("low", [])
                closes = quote.get("close", [])
                volumes = quote.get("volume", [])
                bars = []
                for i, ts in enumerate(timestamps):
                    if i >= len(opens) or i >= len(highs) or i >= len(lows) or i >= len(closes):
                        break
                    o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                    if None in (o, h, l, c):
                        continue
                    change_pct = (c - prev_close) / prev_close * 100
                    bars.append({
                        "time": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"),
                        "open": round(o, 2), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2),
                        "volume": int(volumes[i]) if i < len(volumes) and volumes[i] else 0,
                        "change_pct_from_prev_close": round(change_pct, 2)
                    })
                result["indices"][key] = {"symbol": symbol, "prev_close": round(prev_close, 2), "5min_bars": bars, "bar_count": len(bars)}
            except Exception as e:
                logging.warning(f"获取 {key} 5min 数据失败: {e}")
        return result

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


if __name__ == "__main__":
    # 使用示例
    with CachedIndexDataFetcher() as fetcher:
        # 首次运行：全量获取并缓存
        print("=" * 50)
        print("首次运行（全量获取 + 缓存）")
        print("=" * 50)
        prompt = fetcher.generate_ai_prompt(use_cache=True)
        print(prompt[:500])  # 打印前500字符
        
        # 查看缓存信息
        print("\n" + "=" * 50)
        print("缓存信息")
        print("=" * 50)
        cache_info = fetcher.get_cache_info()
        print(json.dumps(cache_info, ensure_ascii=False, indent=2))
        
        # 再次运行：增量更新
        print("\n" + "=" * 50)
        print("再次运行（增量更新）")
        print("=" * 50)
        prompt2 = fetcher.generate_ai_prompt(use_cache=True)
        print(prompt2[:500])  # 打印前500字符
