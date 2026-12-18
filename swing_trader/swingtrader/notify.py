"""通知: Discord / Slack Webhook、LINE Messaging API、メール(SMTP)、デスクトップ。

秘密情報（Webhook URL・トークン・パスワード）は環境変数で渡す（config.yaml には書かない）:
  DISCORD_WEBHOOK_URL, SLACK_WEBHOOK_URL,
  LINE_CHANNEL_TOKEN, LINE_USER_ID,
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, MAIL_TO
同じシグナルを何度も通知しないよう、送信済みキーを state ファイルに記録する。
"""
from __future__ import annotations

import json
import os
import smtplib
import subprocess
from email.mime.text import MIMEText
from pathlib import Path

import requests

STATE = Path(__file__).resolve().parent.parent / "data_cache" / "notified.json"


def _discord(msg: str) -> bool:
    url = os.getenv("DISCORD_WEBHOOK_URL")
    if not url:
        return False
    for i in range(0, len(msg), 1900):
        requests.post(url, json={"content": msg[i:i + 1900]}, timeout=10).raise_for_status()
    return True


def _slack(msg: str) -> bool:
    url = os.getenv("SLACK_WEBHOOK_URL")
    if not url:
        return False
    requests.post(url, json={"text": msg}, timeout=10).raise_for_status()
    return True


def _line(msg: str) -> bool:
    token, user = os.getenv("LINE_CHANNEL_TOKEN"), os.getenv("LINE_USER_ID")
    if not (token and user):
        return False
    requests.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"to": user, "messages": [{"type": "text", "text": msg[:4900]}]},
        timeout=10,
    ).raise_for_status()
    return True


def _mail(subject: str, msg: str) -> bool:
    host, to = os.getenv("SMTP_HOST"), os.getenv("MAIL_TO")
    if not (host and to):
        return False
    m = MIMEText(msg, "plain", "utf-8")
    m["Subject"], m["To"] = subject, to
    m["From"] = os.getenv("SMTP_USER", to)
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
        s.starttls()
        if os.getenv("SMTP_USER"):
            s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
        s.send_message(m)
    return True


def _desktop(subject: str, msg: str) -> bool:
    try:
        if os.name == "nt":
            return False
        if Path("/usr/bin/osascript").exists():
            subprocess.run(["osascript", "-e", f'display notification "{msg[:200]}" with title "{subject}"'],
                           check=False)
            return True
        subprocess.run(["notify-send", subject, msg[:400]], check=False)
        return True
    except FileNotFoundError:
        return False


def send(subject: str, msg: str, channels: list[str] | None = None) -> list[str]:
    channels = channels or ["console", "discord", "slack", "line", "email"]
    sent = []
    for ch in channels:
        try:
            ok = {
                "console": lambda: print(f"\n[通知] {subject}\n{msg}") or True,
                "discord": lambda: _discord(f"**{subject}**\n{msg}"),
                "slack": lambda: _slack(f"*{subject}*\n{msg}"),
                "line": lambda: _line(f"{subject}\n{msg}"),
                "email": lambda: _mail(subject, msg),
                "desktop": lambda: _desktop(subject, msg),
            }[ch]()
        except Exception as e:  # 通知失敗で本処理を止めない
            print(f"[通知失敗] {ch}: {e}")
            ok = False
        if ok:
            sent.append(ch)
    return sent


def new_only(keys: list[str]) -> list[str]:
    """前回までに通知していないキーだけ返し、記録する。"""
    STATE.parent.mkdir(exist_ok=True)
    seen = set(json.loads(STATE.read_text())) if STATE.exists() else set()
    fresh = [k for k in keys if k not in seen]
    STATE.write_text(json.dumps(sorted(seen | set(keys))[-5000:]))
    return fresh


def notify_screen(res, channels=None, dedupe: bool = True) -> list[str]:
    """スクリーニング結果のうち新しいものだけ通知する。"""
    lines = []
    items = []
    for _, r in res.buy.iterrows():
        items.append((f"BUY|{r['ticker']}|{r['buy']}|{r['date']}",
                      f"★買い {r['ticker']} {r['name']} {r['close']:,} ({r['buy']}) 損切 {r['stop']}"))
    for _, r in res.watch.iterrows():
        items.append((f"WATCH|{r['ticker']}|{r['watch']}|{r['date']}",
                      f"△監視 {r['ticker']} {r['name']} {r['close']:,} ({r['watch']})"))
    for _, r in res.risk.iterrows():
        tag = "【保有】" if r["holding"] else ""
        items.append((f"RISK|{r['ticker']}|{r['risks']}|{r['date']}",
                      f"！リスク{tag} {r['ticker']} {r['name']} {r['close']:,}: {r['risks']}"))
    keys = [k for k, _ in items]
    fresh = set(new_only(keys)) if dedupe else set(keys)
    lines = [m for k, m in items if k in fresh]
    if not lines:
        return []
    return send(f"スクリーニング結果 {len(lines)}件", "\n".join(lines), channels)
