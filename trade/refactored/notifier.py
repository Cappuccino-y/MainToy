"""
通知模块
- 统一使用 logging 风格
- 修复原 notifycation.py 的 print 问题
"""
import logging
import time
import hmac
import hashlib
import base64
import urllib.parse
from typing import Optional

import requests

from .config import dingtalk_config

logger = logging.getLogger(__name__)


class DingTalkNotifier:
    """钉钉通知服务"""

    def __init__(self, webhook: Optional[str] = None, secret: Optional[str] = None):
        self.webhook = webhook or dingtalk_config.webhook
        self.secret = secret or dingtalk_config.secret
        if not self.webhook:
            logger.warning("钉钉 webhook 未配置，通知将不会发送")

    def send(self, content: str) -> bool:
        """发送钉钉 Markdown 消息"""
        if not self.webhook:
            logger.info(f"[通知] {content}")
            return False

        try:
            timestamp = str(round(time.time() * 1000))
            sign_str = f"{timestamp}\n{self.secret}"
            hmac_code = hmac.new(
                self.secret.encode(), sign_str.encode(), digestmod=hashlib.sha256
            ).digest()
            sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))

            url = f"{self.webhook}&timestamp={timestamp}&sign={sign}"

            headers = {"Content-Type": "application/json"}
            data = {
                "msgtype": "markdown",
                "markdown": {
                    "title": "金融技术提醒",
                    "text": content,
                },
                "at": {"isAtAll": True},
            }

            response = requests.post(url, json=data, headers=headers, timeout=10)
            if response.status_code == 200:
                result = response.json()
                if result.get("errcode") == 0:
                    logger.info("钉钉消息发送成功")
                    return True
                else:
                    logger.error(f"钉钉返回错误: {result}")
                    return False
            else:
                logger.error(f"钉钉发送失败: HTTP {response.status_code}, {response.text}")
                return False
        except Exception as e:
            logger.error(f"钉钉通知异常: {e}")
            return False
