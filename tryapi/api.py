from google import genai
import os

# 验证环境变量
print("GEMINI_API_KEY exists:", "GEMINI_API_KEY" in os.environ)
# The client gets the API key from the environment variable `GEMINI_API_KEY`.
client = genai.Client()

response = client.models.generate_content(
    model="gemini-2.5-flash", contents="你是什么"
)
print(response.text)