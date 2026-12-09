# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Sunls / TMail Provider (mail.sunls.de)
════════════════════════════════════════════════════════════════════════════════
Zero-registration, instant On-The-Fly catch-all mailboxes with real-time Long-Polling.
Supports high deliverability *.isco.eu.org, *.sunix.eu.org, and *.chato.eu.org domains.
Pure HTTP REST API with long-polling push notifications.
"""

import os
import re
import time
import requests
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class SunlsProvider(BaseTempMailProvider):
    PROVIDER_NAME = "sunls"
    DOMAINS = ["isco.eu.org", "sunix.eu.org", "chato.eu.org"]
    BASE_URL = "https://mail.sunls.de"

    def __init__(self, turnstile_cookie: Optional[str] = None):
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Accept": "application/json, text/plain, */*",
            "Origin": self.BASE_URL,
            "Referer": f"{self.BASE_URL}/",
        })
        self.session.headers.update(self.headers)

        # Load turnstile cookie from argument or environment if present
        cookie_val = turnstile_cookie or os.environ.get("SUNLS_TURNSTILE_COOKIE", "")
        if cookie_val:
            self.session.cookies.set("tmail_turnstile", cookie_val, domain="mail.sunls.de")

    def get_domains(self) -> List[str]:
        """Fetch live domains from API or fallback to static list."""
        try:
            r = self.session.get(f"{self.BASE_URL}/api/domain", timeout=8)
            if r.status_code == 200:
                data = r.json()
                if data.get("code") == 0 and data.get("data"):
                    return list(data["data"])
        except Exception:
            pass
        return list(self.DOMAINS)

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        """
        Instant On-The-Fly creation.
        Mailbox exists immediately on client generation thanks to server Catch-All.
        """
        available = self.get_domains()
        chosen_dom = domain if (domain and domain in available) else available[0]
        name = self.random_username(8)
        address = f"{name}@{chosen_dom}"

        return TempEmail(
            address=address,
            provider=self.PROVIDER_NAME,
            token=name,
            meta={"domain": chosen_dom, "name": name, "provider": self.PROVIDER_NAME}
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """Fetch all messages for the specified email address."""
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        url = f"{self.BASE_URL}/api/fetch"
        params = {"to": addr, "limit": 30}

        try:
            r = self.session.get(url, params=params, timeout=12)
            if r.status_code != 200:
                return []
            res = r.json()
            if res.get("code") != 0:
                return []

            messages: List[TempMessage] = []
            for item in res.get("data", []):
                mid = str(item.get("id", ""))
                subj = item.get("subject", "")
                sender = item.get("from", "")

                # Fetch full content for the message
                body_html = ""
                try:
                    r_detail = self.session.get(f"{self.BASE_URL}/api/fetch/{mid}", params={"to": addr}, timeout=8)
                    if r_detail.status_code == 200:
                        body_html = r_detail.json().get("data", {}).get("content", "")
                except Exception:
                    pass

                # Extract verification link if present in html
                link_m = re.search(r'https?://[^\s"\'<>\\]+', body_html)
                verif_link = link_m.group(0) if link_m else None

                messages.append(TempMessage(
                    id=mid,
                    sender=sender,
                    subject=subj,
                    preview=subj,
                    body_text=subj,
                    body_html=body_html,
                    verification_link=verif_link,
                    raw=item
                ))

            return messages
        except Exception:
            return []

    def wait_otp(
        self,
        email: TempEmail | str,
        timeout: int = 60,
        pattern: str = r'\b(\d{4,8})\b',
        poll_interval: float = 3.0,
        seen_ids: Optional[set] = None
    ) -> Optional[str]:
        """
        Optimized Long-Polling OTP extraction.
        Uses /api/fetch/latest for instant real-time push notification from server.
        """
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        latest_url = f"{self.BASE_URL}/api/fetch/latest"
        params = {"to": addr, "id": "0"}
        regex = re.compile(pattern)
        preferred_regex = re.compile(r'\b(\d{6})\b')
        seen = seen_ids if seen_ids is not None else set()

        start = time.time()
        while time.time() - start < timeout:
            try:
                # Long poll: server suspends request until message arrives or 60s timeout
                rem = max(5, int(timeout - (time.time() - start)))
                r = self.session.get(latest_url, params=params, timeout=min(65, rem + 5))
                if r.status_code == 200:
                    res = r.json()
                    item = res.get("data")
                    if item and item.get("id"):
                        mid = str(item["id"])
                        if mid not in seen:
                            seen.add(mid)
                            subj = item.get("subject", "")

                            # Check subject for 6-digit or pattern OTP
                            pm = preferred_regex.search(subj)
                            if pm:
                                return pm.group(1) if pm.groups() else pm.group(0)
                            m = regex.search(subj)
                            if m:
                                return m.group(1) if m.groups() else m.group(0)

                            # If not in subject, fetch body content
                            try:
                                r_detail = self.session.get(f"{self.BASE_URL}/api/fetch/{mid}", params={"to": addr}, timeout=8)
                                if r_detail.status_code == 200:
                                    body = r_detail.json().get("data", {}).get("content", "")
                                    pm2 = preferred_regex.search(body)
                                    if pm2:
                                        return pm2.group(1) if pm2.groups() else pm2.group(0)
                                    m2 = regex.search(body)
                                    if m2:
                                        return m2.group(1) if m2.groups() else m2.group(0)
                            except Exception:
                                pass
            except requests.exceptions.Timeout:
                continue
            except Exception:
                time.sleep(poll_interval)

        # Fallback to base poll if long polling didn't catch it
        return super().wait_otp(
            email,
            timeout=max(5, int(timeout - (time.time() - start))),
            pattern=pattern,
            poll_interval=poll_interval,
            seen_ids=seen
        )
