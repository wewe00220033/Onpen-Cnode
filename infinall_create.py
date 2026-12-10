#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Infinall AI (app.infinall.ai) — 100% Pure HTTP Account Provisioner
Token-First Persistence (B2 Guard): persists newly rotated single-use tokens BEFORE
fetching non-critical profile/credits metadata so transient network errors never lose accounts.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from infinall_chat import InfinallClient  # noqa: E402
from infinall_runtime import (  # noqa: E402
    InfinallError,
    RateLimitError,
    TransientUpstreamError,
    WafOrCaptchaBlockError,
    auth_refresh,
    check_waf_or_captcha,
    decode_jwt_payload,
    format_cairo_epoch,
    make_app_headers,
    mask_token,
    new_session,
    now_cairo_str,
    parse_retry_after,
)


def _load_tempmail(client: InfinallClient):
    tempmail_dir = client.cfg_mgr.get().resolve_path("tempmail_dir")
    if str(tempmail_dir) not in sys.path:
        sys.path.insert(0, str(tempmail_dir))
    from tempmail import TempMail  # type: ignore
    return TempMail


def _cleanup_temp_mailbox(TempMail_cls: Any, mailbox: Any, prov_name: str, max_attempts: int = 2) -> bool:
    """Best-effort delete of a temporary mailbox after signup/failure; never discards saved accounts."""
    addr = str(getattr(mailbox, "address", mailbox) or "").strip()
    del_fn = getattr(TempMail_cls, "delete_email", None)
    last_err: Optional[Exception] = None

    for attempt in range(max(1, max_attempts)):
        try:
            if callable(del_fn):
                ok = bool(del_fn(mailbox))
            else:
                from tempmail import get_provider  # type: ignore
                ok = bool(get_provider(prov_name).delete_email(mailbox))
            if ok:
                print(f"[🗑️] Removed temp mailbox: {addr} ({prov_name})")
                return True
        except Exception as exc:
            last_err = exc
        if attempt + 1 < max_attempts:
            time.sleep(0.25)

    detail = f": {last_err}" if last_err else ""
    print(f"[!] Temp mailbox cleanup did not confirm removal for {addr} ({prov_name}){detail}")
    return False


def purge_old_temp_mailboxes(client: InfinallClient, provider: str = "auto") -> Dict[str, int]:
    """Purge leftover persisted mailboxes (e.g. TempMailClub MAPI DB) without touching local Infinall accounts."""
    cfg = client.cfg_mgr.get()
    TempMail = _load_tempmail(client)
    purge_fn = getattr(TempMail, "purge_old_emails", None)
    if not callable(purge_fn):
        return {}

    providers = list(cfg.raw["paths"]["tempmail_providers"])
    candidates = [provider.lower().strip()] if provider and provider != "auto" else providers
    results: Dict[str, int] = {}
    for prov in candidates:
        if prov == "smailpro":
            continue
        try:
            count = int(purge_fn(prov) or 0)
            results[prov] = count
            if count > 0:
                print(f"[🗑️] Purged {count} leftover mailbox(es) from '{prov}'.")
        except Exception as exc:
            print(f"[!] Leftover purge skipped for '{prov}': {exc}")
    return results


def build_account_record(
    client: InfinallClient,
    email: str,
    device_id: str,
    access_token: str,
    refresh_token: str,
    source: str,
    referred_by: Optional[str] = None,
) -> Dict[str, Any]:
    cfg = client.cfg_mgr.get()
    tz = cfg.tz
    claims = decode_jwt_payload(access_token)
    exp = int(claims.get("exp") or 0)

    me = client.get_user_me(access_token)
    bal = client.get_credits_balance(access_token)
    ref_info = client.get_referral(access_token)
    client.set_timezone(access_token, tz)
    try:
        iso_res = client.engine.sync_account_isolation(
            cfg,
            {"email": str(me.get("email") or email), "device_id": device_id, "access_token": access_token},
            force=True,
        )
    except Exception:
        iso_res = {}

    now_str = now_cairo_str(tz)
    return {
        "id": str(me.get("id") or claims.get("sub") or ""),
        "email": str(me.get("email") or email),
        "username": str(me.get("username") or (email.split("@")[0] if "@" in email else "user")),
        "device_id": device_id,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": exp,
        "expires_at_cairo": format_cairo_epoch(exp, tz),
        "plan": str(me.get("plan") or claims.get("plan") or "free"),
        "free_credits": int(bal.get("free_credits") or 0),
        "pro_credits": int(bal.get("pro_credits") or 0),
        "total_credits": int(bal.get("total") or 0),
        "referral_code": str(ref_info.get("code") or ""),
        "rewarded_count": int(ref_info.get("rewarded_count") or 0),
        "credits_earned": int(ref_info.get("credits_earned") or 0),
        "referred_by": referred_by or "",
        "active": True,
        "status": "active",
        "source": source,
        "server_isolated": (
            {"memory_enabled": bool(iso_res["memory_enabled"]), "auto_skills": bool(iso_res["auto_skills"])}
            if iso_res.get("ok")
            else None
        ),
        "created_at": now_str,
        "updated_at": now_str,
    }


