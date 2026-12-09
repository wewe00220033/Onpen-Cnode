# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Emailnator Provider (Gmail & Googlemail Aliases)
════════════════════════════════════════════════════════════════════════════════
Generates genuine Gmail/Googlemail addresses via Emailnator REST API.
POST https://www.emailnator.com/api/generate-email with {"ids": [2, 8]}
POST https://www.emailnator.com/api/message-list
GET  https://www.emailnator.com/api/message/{encoded_id}
"""

import urllib.parse
from typing import Optional, List
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class EmailnatorProvider(BaseTempMailProvider):
    PROVIDER_NAME = "emailnator"
    SUPPORTS_GMAIL_ALIASES = True

    def get_domains(self) -> List[str]:
        return ["gmail.com", "googlemail.com"]

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        try:
            from curl_cffi import requests as cffi
            self.session = cffi.Session(impersonate="chrome124")
        except ImportError:
            import requests
            self.session = requests.Session()

        self.headers = get_dynamic_headers({
            "accept": "application/json",
            "content-type": "application/json",
            "origin": "https://www.emailnator.com",
            "referer": "https://www.emailnator.com/",
        })

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        # types: 1 = Custom, 2 = Plus Gmail, 3 = Dot Gmail, 8 = Googlemail
        if domain and "googlemail" in domain.lower():
            payload = {"ids": [8]}
        elif domain and "gmail" in domain.lower():
            payload = {"ids": [3]}
        else:
            payload = {"ids": [3, 8]}
        r = self.session.post(
            "https://www.emailnator.com/api/generate-email",
            json=payload,
            headers=self.headers,
            timeout=15
        )
        if r.status_code != 200:
            raise RuntimeError(f"emailnator generate error: {r.status_code} {r.text[:100]}")
        data = r.json()
        email_addr = data.get("email", "")
        if not email_addr:
            raise RuntimeError(f"emailnator returned no email: {data}")
        return TempEmail(
            address=email_addr,
            provider=self.PROVIDER_NAME,
            password=self.random_password(14),
            meta=data
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        address = email.address if isinstance(email, TempEmail) else email
        payload = {"email": address, "limit": 20}
        headers = {
            **self.headers,
            "referer": "https://www.emailnator.com/inbox"
        }
        r = self.session.post(
            "https://www.emailnator.com/api/message-list",
            json=payload,
            headers=headers,
            timeout=12
        )
        if r.status_code != 200:
            return []

        try:
            data = r.json()
        except Exception:
            return []

        raw_msgs = data.get("messages", [])
        messages = []

        for m in raw_msgs:
            if m.get("locked") or "Upgrade to Premium" in m.get("subject", ""):
                continue

            mid = m.get("id", "")
            subject = m.get("subject", "")
            sender = m.get("from", "")
            
            body_text = ""
            body_html = ""
            if mid:
                try:
                    encoded_mid = urllib.parse.quote(mid)
                    r_msg = self.session.get(
                        f"https://www.emailnator.com/api/message/{encoded_mid}",
                        headers={"accept": "application/json", "referer": "https://www.emailnator.com/inbox"},
                        timeout=10
                    )
                    if r_msg.status_code == 200:
                        m_data = r_msg.json()
                        body_text = m_data.get("content", "")
                        body_html = m_data.get("content", "")
                except Exception:
                    pass

            messages.append(TempMessage(
                id=mid,
                sender=sender,
                subject=subject,
                preview=subject,
                body_text=body_text,
                body_html=body_html,
                raw=m
            ))

        return messages
