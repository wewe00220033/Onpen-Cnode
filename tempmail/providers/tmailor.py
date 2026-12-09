# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Tmailor Provider — 100% Pure Requests (No Browser Automation)
════════════════════════════════════════════════════════════════════════════════
Production Pure Requests client ported directly from team's reference implementation.
Employs curl_cffi Chrome impersonation, Cloudflare Zaraz handshake, dynamic sk
JWT generation, device rotation, and full message OTP extraction.
"""

import sys
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import json
import base64
import time
import random
import re
from typing import Optional, List, Dict, Any
from core.base import BaseTempMailProvider, TempEmail, TempMessage

try:
    from curl_cffi import requests as cffi
except ImportError:
    import requests as cffi


USER_AGENTS_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
]


def clean_html_text(html_content: str) -> str:
    """Strip script, style, and HTML tags to extract clean text for OTP matching."""
    if not html_content:
        return ""
    text = re.sub(r'<script[^>]*>.*?</script>', '', html_content, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&#160;", " ")
    return re.sub(r'\s+', ' ', text).strip()


def make_dynamic_sk() -> str:
    """Generate dynamic sk JWT token with fresh current timestamp."""
    header = {'alg': 'HS256', 'typ': 'JWT'}
    payload = {
        'e': 'pzkKZT8lM3yiLHH1pSEVqxW2I21hoSMzIac5nyM3LaMnE0tlJKqJoScfAQEOEwEeDySjqyyDI3qiZ0ybpIIKAIM3yaMSFUO2JIOKZUOfIwMnE3N0DHq4nxSUETgOLGR4pT14ARWYJw0=',
        'iat': int(time.time())
    }
    h_b64 = base64.b64encode(json.dumps(header).encode('utf-8')).decode('utf-8').rstrip('=')
    p_b64 = base64.b64encode(json.dumps(payload).encode('utf-8')).decode('utf-8').rstrip('=')
    sig = 'ORmGCvFIRf9z1VW53SspTEtdi9hlpwenOm4i13l9dZ8'
    return f"{h_b64}.{p_b64}.{sig}"


class TmailorProvider(BaseTempMailProvider):
    PROVIDER_NAME = "tmailor"
    SUPPORTS_GMAIL_ALIASES = False
    SUPPORTS_OUTLOOK_ALIASES = False

    def __init__(self, impersonate="chrome124"):
        self.impersonate = impersonate
        self.base_url = "https://tmailor.com"
        self._init_session()

    def _init_session(self):
        """Initial Handshake matching HAR Zaraz Cloudflare protection with randomized Device Headers."""
        self.sk_token = make_dynamic_sk()
        self.session = cffi.Session(impersonate=self.impersonate)
        
        ua = random.choice(USER_AGENTS_POOL)
        chrome_match = re.search(r'Chrome/(\d+)', ua)
        chrome_version = chrome_match.group(1) if chrome_match else "124"
        
        self.headers = {
            "accept": "*/*",
            "accept-encoding": "gzip, deflate, br, zstd",
            "accept-language": "en-US,en;q=0.9,ar;q=0.8",
            "origin": self.base_url,
            "referer": f"{self.base_url}/",
            "sec-ch-ua": f'"Not;A=Brand";v="8", "Chromium";v="{chrome_version}", "Google Chrome";v="{chrome_version}"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "user-agent": ua
        }
        
        # Initial Page Load
        try:
            self.session.get(f"{self.base_url}/", headers=self.headers, timeout=10)
        except Exception:
            pass
        
        # Zaraz Cloudflare Handshake
        try:
            z_payload = {
                "executed": [],
                "t": "Free Temp Mail - Disposable Email for OTPs & Sign-Ups",
                "x": round(random.uniform(0.1, 0.9), 3),
                "w": random.choice([1920, 1536, 1440, 1366]),
                "h": random.choice([1080, 864, 900, 768]),
                "j": random.randint(700, 800),
                "e": random.randint(1200, 1400),
                "l": f"{self.base_url}/",
                "r": "", "k": 24, "n": "UTF-8", "o": -180, "q": []
            }
            z_b64 = base64.b64encode(json.dumps(z_payload).encode('utf-8')).decode('utf-8')
            self.session.get(f"{self.base_url}/sdk/c.js?z={z_b64}", headers=self.headers, timeout=10)
        except Exception:
            pass

    def get_domains(self) -> List[str]:
        return ["beelsil.com", "emailgen.uk", "cdnripple.com", "tmailor.com"]

    def create_email(self, domain: Optional[str] = None, turnstile_token: Optional[str] = None, max_retries: int = 5) -> TempEmail:
        """Create a fresh temporary email account via pure requests (supporting Zaraz & Turnstile)."""
        url = f"{self.base_url}/api/webapp-newemail"
        hdrs = self.headers.copy()
        hdrs["content-type"] = "application/json"

        for attempt in range(1, max_retries + 1):
            self.sk_token = make_dynamic_sk()
            payload = {
                "action": "newemail",
                "curentToken": "",
                "fbToken": None,
                "sk": self.sk_token
            }
            if turnstile_token:
                payload["cf_turnstile_response"] = turnstile_token
                payload["choose_domain"] = "1"

            res = self.session.post(url, json=payload, headers=hdrs, timeout=12)

            if res.status_code == 200:
                data = res.json()
                if data.get("msg") == "ok":
                    addr = data.get("email")
                    token = data.get("accesstoken")
                    ts = data.get("create") or int(time.time())
                    return TempEmail(
                        address=addr,
                        provider=self.PROVIDER_NAME,
                        token=token,
                        meta={"accesstoken": token, "create": ts}
                    )
                elif data.get("msg") in ["errorcaptcha", "block"]:
                    wait_sec = 3 + (attempt * 2)
                    time.sleep(wait_sec)
                    self._init_session()
            elif res.status_code in [403, 429]:
                wait_sec = 3 + (attempt * 2)
                time.sleep(wait_sec)
                self._init_session()

        raise RuntimeError(f"Failed to generate fresh email on Tmailor after {max_retries} attempts.")

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        """Check inbox for messages and fetch full body HTML/Text."""
        addr = email.address if isinstance(email, TempEmail) else email
        accesstoken = (email.token if isinstance(email, TempEmail) else None) or (email.meta.get("accesstoken") if isinstance(email, TempEmail) else None) or ""

        url = f"{self.base_url}/api/webapp-listinbox"
        payload = {
            "action": "listinbox",
            "listToken": {addr: accesstoken},
            "fbToken": None,
            "sk": self.sk_token
        }
        hdrs = self.headers.copy()
        hdrs["content-type"] = "application/json"

        res = self.session.post(url, json=payload, headers=hdrs, timeout=12)
        if res.status_code != 200 or res.json().get("msg") != "ok":
            return []

        inbox_item = res.json().get("data", {}).get(addr, {})
        if not isinstance(inbox_item, dict):
            return []

        raw_msgs = inbox_item.get("data", {})
        msg_dict = {}
        if isinstance(raw_msgs, dict):
            msg_dict = raw_msgs
        elif isinstance(raw_msgs, list):
            msg_dict = {item.get("id"): item for item in raw_msgs if isinstance(item, dict) and "id" in item}

        messages = []
        for msg_id, msg_info in msg_dict.items():
            email_token = msg_info.get("email_id", "") if isinstance(msg_info, dict) else ""
            read_url = f"{self.base_url}/api/webapp-read"
            r_payload = {
                "action": "read",
                "accesstoken": accesstoken,
                "email_code": msg_id,
                "email_token": email_token,
                "body_url": 1,
                "fbToken": None,
                "sk": self.sk_token,
                "curentToken": accesstoken
            }
            r_read = self.session.post(read_url, json=r_payload, headers=hdrs, timeout=12)
            if r_read.status_code == 200 and r_read.json().get("msg") == "ok":
                mail_obj = r_read.json().get("data", {})
                subject = mail_obj.get("subject", "")
                sender_name = mail_obj.get("sender_name", "")
                sender_email = mail_obj.get("sender_email", "")
                sender = f"{sender_name} <{sender_email}>".strip() if sender_name or sender_email else "Unknown Sender"
                
                body = mail_obj.get("html") or mail_obj.get("body") or ""
                body_url = mail_obj.get("url_body") or mail_obj.get("readurl") or mail_obj.get("body_url")
                if body_url and isinstance(body_url, str) and body_url.startswith("http"):
                    try:
                        r_body = self.session.get(body_url, headers=self.headers, timeout=10)
                        if r_body.status_code == 200:
                            body = r_body.text
                    except Exception:
                        pass
                
                clean_body = clean_html_text(body)

                verif_link = None
                link_m = re.search(r'https?://[^\s"\'<>\\]+', f"{clean_body} {subject}")
                if link_m:
                    verif_link = link_m.group(0)

                messages.append(TempMessage(
                    id=str(msg_id),
                    sender=sender,
                    subject=subject,
                    preview=clean_body[:100],
                    body_text=clean_body,
                    body_html=body,
                    verification_link=verif_link,
                    raw=mail_obj
                ))

        return messages


if __name__ == "__main__":
    print("=" * 60)
    print("📧 Tmailor Provider — Pure Requests Verification")
    print("=" * 60)
    p = TmailorProvider()
    email = p.create_email()
    print(f"[+] Fresh Email Created: {email.address}")
    print(f"[+] Token: {email.token[:40]}...")