def _persist_tokens_first_then_merge_meta(
    client: InfinallClient,
    *,
    email: str,
    device_id: str,
    access_token: str,
    refresh_token: str,
    source: str,
    referred_by: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Token-First Guard (B2 + M1/M2): atomically persist/update active credentials under FileLock
    WITHOUT clobbering existing fields (created_at, last_used_at, referral stats) AND using unique
    per-account fallback identity (never colliding shared 'pending@local'), then enrich metadata safely.
    """
    import hashlib

    cfg = client.cfg_mgr.get()
    tz = cfg.tz
    claims = decode_jwt_payload(access_token)
    exp = int(claims.get("exp") or 0)
    sub = str(claims.get("sub") or "").strip()
    token_fp = hashlib.sha256(refresh_token.encode("utf-8", errors="ignore")).hexdigest()[:12]
    fallback_email = f"sub_{sub}@pending.local" if sub else f"tok_{token_fp}@pending.local"
    eff_email = str(email or claims.get("email") or fallback_email).strip()
    eff_em_low = eff_email.lower()
    now_str = now_cairo_str(tz)

    def _upsert_minimal(accounts: List[Dict[str, Any]]) -> Dict[str, Any]:
        existing = None
        for a in accounts:
            a_em = str(a.get("email") or "").strip().lower()
            a_sub = str(a.get("id") or "").strip()
            if (eff_em_low and a_em == eff_em_low) or (sub and a_sub == sub):
                existing = a
                break
        if existing is not None:
            existing["device_id"] = device_id
            existing["access_token"] = access_token
            existing["refresh_token"] = refresh_token
            existing["expires_at"] = exp
            existing["expires_at_cairo"] = format_cairo_epoch(exp, tz)
            existing["active"] = True
            existing["status"] = "active"
            existing["source"] = source
            existing["updated_at"] = now_str
            return dict(existing)

        rec: Dict[str, Any] = {
            "id": sub,
            "email": eff_email,
            "username": eff_email.split("@")[0],
            "device_id": device_id,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": exp,
            "expires_at_cairo": format_cairo_epoch(exp, tz),
            "plan": str(claims.get("plan") or "free"),
            "free_credits": 0,
            "pro_credits": 0,
            "total_credits": 0,
            "referral_code": "",
            "rewarded_count": 0,
            "credits_earned": 0,
            "referred_by": referred_by or "",
            "active": True,
            "status": "active",
            "source": source,
            "created_at": now_str,
            "updated_at": now_str,
        }
        accounts.append(rec)
        return dict(rec)

    minimal = client.store.mutate(_upsert_minimal)

    try:
        full_meta = build_account_record(
            client=client,
            email=eff_email,
            device_id=device_id,
            access_token=access_token,
            refresh_token=refresh_token,
            source=source,
            referred_by=referred_by,
        )
        real_em = str(full_meta.get("email") or eff_email).strip().lower()
        real_sub = str(full_meta.get("id") or sub).strip()
        merge_keys = (
            "id", "email", "username", "plan", "free_credits", "pro_credits",
            "total_credits", "referral_code", "rewarded_count", "credits_earned", "server_isolated",
        )

        def _merge(accounts: List[Dict[str, Any]]) -> Dict[str, Any]:
            # Match by eff_em_low, real_em, or sub while strictly NEVER touching access/refresh_token or last_used_at
            target = next(
                (
                    a for a in accounts
                    if str(a.get("email") or "").strip().lower() in (eff_em_low, real_em)
                    or (real_sub and str(a.get("id") or "").strip() == real_sub)
                ),
                None,
            )
            if target is None:
                return dict(full_meta)
            for k in merge_keys:
                if k in full_meta:
                    target[k] = full_meta[k]
            target["updated_at"] = now_cairo_str(tz)
            seen = False
            deduped = []
            for a in accounts:
                em_a = str(a.get("email") or "").strip().lower()
                if em_a == real_em or (real_sub and str(a.get("id") or "").strip() == real_sub):
                    if not seen:
                        deduped.append(target)
                        seen = True
                else:
                    deduped.append(a)
            accounts[:] = deduped
            return dict(target)

        return client.store.mutate(_merge)
    except Exception as exc:
        print(f"[!] Tokens saved safely; metadata enrichment deferred ({exc})")
        return minimal


def _pick_auto_referral(client: InfinallClient) -> Optional[str]:
    max_refs = int(client.cfg_mgr.get().retry["max_referrals_per_account"])
    for acc in client.load_accounts():
        if acc.get("active") is False:
            continue
        code = str(acc.get("referral_code") or "").strip()
        if code and int(acc.get("rewarded_count") or 0) < max_refs:
            return code
    return None


def _check_auth_step_response(resp: Any, endpoint_path: str) -> None:
    check_waf_or_captcha(resp, f"POST {endpoint_path}")
    if resp.status_code == 429:
        raise RateLimitError(f"Auth rate limit on {endpoint_path}")
    if resp.status_code in (403, 502, 503, 504):
        raise TransientUpstreamError(f"{endpoint_path} upstream unavailable ({resp.status_code})")
    if resp.status_code != 200:
        raise InfinallError(f"{endpoint_path} failed ({resp.status_code}): {resp.text[:200]}")


def register_one_account(
    client: InfinallClient,
    provider: str = "auto",
    referral_code: Optional[str] = None,
    otp_timeout: Optional[int] = None,
) -> Dict[str, Any]:
    cfg = client.cfg_mgr.get()
    eff_timeout = int(otp_timeout if otp_timeout is not None else cfg.retry["otp_timeout_sec"])
    if provider.lower().strip() == "smailpro":
        raise InfinallError("smailpro is forbidden because it depends on seleniumbase (Pure HTTP only).")
    if referral_code == "auto":
        referral_code = _pick_auto_referral(client)

    TempMail = _load_tempmail(client)
    providers = list(cfg.raw["paths"]["tempmail_providers"])
    candidates = [provider.lower().strip()] if provider and provider != "auto" else providers
    app_base = str(cfg.endpoints["app_base"]).rstrip("/")
    meta_tmo = float(cfg.timeouts["meta_sec"])
    last_err: Optional[Exception] = None

    for prov in candidates:
        if prov == "smailpro":
            continue
        mailbox = None
        try:
            print(f"[*] Provisioning mailbox via '{prov}'...")
            mailbox = TempMail.create(prov)
            email_addr = str(mailbox.address).strip()
            print(f"[+] Temp email ready: {email_addr}")

            sess = new_session(cfg)
            dev_id = str(uuid.uuid4())
            referer = f"{app_base}/?ref={referral_code}&login=true" if referral_code else f"{app_base}/login"
            hdrs = make_app_headers(cfg, device_id=dev_id, referer=referer, content_type="application/json")

            r_methods = sess.post(cfg.endpoint_url("auth_methods", "app_base"), headers=hdrs, json={"email": email_addr}, timeout=meta_tmo)
            _check_auth_step_response(r_methods, "/auth/methods")

            if (r_methods.json().get("data") or {}).get("exists"):
                continue

            r_ident = sess.post(cfg.endpoint_url("auth_identify", "app_base"), headers=hdrs, json={"email": email_addr}, timeout=meta_tmo)
            _check_auth_step_response(r_ident, "/auth/identify")

            session_id = str((r_ident.json().get("data") or {}).get("sessionId") or "")
            if not session_id:
                raise InfinallError("Missing sessionId in /auth/identify")

            otp = TempMail.wait_otp(mailbox, timeout=eff_timeout, pattern=r"\b(\d{6})\b")
            if not otp:
                last_err = InfinallError(f"OTP timeout for {email_addr} via {prov}")
                continue

            verify_body: Dict[str, Any] = {"sessionId": session_id, "code": str(otp)}
            if referral_code:
                verify_body["referralCode"] = referral_code

            r_ver = sess.post(cfg.endpoint_url("auth_verify", "app_base"), headers=hdrs, json=verify_body, timeout=meta_tmo)
            check_waf_or_captcha(r_ver, "POST /auth/verify")
            if r_ver.status_code == 429:
                wait_v = parse_retry_after(r_ver, 15, min_sec=5)
                if wait_v <= 20:
                    print(f"[!] Auth rate limit on /auth/verify ({wait_v}s) — waiting once before retry...")
                    time.sleep(float(wait_v) + 0.5)
                    r_ver = sess.post(cfg.endpoint_url("auth_verify", "app_base"), headers=hdrs, json=verify_body, timeout=meta_tmo)
                    check_waf_or_captcha(r_ver, "POST /auth/verify")
            if r_ver.status_code == 429:
                wait_v2 = parse_retry_after(r_ver, 65, min_sec=15)
                raise RateLimitError(
                    f"Auth rate limit on /auth/verify ({wait_v2}s). Wait ~60s and retry or use --add-token / --import-har.",
                    retry_after_sec=wait_v2,
                )
            if r_ver.status_code != 200:
                raise InfinallError(f"/auth/verify failed ({r_ver.status_code}): {r_ver.text[:220]}")

            v_data = r_ver.json().get("data") or {}
            acc_tok = str(v_data.get("accessToken") or "").strip()
            ref_tok = str(sess.cookies.get("refresh_token") or "").strip()
            if not acc_tok or not ref_tok:
                raise InfinallError("Missing tokens after /auth/verify")

            rec = _persist_tokens_first_then_merge_meta(
                client,
                email=email_addr,
                device_id=dev_id,
                access_token=acc_tok,
                refresh_token=ref_tok,
                source=f"pure_http:{prov}",
                referred_by=referral_code,
            )
            print(f"[✅] Saved account: {rec['email']} | credits={rec['total_credits']} | exp={rec['expires_at_cairo']}")
            return rec
        except (WafOrCaptchaBlockError, RateLimitError, TransientUpstreamError):
            raise
        except Exception as exc:
            print(f"[!] Provider '{prov}' failed: {exc}")
            last_err = exc
            continue
        finally:
            if mailbox is not None:
                _cleanup_temp_mailbox(TempMail, mailbox, prov)

    raise InfinallError(f"Failed to register account across providers {candidates}: {last_err}")


def import_from_har(client: InfinallClient, har_path: Path) -> int:
    if not har_path.is_file():
        raise InfinallError(f"HAR file not found: {har_path}")
    cfg = client.cfg_mgr.get()
    data = json.loads(har_path.read_text(encoding="utf-8", errors="replace"))
    candidates: Dict[str, Dict[str, str]] = {}

    for entry in data.get("log", {}).get("entries", []):
        req = entry.get("request", {})
        resp = entry.get("response", {})
        url = req.get("url", "")
        if "/api/v1/auth/refresh" in url or "/api/v1/auth/verify" in url:
            dev = ""
            for h in req.get("headers", []):
                if h.get("name", "").lower() == "x-device-id":
                    dev = h.get("value", "")
            for h in resp.get("headers", []):
                if h.get("name", "").lower() == "set-cookie" and "refresh_token=" in h.get("value", ""):
                    rt = h["value"].split("refresh_token=", 1)[1].split(";", 1)[0].strip()
                    claims = decode_jwt_payload(rt)
                    sub = str(claims.get("sub") or rt[:16])
                    candidates[sub] = {"refresh_token": rt, "device_id": dev}

    active_subs = {
        str(a.get("id") or "").strip()
        for a in client.load_accounts()
        if a.get("active") is not False and a.get("id")
    }
    imported = 0
    for sub, info in candidates.items():
        if sub in active_subs:
            print(f"[!] Skipped sub={sub}: already active in pool (protects single-use token chain).")
            continue
        try:
            ref = auth_refresh(cfg, info["refresh_token"], device_id=info["device_id"] or None)
        except Exception as exc:
            print(f"[!] HAR token for sub={sub} skipped ({exc})")
            continue
        rec = _persist_tokens_first_then_merge_meta(
            client,
            email="",
            device_id=ref["device_id"],
            access_token=ref["access_token"],
            refresh_token=ref["refresh_token"],
            source=f"har:{har_path.name}",
        )
        print(f"[✅] Imported from HAR: {rec['email']} | credits={rec['total_credits']}")
        imported += 1
    return imported


def add_manual_token(client: InfinallClient, refresh_token: str, email_hint: str = "") -> Dict[str, Any]:
    cfg = client.cfg_mgr.get()
    ref = auth_refresh(cfg, refresh_token)
    rec = _persist_tokens_first_then_merge_meta(
        client,
        email=email_hint,
        device_id=ref["device_id"],
        access_token=ref["access_token"],
        refresh_token=ref["refresh_token"],
        source="manual_token",
    )
    print(f"[✅] Added account: {rec['email']} | credits={rec['total_credits']}")
    return rec


def print_status(client: InfinallClient) -> None:
    accounts = client.load_accounts()
    print(f"== Infinall Pool Status ({len(accounts)} accounts in {client.accounts_file.name}) ==")
    for i, acc in enumerate(accounts, 1):
        print(
            f"  {i}. {acc.get('email')} | status={acc.get('status', 'unknown')} "
            f"| credits={acc.get('total_credits', '?')} | ref={acc.get('referral_code', '-')} "
            f"| token={mask_token(str(acc.get('access_token') or ''))} | exp={acc.get('expires_at_cairo', '-')}"
        )


def main() -> int:
    cfg = InfinallClient().cfg_mgr.get()
    def_tmo = int(cfg.retry["otp_timeout_sec"])
    delay_sec = float(cfg.retry["batch_signup_delay_sec"])

    parser = argparse.ArgumentParser(description="Infinall AI 100% Pure-HTTP Account Provisioner")
    parser.add_argument("--count", type=int, default=None, help="Number of accounts to register (default: 1)")
    parser.add_argument("--provider", default="auto", help="TempMail provider (default: auto)")
    parser.add_argument("--ref", default=None, help="Referral code to apply (or 'auto')")
    parser.add_argument("--timeout", type=int, default=def_tmo, help=f"OTP wait timeout in seconds (default: {def_tmo})")
    parser.add_argument("--status", action="store_true", help="Show local account pool status without network calls")
    parser.add_argument("--import-har", default=None, help="Import active refresh_token from a HAR file")
    parser.add_argument("--add-token", default=None, help="Manually validate and add a refresh_token")
    parser.add_argument("--email", default="", help="Optional email hint for --add-token")
    parser.add_argument("--purge-tempmail", action="store_true", help="Purge leftover persisted mailboxes on temp-mail provider(s)")
    args = parser.parse_args()

    client = InfinallClient()
    if args.status:
        print_status(client)
        return 0
    if args.import_har:
        cnt = import_from_har(client, Path(args.import_har))
        print(f"Done. Imported {cnt} active account(s).")
        return 0 if cnt > 0 else 1
    if args.add_token:
        add_manual_token(client, args.add_token, args.email)
        return 0
    if args.purge_tempmail:
        summary = purge_old_temp_mailboxes(client, provider=args.provider)
        total = sum(summary.values())
        print(f"Purge complete: {total} leftover mailbox(es) removed ({summary}).")
        if args.count is None:
            return 0

    eff_count = max(1, 1 if args.count is None else args.count)
    created = 0
    for idx in range(eff_count):
        if idx > 0:
            time.sleep(delay_sec)
        register_one_account(
            client=client,
            provider=args.provider,
            referral_code=args.ref,
            otp_timeout=args.timeout,
        )
        created += 1

    print(f"\n[🎉] Completed: {created}/{eff_count} account(s) created and saved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
