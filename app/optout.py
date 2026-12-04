"""Spot replies that may ask to stop. Only a hint: a person always decides."""
import re

STOP_PATTERN = re.compile(
    r"\b(stop|unsubscribe|opt ?out|not interested|no thanks|no thank you|remove me|leave me alone|"
    r"don'?t (message|contact|dm|text) me|do not (message|contact|dm|text) me|please don'?t|spam)\b"
    r"|đừng nhắn|đừng liên hệ|không quan tâm|ngừng nhắn|thôi nhắn|không cần|làm phiền",
    re.IGNORECASE)


def may_ask_to_stop(text):
    return bool(text) and bool(STOP_PATTERN.search(text))
