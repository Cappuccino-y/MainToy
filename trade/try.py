import requests
import urllib3

urllib3.disable_warnings()  # 关闭 SSL 警告

# ====== 把完整的 Cookie 字符串粘贴到这里 ======
COOKIE = "qgqp_b_id=...; fullscreengg=1; ..."
# ============================================

# 测试的目标 URL：获取你自己的用户信息（需要登录态）
TEST_URL = "https://i.eastmoney.com/api/guba/tauserinfo"
# 把下面的 UID 改成你自己的用户 ID（你复制 Cookie 时对应的账号）
TEST_UID = "1327085321450578"  # 从 uidal 字段里提取，去掉 %e9... 那部分

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36 Edg/139.0.0.0",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Referer": "https://i.eastmoney.com/",
    "Cookie": COOKIE,
    "X-Requested-With": "XMLHttpRequest"
}

def test_cookie():
    try:
        resp = requests.get(
            TEST_URL,
            params={"uid": TEST_UID},
            headers=headers,
            timeout=10,
            verify=False
        )
        print(f"状态码: {resp.status_code}")
        if resp.status_code == 200:
            data = resp.json()
            if data.get("result"):
                nick = data["result"].get("user_nickname", "未知")
                print(f"✅ Cookie 有效！你的昵称是：{nick}")
                return True
            else:
                print("⚠️ Cookie 可能失效或 uid 不对，返回了空结果。")
                return False
        else:
            print(f"❌ 请求失败，状态码 {resp.status_code}")
            print(resp.text[:300])
            return False
    except Exception as e:
        print(f"❌ 网络异常：{e}")
        return False

if __name__ == "__main__":
    test_cookie()