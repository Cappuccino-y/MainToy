import time
import requests
import json
from bs4 import BeautifulSoup


headers={
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36 NetType/WIFI MicroMessenger/7.0.20.1781(0x6700143B) WindowsWechat(0x63090a13) XWEB/9079 Flue',
        'Referer': 'http://his.mobimedical.cn/index.php?g=Weixin&m=CloudRegisterOne&a=four&deptHisId=086028000A000520&docHisId=1368&doc_code=19853103&regType=0&wx=MbTXAN0k',
        'Accept-Encoding': 'gzip, deflate',
        'Accept-Language': 'zh-CN,zh;q=0.9',
        'Cookie': 'PHPSESSID=7ir10h52cv3645jug1kqa32cp6; KQjumpUrl=%22http%3A%5C%2F%5C%2Fhis.mobimedical.cn%5C%2Findex.php%3Fg%3DWeixin%26m%3DCloudRegisterOne%26a%3Dfour%26deptHisId%3D086028000A000520%26docHisId%3D1368%26doc_code%3D19853103%26regType%3D0%26wx%3DMbTXAN0k%22'
    }
url = "http://his.mobimedical.cn/index.php?g=Weixin&m=CloudRegisterOne&a=five&deptHisId=086028000A000520&docHisId=1368&date=2024-05-09&period=am&RbasId=535526870188894&wx=MbTXAN0k&ArrangeDoctorPlanTimeSectionID=535526870188896&startTime=09:00:00&endTime=10:00:00"


response = requests.get(url, headers=headers)

tree = BeautifulSoup(response.text, "html.parser")