import requests
import os
import pandas as pd
import time
import random
from datetime import datetime
from multiprocessing import Pool
from tqdm import tqdm
from bs4 import BeautifulSoup

cookies = {
    'tp': 'ZGFkNDkxMDA5NjZlM2Q5N2EwZmM3ZTNhOTgyMzFkNzE0M2UxZThlZg%3D%3D',
}
headers = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Sec-Ch-Ua": '"Microsoft Edge";v="117", "Not;A=Brand";v="8", "Chromium";v="117"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": "Windows",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36 Edg/117.0.2045.43"
}


def clear_directory(directory_path):
    # 确保目录存在
    if not os.path.exists(directory_path):
        print("Directory does not exist!")
        return

    # 列出文件夹下的所有内容
    for item in os.listdir(directory_path):
        item_path = os.path.join(directory_path, item)

        # 如果是文件，直接删除
        if os.path.isfile(item_path):
            os.remove(item_path)
        # 如果是子文件夹，先递归清空子文件夹，再删除子文件夹
        elif os.path.isdir(item_path):
            clear_directory(item_path)
            os.rmdir(item_path)


def download(args):
    url, filename = args
    response = requests.get(url, cookies=cookies, headers=headers)
    if response.status_code == 200:
        with open("./torrent/{}".format(filename), "wb") as f:
            f.write(response.content)
    else:
        print(f"Request failed with status {response.status_code}.")


def main():
    # now = datetime.now()
    # current_time_string = now.strftime("%Y-%m-%d %H-%M-%S")
    # info = pd.read_csv("torrentURL/1001.csv")
    #
    # info = info.drop(0)
    # urlist = info['embedded href 2']
    #
    # urlist = list(urlist)
    baseURL = "https://kp.m-team.cc/"
    download_links = []
    for page in range(16, 18):
        page = str(page)
        # 电子书 24
        # url = "https://kp.m-team.cc/torrents.php?inclbookmarked=0&incldead=1&spstate=0&cat=427&&sort=5&type=asc"
        # 音乐 16
        # url = "https://kp.m-team.cc/music.php?sort=5&type=asc"
        # 软体 17
        url = "https://kp.m-team.cc/torrents.php?cat=422?sort=5&sort=5&type=asc"

        url = url + "&page=" + page

        response = requests.get(url, cookies=cookies, headers=headers)
        soup = BeautifulSoup(response.text, "html.parser")

        # 首先找到所有匹配的上传量>0的种子
        matched_a_tags = soup.select("td.rowfollow > b > a[href*='seeders']")
        # 为每一个匹配的a标签，找到其对应的兄弟标签下的a[href*="download.php?id="]
        for a_tag in matched_a_tags:
            parent_td = a_tag.find_parent("td", class_="rowfollow")  # 找到父级td.rowfollow
            sibling_td = parent_td.find_previous_sibling("td", class_="torrenttr")  # 找到兄弟级td.rowfollow

            if sibling_td:  # 确保有这样的兄弟元素
                download_link = sibling_td.select_one('a[href*="download.php?id="]')  # 从兄弟元素下找到a标签
                if download_link:  # 确保找到了下载链接
                    download_links.append(download_link)

    urlist = [baseURL + a.attrs['href'] for a in download_links]

    filenamelist = ["{}.torrent".format(i) for i in range(len(urlist))]
    download_list = list(zip(urlist, filenamelist))
    clear_directory("./torrent")

    with Pool(4) as p:
        for _ in tqdm(p.imap_unordered(download, download_list), total=len(download_list)):
            pass


def design():
    url = "https://kp.m-team.cc/torrents.php?cat=422?sort=5&sort=5&type=asc&page=0"
    response = requests.get(url, cookies=cookies, headers=headers)
    soup = BeautifulSoup(response.text, "html.parser")
    baseURL = "https://kp.m-team.cc/"

    # 首先找到所有匹配的上传量>0的种子
    matched_a_tags = soup.select("td.rowfollow > b > a[href*='seeders']")
    # 为每一个匹配的a标签，找到其对应的兄弟标签下的a[href*="download.php?id="]
    download_links = []
    for a_tag in matched_a_tags:
        parent_td = a_tag.find_parent("td", class_="rowfollow")  # 找到父级td.rowfollow
        sibling_td = parent_td.find_previous_sibling("td", class_="torrenttr")  # 找到兄弟级td.rowfollow

        if sibling_td:  # 确保有这样的兄弟元素
            download_link = sibling_td.select_one('a[href*="download.php?id="]')  # 从兄弟元素下找到a标签
            if download_link:  # 确保找到了下载链接
                download_links.append(download_link)


if __name__ == '__main__':
    main()
# main()
# delay = random.uniform(10, 25)
# time.sleep(delay)
