# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 OneTimeMail Provider (onetimemail.com.au)
════════════════════════════════════════════════════════════════════════════════
Session-based temporary email provider for onetimemail.com.au.
"""

import re
import requests
from typing import Optional, List
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class OneTimeMailProvider(BaseTempMailProvider):
    PROVIDER_NAME = "onetimemail"

    def get_domains(self) -> List[str]:
        return ["onetimemail.com.au"]

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        self.session = requests.Session()
        self.base_url = "https://onetimemail.com.au"
        self.headers = get_dynamic_headers({
            "Accept": "application/json, text/plain, */*",
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/",
        })

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        # Fetch initial page to establish cookies
        r = self.session.get(self.base_url, headers=self.headers, timeout=15)
        # Attempt to get email from mailbox endpoint or generate one
        username = self.random_username(10)
        dom = domain or "onetimemail.com.au"
        addr = f"{username}@{dom}"

        return TempEmail(
            address=addr,
            provider=self.PROVIDER_NAME,
            token=username,
            cookies=dict(self.session.cookies)
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        addr = email.address if isinstance(email, TempEmail) else email
        try:
            r = self.session.get(f"{self.base_url}/api/messages/{addr}", headers=self.headers, timeout=10)
            if r.status_code == 200:
                raw_msgs = r.json() if isinstance(r.json(), list) else []
                messages = []
                for m in raw_msgs:
                    messages.append(TempMessage(
                        id=str(m.get("id", "")),
                        sender=m.get("from", ""),
                        subject=m.get("subject", ""),
                        body_text=m.get("body", ""),
                        body_html=m.get("html", ""),
                        raw=m
                    ))
                return messages
        except Exception:
            pass
        return []
