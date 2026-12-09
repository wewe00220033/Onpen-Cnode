# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 IncognitoMail Provider (incognitomail.co) — 100% Pure REST API
════════════════════════════════════════════════════════════════════════════════
High-speed disposable email platform on Cloudflare & AWS S3 with HMAC signing.
Generates highly realistic human-like aliases on *.promail.ink.
Pure HTTP REST API: Zero Turnstile bypass needed (HMAC signed), Zero Cookies.
Fetches full message details and attachments via pre-signed AWS S3 buckets.
"""

import re
import time
import json
import hmac
import hashlib
import requests
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage
from core.fingerprint import get_dynamic_headers


class IncognitoMailProvider(BaseTempMailProvider):
    PROVIDER_NAME = "incognitomail"
    BASE_URL = "https://api.incognitomail.co"
    DOMAINS = ["promail.ink"]

    # Active Master HMAC-SHA256 Key for signing payloads
    HMAC_KEY = "55d096504b2014ff91917b05645a5111493ca7393d63e0cd56c19bee57a85cef"

    def __init__(self):
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": "https://incognitomail.co",
            "Referer": "https://incognitomail.co/",
        })
        self.session.headers.update(self.headers)
        self.tokens_cache: Dict[str, str] = {}

    def get_domains(self) -> List[str]:
        """Return supported domains."""
        return list(self.DOMAINS)

    def _sign(self, payload: Dict[str, Any]) -> str:
        """Sign JSON payload with HMAC-SHA256."""
        data_str = json.dumps(payload, separators=(',', ':'))
        return hmac.new(self.HMAC_KEY.encode('utf-8'), data_str.encode('utf-8'), hashlib.sha256).hexdigest()

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        """
        Create a new temporary email via POST /inbox/v2/create.
        Server generates a human-like address on promail.ink and an inbox token.
        """
        url = f"{self.BASE_URL}/inbox/v2/create"
        ts = int(time.time() * 1000)
        req_body = {
            "ts": ts,
            "domain": ""
        }
        req_body["key"] = self._sign(req_body)

        try:
            r = self.session.post(url, json=req_body, timeout=10)
            r.raise_for_status()
            data = r.json()
            address = data.get("id")
            token = data.get("token", "")

            if not address:
                raise RuntimeError(f"Unexpected response from incognitomail: {data}")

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
                }
            )
        except Exception as e:
            raise RuntimeError(f"Failed to create email on IncognitoMail: {e}")

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """
        Fetch all messages for the specified email via POST /inbox/v1/list.
        Fetches full message body and links via AWS S3 pre-signed messageURL.
        """
        addr = email.address if isinstance(email, TempEmail) else str(email).strip()
        token = ""
        if isinstance(email, TempEmail) and email.token:
            token = email.token
        elif addr in self.tokens_cache:
            token = self.tokens_cache[addr]

        url = f"{self.BASE_URL}/inbox/v1/list"
        ts = int(time.time() * 1000)
        req_body = {
            "inboxId": addr,
            "inboxToken": token,
            "ts": ts
        }
        req_body["key"] = self._sign(req_body)

        try:
            r = self.session.post(url, json=req_body, timeout=10)
            if r.status_code != 200:
                return []
            data = r.json()
            items = data.get("items", [])
            if not isinstance(items, list):
                return []

            messages: List[TempMessage] = []
            for item in items:
                subj = item.get("subject", "")
                sender_info = item.get("sender", {})
                if isinstance(sender_info, dict):
                    sender = f"{sender_info.get('name', '')} <{sender_info.get('email', '')}>".strip()
                else:
                    sender = str(sender_info)

                date_str = item.get("date", "")
                msg_url = item.get("messageURL", "")
                mid = msg_url.split("/")[-1].split(".")[0] if msg_url else str(ts)

                body_html = ""
                body_text = ""
                if msg_url:
                    try:
                        s3_res = self.session.get(msg_url, timeout=6)
                        if s3_res.status_code == 200:
                            s3_data = s3_res.json()
                            body_html = s3_data.get("html", "")
                            body_text = s3_data.get("text", "")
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
