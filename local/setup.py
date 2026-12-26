"""Makes .env from .env.example, or fills in what is missing in the one you have. What is already
there is never changed: a new MASTER_KEY could not open what the old one locked. setup.ps1 is the same for
Windows, where Python may not be installed."""

import re
import secrets
from base64 import urlsafe_b64encode
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
env, example = ROOT / ".env", (ROOT / ".env.example").read_text(encoding="utf-8")
text = env.read_text(encoding="utf-8-sig") if env.exists() else example
for name, real in (("MASTER_KEY", r"[\w-]{43}="), ("INTERNAL_TOKEN", r"[\w-]{16,}=*")):
    line = f"{name}={urlsafe_b64encode(secrets.token_bytes(32)).decode()}"
    if not re.search(rf"(?m)^{name}=[ \t]*{real}[ \t]*$", text):
        text, found = re.subn(rf"(?m)^{name}=.*$", line, text)
        text += "" if found else f"\n{line}\n"
for name, line in re.findall(r"(?m)^([A-Z_]+)(=.*)$", example):  # settings that are newer than this .env
    if not re.search(rf"(?m)^{name}=", text):
        text = f"{text.rstrip()}\n{name}{line}\n"
env.write_text(text, encoding="utf-8")
print(".env is ready. Put one AI provider's key in it, then run: make up")
