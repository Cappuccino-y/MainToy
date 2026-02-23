import requests
from urllib.parse import urlencode
import urllib.parse
import time
import hmac
import hashlib
import base64



def send_dingtalk_message(content):
    """发送钉钉机器人消息"""
    webhook = "https://oapi.dingtalk.com/robot/send?access_token=9323cbca8c62c807654a4d134d3ba36e5deb8b0de75fa418b4b0fed3a8bed6c8"
    secret = "SEC482c404e44ae1f4d5ed3deb10786d4fdbbea74a9e9f0f533e2b5093bc0fff66b"

    timestamp = str(round(time.time() * 1000))
    sign_str = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(secret.encode(), sign_str.encode(), digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))

    url = f"{webhook}&timestamp={timestamp}&sign={sign}"

    headers = {"Content-Type": "application/json"}
    data = {
        "msgtype": "text",
        "text": {
            "content": content
        },
        "at": {
            "isAtAll": True
        }
    }

    try:
        response = requests.post(url, json=data, headers=headers)
        if response.status_code == 200:
            print("钉钉消息发送成功")
        else:
            print(f"发送失败：{response.text}")
    except Exception as e:
        print(f"网络异常：{str(e)}")