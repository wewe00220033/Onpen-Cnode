# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════════════
🚀 TempMail Master Hub — One-Line Integration for Registration Scripts
════════════════════════════════════════════════════════════════════════════════
Enables external automation scripts (Genspark, Syntx, Grok, etc.) to provision
temporary emails and extract OTPs in just 1 to 2 lines of code.

Example 1 (Ultra Short):
    >>> from tempmail import TempMail
    >>> email = TempMail.create("inboxes") # or "do22", "emailnator", "tempnet", "smailpro", "tempmailclub", "mailtm", "mix"
    >>> print(email.address)
    >>> otp = TempMail.wait_otp(email, timeout=60)
    >>> print("OTP:", otp)

Example 2 (Direct Provider):
    >>> from tempmail import get_provider
    >>> prov = get_provider("emailnator")
    >>> email = prov.create_email()
    >>> otp = prov.wait_otp(email, timeout=45)
"""

import sys
import os
import random
from typing import Optional, List, Dict, Type, Any, Callable

# Reconfigure stdout for Windows console UTF-8 support
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Add project root to sys.path
_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if _CURRENT_DIR not in sys.path:
    sys.path.insert(0, _CURRENT_DIR)

from core.base import BaseTempMailProvider, TempEmail, TempMessage
from providers import PROVIDERS_REGISTRY


def get_provider(name: str = "inboxes", **kwargs) -> BaseTempMailProvider:
    """Instantiate and return a provider by name."""
    low = name.lower().strip()
    cls: Optional[Type[BaseTempMailProvider]] = PROVIDERS_REGISTRY.get(low)
    if not cls:
        available = ", ".join(PROVIDERS_REGISTRY.keys())
        raise ValueError(f"Unknown provider '{name}'. Available: {available}")
    return cls(**kwargs)


class TempMail:
    """
    Unified High-Level Interface for all Temporary Email Services.
    """

    @classmethod
    def list_providers(cls) -> List[str]:
        """Return list of dynamically discovered provider names."""
        return list(PROVIDERS_REGISTRY.keys())

    @classmethod
    def get_provider_domains(cls, provider: str) -> List[str]:
        """Return domains supported by a specific provider."""
        prov = get_provider(provider)
        return prov.get_domains()

    @classmethod
    def get_all_domains(cls) -> Dict[str, Any]:
        """
        Aggregate and return all available domains across all discovered providers.
        """
        providers_domains: Dict[str, List[str]] = {}
        all_unique = set()

        for prov_name, prov_cls in PROVIDERS_REGISTRY.items():
            try:
                inst = prov_cls()
                doms = inst.get_domains()
                if doms:
                    providers_domains[prov_name] = doms
                    all_unique.update(doms)
            except Exception:
                pass

        return {
            "total_unique_domains": len(all_unique),
            "unique_domains": sorted(list(all_unique)),
            "providers_domains": providers_domains
        }

    @classmethod
    def create(cls, provider: str = "mix", domain: Optional[str] = None, **kwargs) -> TempEmail:
        """
        Create a new temporary email address with Adaptive Dynamic Failover.
        - If provider is specified (and not 'mix'/'auto'/'random'), tries that provider first.
        - If domain is specified (e.g. 'gmail.com', 'outlook.com', or any custom domain),
          identifies ALL providers that support this domain, shuffles them, and tries sequentially.
        - If any provider fails, automatically falls back to the next candidate without crashing.
        """
        prov_req = provider.lower().strip() if provider else "mix"

        # 1. Resolve candidates
        candidates = []
        if prov_req not in ("mix", "auto", "random"):
            # Check if prov_req is an alias tag like gmail or outlook
            if prov_req in ("gmail", "googlemail"):
                domain = domain or "gmail.com"
            elif prov_req in ("outlook", "hotmail"):
                domain = domain or "outlook.com"
            elif prov_req in PROVIDERS_REGISTRY:
                candidates.append(prov_req)

        if not candidates:
            # Match by domain across all registered providers
            if domain:
                for name, p_cls in PROVIDERS_REGISTRY.items():
                    try:
                        inst = p_cls()
                        if inst.supports_domain(domain):
                            candidates.append(name)
                    except Exception:
                        pass
                if not candidates:
                    # Fallback: if no provider strictly claims domain, allow all providers as fallback
                    candidates = list(PROVIDERS_REGISTRY.keys())
            else:
                candidates = list(PROVIDERS_REGISTRY.keys())

        # 2. Shuffle candidates for fair load-balancing and anti-bias
        random.shuffle(candidates)

        # Prioritize zero-captcha Gmail providers (emailnator, tempnet, do22) when requesting Gmail
        if domain and any(k in domain.lower() for k in ["gmail", "googlemail"]):
            candidates.sort(key=lambda c: 0 if c in ("emailnator", "tempnet", "do22") else 1)

        # 3. Adaptive Failover Loop
        failures = []
        for cand_name in candidates:
            try:
                inst = get_provider(cand_name, **kwargs)
                email = inst.create_email(domain=domain)
                if email and email.address:
                    return email
                failures.append(f"{cand_name}: returned empty email address")
            except Exception as e:
                failures.append(f"{cand_name}: {str(e)}")
                continue

        raise RuntimeError(
            f"Failed to create temporary email across all {len(candidates)} candidate providers "
            f"(domain={domain}, provider={provider}). Details: {'; '.join(failures)}"
        )

    @classmethod
    def get_messages(cls, email: TempEmail | str, provider: Optional[str] = None) -> List[TempMessage]:
        """Fetch all messages for an email."""
        prov_name = email.provider if isinstance(email, TempEmail) else (provider or "inboxes")
        prov_instance = get_provider(prov_name)
        return prov_instance.get_messages(email)

    @classmethod
    def wait_otp(
        cls,
        email: TempEmail | str,
        timeout: int = 60,
        pattern: str = r'\b(\d{6})\b',
        provider: Optional[str] = None,
        poll_interval: float = 3.0
    ) -> Optional[str]:
        """
        Wait for an OTP code matching pattern.
        """
        prov_name = email.provider if isinstance(email, TempEmail) else (provider or "inboxes")
        prov_instance = get_provider(prov_name)
        return prov_instance.wait_otp(
            email=email,
            timeout=timeout,
            pattern=pattern,
            poll_interval=poll_interval
        )

    @classmethod
    def wait_link(
        cls,
        email: TempEmail | str,
        timeout: int = 60,
        filter_domain: Optional[str] = None,
        provider: Optional[str] = None
    ) -> Optional[str]:
        """Wait for an activation or verification link."""
        prov_name = email.provider if isinstance(email, TempEmail) else (provider or "inboxes")
        prov_instance = get_provider(prov_name)
        return prov_instance.wait_verification_link(email=email, timeout=timeout, filter_domain=filter_domain)

    @classmethod
    def wait_message(
        cls,
        email: TempEmail | str,
        timeout: int = 60,
        sender_filter: Optional[str] = None,
        subject_filter: Optional[str] = None,
        handler: Optional[Callable[[TempMessage], Any]] = None,
        provider: Optional[str] = None,
        poll_interval: float = 3.0
    ) -> Optional[Any]:
        """
        Wait for a new message and return the full TempMessage object,
        or the custom result from handler(msg).
        Gives external caller 100% control over message processing.
        """
        prov_name = email.provider if isinstance(email, TempEmail) else (provider or "inboxes")
        prov_instance = get_provider(prov_name)
        return prov_instance.wait_message(
            email=email,
            timeout=timeout,
            sender_filter=sender_filter,
            subject_filter=subject_filter,
            handler=handler,
            poll_interval=poll_interval
        )

    @classmethod
    def wait_between(
        cls,
        email: TempEmail | str,
        before: str,
        after: str = "",
        timeout: int = 60,
        provider: Optional[str] = None,
        poll_interval: float = 3.0
    ) -> Optional[str]:
        """
        Wait for a message and extract whatever text exists between `before` and `after`.
        Works seamlessly for links, OTPs, tokens, or custom credentials.
        """
        prov_name = email.provider if isinstance(email, TempEmail) else (provider or "inboxes")
        prov_instance = get_provider(prov_name)
        return prov_instance.wait_between(
            email=email,
            before=before,
            after=after,
            timeout=timeout,
            poll_interval=poll_interval
        )

    @classmethod
    def delete_email(cls, email: TempEmail | str, provider: Optional[str] = None, **kwargs) -> bool:
        """Delete or dispose a temporary email address via its provider."""
        prov_name = email.provider if isinstance(email, TempEmail) else (provider or "inboxes")
        prov_instance = get_provider(prov_name, **kwargs)
        return bool(prov_instance.delete_email(email))

    @classmethod
    def purge_old_emails(cls, provider: str = "tempmailclub", **kwargs) -> int:
        """Delete leftover mailboxes from a provider's persisted token/DB list when supported."""
        prov_instance = get_provider(provider, **kwargs)
        cleaner = getattr(prov_instance, "clear_old_emails", None)
        if callable(cleaner):
            res = cleaner()
            return int(res) if isinstance(res, int) else (1 if res else 0)
        return 0


# ── Standalone CLI Runner ──────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="TempMail Hub CLI")
    parser.add_argument("--provider", default="inboxes", help="Provider name or 'mix' or 'gmail'")
    parser.add_argument("--wait-otp", action="store_true", help="Wait for OTP after creating email")
    parser.add_argument("--timeout", type=int, default=60, help="Timeout in seconds for OTP")
    parser.add_argument("--purge-old", action="store_true", help="Clear old persisted mailboxes for --provider")
    args = parser.parse_args()

    if args.purge_old:
        purged = TempMail.purge_old_emails(args.provider)
        print(f"[🗑️] Purged {purged} old mailbox(es) from provider '{args.provider}'.")
        raise SystemExit(0)

    print(f"[*] Creating email via provider: {args.provider}...")
    acc = TempMail.create(args.provider)
    print(f"[✅] Created: {acc.address} (Provider: {acc.provider})")

    if args.wait_otp:
        print(f"[*] Waiting for OTP (timeout={args.timeout}s)...")
        code = TempMail.wait_otp(acc, timeout=args.timeout)
        if code:
            print(f"[🎉] OTP Received: {code}")
        else:
            print("[❌] Timeout waiting for OTP.")
