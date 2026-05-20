import os
import re
import logging
import asyncio
from dotenv import load_dotenv
from dingtalk_stream import AckMessage, DingTalkStreamClient, Credential
from dingtalk_stream.chatbot import ChatbotMessage, ChatbotHandler

load_dotenv()
APP_KEY = os.getenv("APP_KEY")
APP_SECRET = os.getenv("APP_SECRET")

from report_news_data import analyze_with_position, analyze_without_position

def setup_logger():
    logger = logging.getLogger()
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter('%(asctime)s %(name)-8s %(levelname)-8s %(message)s [%(filename)s:%(lineno)d]')
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return logger


# ========== 意图识别路由器 ==========

def classify_intent(text: str) -> str:
    """
    根据用户输入识别意图类型。
    返回: 'report' | 'realtime' | 'tomorrow_plan' | 'position_mgmt' | 'help' | 'unknown'
    """
    text = text.strip()
    
    # 1. 帮助指令
    if re.match(r'^(帮助|help|用法|怎么用|使用说明)$', text, re.IGNORECASE):
        return 'help'
    
    # 2. 报告类指令
    if re.match(r'^(报告|来份报告|出个报告|report|market report|大盘|市场报告)$', text, re.IGNORECASE):
        return 'report'
    
    # 3. 未来计划咨询（明天/周一/节后/下周等）
    future_time = r'(明天|明日|下个交易日|周一|周二|周三|周四|周五|下周|节后|未来|开盘后|近期)'
    plan_action = r'(计划|打算|准备|想|预期|预计)'
    direction = r'(做多|做空|多|空)'
    if re.search(f'{future_time}.*{plan_action}.*{direction}', text):
        return 'tomorrow_plan'
    if re.search(f'{future_time}.*{direction}.*{plan_action}', text):
        return 'tomorrow_plan'
    if re.search(f'{future_time}.*{direction}.*(点位|价格|怎么看|如何)', text):
        return 'tomorrow_plan'
    
    # 4. 持仓管理咨询
    if re.search(r'(我|持有|当前).*(多单|空单|做多|做空).*(点位|价格|成本|入场)', text):
        return 'position_mgmt'
    if re.search(r'(多单|空单|持仓).*(止盈|止损|目标|防守)', text):
        return 'position_mgmt'
    if re.search(r'.*(止盈|止损).*(多少|在哪|怎么设|怎么放)', text):
        return 'position_mgmt'
    
    # 5. 实时点位咨询
    if re.search(r'(现在|当前|今天|实时|马上).*(做多|做空|多|空).*(点位|价格|在哪|多少)', text):
        return 'realtime'
    if re.search(r'(现在|当前|今天|实时).*(点位|价格|多少|怎么样)', text):
        return 'realtime'
    
    # 6. 默认：当作咨询问题处理
    return 'realtime'


def get_help_message() -> str:
    """返回帮助信息"""
    return (
        "🤖 **中证1000交易顾问 - 使用指南**\n\n"
        "**📊 生成报告**\n"
        "直接发送：`报告` / `来份报告` / `大盘`\n\n"
        "**⚡ 实时点位咨询**\n"
        "例如：`现在做多点位是多少` / `当前能做空吗`\n\n"
        "**📅 未来计划咨询**\n"
        "例如：`明天计划做多的点位` / `节后做空计划` / `周一怎么做` / `未来走势怎么看`\n\n"
        "**💼 持仓管理咨询**\n"
        "例如：`我多单8100，止盈止损多少` / `空单8133怎么管理`\n\n"
        "**❓ 帮助**\n"
        "发送：`帮助` / `help`"
    )


# ========== 消息处理器 ==========

class CalcBotHandler(ChatbotHandler):
    def __init__(self, logger: logging.Logger = None):
        super().__init__()
        self.logger = logger

    async def process(self, callback):
        incoming_message = ChatbotMessage.from_dict(callback.data)
        words = incoming_message.text.content.strip()
        self.logger.info('收到消息: %s', words)

        # 空消息处理
        if not words:
            self.reply_markdown("提示", "请输入您的问题或指令，发送 `帮助` 查看用法。", incoming_message)
            return AckMessage.STATUS_OK, 'OK'

        # 意图识别
        intent = classify_intent(words)
        self.logger.info('识别意图: %s', intent)

        # 根据意图分发处理
        if intent == 'help':
            self.reply_markdown("📖 使用指南", get_help_message(), incoming_message)
            return AckMessage.STATUS_OK, 'OK'

        elif intent == 'report':
            self.reply_markdown("提示", "⏳ 报告生成中，预计需要一些时间，请稍后...", incoming_message)
            asyncio.create_task(self._handle_report_async(incoming_message))
            return AckMessage.STATUS_OK, 'OK'

        elif intent in ('realtime', 'tomorrow_plan', 'position_mgmt'):
            # 所有咨询类问题都走 analyze_with_position
            intent_label = {
                'realtime': '⏳ 正在分析实时点位，请稍后...',
                'tomorrow_plan': '⏳ 正在生成未来计划，请稍后...',
                'position_mgmt': '⏳ 正在分析持仓管理方案，请稍后...'
            }
            self.reply_markdown("提示", intent_label[intent], incoming_message)
            asyncio.create_task(self._handle_consult_async(incoming_message, words))
            return AckMessage.STATUS_OK, 'OK'

        else:
            # 未知意图，当作咨询问题处理
            self.reply_markdown("提示", "⏳ 正在分析您的问题，请稍后...", incoming_message)
            asyncio.create_task(self._handle_consult_async(incoming_message, words))
            return AckMessage.STATUS_OK, 'OK'

    async def _handle_report_async(self, incoming_message):
        """后台任务：生成市场报告"""
        loop = asyncio.get_running_loop()
        try:
            result_markdown = await loop.run_in_executor(None, analyze_without_position)
            title = '📊 中证1000市场报告'
        except Exception as e:
            result_markdown = f"生成报告时出错：{e}"
            title = '❌ 错误'
            self.logger.error("报告生成出错: %s", e)

        try:
            self.reply_markdown(title=title, text=result_markdown, incoming_message=incoming_message)
            self.logger.info("报告结果已推送")
        except Exception as e:
            self.logger.error("推送报告结果失败: %s", e)

    async def _handle_consult_async(self, incoming_message, question: str):
        """后台任务：处理咨询问题（实时点位/明日计划/持仓管理）"""
        loop = asyncio.get_running_loop()
        try:
            result_markdown = await loop.run_in_executor(None, analyze_with_position, question)
            title = '💡 交易咨询结果'
        except Exception as e:
            result_markdown = f"分析时出错：{e}"
            title = '❌ 错误'
            self.logger.error("咨询分析出错: %s", e)

        try:
            self.reply_markdown(title=title, text=result_markdown, incoming_message=incoming_message)
            self.logger.info("咨询结果已推送")
        except Exception as e:
            self.logger.error("推送咨询结果失败: %s", e)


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
        client.start_forever()
    except KeyboardInterrupt:
        logger.info("🛑 收到退出信号，正在关闭连接...")
        if hasattr(client, 'stop'):
            pass
    finally:
        logger.info("✅ 清理完成，进程退出。")

if __name__ == '__main__':
    main()
