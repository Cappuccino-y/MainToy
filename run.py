from pynput import keyboard
from auto_action import AutoAction
from multiprocessing import Process

import pyautogui

def switch_to_window(window_name):
    try:
        # 尝试激活窗口
        pyautogui.getWindowsWithTitle(window_name)[0].activate()
    except IndexError:
        print("窗口未找到:", window_name)
        return False

    # 模拟按下 Alt + Tab 键切换窗口
    pyautogui.hotkey('alt', 'tab')
    return True



T = False
a = AutoAction()
p = None  # 用于存储进程

def action_set_process():
    while True:
        a.ActionSet2(r"D:\ScreenClick\JumpDialogue", 0)
def on_press(key):
    global T
    global p
    if key == keyboard.KeyCode(char='i'):
        T = not T
        if T and p is None:  # 如果T是True并且进程没有运行
            p = Process(target=action_set_process)
            p.start()
        elif not T and p is not None:  # 如果T是False并且进程正在运行
            p.terminate()
            p.join()
            p = None
    if key == keyboard.KeyCode(char='p'):
        if p:
            p.terminate()
            p.join()
            p=None
        exit()

def main():
    listener = keyboard.Listener(on_press=on_press)
    listener.start()
    listener.join()


if __name__ == '__main__':
    # 要切换的窗口名
    window_name = "原神"

    switched=switch_to_window(window_name)
    main()
