import json
import urllib.parse


def encode_flash_params(data_dict):
    """
    将参数字典编码成金十API能识别的格式。
    """
    # 1. 生成紧凑的JSON字符串，保留中文字符原样
    json_string = json.dumps(
        data_dict,
        separators=(',', ':'),  # 去掉空格，使字符串更紧凑
        ensure_ascii=False  # 关键：确保中文不被转义为 \u 格式
    )

    # 2. 对JSON字符串进行URL编码
    encoded = urllib.parse.quote(
        json_string,
        safe=':,'  # 关键：确保JSON结构字符冒号、逗号不被编码
    )

    # 3. 将空格的编码 '%20' 替换为 '+'
    encoded = encoded.replace('%20', '+')

    return encoded


# 示例数据
params = {
    "hot": ["火", "热", "沸", "爆"],
    "max_time": "2026-04-23 11:11:14",
    "channel": [1, 5]
}

# 生成编码后的参数字符串
params_encoded = encode_flash_params(params)

# 构造完整URL
base_url = "https://3318fc142ea545eab931e22a61ec6e5c.z3c.jin10.com"
full_url = f"{base_url}/flash?params={params_encoded}"

print("生成的URL:")
print(full_url)

# 可选：与期望的URL进行比较
expected_url = "https://3318fc142ea545eab931e22a61ec6e5c.z3c.jin10.com/flash?params=%7B%22hot%22:[%22%E7%81%AB%22,%22%E7%83%AD%22,%22%E6%B2%B8%22,%22%E7%88%86%22],%22max_time%22:%222026-04-23+11:11:14%22,%22channel%22:[1,5]%7D"
print("\n期望的URL:")
print(expected_url)

# 检查是否一致
if full_url == expected_url:
    print("\n✅ 成功！生成的URL与期望完全一致。")
else:
    print("\n❌ 生成的URL与期望不一致，请检查差异。")