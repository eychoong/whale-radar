"""Optional alerts: macOS notification centre, and Telegram if both env vars are set."""
import json, os, subprocess, sys, urllib.request


def send(title, body, log=print):
    if sys.platform == "darwin":
        # text goes in as arguments, never inside the script
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                        title, body], capture_output=True, timeout=10)
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage",
                                         json.dumps({"chat_id": chat, "text": f"{title}\n{body}"}).encode(),
                                         {"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).close()
        except Exception as e:  # never print the URL: it contains the token
            log(f"telegram alert failed: {type(e).__name__}")
