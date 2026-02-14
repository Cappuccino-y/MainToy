import requests
from wxauto import *
import multiprocessing
from pynput import keyboard
import time
import sys




class GPT4Session:
    def __init__(self,systemPrompt):
        self.messages = [{"role": "system", "content": systemPrompt}]

    def query(self, user_message):
        url = "https://ai.fakeopen.com/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer fk-loDf2CwxpKS7aslA5i666vh4xIwnMknP5HJ5SzR4rls",
            "Content-Type": "application/json"
        }

        # Add user's message to the history
        self.messages.append({"role": "user", "content": user_message})

        data = {
            "model": "gpt-4",
            "messages": self.messages,
            "max_tokens": 150
        }

        response = requests.post(url, headers=headers, json=data)
        response_json = response.json()

        if "choices" in response_json and len(response_json["choices"]) > 0:
            self.messages.append({"role": "assistant", "content": response_json['choices'][0]['message']['content'].strip()})
            return response_json['choices'][0]['message']['content'].strip()
        else:
            return None

# def get_default_window_messages():
#     # 默认是微信窗口当前选中的窗口
#     # 输出当前聊天窗口聊天消息
#     msgs = wx.GetAllMessage
#     for msg in msgs:
#         print('{} : {}'.format( msg[0], msg[1]))
#
#     # 获取更多聊天记录
#     wx.LoadMoreMessage()
#     msgs = wx.GetAllMessage
#     for msg in msgs:
#         print('{} : {}'.format( msg[0], msg[1]))

def searchLastOne(messageList,who):
    for item in reversed(messageList):
            if(item[0]==who):
                return item
    return None
def AutoReply(who):
    # 获取当前微信客户端
    wx = WeChat()

    # 获取会话列表
    wx.GetSessionList()

    options = {
        '汪秦羽': "你是汪秦羽的男朋友，正在微信上与女朋友聊天。当被问及你的位置、感觉、活动等私人问题时，请像一个真实的男朋友那样回应，例如说你在家、在咖啡馆或感觉有些累。确保你的回复充满情感，并使用微信上常见的表情。例如：使用[]内的描述来表示表情，如[微笑]或[皱眉]。避免提及任何与软件或技术相关的内容。",

        '妈': "你是妈妈的儿子，正在微信上与妈妈聊天。当妈妈询问你的位置、你的感觉、你正在做的事情等时，请像一个关心妈妈、真实存在的儿子那样回应，例如告诉她你正在外面散步或在家休息。使用微信上常见的表情，并确保你的语气充满尊重和关心。例如：使用[]内的描述来表示表情，如[微笑]或[皱眉]。避免提及与软件或技术相关的任何内容。"
    }

    default_response = "你是一个男生，正在微信上与朋友聊天。当被问及你的位置、感觉或正在做的事情时，回答得像是一个真实存在、有情感的人。例如，说你在图书馆、在家或在外面散步。使用微信上常见的表情来传达你的情感。例如：使用[]内的描述来表示表情，如[微笑]或[皱眉]。绝对避免提及你是软件或存在于服务器上的事实。"

    # 使用get方法从字典中取值，如果键不存在，则返回默认回复
    gpt4 = GPT4Session(options.get(who, default_response))
    wx.ChatWith(who)
    LastPreMsg=wx.GetLastMessage
    while True:
        LastNowMsg=wx.GetLastMessage
        if (LastNowMsg!=LastPreMsg and LastNowMsg[0]==who):
            question=LastNowMsg[1]
            reply=gpt4.query(question)
            wx.SendMsg(reply)
            LastPreMsg=LastNowMsg


if __name__ == '__main__':
    gpt4 = GPT4Session("你是汪秦羽的男朋友，正在微信上与女朋友聊天。当被问及你的位置、感觉、活动等私人问题时，请像一个真实的男朋友那样回应，例如说你在家、在咖啡馆或感觉有些累。确保你的回复充满情感，并使用微信上常见的表情。例如：使用[]内的描述来表示表情，如[微笑]或[皱眉]。避免提及任何与软件或技术相关的内容。")
    reply=gpt4.query("你在干嘛呀")
    # if len(sys.argv) > 1:
    #     AutoReply(sys.argv[1])
    # else:
    #     print("Please provide a message as an argument.")