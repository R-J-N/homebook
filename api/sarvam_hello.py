"""One Sarvam chat call to check the key works. Run: python3 api/sarvam_hello.py"""
import os
from pathlib import Path

from sarvamai import SarvamAI

# Load the repo-root .env into the environment (stdlib only; existing env vars win).
env_file = Path(__file__).resolve().parent.parent / ".env"
if env_file.exists():
    for line in env_file.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))

api_key = os.environ.get("SARVAM_API_KEY")
if not api_key:
    raise SystemExit("SARVAM_API_KEY is not set. Add it to .env.")

client = SarvamAI(api_subscription_key=api_key)
response = client.chat.completions_v2(
    model="sarvam-105b-conversations",
    messages=[{"role": "user", "content": "Say hello in Malayalam and English, in one line."}],
)
print(response.choices[0].message.content)
