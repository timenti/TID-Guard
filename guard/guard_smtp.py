"""SMTP submission over verified implicit TLS for an independently owned KVM."""
import asyncio
from email.message import EmailMessage
from email.headerregistry import Address
import re
import smtplib
import ssl

from guard_auth import AuthError
from guard_mail import BINDING, CODE, EMAIL, PURPOSES, UUID


def mailbox(value):
    if (not isinstance(value, str) or not value.isascii() or not 3 <= len(value) <= 254
            or not EMAIL.fullmatch(value) or any(c in value for c in ",;<>")):
        raise ValueError("Invalid email address")
    if Address(addr_spec=value).addr_spec != value:
        raise ValueError("Use a plain address")
    return value


class SmtpDelivery:
    def __init__(self, *, host, sender, password_file, username=None, port=465):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,251}[a-zA-Z0-9]", host):
            raise ValueError("Invalid SMTP host")
        if type(port) is not int or port != 465:
            raise ValueError("SMTP over TLS requires port 465")
        self.host, self.sender, self.port = host, mailbox(sender), port
        self.username, self.password_file = username or sender, password_file
        self.slots = asyncio.Semaphore(2)

    async def start(self):
        if not 0 < self.password_file.stat().st_size <= 8192:
            raise ValueError("SMTP credential missing")

    async def close(self):
        pass

    def _deliver(self, recipient, code):
        msg = EmailMessage()
        msg["From"], msg["To"] = self.sender, mailbox(recipient)
        msg["Subject"] = "TID Guard · Код подтверждения"
        msg.set_content(f"Код подтверждения для TID Guard — {code}\n\n"
                        "Если вы не запрашивали код, проигнорируйте это письмо. "
                        "Никому не сообщайте код.")
        with smtplib.SMTP_SSL(self.host, self.port, timeout=12, context=ssl.create_default_context()) as mail:
            mail.login(self.username, self.password_file.read_text().rstrip("\r\n"))
            if mail.send_message(msg, from_addr=self.sender, to_addrs=[recipient]):
                raise ValueError("Mail was refused")

    async def send_code(self, binding, purpose, email, code, operation_id):
        try:
            if (purpose not in PURPOSES or not BINDING.fullmatch(binding)
                    or not CODE.fullmatch(code) or not UUID.fullmatch(operation_id)):
                raise ValueError("Invalid delivery request")
            async with self.slots:
                await asyncio.to_thread(self._deliver, email, code)
        except (ValueError, TypeError, OSError, smtplib.SMTPException):
            raise AuthError("mail_unavailable") from None
