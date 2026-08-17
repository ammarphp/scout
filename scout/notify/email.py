"""Digest email via Gmail SMTP app password. Missing creds degrade gracefully."""
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from scout import config


def send_digest(html: str, text: str, subject: str) -> bool:
    user = config.get("SCOUT_SMTP_USER")
    password = config.get("SCOUT_SMTP_APP_PASSWORD")
    to = config.get("SCOUT_DIGEST_TO", user)
    if not user or not password:
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = to
    msg.attach(MIMEText(text, "plain"))
    msg.attach(MIMEText(html, "html"))
    with smtplib.SMTP_SSL(config.get("SCOUT_SMTP_HOST", "smtp.gmail.com"), 465,
                          timeout=30) as server:
        server.login(user, password)
        server.sendmail(user, [to], msg.as_string())
    return True
