import time
import requests
import json
import brotli
import random
import datetime

def LoginAndSign():
    urlLogin='https://dukou.io/api/token'
    headersLogin={
        'Accept': 'application/json, text/plain, */*',
        'Accept-Encoding': 'gzip, deflate, br',
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'Referer': 'https://dukou.io/user/login?redirect=%2Fuser%2Findex',
        'Sec-Ch-Ua': '"Not.A/Brand";v="8", "Chromium";v="114", "Microsoft Edge";v="114"',
        'Sec-Ch-Ua-Mobile': '?0',
        'Sec-Ch-Ua-Platform': '"Windows"',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-origin',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36 Edg/114.0.1823.79',
    }
    dataLogin={'email': "472860802@qq.com", 'passwd': "0123698745Jik"}
    responseLogin=requests.post(urlLogin,data=dataLogin,headers=headersLogin)
    token=json.loads(responseLogin.text)['token']

    url = "https://dukou.io/api/user/checkin"
    headers = {
        'Accept': 'application/json, text/plain, */*',
        'Accept-Encoding': 'gzip, deflate, br',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6',
        'Access-Token': token,
        # 'Cookie': '_ga=GA1.2.2139509656.1688965707; _gid=GA1.2.271651112.1690963717; _gat=1; _ga_D99H21WWXS=GS1.2.1691043465.8.0.1691043465.0.0.0',
        'Referer': 'https://dukou.io/user/index',
        'Sec-Ch-Ua': '"Not.A/Brand";v="8", "Chromium";v="114", "Microsoft Edge";v="114"',
        'Sec-Ch-Ua-Mobile': '?0',
        'Sec-Ch-Ua-Platform': '"Windows"',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-origin',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36 Edg/114.0.1823.79',
    }
    response = requests.get(url, headers=headers)
    return response

targetTime = datetime.time(18,18 , 0)
timeRange=3
randomRange=500


while True:
    time.sleep(timeRange+1)
    randomTime = random.randint(-randomRange, randomRange)
    deltaTime=datetime.timedelta(seconds=randomTime)
    while True:
        now = datetime.datetime.now()
        diffTime=now+deltaTime
        if (diffTime.hour==targetTime.hour and diffTime.minute==targetTime.minute and abs(diffTime.second-targetTime.second)<=timeRange):
                response = LoginAndSign()
                print('运行状态码:',response.status_code)
                print(json.loads(response.text))
                break
        time.sleep(1)
    # response.encoding=response.headers['Content-Type']
    # print(response.headers['Content-Type'])
    # print(response.status_code)
    # print(response.text)
    # print(json.load(response.text))
    # print(response.headers['Content-Encoding'])
    #
    # #解压方法演示(如果是乱码可以这样做，直接指定解压方式)
    # if 'br' in response.headers['Content-Encoding']:
    #     decompressed_data = brotli.decompress(response.content)
    #     decompressed_data_string=decompressed_data.decode('utf-8')  # 你可能需要根据实际情况调整解码方式
    # print(json.load(decompressed_data_string))

