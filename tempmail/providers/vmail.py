# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Vmail Provider (vmail.dev) — 100% Pure REST API
════════════════════════════════════════════════════════════════════════════════
Zero-registration, instant On-The-Fly mailboxes on Cloudflare Email Workers.
Supports high deliverability *.vmail.dev and *.wemails.top domains.
Pure HTTP REST API: Zero Turnstile, Zero Cookies, Instant Inbox Polling.
"""

import re
import time
import requests
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class VmailProvider(BaseTempMailProvider):
    PROVIDER_NAME = "vmail"
    DOMAINS = ["vmail.dev", "wemails.top"]
    BASE_URL = "https://vmail.dev"

    def __init__(self):
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": self.BASE_URL,
            "Referer": f"{self.BASE_URL}/",
        })
        self.session.headers.update(self.headers)

    def get_domains(self) -> List[str]:
        """Fetch live supported domains from /config or fallback to static list."""
        try:
            r = self.session.get(f"{self.BASE_URL}/config", timeout=8)
            if r.status_code == 200:
                data = r.json()
                domains = data.get("emailDomain")
                if domains and isinstance(domains, list):
                    return list(domains)
        except Exception:
            pass
        return list(self.DOMAINS)

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        """
        Instant On-The-Fly creation (Zero Network Requests).
        Cloudflare Email Worker catches all incoming emails for any address automatically.
        """
        available = self.get_domains()
        chosen_dom = domain if (domain and domain in available) else available[0]
        name = self.random_username(16)
        address = f"{name}@{chosen_dom}"

        return TempEmail(
            address=address,
            provider=self.PROVIDER_NAME,
            token=name,
            meta={"domain": chosen_dom, "name": name, "provider": self.PROVIDER_NAME}
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """Fetch all messages for the specified email address via POST /api/emails."""
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        url = f"{self.BASE_URL}/api/emails"
        payload = {"address": addr, "limit": 50}

        try:
            r = self.session.post(url, json=payload, timeout=10)
            if r.status_code != 200:
                return []
            data = r.json()
            if not isinstance(data, list):
                return []

            messages: List[TempMessage] = []
            for item in data:
                mid = str(item.get("id", ""))
                subj = item.get("subject", "")
                sender = item.get("messageFrom") or item.get("from", "")
                text = item.get("text", "")
                html = item.get("html", "")

                # Extract verification link if present
                link_m = re.search(r'https?://[^\s"\'<>\\]+', f"{html} {text}")
                verif_link = link_m.group(0) if link_m else None

                messages.append(TempMessage(
                    id=mid,
                    sender=sender,
                    subject=subj,
                    preview=subj,
                    body_text=text,
                    body_html=html,
                    verification_link=verif_link,
                    raw=item
                ))

            return messages
        except Exception:
            return []

    def delete_email(self, email: TempEmail | str) -> bool:
        """Delete all received emails for this address."""
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        url = f"{self.BASE_URL}/api/delete-emails"
        try:
            r = self.session.post(url, json={"address": addr}, timeout=10)
            return r.status_code == 200
        except Exception:
            return False
