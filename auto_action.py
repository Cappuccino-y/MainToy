import pyautogui
import numpy as np
import time
import os
import cv2

# import win32api, win32con

# def Click(x,y,interval):
#     try:
#         win32api.SetCursorPos((x, y))
#         win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, x, y, 0, 0)
#         time.sleep(interval)
#         win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, x, y, 0, 0)
#     except Exception as e:
#         print(f"Error: {str(e)}")

class AutoAction:
    def ActionSet1(self,img_folder,interval):
        shape = []
        # 指定图片文件夹路径
        # 获取文件夹中所有.png文件的文件名
        img_files = [f for f in os.listdir(img_folder) if f.endswith('.png')]

        # 对文件名进行排序，根据文件名中的数字部分
        img_files.sort(key=lambda f: int(f.split('img')[1].split('.png')[0]))

        # 读取所有的.png文件
        imgs = [cv2.imread(os.path.join(img_folder, f), 0) for f in img_files]
        threshold = 0.9
        for i in imgs:
            shape.append(i.shape)
        for i in range(len(imgs)):
            while (True):
                screenshot = pyautogui.screenshot()
                # 在截图中寻找按钮图片
                result = cv2.matchTemplate(cv2.cvtColor(np.array(screenshot), cv2.COLOR_RGB2GRAY), imgs[i],
                                           cv2.TM_CCOEFF_NORMED)

                # 获取匹配的坐标
                min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                if max_val > threshold:
                    center_loc = (max_loc[0] + shape[i][0] // 2, max_loc[1] + shape[i][1] // 2)
                    # 在中心位置点击
                    pyautogui.click(*center_loc)
                    # pyautogui.click(center_loc)
                    break
                # 等待一段时间再次检查
                time.sleep(interval)
                # 计算中心位置

    def ActionSet2(self,img_folder,interval):
        shape = []
        # 指定图片文件夹路径
        # 获取文件夹中所有.png文件的文件名
        img_files = [f for f in os.listdir(img_folder) if f.endswith('.png')]

        # 对文件名进行排序，根据文件名中的数字部分
        img_files.sort(key=lambda f: int(f.split('img')[1].split('.png')[0]))

        # 读取所有的.png文件
        imgs = [cv2.imread(os.path.join(img_folder, f), 0) for f in img_files]
        threshold = 0.9
        for i in imgs:
            shape.append(i.shape)
        for i in range(len(imgs)):
            while (True):
                screenshot = pyautogui.screenshot()
                # 在截图中寻找按钮图片
                result = cv2.matchTemplate(cv2.cvtColor(np.array(screenshot), cv2.COLOR_RGB2GRAY), imgs[i],
                                           cv2.TM_CCOEFF_NORMED)

                # 获取匹配的坐标
                min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                pyautogui.click(1000,1000)
                if max_val > threshold:
                    center_loc = (max_loc[0] + shape[i][0] // 2, max_loc[1] + shape[i][1] // 2)
                    # 在中心位置点击
                    pyautogui.click(*center_loc)
                    # pyautogui.click(center_loc)
                    break
                # 等待一段时间再次检查
                time.sleep(interval)
                # 计算中心位置



