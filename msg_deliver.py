import requests
import json
from urllib.parse import urlencode
import urllib.parse
import time
import hmac
import hashlib
import base64
from datetime import datetime
import random

headers = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Connection": "keep-alive",
    "Cookie": "qgqp_b_id=498b266690ac78657b790dfa658514a9; websitepoptg_api_time=1747314970475; st_si=62481564766674; p_origin=https%3A%2F%2Fpassport2.eastmoney.com; mtp=1; ct=CQDPB1fPUdlb7WE_Gv7aYGSfGqBScQlHtbdecgVuzvkF5ct3TblagTh9E8wv1PFBgFG-IW3OEEG3oewu7TM410cwa2oTXi12FdDI5KmOImbj2WnOxsjEcqfVI8xg5y1Hqr4ccpiYMupJ6xi6zRUSAqYwQQcIsVALXVcpXYOWZE0; ut=FobyicMgeV7qB1hRtBE8izHM9nuxvZpu8I2AGbGDO5OWCz46hXugyX-nuyNRfqSLLFdEVjt8JlEKmfTOXuKZ8QV7YCJwuzjRjFqJL4wbgtUy64M8uj7EH418QEv5wCnxTRHnshfsutOP_CM2oitT5yvk6I_2Yv2a4RdqQVyeCux68UGmm37P9Nf45J2-V7cXtZSjP7f4ke2v2YO_RoMOonV1ZjRWzeQLHun3fgfYX_MYexLpcGGncIa7WN3Ai-GkrDUKesBHH3O4PewikVoGlnIICMspNQLmuFIn7a_GqMw7ESbqhSrk9kQLhxdBqAMPcvRdMFauYHjK-L30uSYi2UNlLeoq5wNTeQ9VC0em-B_pIlfKCIyb7rACr4K54G17TjrzqZBMJ2eJAm0vehjAgiAzbexZ5w3iNFU2cJz_eV5IGoyTXR_zv34wPY5QVD4olG3mvEFtBKXDhdg_iZDSOE-zDx0KIK5oS7XjGmf_2hPlA1M9RxU7D2JcONXtf73LLRo2gYwHae2hoXqIF099jz3kZ7NrpVy7; pi=1327085321450578%3Bl1327085321450578%3B%E9%95%87%E5%AE%9A%E7%9A%84%E6%AC%A7%E9%98%B3%E6%98%8E%E9%9B%AA%3Bw4VjksVLrGfK9Y5BvkSNPCskpfbEql7V%2BNwL4M1RybWbEKPb4GQOOfctj6sAyD%2B1TnSeMRA5IrXkcxOG3jIP9rWke9qTOS0xF3YkXhvipssVnzWxxNxSYBGewpb5%2FEl3En%2B7zBmcwx6FozIkzwyzf9M6F23411By7X3WJlDWiAfu6pYkvPfTq6WGr0i9a%2Bjl7%2BiJrWBM%3Bc6ImN0gHueQUhMAIBBW43UQy5rj8nbc%2F2xMhGyj%2FOEB5nDdhwKQqKbjCNg0JYf%2FsII%2BWWjVn7bwmBCgu3ZYUH4LirrKtdhdqfpssDcL%2BJ3aTuyY8X6ytxGbdskQye87wHZYTExwKxj16xLTjCZreFaAy0A%2BBUA%3D%3D; uidal=1327085321450578%e9%95%87%e5%ae%9a%e7%9a%84%e6%ac%a7%e9%98%b3%e6%98%8e%e9%9b%aa; sid=126442985; vtpst=|; usercenterck=0BuGDG4Ynsz05aXi0hg/HpvpuXCb44CVLJ5v5trZBQOcajsMuW5MB6llxgbKHX0460OcnRWqJ7X7+fxSKUf7KgsMF3dqMsD2fhWgADZIQSyH8/Mq6As21r+5ZWzTm6tc; fullscreengg=1; fullscreengg2=1; st_asi=delete; st_pvi=11191595333064; st_sp=2025-05-15%2021%3A16%3A10; st_inirUrl=https%3A%2F%2Fcn.bing.com%2F; st_sn=9; st_psi=20250515212014561-1190142402278-7797074573", # 需填写完整cookie
    "Host": "i.eastmoney.com",
    "Referer": "https://i.eastmoney.com/5319613554589132",
    "Sec-Ch-Ua": '"Chromium";v="136", "Microsoft Edge";v="136", "Not.A/Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36 Edg/136.0.0.0",
    "X-Requested-With": "XMLHttpRequest"
}
def generate_timestamp():
    return str(int(time.time() * 1000))  # 生成13位时间戳

