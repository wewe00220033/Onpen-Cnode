# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 TempNet Provider (temporary-mail.net - Gmail & Googlemail Aliases)
════════════════════════════════════════════════════════════════════════════════
Pure Python client for temporary-mail.net.
Generates genuine +Gmail and Googlemail addresses.
"""

import re
import time
from typing import Optional, List
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class TempNetProvider(BaseTempMailProvider):
    PROVIDER_NAME = "tempnet"
    SUPPORTS_GMAIL_ALIASES = True

    def get_domains(self) -> List[str]:
        return ["gmail.com", "googlemail.com"]

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        try:
            import cloudscraper
            self.session = cloudscraper.create_scraper(
                browser={"browser": "chrome", "platform": "windows", "mobile": False}
            )
        except ImportError:
            try:
                from curl_cffi import requests as cffi
                self.session = cffi.Session(impersonate="chrome124")
            except ImportError:
                import requests
                self.session = requests.Session()

        self.base_url = "https://www.temporary-mail.net"
        self.headers = get_dynamic_headers({
            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        self.post_headers = get_dynamic_headers({
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
            "origin": self.base_url,
            "referer": f"{self.base_url}/",
        })

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        # 1. Visit homepage
        try:
            self.session.get(f"{self.base_url}/", timeout=15)
        except Exception:
            pass

        # 2. Get mailbox candidate (type 1 = Dot-Gmail, 3 = Dot-Googlemail) - exclude type 2 (plus +)
        email_addr = ""
        activate_token = ""
        for _ in range(12):
            try:
                r = self.session.post(
                    f"{self.base_url}/get-mailbox",
                    json={"types": ["1", "3"]},
                    headers=self.post_headers,
                    timeout=12
                )
                if r.status_code == 200:
                    d = r.json()
                    cand_email = d.get("email", "")
                    cand_token = d.get("activate_token", "")
                    if cand_email and cand_token and "+" not in cand_email:
                        email_addr = cand_email
                        activate_token = cand_token
                        break
            except Exception:
                pass
            time.sleep(0.3)

        if not email_addr or not activate_token:
            raise RuntimeError("tempnet: failed to acquire mailbox from get-mailbox")

        # 3. Activate email
        act_payload = {"email": email_addr, "source": "homepage", "activate_token": activate_token}
        r3 = self.session.post(
            f"{self.base_url}/activate-email",
            json=act_payload,
            headers=self.post_headers,
            timeout=12
        )
        if r3.status_code != 200:
            raise RuntimeError(f"tempnet: activation failed HTTP {r3.status_code}")

        # 4. Extract data-code from homepage
        time.sleep(1.0)
        r4 = self.session.get(f"{self.base_url}/", timeout=15)
        m_code = re.search(r'data-code=["\']([a-zA-Z0-9]{32,})["\']', r4.text)
        code = m_code.group(1) if m_code else ""
        if not code:
            m_code2 = re.search(r'id=["\']active-mail["\'][^>]*data-code=["\']([^"\']+)["\']', r4.text)
            code = m_code2.group(1) if m_code2 else ""

        cookies = dict(self.session.cookies) if hasattr(self.session, "cookies") else {}

        return TempEmail(
            address=email_addr,
            provider=self.PROVIDER_NAME,
            token=code,
            code=code,
            cookies=cookies,
            meta={"activate_token": activate_token}
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        address = email.address if isinstance(email, TempEmail) else email
        code = email.code if isinstance(email, TempEmail) else ""
        if not code:
            return []

        payload = {"email": address, "code": code}
        r = self.session.post(
            f"{self.base_url}/get-emails?lang=",
            json=payload,
            headers=self.post_headers,
            timeout=12
        )
        if r.status_code != 200:
            return []

        try:
            data = r.json()
        except Exception:
            return []

        raw_msgs = []
        if isinstance(data, list):
            raw_msgs = data
        elif isinstance(data, dict):
            for k in ("emails", "messages", "data"):
                val = data.get(k)
                if isinstance(val, list):
                    raw_msgs = val
                    break
            if not raw_msgs:
                res = data.get("result")
                if isinstance(res, list):
                    raw_msgs = res
                elif isinstance(res, dict):
                    for k in ("emails", "messages", "data"):
                        val = res.get(k)
                        if isinstance(val, list):
                            raw_msgs = val
                            break

        messages = []
        for m in raw_msgs:
            if not isinstance(m, dict):
                continue
            subject = m.get("subject", "") or m.get("Subject", "")
            sender = m.get("from", "") or m.get("from_name", "")
            cid = m.get("Code") or m.get("content_id") or m.get("id") or m.get("code") or ""
            
            body_text = ""
            body_html = ""
            if cid:
                try:
                    r_c = self.session.get(
                        f"{self.base_url}/mail/gmail-content/{cid}",
                        headers=self.headers,
                        timeout=10
                    )
                    if r_c.status_code == 200:
                        res = r_c.json().get("result", {})
                        body_html = res.get("content", "") or res.get("body", "")
                        body_text = body_html
                except Exception:
                    pass

            messages.append(TempMessage(
                id=str(cid or subject),
                sender=sender,
                subject=subject,
                preview=subject,
                body_text=body_text,
                body_html=body_html,
                raw=m
            ))

        return messages
