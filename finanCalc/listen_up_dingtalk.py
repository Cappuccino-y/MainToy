import os
import logging
import asyncio
from dotenv import load_dotenv
from dingtalk_stream import AckMessage, DingTalkStreamClient, Credential
from dingtalk_stream.chatbot import ChatbotMessage, ChatbotHandler

load_dotenv()
APP_KEY = os.getenv("APP_KEY")
APP_SECRET = os.getenv("APP_SECRET")

from report_news_data import analyze_with_position,analyze_without_position

def setup_logger():
    logger = logging.getLogger()
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter('%(asctime)s %(name)-8s %(levelname)-8s %(message)s [%(filename)s:%(lineno)d]')
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return logger

class CalcBotHandler(ChatbotHandler):
    def __init__(self, logger: logging.Logger = None):
        super().__init__()
        self.logger = logger

    async def process(self, callback):
        incoming_message = ChatbotMessage.from_dict(callback.data)
        words = incoming_message.text.content.strip()
        self.logger.info('收到消息: %s', words)

        # 1. 触发“报告”
        if words == '报告':
            # 立即返回“处理中”的提示
            self.reply_markdown("提示","⏳ 报告生成中，预计需要一些时间，请稍后...", incoming_message)
            # 创建后台任务执行真正的分析
            asyncio.create_task(self._handle_report_async(incoming_message))
            return AckMessage.STATUS_OK, 'OK'

        # 2. 触发“持仓”
        elif words.startswith('持仓'):
            param = words[2:].strip()
            if not param:
                self.reply_markdown("提示","请在“持仓”后输入要分析的内容，例如：`持仓 600519`", incoming_message)
                return AckMessage.STATUS_OK, 'OK'

            # 立即返回“处理中”的提示
            self.reply_markdown("提示",f"⏳ 正在分析持仓「{param}」，请稍后...", incoming_message)
            # 创建后台任务执行真正的分析
            asyncio.create_task(self._handle_position_async(incoming_message, param))
            return AckMessage.STATUS_OK, 'OK'

        # 3. 无效指令
        else:
            help_msg = (
                "🤖 支持以下两种指令：\n"
                "- **持仓 + 内容**  例如：`持仓 贵州茅台`\n"
                "- **报告**  直接发送“报告”即可"
            )
            self.reply_markdown("提示",help_msg, incoming_message)
            return AckMessage.STATUS_OK, 'OK'

    async def _handle_report_async(self, incoming_message):
        """后台任务：生成金融报告"""
        loop = asyncio.get_running_loop()
        try:
            # 在线程池中执行同步的阻塞函数
            result_markdown = await loop.run_in_executor(None, analyze_without_position)
            title = '📊 金融报告'
        except Exception as e:
            result_markdown = f"生成报告时出错：{e}"
            title = '错误'
            self.logger.error("报告生成出错: %s", e)

        # 主动推送结果给用户
        try:
            self.reply_markdown(title=title, text=result_markdown, incoming_message=incoming_message)
            self.logger.info("报告结果已推送")
        except Exception as e:
            self.logger.error("推送报告结果失败: %s", e)

    async def _handle_position_async(self, incoming_message, param):
        """后台任务：分析持仓"""
        loop = asyncio.get_running_loop()
        try:
            result_markdown = await loop.run_in_executor(None, analyze_with_position, param)
            title = '📈 持仓分析结果'
        except Exception as e:
            result_markdown = f"持仓分析时出错：{e}"
            title = '错误'
            self.logger.error("持仓分析出错: %s", e)

        # 主动推送结果给用户
        try:
            self.reply_markdown(title=title, text=result_markdown, incoming_message=incoming_message)
            self.logger.info("持仓分析结果已推送")
        except Exception as e:
            self.logger.error("推送持仓分析结果失败: %s", e)

def main():
    logger = setup_logger()
    if not APP_KEY or not APP_SECRET:
        logger.error("❌ 环境变量 APP_KEY 或 APP_SECRET 未设置！")
        return

    credential = Credential(APP_KEY, APP_SECRET)
    client = DingTalkStreamClient(credential)
    client.register_callback_handler(ChatbotMessage.TOPIC, CalcBotHandler(logger))

    logger.info("🤖 机器人启动中...")
    try:
        # start_forever 内部会创建并运行事件循环，阻塞直到被中断
        client.start_forever()
    except KeyboardInterrupt:
        logger.info("🛑 收到退出信号，正在关闭连接...")
        # 主动关闭连接（如果有stop方法）
        if hasattr(client, 'stop'):
            # stop可能是协程，但在这里无法await，所以直接忽略或在新循环中运行
            # 实际上KeyboardInterrupt后进程会退出，无需额外清理
            pass
    finally:
        logger.info("✅ 清理完成，进程退出。")

if __name__ == '__main__':
    main()