# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
📬 Mailnesia Provider (mailnesia.com)
════════════════════════════════════════════════════════════════════════════════
Zero-registration, public temporary email service.
Generates an address immediately without signup.
GET https://mailnesia.com/mailbox/{name}
GET https://mailnesia.com/mailbox/{name}/{msg_id}
"""

import re
import requests
from typing import Optional, List
from core.base import BaseTempMailProvider, TempEmail, TempMessage


class MailnesiaProvider(BaseTempMailProvider):
    PROVIDER_NAME = "mailnesia"

    def get_domains(self) -> List[str]:
        return ["mailnesia.com"]

    def __init__(self):
        from core.fingerprint import get_dynamic_headers
        self.session = requests.Session()
        self.headers = get_dynamic_headers({
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })

    def create_email(self, domain: Optional[str] = None) -> TempEmail:
        username = self.random_username(10)
        dom = "mailnesia.com"
        return TempEmail(
            address=f"{username}@{dom}",
            provider=self.PROVIDER_NAME,
            token=username,
            meta={"mailbox": username}
        )

    def get_messages(self, email: TempEmail | str) -> List[TempMessage]:
        if isinstance(email, TempEmail):
            mailbox = email.token or email.address.split("@")[0]
        else:
            mailbox = email.split("@")[0]

        url = f"https://mailnesia.com/mailbox/{mailbox}"
        r = self.session.get(url, headers=self.headers, timeout=12)
        if r.status_code != 200:
            return []

        # Find message IDs
        msg_ids = set(re.findall(rf'/mailbox/{re.escape(mailbox)}/(\d+)', r.text))
        messages = []

        ajax_headers = {
            **self.headers,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": url
        }

        for mid in msg_ids:
            try:
                r_msg = self.session.get(f"{url}/{mid}", params={'noheadernofooter': 'ajax'}, headers=ajax_headers, timeout=10)
                if r_msg.status_code == 200:
                    body = r_msg.text
                    subj_m = re.search(r'<td>Subject:</td><td>(.*?)</td>', body)
                    subj = subj_m.group(1).strip() if subj_m else ""
                    from_m = re.search(r'<td>From:</td><td>(.*?)</td>', body)
                    sender = from_m.group(1).strip() if from_m else ""

                    messages.append(TempMessage(
                        id=str(mid),
                        sender=sender,
                        subject=subj,
                        preview=subj,
                        body_text=body,
                        body_html=body
                    ))
            except Exception:
                pass

        return messages
