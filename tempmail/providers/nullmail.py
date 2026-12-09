# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Nullmail Provider (nullmail.cc) — 100% Pure REST API
════════════════════════════════════════════════════════════════════════════════
High-speed, privacy-focused temporary email service hosted on Vercel.
Generates highly realistic human-like email aliases on *.maildock.store.
Pure HTTP REST API: Zero Cloudflare challenges, Zero Cookies, Zero Auth Tokens.
Supports auto-fetch of full email body and extensible inbox expiration.
"""

import re
import time
import requests
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class NullmailProvider(BaseTempMailProvider):
    PROVIDER_NAME = "nullmail"
    DOMAINS = ["maildock.store"]
    BASE_URL = "https://www.nullmail.cc"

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
        """Return list of supported domains."""
        return list(self.DOMAINS)

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        """
        Create a new temporary email address via POST /api/emails.
        Server generates a realistic human-like alias on maildock.store.
        """
        url = f"{self.BASE_URL}/api/emails"
        try:
            r = self.session.post(url, timeout=10)
            r.raise_for_status()
            data = r.json()
            addr = data.get("address")
            if not addr:
                raise RuntimeError(f"Nullmail returned unexpected payload: {data}")

            dom = addr.split("@")[-1] if "@" in addr else self.DOMAINS[0]
            expiry = data.get("expiry", "")

            return TempEmail(
                address=addr,
                provider=self.PROVIDER_NAME,
                token=addr,
                meta={
                    "domain": dom,
                    "expiry": expiry,
                    "provider": self.PROVIDER_NAME
                }
            )
        except Exception as e:
            raise RuntimeError(f"Failed to create email on Nullmail: {e}")

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """
        Fetch all messages for the email address via GET /api/emails/{address}.
        Also automatically fetches the full email body via /api/emails/{address}/body/{id}.
        """
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        url = f"{self.BASE_URL}/api/emails/{addr}"

        try:
            r = self.session.get(url, timeout=10)
            if r.status_code != 200:
                return []
            data = r.json()
            raw_emails = data.get("emails", [])
            if not isinstance(raw_emails, list):
                return []

            messages: List[TempMessage] = []
            for item in raw_emails:
                mid = str(item.get("id", ""))
                subj = item.get("subject", "")
                sender = item.get("sender", "")
                delivered = item.get("delivered", "")

                body_html = ""
                body_text = ""
                try:
                    b_res = self.session.get(f"{self.BASE_URL}/api/emails/{addr}/body/{mid}", timeout=5)
                    if b_res.status_code == 200:
                        body_html = b_res.json().get("body", "")
                        body_text = re.sub(r'<[^>]+>', ' ', body_html).strip()
                except Exception:
                    pass

                # Extract verification link
                verif_link = None
                link_m = re.search(r'https?://[^\s"\'<>\\]+', f"{body_html} {body_text}")
                if link_m:
                    verif_link = link_m.group(0)

                messages.append(TempMessage(
                    id=mid,
                    sender=sender,
                    subject=subj,
                    preview=subj,
                    body_text=body_text,
                    body_html=body_html,
                    verification_link=verif_link,
                    raw=item
                ))

            return messages
        except Exception:
            return []

    def extend_expiry(self, email: TempEmail | str, duration: str = "1h") -> bool:
        """
        Extend the mailbox expiration time.
        Valid durations: '5m', '10m', '15m', '30m', '1h', '2h'.
        """
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        url = f"{self.BASE_URL}/api/emails/{addr}/extend/{duration}"
        try:
            r = self.session.put(url, timeout=8)
            return r.status_code == 200
        except Exception:
            return False
