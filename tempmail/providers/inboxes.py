# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Inboxes.com Provider
════════════════════════════════════════════════════════════════════════════════
Pure REST API provider. No captcha or session token required.
POST https://inboxes.com/api/v2/inbox -> {inbox: "..."}
GET  https://inboxes.com/api/v2/inbox/{email} -> {msgs: [...]}
GET  https://inboxes.com/api/v2/message/{uid} -> {text, html}
"""

import re
import requests
from typing import Optional, List
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class InboxesProvider(BaseTempMailProvider):
    PROVIDER_NAME = "inboxes"

    def get_domains(self) -> List[str]:
        return ["inboxes.com", "blondmail.com", "getmule.com"]

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Host": "inboxes.com",
            "Origin": "https://inboxes.com",
            "Referer": "https://inboxes.com/",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        }, device="mobile")

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        r = self.session.post("https://inboxes.com/api/v2/inbox", headers=self.headers, timeout=15)
        if r.status_code != 200:
            raise RuntimeError(f"inboxes.com API error: {r.status_code} {r.text[:100]}")
        data = r.json()
        addr = data.get("inbox")
        if not addr:
            raise RuntimeError("inboxes.com returned no email address in response")
        return TempEmail(
            address=addr,
            provider=self.PROVIDER_NAME,
            password=self.random_password(14),
            raw=data
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        address = email.address if isinstance(email, TempEmail) else email
        r = self.session.get(f"https://inboxes.com/api/v2/inbox/{address}", headers=self.headers, timeout=12)
        if r.status_code != 200:
            return []
        
        data = r.json()
        raw_msgs = data.get("msgs", [])
        messages = []

        for m in raw_msgs:
            uid = m.get("uid", "")
            subject = m.get("s", "")
            sender = m.get("f", "")
            preview = m.get("ph", "")
            
            # Fetch message body if uid is available
            body_text = ""
            body_html = ""
            if uid:
                try:
                    r_msg = self.session.get(f"https://inboxes.com/api/v2/message/{uid}", headers=self.headers, timeout=10)
                    if r_msg.status_code == 200:
                        m_data = r_msg.json()
                        body_text = m_data.get("text", "")
                        body_html = m_data.get("html", "")
                except Exception:
                    pass

            messages.append(TempMessage(
                id=uid,
                sender=sender,
                subject=subject,
                preview=preview,
                body_text=body_text,
                body_html=body_html,
                raw=m
            ))

        return messages
