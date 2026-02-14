from pynput import keyboard
import pyperclip
import time


def on_activate():
    print("按键组合已激活，正在替换剪贴板内容...")
    # 模拟Ctrl+C复制操作
    keyboard.Controller().press(keyboard.Key.ctrl)
    keyboard.Controller().press('c')
    keyboard.Controller().release('c')
    keyboard.Controller().release(keyboard.Key.ctrl)

    # 稍等片刻以确保内容被复制
    time.sleep(0.1)

    try:
        # 获取剪贴板内容
        clipboard_content = pyperclip.paste()

        # 替换内容
        new_content = f"\\bm{{{clipboard_content}}}"

        # 将新内容设置到剪贴板
        pyperclip.copy(new_content)

        print("剪贴板内容已替换。")
    except Exception as e:
        print("发生错误：", e)


def for_canonical(f):
    return lambda k: f(l.canonical(k))


hotkey = keyboard.HotKey(
    keyboard.HotKey.parse('<ctrl>+<shift>+x'),
    on_activate)

with keyboard.Listener(
        on_press=for_canonical(hotkey.press),
        on_release=for_canonical(hotkey.release)) as l:
    l.join()
