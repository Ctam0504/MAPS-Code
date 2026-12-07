from openai import OpenAI
from dotenv import load_dotenv
load_dotenv()
client = OpenAI()
raw = client.chat.completions.with_raw_response.create(
    model="gpt-4o-mini",
    messages=[{"role": "user", "content": "ping"}],
    max_tokens=5,
)

print("RPM limit:", raw.headers.get("x-ratelimit-limit-requests"))
print("RPM remaining:", raw.headers.get("x-ratelimit-remaining-requests"))
print("TPM limit:", raw.headers.get("x-ratelimit-limit-tokens"))
print("TPM remaining:", raw.headers.get("x-ratelimit-remaining-tokens"))