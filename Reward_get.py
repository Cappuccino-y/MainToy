import time
import requests
import json
import brotli
import random
import datetime


url = "https://api.bilibili.com/x/activity/mission/task/reward/receive"
headers = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Content-Length": "405",
    "Content-Type": "application/x-www-form-urlencoded",
    "Cookie": "buvid3=86B9CDD7-3792-9D9E-9EB1-3493CE1BD63B00948infoc; b_nut=1685981400; _uuid=2D99B71F-A9C5-5751-1AAA-B11071A65FCC800800infoc; nostalgia_conf=-1; rpdid=0zbfPTnPYk|E3bWPeVj|3M0|3w1Q6cMJ; buvid4=B74B2BE1-94BD-BF5D-DFD8-6DBD0986FAA502011-023060600-FZBVDX6sVb2X5dyEhpGq%2Fed8ET3zIHZTKP%2FQ86JztNQfp5rPh%2Bqnxw%3D%3D; i-wanna-go-back=-1; header_theme_version=CLOSE; DedeUserID=402753461; DedeUserID__ckMd5=a25497cee397cf42; b_ut=5; buvid_fp_plain=undefined; is-2022-channel=1; CURRENT_BLACKGAP=0; LIVE_BUVID=AUTO9016875245022657; SESSDATA=64034f73%2C1706329651%2C0c405%2A72oHGxttIg4DbxhjVQh0V4snElYF4vnxdouciKtw9gh4VHj60OYlaX8-daww_SsvCwmRng3AAAPQA; bili_jct=cf3296597f0feae45d1eb4940ae7996c; home_feed_column=5; CURRENT_QUALITY=116; FEED_LIVE_VERSION=V_SEO_FIRST_CARD; CURRENT_FNVAL=4048; fingerprint=54e4c5881f10158e24c43d6b541b34b7; browser_resolution=1695-852; buvid_fp=94ceaadeb7dceae447d8c229a33b344a; sid=64z9zh5c; bili_ticket=eyJhbGciOiJFUzM4NCIsImtpZCI6ImVjMDIiLCJ0eXAiOiJKV1QifQ.eyJleHAiOjE2OTI5MzEwMDcsImlhdCI6MTY5MjY3MTgwNywicGx0IjotMX0.qL8_bN6YOqZAdMTiVNDRdsDpElpZKswosaVAJD90N-KzZ6j5XdEAMFJtcLPw7dZM-BVttbdZCZ9hiGW0DDytHHn8VsBN-GS9HL0Hgm0B9iyYRcj-aSoc4UixQjkdiSVn; bili_ticket_expires=1692931007; bp_video_offset_402753461=832515174820741152; innersign=0; PVID=5; b_lsid=8A7AC2B8_18A1BD4BC52",
    "Origin": "https://www.bilibili.com",
    "Referer": "https://www.bilibili.com/blackboard/activity-award-exchange.html?task_id=6e55506f",
    "Sec-Ch-Ua": '"Not/A)Brand";v="99", "Microsoft Edge";v="115", "Chromium";v="115"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36 Edg/115.0.1901.203"
}

data = {
    "csrf": "cf3296597f0feae45d1eb4940ae7996c",
    "act_id": "797",
    "task_id": "3264",
    "group_id": "0",
    "receive_id": "709846",
    "receive_from": "missionPage",
    "act_name": "原神4.0直播任务",
    "task_name": "开播＞60分钟且有2人发送弹幕",
    "reward_name": "原石*50（限定任务）",
    "gaia_vtoken": ""
}

response = requests.post(url,data=data, headers=headers)