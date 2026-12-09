# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 TempMail.lol Provider (tempmail.lol) — 100% Pure REST API
════════════════════════════════════════════════════════════════════════════════
High-speed disposable email platform running on Cloudflare & api.tempmail.lol.
Provides instant disposable mailboxes across dynamic rotating domains 
(e.g., *.9n.26ai.art, *.vik.imagesthere.com).

Security & Architecture Characteristics:
- Pure HTTP REST API: Zero WebSockets, Zero DOM scraping.
- Inbox Generation: POST /v2/inbox/create -> returns {"address", "token"}.
  * Note: The free tier enforces a Cloudflare Geo-check blocking direct requests
    from Egypt (EG) with captcha_required: true due to historic abuse.
    Works instantly without captcha when requested via non-EG proxies/VPNs or with
    a TempMail Plus/Ultra API key.
- Inbox Polling & Message Retrieval: GET /v2/inbox?token={token} -> returns full email list.
  * Note: Polling has ZERO Geo-blocking and works freely from any country (including EG).
"""

import os
import re
import requests
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class TempMailLolProvider(BaseTempMailProvider):
    PROVIDER_NAME = "tempmail_lol"
    BASE_URL = "https://api.tempmail.lol/v2"
    DOMAINS = ["9n.26ai.art", "vik.imagesthere.com"]

    def __init__(self, api_key: Optional[str] = None, proxy: Optional[str] = None):
        self.session = requests.Session()
        self.api_key = api_key or os.getenv("TEMPMAIL_API_KEY")
        self.proxy = proxy or os.getenv("TEMPMAIL_PROXY") or os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
        
        if self.proxy:
            self.session.proxies.update({
                "http": self.proxy,
                "https": self.proxy
            })

        self.headers = get_dynamic_headers({
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": "https://tempmail.lol",
            "Referer": "https://tempmail.lol/",
        })
        if self.api_key:
            self.headers["Authorization"] = f"Bearer {self.api_key}"

        self.session.headers.update(self.headers)
        self.tokens_cache: Dict[str, str] = {}

    def get_domains(self) -> List[str]:
        """Return supported known domains."""
        return list(self.DOMAINS)

    def set_proxy(self, proxy_url: str):
        """Configure or change the proxy for subsequent requests."""
        self.proxy = proxy_url
        self.session.proxies.update({
            "http": proxy_url,
            "https": proxy_url
        })

    def create_email(self, domain: Optional[str] = None, proxy: Optional[str] = None) -> TempEmail:
        """
        Create a new temporary email via POST /v2/inbox/create.
        If a proxy is provided, it will be used for this creation request.
        """
        if proxy:
            self.set_proxy(proxy)

        url = f"{self.BASE_URL}/inbox/create"
        req_body: Dict[str, Any] = {
            "domain": domain,
            "captcha": None
        }

        try:
            r = self.session.post(url, json=req_body, timeout=12)
            if r.status_code == 201:
                data = r.json()
                address = data.get("address")
                token = data.get("token", "")

                if not address:
                    raise RuntimeError(f"Unexpected response format from tempmail.lol: {data}")

                self.tokens_cache[address] = token
                dom = address.split("@")[-1] if "@" in address else self.DOMAINS[0]

                return TempEmail(
                    address=address,
                    provider=self.PROVIDER_NAME,
                    token=token,
                    meta={
                        "token": token,
                        "domain": dom,
                        "provider": self.PROVIDER_NAME
                    },
                    raw=data
                )

            elif r.status_code == 403:
                err_data = r.json() if "application/json" in r.headers.get("Content-Type", "") else {}
                err_msg = err_data.get("error", r.text)
                if "EG" in err_msg or err_data.get("captcha_required"):
                    raise PermissionError(
                        f"[TempMail.lol Geo-Block] Server returned 403: {err_msg}. "
                        "The TempMail.lol free tier restricts direct Egyptian IP requests. "
                        "To use TempMail.lol from Egypt, pass a non-EG proxy (e.g. create_email(proxy='http://...')) "
                        "or provide a TempMail Plus API Key (TEMPMAIL_API_KEY)."
                    )
                raise RuntimeError(f"TempMail.lol 403 Forbidden: {err_msg}")
            else:
                r.raise_for_status()
                raise RuntimeError(f"Failed to create email, status: {r.status_code}")

        except Exception as e:
            if isinstance(e, PermissionError):
                raise
            raise RuntimeError(f"Failed to create email on TempMail.lol: {e}")

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """
        Fetch all messages for the specified email via GET /v2/inbox?token={token}.
        Works freely across all networks without Geo-blocking.
        """
        token = ""
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()

        if isinstance(email, TempEmail) and email.token:
            token = email.token
        elif addr in self.tokens_cache:
            token = self.tokens_cache[addr]
        else:
            # If the user passed token directly
            token = addr

        url = f"{self.BASE_URL}/inbox?token={token}"
        try:
            r = self.session.get(url, timeout=10)
            if r.status_code != 200:
                return []

            data = r.json()
            emails = data.get("emails", [])
            if not isinstance(emails, list):
                return []

            messages: List[TempMessage] = []
            for item in emails:
                mid = str(item.get("_id", ""))
                sender = item.get("from", "")
                subj = item.get("subject", "")
                body_text = item.get("body", "")
                body_html = item.get("html", "")
                timestamp = item.get("date", None)
                if timestamp:
                    timestamp = float(timestamp) / 1000.0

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
                    timestamp=timestamp,
                    verification_link=verif_link,
                    raw=item
                ))

            return messages
        except Exception:
            return []