params = {
    "uid": "5319613554589132",
    "pagenum": 1,        # 动态变化的页码
    "pagesize": 10,
    "type": 1,
    "filterType": 0,
    "onlyYt": 0,
    "callbackParam": "",
    "_": generate_timestamp()  # 动态时间戳防缓存
}

def fetch_real_time_data(page=1, retry=3):
    try:
        # 动态更新参数
        params.update({
            "pagenum": page,
            "_": generate_timestamp()
        })

        url = "https://i.eastmoney.com/api/guba/postCenterList?" + urlencode(params)

        response = requests.get(
            url,
            headers=headers,
            timeout=10,
            verify=True  # 若出现SSL验证问题可临时启用
        )

        if response.status_code == 200:
            # 处理JSONP响应（如果存在）
            raw_data = response.text
            if raw_data.startswith("callbackParam("):
                json_str = raw_data.split("(", 1)[1].rsplit(")", 1)[0]
                return json.loads(json_str)
            else:
                return response.json()
        else:
            print(f"请求失败，状态码：{response.status_code}")
            if retry > 0:
                return fetch_real_time_data(page, retry - 1)

    except Exception as e:
        print(f"发生异常：{str(e)}")
        if retry > 0:
            return fetch_real_time_data(page, retry - 1)

# 新的POST请求头
post_headers = {
    "Accept": "*/*",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Connection": "keep-alive",
    "Content-Type": "application/x-www-form-urlencoded",
    "Cookie":"qgqp_b_id=498b266690ac78657b790dfa658514a9; mtp=1; uidal=1327085321450578%e9%95%87%e5%ae%9a%e7%9a%84%e6%ac%a7%e9%98%b3%e6%98%8e%e9%9b%aa; sid=126442985; vtpst=|; fullscreengg=1; fullscreengg2=1; st_si=84570051292404; st_nvi=N7dqgLvnUKmB6kHPh4gxG0e80; nid=030edfb4002722644ed713123bfffb46; nid_create_time=1755175338025; gvi=esyr_lEWvCGMV2DmYrQAy0af6; gvi_create_time=1755175338025; p_origin=https%3A%2F%2Fpassport2.eastmoney.com; ct=BBJAK80bsrumrLmiusKuuifg03PMgBDcjOdA_9FYsBad_PagzixdAuJCxpRA4mrW_r4gmJKqDMu8mXEoNVSKNRwMlvbYkfiPr1alHjVpRqQjrNm120wg2Sk8bqrAm_a-_7dvpRTBs8C6t3N3J3D0_FpxL1CikIFvBDQtgK9qNMI; ut=FobyicMgeV5FJnFT189SwMp6Eg_SFCkHrpKEBcSVFybOv6oO_lk-31UDk8U8b2OhWofra8mz20Ptvq7YuEYdvl0RplBphfo9QTGJon-iXTydCB9DNJRyMuNKR6GM8_04pBYw_MeRf6Lm3K06AeTp53_0rbg6TkIux0LMZ6JsfJMJv49-zHJkcBr0rkaUxk9JzEBphM1O22I8ZKho7pKP94shuWbarO-1pnO5ss-euDgVp0Zz0Cml5WCqkZP4vMEwm8XfJimZuHPHZr-fK8JrhGUG9kRJ8OdYHTiQkVN4w6sMglb7uTFkPgVG8Z6arQjdsFELd4NlkfDOq5_VYugriYonWT1WuCd1; pi=1327085321450578%3Bl1327085321450578%3B%E9%95%87%E5%AE%9A%E7%9A%84%E6%AC%A7%E9%98%B3%E6%98%8E%E9%9B%AA%3BrDGSMaC5%2BZYXoISShpI2XR17SuVMJyqo4C%2FKrt4XWLDQyjMtmLqyEyH7bGs7%2F9PfC%2Byi%2FCLdiSB1nUKMNISZuRD%2FsJT7NttOa%2F3Ykv7XqEf2vcuiFJwtV19Tn3w%2BN8Dqpka8fB6DGnGRjAGICfujqhIi%2BJra5huYbIKkHeZEH2LmZGXWsMXMw6%2BShaEbj9sn9gMmpNY4%3BsM8HlqGrMlAgk5S5XhLgNMLG6HY57f%2Bz0AYxOt8dQ3QK%2BP1pI%2FrJwYkXy%2F1%2BT80%2F1VGV9X6U6w%2FTmOw8qN8N%2FoblAmZ5s4BHFVDud%2BssdzsWrkBqVcl6Q6%2Bto4zzzRlo6ClwXmpzqenoOY5JFeN0cX24V%2B83Yw%3D%3D; testtc=0.20986609857723848; st_asi=delete; nid_id=21190523; st_pvi=11191595333064; st_sp=2025-05-15%2021%3A16%3A10; st_inirUrl=https%3A%2F%2Fcn.bing.com%2F; st_sn=45; st_psi=20250814212155600-1190142402278-3038895983",
    "Host": "guba.eastmoney.com",
    "Origin": "https://guba.eastmoney.com",
    "Referer": "https://guba.eastmoney.com/news,gzqh,1583614387.html",
    "Sec-Ch-Ua": '"Not;A=Brand";v="99", "Microsoft Edge";v="139", "Chromium";v="139"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36 Edg/139.0.0.0"
}
# 新增函数：通过POST请求获取回复列表
# 修改后的fetch_replies函数
def fetch_replies(post_id, retry=3):
    """通过POST请求获取帖子的回复列表"""
    try:
        # 构造POST请求的URL（根据实际接口）
        url = "https://guba.eastmoney.com/api/getData?code=gzqh&path=reply/api/Reply/ArticleNewReplyList"  # 接口URL

        # 动态更新Referer
        post_headers["Referer"] = f"https://guba.eastmoney.com/news,gzqh,{post_id}.html"

        # 构建param字符串（核心修改部分）
        param_str = f"postid={post_id}&sort=1&sorttype=1&p=1&ps=30"

        # POST请求的表单数据（根据您提供的数据格式）
        form_data = {
            "param": param_str,
            "plat": "Web",
            "path": "reply/api/Reply/ArticleNewReplyList",
            "env": "2",
            "origin": "",
            "version": "2022",
            "product": "Guba"
        }

        response = requests.post(
            url,
            headers=post_headers,
            data=form_data,
            timeout=10,
            verify=True
        )

        if response.status_code == 200:
            # 解析响应数据
            response_data = response.json()

            # 优先检查 "fake_reply_list" 字段是否存在且非空
            fake_reply_list = response_data.get("fake_reply_list")
            if fake_reply_list:
                print("fake_reply_list存在")
                return fake_reply_list

            # 否则返回 "re" 字段中的 "reply" 数组
            return response_data.get("re", {})
        else:
            print(f"获取回复失败，状态码：{response.status_code}")
            if retry > 0:
                return fetch_replies(post_id, retry - 1)
            return []

    except Exception as e:
        print(f"获取回复发生异常：{str(e)}")
        if retry > 0:
            return fetch_replies(post_id, retry - 1)
        return []

