import os
import sys
import time
import schedule
import subprocess
import pyautogui
import cv2
import numpy as np
from datetime import datetime
import logging
import json
import threading
import psutil
import signal
import pandas as pd


# 获取脚本所在目录的绝对路径
def get_script_dir():
    """获取脚本所在的目录路径"""
    if getattr(sys, 'frozen', False):
        # 如果是打包后的exe文件
        return os.path.dirname(sys.executable)
    else:
        # 如果是Python脚本
        return os.path.dirname(os.path.abspath(__file__))


SCRIPT_DIR = get_script_dir()

# 设置日志
log_path = os.path.join(SCRIPT_DIR, "multi_image_clicker.log")
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(log_path, encoding='utf-8'),
        logging.StreamHandler()
    ]
)


class MultiImageClicker:
    def __init__(self, config_file="./config/config.json"):
        self.script_dir = SCRIPT_DIR
        self.templates = {}  # 存储预加载的图片模板
        self.process = None
        self.current_operation = None
        self.load_config(config_file)
        self.preload_templates()

    def get_absolute_path(self, relative_path):
        """将相对路径转换为基于脚本目录的绝对路径"""
        if os.path.isabs(relative_path):
            return relative_path
        return os.path.join(self.script_dir, relative_path)

    def load_config(self, config_file):
        """加载配置文件"""
        try:
            config_path = self.get_absolute_path(config_file)
            logging.info(f"加载配置文件: {config_path}")

            with open(config_path, 'r', encoding='utf-8') as f:
                self.config = json.load(f)

            # 设置配置项
            self.exe_path = self.config.get("exe_path", "")
            if self.exe_path:
                self.exe_path = self.get_absolute_path(self.exe_path)

            self.operations = self.config.get("operations", [])
            self.global_confidence = self.config.get("confidence", 0.8)
            self.max_wait_time = self.config.get("max_wait_time", 30)
            self.retry_count = self.config.get("retry_count", 3)
            self.retry_delay = self.config.get("retry_delay", 2)

            # 进程管理配置
            self.force_kill_existing = self.config.get("force_kill_existing", True)
            self.kill_timeout = self.config.get("kill_timeout", 20)
            logging.info(f"配置文件加载成功，共 {len(self.operations)} 个操作")

        except Exception as e:
            logging.error(f"加载配置文件失败: {e}")
            # 使用默认配置
            self.set_default_config()

    def preload_templates(self):
        """预加载所有图片模板到内存"""
        logging.info("开始预加载图片模板...")
        loaded_count = 0

        for operation in self.operations:
            image_path = operation.get("image")
            if not image_path:
                logging.warning(f"操作 {operation.get('name')} 没有指定图片路径")
                continue

            # 转换为绝对路径
            abs_image_path = self.get_absolute_path(image_path)

            # 检查图片文件是否存在
            if not os.path.exists(abs_image_path):
                logging.error(f"图片文件不存在: {abs_image_path}")
                continue

            # 使用绝对路径作为键
            if abs_image_path not in self.templates:
                try:
                    # 读取图片
                    template = cv2.imread(abs_image_path)
                    if template is not None:
                        self.templates[abs_image_path] = template
                        loaded_count += 1
                        logging.debug(f"预加载图片: {abs_image_path}")
                    else:
                        logging.error(f"无法读取图片: {abs_image_path}")
                except Exception as e:
                    logging.error(f"加载图片失败 {abs_image_path}: {e}")

        logging.info(f"图片模板预加载完成，成功加载 {loaded_count}/{len(self.operations)} 个图片")

    def set_default_config(self):
        """设置默认配置"""
        self.exe_path = ""
        self.operations = [
            {
                "name": "操作1",
                "image": "image1.png",
                "confidence": 0.8,
                "click_type": "single",
                "offset_x": 0,
                "offset_y": 0,
                "wait_after": 2
            },
            {
                "name": "操作2",
                "image": "image2.png",
                "confidence": 0.8,
                "click_type": "single",
                "offset_x": 0,
                "offset_y": 0,
                "wait_after": 2
            }
        ]
        self.global_confidence = 0.8
        self.max_wait_time = 30
        self.retry_count = 3
        self.retry_delay = 2

    def is_process_running(self, process_name=None):
        """检查目标程序是否正在运行"""
        if not self.exe_path:
            return False

        exe_name = os.path.basename(self.exe_path).lower()

        for proc in psutil.process_iter(['name', 'exe', 'pid']):
            try:
                # 检查进程名称或可执行文件路径
                if (proc.info['name'] and proc.info['name'].lower() == exe_name) or \
                        (proc.info['exe'] and proc.info['exe'].lower() == self.exe_path.lower()):
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass

        return False

    def kill_existing_process(self, process_name=None):
        """终止正在运行的目标程序"""
        if not self.exe_path:
            return True

        exe_name = os.path.basename(self.exe_path).lower()
        killed_count = 0

        for proc in psutil.process_iter(['name', 'exe', 'pid']):
            try:
                # 检查进程名称或可执行文件路径
                if (proc.info['name'] and proc.info['name'].lower() == exe_name) or \
                        (proc.info['exe'] and proc.info['exe'].lower() == self.exe_path.lower()):
                    logging.info(f"发现正在运行的程序: {proc.info['name']} (PID: {proc.info['pid']})")

                    # 尝试正常终止
                    proc.kill()
                    proc.wait(timeout=self.kill_timeout)

                    killed_count += 1
                    logging.info(f"已终止程序: {proc.info['name']} (PID: {proc.info['pid']})")

            except psutil.TimeoutExpired:
                # 如果正常终止超时，强制杀死
                if self.force_kill_existing:
                    logging.warning(f"正常终止超时，强制杀死进程: {proc.info['name']} (PID: {proc.info['pid']})")
                    proc.kill()
                    killed_count += 1
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                # 进程已经不存在或无权限访问
                pass

        return killed_count > 0
    def open_program(self):
        """打开目标程序"""
        try:
            if not self.exe_path:
                logging.info("未配置程序路径，跳过打开程序")
                return True

            if not os.path.exists(self.exe_path):
                logging.error(f"程序路径不存在: {self.exe_path}")
                return False

            # 检查程序是否已经在运行
            if self.is_process_running():
                logging.info("发现程序正在运行，先关闭已运行实例")
                if not self.kill_existing_process():
                    logging.error("无法关闭已运行的程序实例")
                    return False

                # 等待程序完全关闭
                time.sleep(2)

            if self.process is None or self.process.poll() is not None:
                logging.info(f"正在打开程序: {self.exe_path}")
                self.process = subprocess.Popen(self.exe_path)

                # 等待程序启动
                wait_time = self.config.get("program_start_wait", 5)
                time.sleep(wait_time)
                return True
            else:
                logging.info("程序已经在运行")
                return True
        except Exception as e:
            logging.error(f"打开程序失败: {e}")
            return False

    def find_image(self, image_path, confidence=None):
        """查找图片在屏幕上的位置（使用预加载的模板）"""
        if confidence is None:
            confidence = self.global_confidence

        try:
            # 获取图片的绝对路径
            abs_image_path = self.get_absolute_path(image_path)

            # 从预加载的模板中获取图片
            template = self.templates.get(abs_image_path)
            if template is None:
                logging.error(f"未找到预加载的图片模板: {abs_image_path}")
                return None

            # 截取屏幕
            screenshot = pyautogui.screenshot()
            screenshot_cv = cv2.cvtColor(np.array(screenshot), cv2.COLOR_RGB2BGR)

            # 模板匹配
            result = cv2.matchTemplate(screenshot_cv, template, cv2.TM_CCOEFF_NORMED)
            min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)

            if max_val >= confidence:
                # 计算中心位置
                h, w = template.shape[:2]
                center_x = max_loc[0] + w // 2
                center_y = max_loc[1] + h // 2

                logging.debug(
                    f"找到图片 {os.path.basename(image_path)}, 置信度: {max_val:.2f}, 位置: ({center_x}, {center_y})")
                return (center_x, center_y, max_val)
            else:
                logging.debug(f"未找到图片 {os.path.basename(image_path)}, 最高置信度: {max_val:.2f}")
                return None

        except Exception as e:
            logging.error(f"图像识别失败: {e}")
            return None

    def perform_click(self, position, operation):
        """执行点击操作"""
        try:
            x, y, confidence = position

            # 应用偏移
            x += operation.get("offset_x", 0)
            y += operation.get("offset_y", 0)

            # 移动到位置
            pyautogui.moveTo(x, y, duration=0.3)
            time.sleep(0.2)

            # 执行点击
            click_type = operation.get("click_type", "single")
            if click_type == "double":
                pyautogui.doubleClick()
            elif click_type == "right":
                pyautogui.rightClick()
            else:  # 默认单机
                pyautogui.click()

            logging.info(f"执行 {operation['name']} - {click_type}点击位置: ({x}, {y}), 置信度: {confidence:.2f}")

            # 点击后等待
            wait_time = operation.get("wait_after", 1)
            if wait_time > 0:
                time.sleep(wait_time)

            return True

        except Exception as e:
            logging.error(f"点击操作失败: {e}")
            return False

    def execute_operation(self, operation, retry_count=None):
        """执行单个操作"""
        if retry_count is None:
            retry_count = self.retry_count

        operation_name = operation.get("name", "未知操作")
        image_path = operation.get("image")
        confidence = operation.get("confidence", self.global_confidence)

        self.current_operation = operation_name
        logging.info(f"开始执行操作: {operation_name}")

        # 重试机制
        for attempt in range(retry_count):
            position = self.find_image(image_path, confidence)

            if position:
                if self.perform_click(position, operation):
                    logging.info(f"操作成功: {operation_name}")
                    return True
            else:
                logging.warning(f"第 {attempt + 1} 次尝试未找到目标: {operation_name}")
                if attempt < retry_count - 1:  # 不是最后一次尝试
                    time.sleep(self.retry_delay)

        logging.error(f"操作失败: {operation_name}，已达到最大重试次数")
        return False

    def execute_all_operations(self):
        """按顺序执行所有操作"""
        logging.info("开始执行所有操作...")

        # 打开程序（如果配置了程序路径）
        if self.exe_path and not self.open_program():
            logging.error("无法打开程序，停止执行")
            return False

        # 等待程序加载
        initial_wait = self.config.get("initial_wait", 3)
        if initial_wait > 0:
            time.sleep(initial_wait)

        # 执行每个操作
        success_count = 0
        for i, operation in enumerate(self.operations):
            logging.info(f"执行第 {i + 1}/{len(self.operations)} 个操作")

            if self.execute_operation(operation):
                success_count += 1
            else:
                # 如果配置了遇到失败就停止
                if self.config.get("stop_on_failure", False):
                    logging.error("遇到失败操作，停止执行后续操作")
                    break

        logging.info(f"所有操作执行完成，成功: {success_count}/{len(self.operations)}")

        # 添加15分钟后kill指定程序的逻辑
        def kill_program():
            program_path = r"D:\Wuthering Waves\Wuthering Waves Game\Client\Binaries\Win64\Client-Win64-Shipping.exe"
            program_name = os.path.basename(program_path)

            try:
                # 方法1: 使用taskkill命令 (Windows)
                subprocess.call(["taskkill", "/f", "/im", program_name])
                print(f"已尝试结束程序: {program_name}")

                # 方法2: 如果知道进程ID，也可以使用os.kill
                # 但这里我们不知道具体PID，所以用taskkill更直接

            except Exception as e:
                print(f"结束程序时出错: {e}")

        # 创建15分钟后的定时器 (15 * 60 = 900秒)
        timer = threading.Timer(900.0, kill_program)
        timer.daemon = True  # 设置为守护线程，这样主程序退出时定时器也会退出
        timer.start()
        print("已设置15分钟后自动结束程序")
        return success_count == len(self.operations)

    def run_scripts(self):
        if self._is_market_closed() or not self._is_trading_day():
            print("非交易日或者已收盘，自动退出")
            return
        # 1. 启动三个子进程，保存 Popen 对象以便后续控制
        procs = []
        procs.append(subprocess.Popen(
            ["python", "msg_deliver_try.py"],
            cwd=r"D:\PythonProject\MainToy"
        ))
        procs.append(subprocess.Popen(
            ["python", "wrmonitor.py"],
            cwd=r"D:\PythonProject\MainToy\finanCalc"
        ))
        procs.append(subprocess.Popen(
            ["python", "report_news_data.py"],
            cwd=r"D:\PythonProject\MainToy\finanCalc"
        ))
        procs.append(subprocess.Popen(
            ["python", "listen_up_dingtalk.py"],
            cwd=r"D:\PythonProject\MainToy\finanCalc"
        ))
        procs.append(subprocess.Popen(
            ["python", "autotrade.py"],
            cwd=r"D:\PythonProject\MainToy\trade"
        ))

        # 2. 收盘检测循环（在主线程中阻塞，直到满足关机条件）
        print("子进程已启动，进入收盘检测...")
        while True:
            # 建议每 30 秒检测一次，避免过于频繁
            time.sleep(30)
            if self._is_market_closed() and self._is_trading_day():
                print("检测到 A 股已收盘，开始执行优雅关机流程...")
                break

        # 3. 优雅终止子进程（发送 terminate 信号）
        print("正在终止子进程...")
        for p in procs:
            if p.poll() is None:  # 进程还在运行
                p.terminate()

        # 4. 等待最多 5 秒，让子进程有机会清理并退出
        time.sleep(5)

        # 5. 强制终止仍未退出的子进程
        for p in procs:
            if p.poll() is None:
                print(f"进程 {p.pid} 未响应 terminate，执行 kill")
                p.kill()

        # 6. 执行系统关机
        print("所有子进程已结束，10 秒后自动关机...")
        # 提供 10 秒倒计时，方便用户取消（可通过 shutdown /a 取消）
        os.system("shutdown /s /t 10")

    # 辅助方法：判断是否为交易日（需根据实际情况完善）
    def _is_trading_day(self, date: datetime = None):
        if date is None:
            date = datetime.now()
        try:
            import akshare as ak
            df = ak.tool_trade_date_hist_sina()
            # 将 trade_date 列转为 datetime 类型
            df['trade_date'] = pd.to_datetime(df['trade_date'])
            target_date = pd.to_datetime(date.date())
            return (df['trade_date'] == target_date).any()
        except Exception as e:
            logging.warning(f"获取交易日历失败: {e}，使用简易判断（周一至周五）")
            return date.weekday() < 5


    # 辅助方法：判断是否收盘
    def _is_market_closed(self):
        """判断当前时间是否在 A 股收盘后（15:00:00 之后）"""
        now = datetime.now()
        # 收盘时间设为 15:00:30，给行情同步留出缓冲
        close_time = now.replace(hour=15, minute=0, second=30)
        return now >= close_time

    def schedule_tasks(self):
        """设置定时任务"""
        schedule_times = self.config.get("schedule_times", ["09:10", "14:00", "18:00"])

        for time_str in schedule_times:
            schedule.every().day.at(time_str).do(self.execute_all_operations)
            logging.info(f"已设置定时任务: {time_str}")

        # 测试用：每分钟执行一次
        # schedule.every(1).minutes.do(self.execute_all_operations)
        # self.execute_all_operations()

        logging.info(f"共设置 {len(schedule_times)} 个定时任务")

    def run(self):
        """主运行循环"""
        self.run_scripts()
        logging.info("多图片自动点击服务启动")
        # self.schedule_tasks()

        try:
            while True:
                schedule.run_pending()
                time.sleep(1)
        except KeyboardInterrupt:
            logging.info("服务被用户中断")
        except Exception as e:
            logging.error(f"服务异常: {e}")
        finally:
            if self.process:
                self.process.terminate()


if __name__ == "__main__":
    clicker = MultiImageClicker()
    clicker.run()
