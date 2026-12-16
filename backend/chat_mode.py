import os


def chat_enabled():
    return os.getenv("STUDIO_CHAT_ENABLED") == "1" or os.getenv("STUDIO_CHAT_SANDBOX") == "1"