# 全局状态缓存变量
last_post_time = 0.0  # 初始化为最早时间
last_reply_time = 0.0
latest_post = None
latest_reply = None  # 存储最新回复对象


new_post = 1
new_reply = 2


def send_dingtalk_message(content):
    """发送钉钉机器人消息"""
    # 配置钉钉机器人（需替换以下参数）
    webhook = "https://oapi.dingtalk.com/robot/send?access_token=9323cbca8c62c807654a4d134d3ba36e5deb8b0de75fa418b4b0fed3a8bed6c8"
    secret = "SEC482c404e44ae1f4d5ed3deb10786d4fdbbea74a9e9f0f533e2b5093bc0fff66b"  # 加签模式必填

    # 生成安全签名（网页1）
    timestamp = str(round(time.time() * 1000))
    sign_str = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(secret.encode(), sign_str.encode(), digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))

    # 构造最终请求URL（网页3）
    url = f"{webhook}&timestamp={timestamp}&sign={sign}"

    # 构建消息体（网页4）
    headers = {"Content-Type": "application/json"}
    data = {
        "msgtype": "text",
        "text": {
            "content": content
        },
        "at": {
            "isAtAll": True  # @所有人
        }
    }

    # 发送请求
    try:
        response = requests.post(url, json=data, headers=headers)
        if response.status_code == 200:
            print("钉钉消息发送成功")
        else:
            print(f"发送失败：{response.text}")
    except Exception as e:
        print(f"网络异常：{str(e)}")

