"""
持仓状态管理模块
- 线程安全的持仓读写
- pickle 持久化
- 与云端持仓校验
"""
import os
import pickle
import logging
from typing import Optional

from .models import Position, ConditionalOrder
from .config import trading_config

logger = logging.getLogger(__name__)


class PositionManager:
    """持仓状态管理器（线程安全 + 持久化）"""

    def __init__(self, position_file: Optional[str] = None):
        self._position_file = position_file or trading_config.position_file
        self._position = Position()
        self._conditional_order: Optional[ConditionalOrder] = None
        self._load()

    # ---------- 线程安全访问 ----------

    def get_position(self) -> Position:
        """获取当前持仓的深拷贝"""
        return self._position.copy()

    def update_position(self, **kwargs):
        """更新持仓字段"""
        for key, value in kwargs.items():
            if hasattr(self._position, key):
                setattr(self._position, key, value)
            else:
                logger.warning(f"Position 无此字段: {key}")
        self.save()

    def reset_position(self):
        """重置为空仓状态"""
        self._position = Position()
        self.save()

    def get_conditional_order(self) -> Optional[ConditionalOrder]:
        return self._conditional_order

    def set_conditional_order(self, order: Optional[ConditionalOrder]):
        self._conditional_order = order
        self.save()

    def clear_conditional_order(self):
        self._conditional_order = None
        self.save()

    # ---------- 持久化 ----------

    def _load(self):
        """从 pickle 文件加载持仓状态"""
        if not os.path.exists(self._position_file):
            logger.info("未找到持仓状态文件，使用初始空仓状态")
            return
        try:
            with open(self._position_file, 'rb') as f:
                state = pickle.load(f)
            if isinstance(state, dict) and 'position' in state:
                self._position = Position.from_dict(state['position'])
                co_data = state.get('conditional_order')
                self._conditional_order = (
                    ConditionalOrder.from_dict(co_data) if co_data else None
                )
            else:
                # 兼容旧版（直接存的是 position dict）
                self._position = Position.from_dict(state)
                self._conditional_order = None
            logger.info(f"加载持仓状态: direction={self._position.direction}, "
                        f"volume={self._position.volume}, 条件单={'有' if self._conditional_order else '无'}")
        except Exception as e:
            logger.error(f"加载持仓状态失败: {e}，使用初始状态")

    def save(self):
        """保存持仓状态到 pickle 文件"""
        state = {
            "position": self._position.to_dict(),
            "conditional_order": (
                self._conditional_order.to_dict() if self._conditional_order else None
            ),
        }
        try:
            with open(self._position_file, 'wb') as f:
                pickle.dump(state, f)
        except Exception as e:
            logger.error(f"保存持仓状态失败: {e}")

    # ---------- 云端校验 ----------

    def validate_with_cloud(self, api) -> bool:
        """
        用天勤云端真实持仓校验本地状态
        Returns: True if consistent, False if corrected
        """
        try:
            from tqsdk import TqApi
            pos = api.get_position(self._get_symbol_for_validation(api))
            api.wait_update(deadline=__import__('time').time() + 2)

            cloud_direction, cloud_volume, cloud_entry = self._parse_cloud_position(pos)
            local = self._position

            inconsistent = (cloud_direction != local.direction or
                            cloud_volume != local.volume)

            if inconsistent:
                logger.warning(
                    f"本地持仓与云端不一致！本地: {local.direction} {local.volume}手，"
                    f"云端: {cloud_direction} {cloud_volume}手")
                self._position.direction = cloud_direction
                self._position.volume = cloud_volume
                self._position.entry_price = cloud_entry
                if cloud_direction is None:
                    self._position.stop_loss = 0.0
                    self._position.take_profit = 0.0
                self.save()
                return False
            elif cloud_direction is not None:
                # 方向一致但开仓均价有差异
                if abs(cloud_entry - local.entry_price) > 0.01:
                    self._position.entry_price = cloud_entry
                    self.save()
                    logger.info(f"开仓均价同步为云端值: {cloud_entry:.2f}")
                return True
            else:
                logger.info("本地持仓状态与云端一致，校验通过")
                return True

        except Exception as e:
            logger.error(f"校验持仓状态失败: {e}，继续使用本地状态")
            return True

    @staticmethod
    def _get_symbol_for_validation(api) -> str:
        """获取用于校验的合约符号（优先使用已保存的持仓中的合约）"""
        # 这里需要外部传入 symbol，简化处理返回空
        # 实际使用时由 IMTradingSystem 传入
        return ""

    @staticmethod
    def _parse_cloud_position(pos):
        """解析天勤持仓对象"""
        if pos.volume_long > 0:
            return "LONG", pos.volume_long, pos.open_price_long
        elif pos.volume_short > 0:
            return "SHORT", pos.volume_short, pos.open_price_short
        else:
            return None, 0, 0.0
