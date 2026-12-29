"""Outgoing mail over SMTP, for password resets. Off until SMTP_HOST and SMTP_FROM are set."""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

log = logging.getLogger("copilot")


@dataclass(frozen=True)
class Mailer:
    host: str
    port: int
    sender: str
    user: str
    password: str

    @classmethod
    def from_env(cls) -> Mailer | None:
        host, sender = os.environ.get("SMTP_HOST", "").strip(), os.environ.get("SMTP_FROM", "").strip()
        if not host or not sender:
            return None
        return cls(host, int(os.environ.get("SMTP_PORT", "587")), sender, os.environ.get("SMTP_USER", ""), os.environ.get("SMTP_PASSWORD", ""))

    def send(self, to: str, subject: str, text: str) -> bool:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self.sender, to, subject
        message.set_content(text)
        try:
            context = ssl.create_default_context()
            if self.port == 465:
                server: smtplib.SMTP = smtplib.SMTP_SSL(self.host, self.port, timeout=20, context=context)
            else:
                server = smtplib.SMTP(self.host, self.port, timeout=20)
            with server:
                if self.port != 465:
                    server.ehlo()
                    if server.has_extn("starttls"):
                        server.starttls(context=context)
                    elif self.user:
                        raise smtplib.SMTPException("the server offers no encryption, so the password was not sent")
                if self.user:
                    server.login(self.user, self.password)
                server.send_message(message)
        except (OSError, smtplib.SMTPException):
            log.exception("mail could not be sent")
            return False
        return True