reply_check_range = 3
def check_updates(current_data):
    global last_post_time, last_reply_time, latest_post, latest_reply
    check_res = 0
    # 获取首帖信息
    post_list = current_data['result']
    if not post_list:
        return 0

    latest_post = current_data['result'][0]

    # 解析帖子时间
    current_post_time = datetime.strptime(
        latest_post['post_publish_time'],
        '%Y-%m-%d %H:%M:%S'
    ).timestamp()

    # 检测新帖子（比最后记录时间晚至少1秒）
    if current_post_time > last_post_time:
        print(f"发现新帖子：[{latest_post['post_content'][:20]}...]")
        last_post_time = current_post_time  # 更新状态
        check_res += 1

    # 获取帖子的回复列表（使用POST请求）
    post_id = latest_post.get('post_id', '')
    if not post_id:
        # 尝试从其他字段提取post_id（如果数据结构不同）
        # 例如：如果post_id在URL中，可以使用正则提取
        # 这里假设数据结构中有post_id字段
        print("无法获取post_id，跳过回复检查")
        return check_res

    # 使用新的POST方法获取回复列表
    reply_list = fetch_replies(post_id)

    # 检测新回复
    if reply_list:
        for index in range(min(reply_check_range, len(reply_list))):
            current_reply = reply_list[index]
            current_reply_time = datetime.strptime(
                current_reply['reply_time'],
                '%Y-%m-%d %H:%M:%S'
            ).timestamp()

            # 检查目标用户的新回复
            if (current_reply_time > last_reply_time and
                    current_reply.get('reply_user', {}).get('user_nickname') == "股海狂龙1562"):
                print(f"目标用户新评论：{current_reply['reply_text']}")
                latest_reply = current_reply
                last_reply_time = current_reply_time
                check_res += 2

    return check_res


def random_sleep():
    """正态分布随机休眠（3-5秒区间）"""
    mu = 1.5  # 均值（中心点）
    sigma = 0.2  # 标准差（控制波动幅度）

    # 生成正态分布随机数
    sleep_time = random.normalvariate(mu, sigma)

    # 强制限制在3-5秒区间（避免极端值）
    sleep_time = max(0.01, max(sleep_time, 0.98))

    # 可选：打印调试信息
    print(f"[DEBUG] 休眠时间：{sleep_time:.2f}秒")

    time.sleep(sleep_time)
# 使用示例
def monitoring_loop():
    while True:
        raw_data = fetch_real_time_data()
        res = check_updates(raw_data)# 你的数据获取函数
        if res == 1:
            # case 1 new post
            send_dingtalk_message(latest_post['post_content'])
        elif res == 2:
            # case 2 new reply
            send_dingtalk_message(latest_reply['reply_text'])
        elif res >= 3:
            send_dingtalk_message(f"帖子内容:{latest_post['post_content']}\n\n帖子评论：{latest_reply['reply_text']}")

        # 随机休眠
        random_sleep()


# 运行监控
if __name__=='__main__':
    monitoring_loop()