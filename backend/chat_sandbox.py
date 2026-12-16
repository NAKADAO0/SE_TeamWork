"""Run the chat UI against a separate local Studio store and workspace."""
import os

from .__main__ import ROOT, main


if __name__ == "__main__":
    state = ROOT / ".local" / "chat-sandbox" / "state"
    state.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        HOST="127.0.0.1",
        PORT=os.getenv("STUDIO_CHAT_PORT", "8015"),
        PLAN_DB=str(state / "studio.sqlite3"),
        STUDIO_CHAT_SANDBOX="1",
    )
    main()
