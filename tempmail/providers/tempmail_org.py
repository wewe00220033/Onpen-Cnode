# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 TempMail.org Provider (temp-mail.org Web2 API)
════════════════════════════════════════════════════════════════════════════════
Official web2 API integration with bearer token authentication.
POST https://web2.temp-mail.org/mailbox
GET  https://web2.temp-mail.org/messages
GET  https://web2.temp-mail.org/messages/{id}
"""

from typing import Optional, List
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class TempMailOrgProvider(BaseTempMailProvider):
    PROVIDER_NAME = "tempmail_org"

    def get_domains(self) -> List[str]:
        return ["airychen.com", "meonvr.com", "temp-mail.org"]

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        try:
            from curl_cffi import requests as cffi
            self.session = cffi.Session(impersonate="chrome124")
        except ImportError:
            import requests
            self.session = requests.Session()

        self.base_url = "https://web2.temp-mail.org"
        self.headers = get_dynamic_headers({
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://temp-mail.org",
            "Referer": "https://temp-mail.org/",
        })

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        r = self.session.post(f"{self.base_url}/mailbox", headers=self.headers, json={}, timeout=15)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"temp-mail.org mailbox error: {r.status_code} {r.text[:80]}")
        data = r.json()
        email_addr = data.get("mailbox", "")
        token = data.get("token", "")
        if not email_addr:
            raise RuntimeError(f"temp-mail.org returned empty mailbox: {data}")

        return TempEmail(
            address=email_addr,
            provider=self.PROVIDER_NAME,
            token=token,
            meta=data
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        token = email.token if isinstance(email, TempEmail) else ""
        if not token:
            return []

        hdrs = {
            **self.headers,
            "Authorization": f"Bearer {token}"
        }
        r = self.session.get(f"{self.base_url}/messages", headers=hdrs, timeout=12)
        if r.status_code != 200:
            return []

        data = r.json()
        raw_msgs = data.get("messages", data) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        messages = []

        for m in (raw_msgs if isinstance(raw_msgs, list) else []):
            mid = m.get("_id") or m.get("id") or ""
            subj = m.get("subject", "")
            sender = m.get("from", "")
            preview = m.get("bodyPreview", "") or m.get("intro", "")

            body = ""
            if mid:
                try:
                    r_msg = self.session.get(f"{self.base_url}/messages/{mid}", headers=hdrs, timeout=10)
                    if r_msg.status_code == 200:
                        m_full = r_msg.json()
                        body = m_full.get("bodyHtml", "") or m_full.get("bodyPreview", "")
                except Exception:
                    pass

            messages.append(TempMessage(
                id=str(mid),
                sender=sender,
                subject=subj,
                preview=preview,
                body_text=body,
                body_html=body,
                raw=m
            ))

        return messages
