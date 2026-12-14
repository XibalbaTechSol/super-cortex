"""Contact inquiries relay via the shared Gmail SMTP credential (CORTEX_SMTP_*)."""
from __future__ import annotations

from super_cortex.managed import ManagedControl


class _FakeSMTP:
    sent = []
    logged_in = None

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def ehlo(self):
        return self

    def starttls(self, context=None):
        return self

    def login(self, username, password):
        type(self).logged_in = (username, password)

    def send_message(self, message):
        type(self).sent.append(message)


def test_send_contact_email_via_shared_gmail(monkeypatch):
    monkeypatch.setenv("CORTEX_SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("CORTEX_SMTP_PORT", "587")
    monkeypatch.setenv("CORTEX_SMTP_USERNAME", "shared@gmail.example")
    monkeypatch.setenv("CORTEX_SMTP_PASSWORD", "app-password")
    monkeypatch.setenv("CORTEX_SMTP_FROM", "shared@gmail.example")
    monkeypatch.setenv("CONTACT_INBOX", "inbox@example.com")
    _FakeSMTP.sent, _FakeSMTP.logged_in = [], None
    monkeypatch.setattr("super_cortex.managed.smtplib.SMTP", _FakeSMTP)

    delivered = ManagedControl.send_contact_email(
        name="Jane Visitor", email="jane@example.com",
        organization="Acme", message="Interested in Cortex.",
    )
    assert delivered is True
    assert _FakeSMTP.logged_in == ("shared@gmail.example", "app-password")
    assert len(_FakeSMTP.sent) == 1
    msg = _FakeSMTP.sent[0]
    assert msg["To"] == "inbox@example.com"
    assert msg["Reply-To"] == "jane@example.com"
    assert "Interested in Cortex." in msg.get_content()


def test_send_contact_email_skips_when_unconfigured(monkeypatch):
    for key in ("CORTEX_SMTP_HOST", "CORTEX_SMTP_USERNAME", "CORTEX_SMTP_PASSWORD", "CORTEX_SMTP_FROM"):
        monkeypatch.delenv(key, raising=False)
    assert ManagedControl.send_contact_email(name="J", email="j@example.com", message="hi") is False
