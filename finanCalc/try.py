from curl_cffi import requests as cffi_requests
import re
import json
import time
import random
import requests
from datetime import datetime, timedelta
import logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
# 你的 Cookie 字符串（从浏览器复制）


def get_latest_z3c_base_url():
    """
    从金十首页 JS 中提取快讯接口对应的 z3c 子域名。
    通过匹配独特的模式：baseURL: "//[32位hex].z3c.jin10.com", headers: _(...)
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36 Edg/146.0.0.0",
        "Referer": "https://www.jin10.com/",
    }
    session = requests.Session()

    try:
        # 1. 获取首页，提取最新 index.js 路径
        resp_home = session.get("https://www.jin10.com/", headers=headers, timeout=10)
        resp_home.raise_for_status()

        match_js = re.search(r'/new/js/index\.([a-f0-9]+)\.js', resp_home.text)
        if not match_js:
            raise ValueError("未找到 index.js 路径")

        js_url = f"https://www.jin10.com/new/js/index.{match_js.group(1)}.js"
        logging.info(f"获取到 JS 文件: {js_url}")

        # 2. 获取 JS 内容
        resp_js = session.get(js_url, headers=headers, timeout=10)
        resp_js.raise_for_status()
        js_text = resp_js.text

        # 3. 使用独特模式匹配快讯接口域名
        #    模式：baseURL 后跟 "//域名"，之后是换行和 headers: _(
        pattern = r',\s*T\s*=\s*Object\(i\.a\)\s*\(\s*\{?\s*baseURL:\s*"//([a-f0-9]{32})\.z3c\.jin10\.com"'
        match = re.search(pattern, js_text)
        if match:
            base_url = f"https://{match.group(1)}.z3c.jin10.com"
            logging.info(f"匹配到 T 对应的域名: {base_url}")
            return base_url

        # 备用：若模式失效，尝试全局匹配
        match_z3c = re.search(r'([a-f0-9]{32})\.z3c\.jin10\.com', js_text)
        if match_z3c:
            return f"https://{match_z3c.group(1)}.z3c.jin10.com"

        raise ValueError("未找到任何 z3c 域名")

    except Exception as e:
        logging.error(f"获取最新域名失败: {e}，使用备用硬编码域名。")
        return "https://3318fc142ea545eab931e22a61ec6e5c.z3c.jin10.com"


# ---------- 核心抓取函数（带翻页、重试、延时） ----------
def fetch_jin10_important_news(start_time_str, end_time_str, base_url=None):
    """
    从金十获取指定时间段内带有热度标签的重要快讯。

    参数:
        start_time_str: 开始时间 "YYYY-MM-DD HH:MM:SS"
        end_time_str:   结束时间 "YYYY-MM-DD HH:MM:SS"
        base_url:       可选，若不提供则自动获取最新域名

    返回:
        list: 重要快讯列表（按时间正序）
    """
    if base_url is None:
        base_url = get_latest_z3c_base_url()

    api_path = "/flash"
    hot_tags = ["火", "热", "沸", "爆"]
    channel_list = [1, 5]

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, deflate, br",  # 关键修改：不使用 zstd
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": "https://www.jin10.com",
        "Referer": "https://www.jin10.com/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36 Edg/146.0.0.0",
        "X-App-Id": "bVBF4FyRTn5NJF5n",
        "X-Version": "1.0",
        "Handleerror": "true"
    }

    all_important_news = []
    current_max_time = end_time_str
    target_start_dt = datetime.strptime(start_time_str, "%Y-%m-%d %H:%M:%S")

    correct_url="https://3318fc142ea545eab931e22a61ec6e5c.z3c.jin10.com/flash?params=%7B%22hot%22:[%22%E7%81%AB%22,%22%E7%83%AD%22,%22%E6%B2%B8%22,%22%E7%88%86%22],%22max_time%22:%222026-04-23+11:11:14%22,%22channel%22:[1,5]%7D"
    r = cffi_requests.get(
        correct_url,
        headers=headers,
        impersonate="chrome124",  # 或 edge101
    )
    print(r.status_code)
    print(r.text[:200])

    page = 1
    while True:
        # 构造请求 URL
        params_obj = {
            "hot": hot_tags,
            "max_time": current_max_time,
            "channel": channel_list
        }
        params_str = json.dumps(params_obj, separators=(',', ':'))
        url = f"{base_url}{api_path}?params={requests.utils.quote(params_str)}"

        logging.info(f"第 {page} 页请求，max_time = {current_max_time}")

        # 带指数退避的重试（针对 5xx 错误）
        data = None
        for attempt in range(5):
            try:
                resp = cffi_requests.get(url, headers=headers, impersonate="chrome124",timeout=20)
                if resp.status_code == 502:
                    logging.warning(f"502 Bad Gateway (尝试 {attempt + 1}/5)，等待后重试...")
                    time.sleep(2 ** (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                break
            except requests.exceptions.RequestException as e:
                logging.warning(f"请求异常 (尝试 {attempt + 1}/5): {e}")
                time.sleep(2 ** attempt)
            except json.JSONDecodeError as e:
                logging.warning(f"JSON解析失败 (尝试 {attempt + 1}/5): {e}")
                time.sleep(2)

        if data is None:
            logging.error("连续5次请求失败，终止抓取。")
            break

        news_list = data.get("data", [])
        if not news_list:
            logging.info("本页无数据，翻页结束。")
            break

        # 过滤：仅保留时间范围内的新闻（该接口已通过 hot 参数过滤热度）
        in_range_news = []
        earliest_time_in_page = None
        for item in news_list:
            time_str = item.get("time")
            if not time_str:
                continue
            try:
                news_dt = datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S")
            except:
                continue

            if earliest_time_in_page is None or news_dt < earliest_time_in_page:
                earliest_time_in_page = news_dt

            if news_dt < target_start_dt:
                continue

            in_range_news.append(item)

        all_important_news.extend(in_range_news)
        logging.info(
            f"本页获取 {len(news_list)} 条，符合时间范围 {len(in_range_news)} 条，累计 {len(all_important_news)} 条。")

        # 判断是否继续翻页
        if earliest_time_in_page and earliest_time_in_page <= target_start_dt:
            logging.info("已覆盖目标时间范围，停止翻页。")
            break
        if len(news_list) < 30:
            logging.info("返回数据量较少，可能已到末尾。")
            break

        # 准备下一页的 max_time
        if earliest_time_in_page:
            next_max_time = (earliest_time_in_page - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")
            current_max_time = next_max_time
        else:
            break

        page += 1
        sleep_sec = random.uniform(1.5, 5.5)
        logging.info(f"等待 {sleep_sec:.2f} 秒后请求下一页...")
        time.sleep(sleep_sec)

    # 按时间正序返回（原始数据是倒序的）
    all_important_news.reverse()
    logging.info(f"总共获取到 {len(all_important_news)} 条重要快讯。")
    return all_important_news


if __name__ == "__main__":
    news = fetch_jin10_important_news("2026-04-23 00:00:00", "2026-04-23 07:00:00")
    print(news)

