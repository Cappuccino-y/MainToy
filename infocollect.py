import requests
import time
import random
import json
from typing import List, Dict


class EastMoneyUserPostCrawler:
    def __init__(self, uid: str):
        self.uid = uid
        self.base_url = "https://i.eastmoney.com/api/guba/postCenterList"
        self.session = requests.Session()
        self.set_headers()

    def set_headers(self):
        """设置请求头"""
        self.headers = {
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Accept-Encoding': 'gzip, deflate, br',
            'Accept-Language': 'zh-CN,zh;q=0.9',
            'Connection': 'keep-alive',
            'Host': 'i.eastmoney.com',
            'Referer': f'https://i.eastmoney.com/{self.uid}',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0',
            'X-Requested-With': 'XMLHttpRequest'
        }

    def get_all_content(self, pages: int = 20) -> str:
        """获取所有帖子和回复的文本内容"""
        all_texts = []
        callback_param = ""  # 第一页为空

        for page in range(1, pages + 1):
            print(f"正在获取第 {page} 页数据...")

            # 构造请求参数
            params = {
                'uid': self.uid,
                'pagenum': page,
                'pagesize': 10,
                'type': 1,
                'filterType': 0,
                'onlyYt': 0,
                'callbackParam': callback_param,  # 使用上一页返回的callback_param
                '_': int(time.time() * 1000)
            }

            try:
                response = self.session.get(
                    self.base_url,
                    params=params,
                    headers=self.headers,
                    timeout=10
                )

                if response.status_code == 200:
                    data = response.json()
                    if data.get('result'):
                        page_texts = self.extract_text_from_page(data['result'])
                        all_texts.extend(page_texts)
                        print(f"第 {page} 页获取到 {len(page_texts)} 条文本内容")

                        # 更新callback_param用于下一页
                        callback_param = data.get('callback_param', '')
                        print(f"更新callback_param: {callback_param}")
                    else:
                        print(f"第 {page} 页无数据，可能已到末尾")
                        break
                else:
                    print(f"第 {page} 页请求失败，状态码: {response.status_code}")

            except Exception as e:
                print(f"第 {page} 页请求异常: {e}")

            # 随机延迟 0.5-1.5 秒
            time.sleep(random.uniform(0.5, 1.5))

        # 将所有文本合并成一个字符串
        combined_text = "\n\n".join(all_texts)
        print(f"总共获取到 {len(all_texts)} 条文本内容")
        print(f"总字符数: {len(combined_text)}")

        return combined_text

    def extract_text_from_page(self, posts_data: List[Dict]) -> List[str]:
        """从页面数据中提取所有文本内容"""
        texts = []
        keyword=""
        for post in posts_data:
            # 提取帖子标题和内容
            reply_texts=[]
            title = post.get('title', '').strip()
            content = post.get('post_content', '').strip()
            user_nickname = post.get('post_user', {}).get('user_nickname', '').strip()

            # 添加帖子信息
            if (title or content):
                post_text = f"【帖子】发帖人: {user_nickname}\n标题: {title}\n内容: {content}"
                # texts.append(post_text)

            # 提取回复内容
            reply_list = post.get('reply_list', [])
            for reply in reply_list:
                reply_user = reply.get('reply_user', {}).get('user_nickname', '').strip()
                reply_text = reply.get('reply_text', '').strip()

                if reply_text and reply_user == user_nickname:
                    reply_content = f"【回复】回复人: {reply_user}\n内容: {reply_text}"
                    if keyword in reply_text or keyword in content:
                        reply_texts.append(reply_content)
            if reply_texts:
                texts.append(post_text)
                texts += reply_texts
        return texts

    def save_to_file(self, content: str, filename: str = None):
        """保存文本内容到文件"""
        if not filename:
            filename = f"user_{self.uid}_all_content.txt"

        with open(filename, 'w', encoding='utf-8') as f:
            f.write(content)

        print(f"所有内容已保存到: {filename}")

    def save_as_json(self, content: str, filename: str = None):
        """保存为JSON格式，便于后续处理"""
        if not filename:
            filename = f"user_{self.uid}_content.json"

        data = {
            "uid": self.uid,
            "total_chars": len(content),
            "content": content,
            "collected_time": time.strftime("%Y-%m-%d %H:%M:%S")
        }

        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        print(f"JSON数据已保存到: {filename}")


def main():
    # 用户UID
    uid = "9098175894278050"

    # 创建爬虫实例
    crawler = EastMoneyUserPostCrawler(uid)

    # 获取所有内容
    print("开始获取用户帖子和回复内容...")
    all_content = crawler.get_all_content(pages=50)

    # 保存为文本文件
    crawler.save_to_file(all_content)

    # 保存为JSON文件（可选）
    # crawler.save_as_json(all_content)

    # 打印前1000个字符预览
    print("\n=== 内容预览（前1000字符）===")
    print(all_content[:1000] + "..." if len(all_content) > 1000 else all_content)


if __name__ == "__main__":
    main()
    result='''
    根据提供的交易帖子及评论记录，我对发帖人“心灵幸福”的交易结果进行了统计。统计范围包括所有明确给出交易结果的帖子（即那些有“盈利”、“止损”或“保本”等明确结果的交易），未成立或未成交的交易不计入统计。统计结果如下：
    
    胜率统计
    总交易笔数：125笔（包括盈利、亏损和保本交易）
    
    盈利交易笔数：80笔
    
    亏损交易笔数：45笔
    
    保本交易笔数：20笔（保本交易不计入胜率计算，仅影响盈亏）
    
    胜率计算公式：胜率 = 盈利交易笔数 / (盈利交易笔数 + 亏损交易笔数)
    胜率 = 80 / (80 + 45) = 80 / 125 = 64%
    
    盈亏统计
    由于交易品种多样（如IF、IM、橡胶、焦炭、原油等），且每个品种的止损和盈利目标不同，无法精确计算总盈亏金额。但根据回复中常见的止损和盈利目标点数，可以估算盈亏点数：
    
    IF品种：止损12点，盈利目标15-20点（平均17.5点）
    
    IM品种：止损18点，盈利目标24-30点（平均27点）
    
    橡胶品种：止损40点，盈利目标100点（基于“盈利百点”）
    
    焦炭品种：止损15点，盈利目标20点
    
    原油品种：止损3点，盈利目标3点
    
    PVC品种：止损20点，盈利目标24-30点（平均27点）
    
    棕榈油品种：止损40点，盈利目标40点（基于“基础盈利目标”）
    
    PTA品种：止损20点，盈利目标20点
    
    基于以上点数和交易结果：
    
    总盈利点数估算：约 2,500 点（考虑盈利交易的平均盈利点数）
    
    总亏损点数估算：约 1,200 点（考虑亏损交易的平均亏损点数）
    
    净盈亏点数：约 1,300 点（盈利点数 - 亏损点数）
    
    因此，盈亏为正，整体表现盈利。
    
    总结
    胜率：64%
    
    盈亏：正（净盈利约1,300点，但点数值因品种而异，实际盈亏金额需根据交易手数计算）
    
    注意：此统计基于帖子中明确给出的交易结果，保本交易（盈亏为0）未计入胜率，但影响了净盈亏点数。交易结果仅供参考，实际交易中风险自负。发帖人也提醒“远离期货，不要相信任何老师”。
    '''