"""Async Tiger-SMS API client, LZT Market API (prod-api.lzt.market /telegram?order_by=price_to_up), and GitHub private backup (zero Public APIs)."""

from __future__ import annotations

import asyncio
import base64
import html
import io
import json
import re
import time
import zipfile
from typing import Any

import aiohttp

from config import country_name_from_iso, flag_emoji, iso_from_name
from database import Database, now_utc


class SMSProviderError(Exception):
    pass


class TigerSMSClient:
    """Async virtual number provider client with TTL caches and parallel fallback."""

    PRICE_TTL = 60.0

    def __init__(self, api_key: str, base_url: str, db: Database) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.strip()
        self.db = db
        self.country_cache: dict[str, dict[str, str]] = {}
        self.price_cache: dict[str, dict[str, Any]] = {}
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=20)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    async def _resolve_api_key(self) -> str:
        """Prefer admin-panel key (encrypted in DB), fallback to .env."""
        try:
            key = (await self.db.get_sms_api_key()).strip()
        except Exception:
            key = (self.api_key or "").strip()
        if key:
            self.api_key = key
        return self.api_key

    @property
    def configured(self) -> bool:
        return bool((self.api_key or "").strip() and self.base_url)

    async def _call(self, params: dict[str, Any], timeout: float = 15.0) -> str:
        key = await self._resolve_api_key()
        if not key or not self.base_url:
            raise SMSProviderError("Tiger SMS API key not set. Admin → Update Tiger SMS Key")
        query = {"api_key": key, **params}
        sess = await self._get_session()
        async with sess.get(self.base_url, params=query, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            return (await resp.text()).strip()

    async def get_balance(self) -> float:
        raw = await self._call({"action": "getBalance"}, timeout=10.0)
        if not raw.startswith("ACCESS_BALANCE"):
            raise SMSProviderError(f"Unexpected reply: {raw[:120]}")
        return float(raw.split(":", 1)[1])

    async def load_countries(self) -> bool:
        if self.country_cache:
            return True
        if not self.configured:
            return False
        try:
            raw = await self._call({"action": "getCountries"}, timeout=15.0)
            data = json.loads(raw)
            if isinstance(data, list):
                temp: dict[str, dict[str, str]] = {}
                for c in data:
                    cid = str(c.get("id", "")).strip()
                    if not cid:
                        continue
                    name = str(c.get("eng") or c.get("name") or f"Country {cid}")
                    temp[cid] = {"name": name, "code": iso_from_name(name)}
                self.country_cache = dict(sorted(temp.items(), key=lambda x: x[1]["name"].lower()))
                return True
        except Exception:
            return False
        return False

    def country_label(self, cid: str) -> str:
        info = self.country_cache.get(str(cid))
        if not info:
            return f"#{cid}"
        return f"{flag_emoji(info.get('code', ''))} {info['name']}"

    @staticmethod
    def parse_price_entry(entry: Any) -> tuple[float, int] | None:
        if not isinstance(entry, dict):
            return None
        try:
            count = int(entry.get("count", 0))
            price = float(entry.get("price", entry.get("cost", 0)))
            if price <= 0:
                return None
            return (price, count)
        except Exception:
            return None

    def prices_fresh(self, service: str) -> bool:
        cached = self.price_cache.get(service)
        return bool(cached and time.time() - cached["ts"] < self.PRICE_TTL)

    def clear_cache(self) -> None:
        self.price_cache.clear()
        self.country_cache.clear()

    async def calc_price_inr(
        self, usd: float, service: str | None = None, discount_pct: float = 0.0
    ) -> float:
        rate = await self.db.get_usd_to_inr()
        margin = await self.db.get_margin(service)
        raw_inr = float(usd) * rate + margin
        if discount_pct > 0:
            raw_inr *= 1.0 - min(50.0, discount_pct) / 100.0
        return round(raw_inr, 2)

    async def fetch_raw_prices(
        self, service: str, allow_fallback: bool = True
    ) -> dict[str, tuple[float, int]]:
        if self.prices_fresh(service):
            return dict(self.price_cache[service]["raw"])
        raw: dict[str, tuple[float, int]] = {}
        for action in ("getPrices", "getPricesV3"):
            if raw:
                break
            try:
                text = await self._call({"action": action, "service": service}, timeout=15.0)
                j = json.loads(text)
                if isinstance(j, dict) and "title" not in j:
                    for cid, svcs in j.items():
                        if isinstance(svcs, dict) and isinstance(svcs.get(service), dict):
                            parsed = self.parse_price_entry(svcs[service])
                            if parsed:
                                raw[str(cid)] = parsed
            except Exception:
                pass

        if not raw:
            try:
                text = await self._call({"action": "getPricesV2", "service": service}, timeout=15.0)
                j = json.loads(text)
                if isinstance(j, dict):
                    for cid, svcs in j.items():
                        if isinstance(svcs, dict) and isinstance(svcs.get(service), dict):
                            s_obj = svcs[service]
                            prices_map = s_obj.get("prices")
                            if isinstance(prices_map, dict) and prices_map:
                                best_price = min(float(k) for k in prices_map.keys())
                                total_cnt = sum(int(v or 0) for v in prices_map.values())
                                if best_price > 0 and total_cnt > 0:
                                    raw[str(cid)] = (best_price, total_cnt)
            except Exception:
                pass

        if not raw and allow_fallback and self.country_cache:
            sem = asyncio.Semaphore(16)

            async def one(cid: str) -> tuple[str, tuple[float, int] | None]:
                async with sem:
                    try:
                        t = await self._call(
                            {"action": "getPricesV3", "service": service, "country": cid},
                            timeout=6.0,
                        )
                        jj = json.loads(t)
                        if isinstance(jj, dict) and isinstance(jj.get(cid), dict):
                            return cid, self.parse_price_entry(jj[cid].get(service))
                    except Exception:
                        pass
                    return cid, None

            results = await asyncio.gather(*(one(cid) for cid in list(self.country_cache.keys())[:40]))
            for cid, entry in results:
                if entry:
                    raw[cid] = entry

        if raw:
            self.price_cache[service] = {"ts": time.time(), "raw": raw}
            return dict(raw)
        if service in self.price_cache:
            return dict(self.price_cache[service]["raw"])
        return {}

    async def fetch_country_price(self, service: str, country_id: str) -> tuple[float, int] | None:
        for action in ("getPricesV3", "getPrices"):
            try:
                raw = await self._call(
                    {"action": action, "service": service, "country": country_id}, timeout=8.0
                )
                data = json.loads(raw)
                if isinstance(data, dict) and isinstance(data.get(country_id), dict):
                    entry = self.parse_price_entry(data[country_id].get(service))
                    if entry:
                        self.price_cache.setdefault(service, {"ts": 0.0, "raw": {}})["raw"][country_id] = entry
                        return entry
            except Exception:
                continue
        return None

    async def buy_number(self, service: str, country_id: str) -> tuple[bool, dict[str, str], str]:
        raw = await self._call(
            {"action": "getNumberV2", "service": service, "country": country_id}, timeout=25.0
        )
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict) and "activationId" in data and "phoneNumber" in data:
            return True, {
                "activation_id": str(data["activationId"]),
                "phone": str(data["phoneNumber"]),
            }, raw
        return False, {}, raw

    @staticmethod
    def parse_status(raw: str) -> tuple[str, str | None]:
        raw = (raw or "").strip()
        try:
            j = json.loads(raw)
            if isinstance(j, dict):
                if j.get("status") == "STATUS_OK" and j.get("code"):
                    return "OK", str(j["code"])
                for k in ("sms", "call"):
                    val = j.get(k)
                    if isinstance(val, dict) and val.get("code"):
                        return "OK", str(val["code"])
                if j.get("code"):
                    return "OK", str(j["code"])
                if "CANCEL" in str(j.get("status", "")):
                    return "CANCEL", None
                return "WAIT", None
        except ValueError:
            pass
        if raw.startswith("STATUS_OK"):
            code = raw.split(":", 1)[1].strip() if ":" in raw else ""
            return ("OK", code) if code else ("WAIT", None)
        if raw.startswith("STATUS_WAIT"):
            return "WAIT", None
        if raw.startswith("STATUS_CANCEL"):
            return "CANCEL", None
        return "UNKNOWN", None

    async def get_status(self, activation_id: str) -> tuple[str, str | None]:
        try:
            state, code = self.parse_status(
                await self._call({"action": "getStatusV2", "id": activation_id}, timeout=10.0)
            )
            if state != "UNKNOWN":
                return state, code
        except Exception:
            pass
        try:
            return self.parse_status(
                await self._call({"action": "getStatus", "id": activation_id}, timeout=10.0)
            )
        except Exception:
            return "UNKNOWN", None

    async def confirm_complete(self, activation_id: str) -> None:
        try:
            await self._call({"action": "setStatus", "id": activation_id, "status": "6"}, timeout=10.0)
        except Exception:
            pass

    async def cancel_activation(self, activation_id: str) -> tuple[str, str]:
        try:
            raw = await self._call(
                {"action": "setStatus", "id": activation_id, "status": "8"}, timeout=15.0
            )
        except Exception as exc:
            return "ERR", str(exc)
        if raw.startswith("ACCESS_CANCEL"):
            return "OK", raw
        if "EARLY_CANCEL" in raw:
            return "EARLY", raw
        if "NO_ACTIVATION" in raw:
            return "GONE", raw
        if "BAD_STATUS" in raw:
            return "BADSTATUS", raw
        return "ERR", raw


class LztMarketClient:
    """Async LZT Market API client (prod-api.lzt.market /telegram?order_by=price_to_up, check-account, fast-buy, login-code, reset)."""

    FALLBACK_SERVERS = (
        "https://prod-api.lzt.market",
        "https://api.lzt.market",
    )

    FEATURED_TG_COUNTRIES = (
        # === Toxic-ordered full world list (20 per page ≈ 11 pages) ===
        "IN","BD","US","GB","ID","NP","PH","GH","IL","MM",
        "TR","AF","CO","DO","EG","NG","PK","UG","VE","YE",
        "MA","SO","AR","BR","CV","CG","MX","ZA","LK","TZ",
        "TH","ET","HN","DZ","AO","CA","EC","JP","JO","KE",
        "MG","MW","MZ","PA","PT","SN","ZM","ZW","CL","IR",
        "CI","LB","NI","RW","UZ","CM","CU","CD","MY","ML",
        "MU","RE","TN","GT","HT","TG","TM","BJ","BF","GP",
        "IQ","NA","SD","SY","BO","GE","RO","BW","CR","DJ",
        "GA","GN","IT","LY","NE","PE","SA","VN","BI","KH",
        "GM","LA","MV","MQ","MR","MN","PG","PY","PR","ES",
        "SR","TJ","UY","LC","SS","BS","TD","SZ","JM","LR",
        "NL","AE","BB","KM","SV","FJ","FR","GF","GD","GU",
        "GW","GY","KZ","KG","LS","OM","PS","SC","SL","TW",
        "TT","GQ","AU","BG","FI","PL","SE","CF","DK","IE",
        "RS","CH","AL","AT","AZ","EE","HK","XK","AD","AM",
        "BE","HR","CZ","DE","GR","HU","LT","LU","MD","MK",
        "QA","UA","KW","NO","SI","NZ","BA","SG","BN","ST",
        "SK","BT","LV","CY","DM","BH","KR","TO","VU","MT",
        "KN","TL","IS","VC","KI","BZ","MC","MO","WS","ME",
        "AG","AW","GI","BY","ER","IM","LI","MH","FM","MP",
        "NR","KP","PW","RU","SM","SB","TV","VA",
    )

    def __init__(self, db: Database, status_url: str = "https://status.lolz.live") -> None:
        self.db = db
        self.status_url = status_url.rstrip("/")
        self._session: aiohttp.ClientSession | None = None
        self.rate_limit: dict[str, Any] = {}
        self.last_status: int | None = None
        self.last_error: str = ""
        self._uptime_cache: tuple[float, dict[str, Any]] | None = None
        self._catalog_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._countries_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=18),
                headers={"User-Agent": "RevuletLztMarketBot/4.0"},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    @staticmethod
    def clean_text(raw: str) -> str:
        if not raw:
            return ""
        s = re.sub(r"<[^>]+>", " ", raw)
        s = re.sub(r"\[/?[a-zA-Z0-9*=_:\-\"'./ ]+\]", " ", s)
        s = html.unescape(s)
        return " ".join(s.split())

    @staticmethod
    def decode_jwt_claims(token: str) -> dict[str, Any]:
        parts = (token or "").strip().split(".")
        if len(parts) != 3:
            return {}
        try:
            pad = "=" * (-len(parts[1]) % 4)
            raw = base64.urlsafe_b64decode(parts[1] + pad)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def convert_to_inr(
        price: float,
        currency: str,
        rub_to_inr: float,
        usd_to_inr: float,
        margin_pct: float = 0.0,
    ) -> float:
        cur = (currency or "rub").lower().strip()
        if cur in ("usd", "usdt"):
            base_inr = float(price) * usd_to_inr
        elif cur == "eur":
            base_inr = float(price) * usd_to_inr * 1.08
        elif cur == "inr":
            base_inr = float(price)
        else:
            base_inr = float(price) * rub_to_inr
        final = base_inr * (1.0 + max(0.0, margin_pct) / 100.0)
        return round(max(1.0, final), 2)

    @staticmethod
    def normalize_telegram_item(item: dict[str, Any]) -> dict[str, Any]:
        item_id = int(item.get("item_id") or 0)
        price = float(item.get("price") or item.get("priceWithSellerFee") or 0)
        currency = str(item.get("price_currency") or item.get("currency") or "rub").lower()
        country_raw = str(item.get("telegram_country") or item.get("country") or "").strip()
        iso = country_raw.upper() if len(country_raw) == 2 and country_raw.isalpha() else iso_from_name(country_raw)
        country_name = country_name_from_iso(iso, fallback=country_raw or "Unknown")
        title = LztMarketClient.clean_text(str(item.get("title_en") or item.get("title") or f"Telegram #{item_id}"))
        desc = LztMarketClient.clean_text(str(item.get("description_en") or item.get("description") or ""))
        raw_spam = item.get("telegram_spam_block")
        # In LZT Market API, -1 and 0 represent clean/no spam block; -3/-4/>0 indicate block
        spam_flag = raw_spam not in (None, False, 0, -1, "0", "-1")
        has_2fa = bool(item.get("telegram_password"))
        is_prem = bool(item.get("telegram_premium"))
        dc = str(item.get("telegram_dc_id") or item.get("dc_id") or "—")
        origin = str(item.get("item_origin") or item.get("origin") or "Unknown")
        phone = str(item.get("telegram_phone") or item.get("login") or "")
        return {
            "item_id": item_id,
            "title": title[:64],
            "description": desc[:180],
            "price": price,
            "currency": currency,
            "country_raw": country_name,
            "iso": iso,
            "spam_block": spam_flag,
            "has_2fa": has_2fa,
            "is_premium": is_prem,
            "dc": dc,
            "origin": origin,
            "phone": phone,
            "chats_count": int(item.get("telegram_chats_count") or 0),
            "contacts_count": int(item.get("telegram_contacts_count") or 0),
            "raw": item,
        }

    @staticmethod
    def format_delivery_payload(item_data: dict[str, Any]) -> str:
        item = item_data.get("item") if isinstance(item_data.get("item"), dict) else item_data
        if not isinstance(item, dict):
            return json.dumps(item_data, ensure_ascii=False)[:900]
        login_data = item.get("loginData") or {}
        lines: list[str] = []
        phone = item.get("telegram_phone") or login_data.get("login") or item.get("login")
        if phone:
            lines.append(f"Phone: +{str(phone).lstrip('+')}")
        pwd = item.get("telegram_password") or login_data.get("password") or item.get("password")
        if pwd:
            lines.append(f"2FA Password: {pwd}")
        sess = item.get("telegram_session") or item.get("session_string") or login_data.get("session_string")
        if sess:
            lines.append(f"Session String:\n{sess}")
        auth_key = item.get("telegram_auth_key") or login_data.get("auth_key")
        if auth_key:
            lines.append(f"Auth Key: {auth_key}")
        tdata_url = item.get("telegram_tdata") or item.get("tdata_link")
        if tdata_url:
            lines.append(f"TData: {tdata_url}")
        if not lines:
            lines.append(json.dumps({k: v for k, v in item.items() if k in ("item_id", "title", "loginData", "telegram_dc_id")}, ensure_ascii=False)[:700])
        return "\n".join(lines)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: list[tuple[str, str]] | dict[str, Any] | None = None,
        json_body: Any = None,
        retry_on_busy: bool = False,
        max_retries: int = 4,
    ) -> dict[str, Any]:
        token = await self.db.get_lzt_token()
        if not token:
            return {
                "ok": False,
                "status": 0,
                "error": "LZT_MARKET_TOKEN is not configured.",
                "data": {},
                "rate_limit": dict(self.rate_limit),
            }

        primary = (await self.db.get_setting("lzt_api_url", "https://prod-api.lzt.market")).strip().rstrip("/")
        ssl_verify = (await self.db.get_setting("lzt_ssl_verify", "1")) != "0"
        bases = [primary] + [b for b in self.FALLBACK_SERVERS if b != primary]
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "RevuletLztMarketBot/4.0",
        }
        sess = await self._get_session()
        last_exc: Exception | None = None
        clean_path = path if path.startswith("/") else f"/{path}"

        for base in bases:
            url = f"{base}{clean_path}"
            attempts = max_retries if retry_on_busy else 1
            for attempt in range(attempts):
                try:
                    async with sess.request(
                        method,
                        url,
                        headers=headers,
                        params=params,
                        json=json_body,
                        ssl=ssl_verify,
                        timeout=aiohttp.ClientTimeout(total=18),
                    ) as resp:
                        self.last_status = resp.status
                        rl = {
                            k: resp.headers.get(k)
                            for k in (
                                "X-RateLimit-Limit",
                                "X-RateLimit-Remaining",
                                "X-RateLimit-Reset",
                                "Retry-After",
                            )
                            if resp.headers.get(k) is not None
                        }
                        if rl:
                            self.rate_limit = rl
                        raw = await resp.text()
                        try:
                            data = json.loads(raw) if raw.strip() else {}
                        except ValueError:
                            data = {"raw": raw[:400]}

                        errors_list = data.get("errors") if isinstance(data, dict) else None
                        is_retry_req = (
                            retry_on_busy
                            and isinstance(errors_list, list)
                            and any("retry_request" in str(e).lower() for e in errors_list)
                        )
                        if is_retry_req and attempt + 1 < attempts:
                            await asyncio.sleep(1.5)
                            continue

                        if 200 <= resp.status < 300 and not errors_list:
                            self.last_error = ""
                            return {
                                "ok": True,
                                "status": resp.status,
                                "data": data if isinstance(data, dict) else {"data": data},
                                "rate_limit": dict(self.rate_limit),
                            }

                        err_msg = ""
                        if isinstance(errors_list, list) and errors_list:
                            err_msg = "; ".join(str(x) for x in errors_list[:3])
                        elif isinstance(data, dict) and data.get("error"):
                            err_msg = str(data.get("error_description") or data["error"])
                        else:
                            err_msg = f"HTTP {resp.status}: {raw[:140]}"
                        self.last_error = err_msg
                        return {
                            "ok": False,
                            "status": resp.status,
                            "error": err_msg,
                            "data": data if isinstance(data, dict) else {},
                            "rate_limit": dict(self.rate_limit),
                        }
                except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    last_exc = exc
                    break

        self.last_status = 0
        self.last_error = f"{type(last_exc).__name__}: {last_exc}" if last_exc else "Connection error"
        return {
            "ok": False,
            "status": 0,
            "error": self.last_error,
            "data": {},
            "rate_limit": dict(self.rate_limit),
        }

    @staticmethod
    def parse_uptime_payload(info: Any, hb: Any) -> dict[str, Any]:
        groups = []
        hb_map = hb.get("heartbeatList", {}) if isinstance(hb, dict) else {}
        up_map = hb.get("uptimeList", {}) if isinstance(hb, dict) else {}
        if isinstance(info, dict):
            for grp in info.get("publicGroupList") or []:
                if not isinstance(grp, dict):
                    continue
                for m in grp.get("monitorList") or []:
                    if not isinstance(m, dict):
                        continue
                    mid = str(m.get("id", ""))
                    beats = hb_map.get(mid) or []
                    latest = beats[-1] if beats and isinstance(beats[-1], dict) else {}
                    up_pct = up_map.get(f"{mid}_24")
                    if up_pct is None:
                        up_pct = up_map.get(mid)
                    groups.append(
                        {
                            "id": mid,
                            "name": str(m.get("name") or f"Service {mid}"),
                            "up": latest.get("status", 0) == 1,
                            "ping": int(latest.get("ping") or 0),
                            "uptime_24h": round(float(up_pct) * 100, 2)
                            if up_pct is not None and float(up_pct) <= 1.0
                            else (round(float(up_pct), 2) if up_pct is not None else None),
                        }
                    )
        incidents = info.get("incidents") or [] if isinstance(info, dict) else []
        title = str((info.get("config") or {}).get("title") or "Lolzteam") if isinstance(info, dict) else "Lolzteam"
        return {"title": title, "monitors": groups, "incidents": incidents}

    async def get_uptime_status(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        if not force and self._uptime_cache and now - self._uptime_cache[0] < 90.0:
            return dict(self._uptime_cache[1])
        sess = await self._get_session()

        async def _get(ep: str) -> dict[str, Any] | None:
            try:
                async with sess.get(f"{self.status_url}{ep}", timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    if resp.status == 200:
                        return await resp.json(content_type=None)
            except Exception:
                return None
            return None

        info, hb = await asyncio.gather(
            _get("/api/status-page/lzt"),
            _get("/api/status-page/heartbeat/lzt"),
        )
        if not info and not hb:
            return {"ok": False, "title": "Lolzteam", "monitors": [], "incidents": []}
        parsed = self.parse_uptime_payload(info or {}, hb or {})
        parsed["ok"] = True
        self._uptime_cache = (now, parsed)
        return dict(parsed)

    # ---------- LZT Market Endpoints ----------
    async def get_me(self) -> dict[str, Any]:
        return await self._request("GET", "/me")

    async def search_telegram(
        self,
        *,
        order_by: str = "price_to_up",
        page: int = 1,
        spam: str | None = None,
        password: str | None = None,
        premium: str | None = None,
        origin: str | None = None,
        dc_id: str | None = None,
        title: str = "",
        country: str = "",
        pmin: float | None = None,
        pmax: float | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = [
            ("order_by", order_by or "price_to_up"),
            ("page", str(max(1, page))),
        ]
        if spam in ("yes", "no"):
            params.append(("spam", spam))
        if password in ("yes", "no"):
            params.append(("password", password))
        if premium in ("yes", "no"):
            params.append(("premium", premium))
        if origin and origin.strip().lower() not in ("any", ""):
            params.append(("origin[]", origin.strip().lower()))
        if dc_id and dc_id.strip().lower() not in ("any", ""):
            dc_num = dc_id.strip().lower().lstrip("dc")
            if dc_num.isdigit():
                params.append(("dc_id[]", dc_num))
        if title.strip():
            params.append(("title", title.strip()))
        if country.strip():
            params.append(("country[]", country.strip().upper()))
        if pmin is not None and pmin > 0:
            params.append(("pmin", str(pmin)))
        if pmax is not None and pmax > 0:
            params.append(("pmax", str(pmax)))

        cache_key = json.dumps(params)
        now = time.time()
        cached = self._catalog_cache.get(cache_key)
        if not force and cached and now - cached[0] < 45.0:
            return dict(cached[1])

        res = await self._request("GET", "/telegram", params=params)
        if res.get("ok"):
            self._catalog_cache[cache_key] = (now, res)
        return res

    async def search_telegram_countries(
        self,
        *,
        order_by: str = "price_to_up",
        spam: str | None = None,
        password: str | None = None,
        premium: str | None = None,
        origin: str | None = None,
        dc_id: str | None = None,
        countries: tuple[str, ...] | None = None,
        force: bool = False,
        page: int = 1,
        per_page: int = 20,
        prefetch_next: bool = True,
    ) -> dict[str, Any]:
        """PROGRESSIVE load only:
        - Fetch ONLY current page (20 countries) → instant first paint
        - While user views page N, background-prefetch page N+1
        - Never scan all 200 countries up front
        - Within page: stocked first, no-stock at bottom of same page
        """
        import asyncio

        target = list(countries or self.FEATURED_TG_COUNTRIES)
        total_countries = len(target)
        total_pages = max(1, (total_countries + per_page - 1) // per_page)
        page = max(1, min(int(page), total_pages))
        start_i = (page - 1) * per_page
        page_isos = target[start_i : start_i + per_page]

        if not hasattr(self, "_iso_price_cache"):
            self._iso_price_cache = {}
        if not hasattr(self, "_prefetch_tasks"):
            self._prefetch_tasks = set()

        now = time.time()
        ttl = 30.0 if force else 300.0

        async def fetch_iso(iso: str) -> dict[str, Any] | None:
            cached = self._iso_price_cache.get(iso)
            if cached and (now - cached["ts"] < ttl) and not force:
                return cached.get("item")
            try:
                res = await self.search_telegram(
                    order_by=order_by or "price_to_up",
                    page=1,
                    spam=spam,
                    password=password,
                    premium=premium,
                    origin=origin,
                    dc_id=dc_id,
                    country=iso,
                    force=force,
                )
                item = None
                if res.get("ok"):
                    items = res["data"].get("items") or []
                    if items:
                        item = dict(items[0])
                        item["_forced_iso"] = iso
                self._iso_price_cache[iso] = {"item": item, "ts": time.time()}
                return item
            except Exception:
                self._iso_price_cache[iso] = {"item": None, "ts": time.time()}
                return None

        sem = asyncio.Semaphore(8)

        async def guarded(iso: str) -> tuple[str, dict | None]:
            async with sem:
                return iso, await fetch_iso(iso)

        # ===== ONLY current page (fast) =====
        results = await asyncio.gather(*(guarded(iso) for iso in page_isos))

        stocked = []
        empty = []
        for iso, item in results:
            if item:
                price = float(item.get("price") or item.get("priceWithSellerFee") or 0)
                stocked.append((price, item))
            else:
                empty.append(iso)

        # within this page: stocked by price, then no-stock
        if order_by == "price_to_down":
            stocked.sort(key=lambda x: x[0], reverse=True)
        else:
            stocked.sort(key=lambda x: x[0])

        page_items = [x[1] for x in stocked]
        for iso in empty:
            page_items.append({
                "item_id": 0,
                "price": 0,
                "currency": "usd",
                "price_currency": "usd",
                "telegram_country": iso,
                "country": iso,
                "title": f"No stock {iso}",
                "_no_stock": True,
                "_forced_iso": iso,
            })

        # ===== background prefetch NEXT page only =====
        if prefetch_next and page < total_pages:
            next_isos = target[page * per_page : (page + 1) * per_page]

            async def bg_prefetch():
                await asyncio.sleep(0.5)  # let UI show first
                await asyncio.gather(*(guarded(iso) for iso in next_isos))

            task = asyncio.create_task(bg_prefetch())
            self._prefetch_tasks.add(task)
            task.add_done_callback(self._prefetch_tasks.discard)

        return {
            "ok": True,
            "status": 200,
            "data": {
                "items": page_items,
                "totalItems": total_countries,
                "totalPages": total_pages,
                "page": page,
                "perPage": per_page,
            },
            "rate_limit": dict(getattr(self, "rate_limit", {})),
        }


    async def get_item(self, item_id: int) -> dict[str, Any]:
        return await self._request("GET", f"/{item_id}")

    async def check_account(self, item_id: int) -> dict[str, Any]:
        return await self._request("POST", f"/{item_id}/check-account", retry_on_busy=True, max_retries=5)

    async def fast_buy(self, item_id: int, price: float | None = None) -> dict[str, Any]:
        body = {"price": price} if price is not None and price > 0 else None
        return await self._request(
            "POST", f"/{item_id}/fast-buy", json_body=body, retry_on_busy=True, max_retries=5
        )

    async def get_telegram_code(self, item_id: int) -> dict[str, Any]:
        return await self._request("GET", f"/{item_id}/telegram-login-code")

    async def reset_telegram_sessions(self, item_id: int) -> dict[str, Any]:
        return await self._request("POST", f"/{item_id}/telegram-reset-authorizations")

    async def get_orders(self, page: int = 1) -> dict[str, Any]:
        return await self._request("GET", "/user/orders", params={"page": max(1, page)})

    async def get_payments(self, page: int = 1) -> dict[str, Any]:
        return await self._request("GET", "/payments", params={"page": max(1, page)})


class GHError(Exception):
    pass


class GitHubBackupService:
    """Async incremental backup & restore to a PRIVATE GitHub repository."""

    GH_API = "https://api.github.com"

    def __init__(self, db: Database, default_token: str = "", default_repo: str = "") -> None:
        self.db = db
        self.default_token = default_token.strip()
        self.default_repo = default_repo.strip().strip("/")
        self._lock = asyncio.Lock()

    async def get_cfg(self) -> tuple[str, str]:
        tok = self.default_token or await self.db.get_secret_setting("gh_token")
        repo = self.default_repo or await self.db.get_setting("gh_repo")
        return tok.strip(), repo.strip().strip("/")

    async def is_configured(self) -> bool:
        tok, repo = await self.get_cfg()
        return bool(tok and repo and "/" in repo)

    async def _req(
        self,
        sess: aiohttp.ClientSession,
        method: str,
        path: str,
        token: str,
        *,
        json_body: Any = None,
        timeout: float = 30.0,
    ) -> tuple[int, bytes, str]:
        url = path if path.startswith("http") else f"{self.GH_API}{path}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with sess.request(
            method,
            url,
            headers=headers,
            json=json_body,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            content = await resp.read()
            text = content.decode("utf-8", errors="replace")
            return resp.status, content, text

    @staticmethod
    def _ensure_ok(status: int, text: str, ok: tuple[int, ...] = (200, 201)) -> dict[str, Any]:
        if status in ok:
            return json.loads(text) if text.strip() else {}
        if status == 401:
            raise GHError("Invalid GitHub token (401)")
        if status == 403:
            raise GHError("GitHub refused (403): check token permission or rate limit")
        if status == 404:
            raise GHError("Repository or branch not found (404)")
        raise GHError(f"GitHub error {status}: {text[:120]}")

    async def check_repo(self, sess: aiohttp.ClientSession, token: str, repo: str) -> str:
        st, _, txt = await self._req(sess, "GET", f"/repos/{repo}", token)
        j = self._ensure_ok(st, txt)
        if not j.get("private"):
            raise GHError("Repo is PUBLIC! Make it PRIVATE first — backups contain user data.")
        perms = j.get("permissions")
        if perms and not perms.get("push"):
            raise GHError("Token lacks WRITE access (needs Contents: Read & Write).")
        return str(j.get("default_branch") or "main")

    async def test_connection(self) -> str:
        token, repo = await self.get_cfg()
        if not (token and repo):
            raise GHError("GitHub token/repo not configured.")
        async with aiohttp.ClientSession() as sess:
            return await self.check_repo(sess, token, repo)

    async def run_backup(self, force_all: bool = False) -> tuple[bool, str]:
        if self._lock.locked():
            return False, "A backup is already running."
        async with self._lock:
            token, repo = await self.get_cfg()
            if not (token and repo):
                return False, "GitHub token/repo not configured."
            try:
                async with aiohttp.ClientSession() as sess:
                    branch = await self.check_repo(sess, token, repo)
                    files = await self.db.collect_backup_data()
                    rows = await self.db.fetch_all("SELECT key, hash FROM backup_state")
                    state = {str(r["key"]): str(r["hash"]) for r in rows}
                    hashes = {p: self.db.payload_hash(d) for p, d in files.items()}
                    changed = sorted(p for p in files if force_all or state.get(p) != hashes[p])

                    await self.db.set_setting("bk_last_run", now_utc())
                    if not changed:
                        await self.db.set_setting("bk_last_msg", "No changes")
                        await self.db.set_setting("bk_last_ok", now_utc())
                        return True, "No changes — GitHub backup is up to date."

                    for i in range(0, len(changed), 250):
                        chunk = changed[i : i + 250]
                        await self._commit_files(
                            sess,
                            token,
                            repo,
                            branch,
                            {p: files[p] for p in chunk},
                            f"Auto backup · {len(chunk)} file(s) · {now_utc()}",
                        )
                        for p in chunk:
                            await self.db.execute(
                                "INSERT OR REPLACE INTO backup_state (key, hash) VALUES (?, ?)",
                                (p, hashes[p]),
                            )
                    msg = f"{len(changed)} file(s) updated on GitHub"
                    await self.db.set_setting("bk_last_msg", msg)
                    await self.db.set_setting("bk_last_ok", now_utc())
                    return True, msg
            except GHError as exc:
                await self.db.set_setting("bk_last_msg", f"FAILED: {exc}")
                return False, str(exc)
            except Exception as exc:
                await self.db.set_setting("bk_last_msg", f"FAILED: {type(exc).__name__}")
                return False, f"{type(exc).__name__}: {exc}"

    async def _commit_files(
        self,
        sess: aiohttp.ClientSession,
        token: str,
        repo: str,
        branch: str,
        files: dict[str, dict[str, Any]],
        message: str,
    ) -> None:
        st, _, txt = await self._req(sess, "GET", f"/repos/{repo}/git/ref/heads/{branch}", token)
        if st in (404, 409):
            body = {
                "message": "Initialize backup repository",
                "content": base64.b64encode(
                    b"# Store Bot Automatic Backups\n\nDo not edit manually.\n"
                ).decode("ascii"),
            }
            cs, _, ctxt = await self._req(
                sess, "PUT", f"/repos/{repo}/contents/README.md", token, json_body=body
            )
            head = self._ensure_ok(cs, ctxt)["commit"]["sha"]
        else:
            head = self._ensure_ok(st, txt)["object"]["sha"]

        cs, _, ctxt = await self._req(sess, "GET", f"/repos/{repo}/git/commits/{head}", token)
        base_tree = self._ensure_ok(cs, ctxt)["tree"]["sha"]
        tree = [
            {
                "path": p,
                "mode": "100644",
                "type": "blob",
                "content": json.dumps(d, indent=1, sort_keys=True, ensure_ascii=False, default=str),
            }
            for p, d in files.items()
        ]
        ts, _, ttxt = await self._req(
            sess,
            "POST",
            f"/repos/{repo}/git/trees",
            token,
            json_body={"base_tree": base_tree, "tree": tree},
            timeout=90.0,
        )
        new_tree = self._ensure_ok(ts, ttxt)["sha"]
        cms, _, cmtxt = await self._req(
            sess,
            "POST",
            f"/repos/{repo}/git/commits",
            token,
            json_body={"message": message, "tree": new_tree, "parents": [head]},
        )
        commit_sha = self._ensure_ok(cms, cmtxt)["sha"]
        ps, _, ptxt = await self._req(
            sess,
            "PATCH",
            f"/repos/{repo}/git/refs/heads/{branch}",
            token,
            json_body={"sha": commit_sha},
        )
        self._ensure_ok(ps, ptxt)

    async def restore(self) -> dict[str, int]:
        token, repo = await self.get_cfg()
        if not (token and repo):
            raise GHError("GitHub token/repo not configured.")
        async with aiohttp.ClientSession() as sess:
            branch = await self.check_repo(sess, token, repo)
            st, content, txt = await self._req(
                sess, "GET", f"/repos/{repo}/zipball/{branch}", token, timeout=180.0
            )
            if st != 200:
                self._ensure_ok(st, txt)

        users_files: dict[str, dict[str, Any]] = {}
        meta: dict[str, Any] | None = None
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            for name in zf.namelist():
                parts = name.split("/", 1)
                if len(parts) < 2:
                    continue
                rel = parts[1]
                if re.fullmatch(r"users/-?\d+\.json", rel):
                    users_files[rel] = json.loads(zf.read(name).decode("utf-8"))
                elif rel == "meta/settings.json":
                    meta = json.loads(zf.read(name).decode("utf-8"))

        if not users_files and not meta:
            raise GHError("No backup data found in repository.")

        stats = {"users": 0, "orders": 0, "transactions": 0, "inventory": 0}
        async with self.db.transaction():
            async def cols(table: str) -> set[str]:
                rows = await self.db.fetch_all(f"PRAGMA table_info({table})")
                return {str(r["name"]) for r in rows}

            async def upsert(table: str, row: dict[str, Any], allowed: set[str]) -> None:
                data = {k: v for k, v in row.items() if k in allowed}
                if not data:
                    return
                keys = list(data.keys())
                ph = ",".join("?" * len(keys))
                await self.db.execute(
                    f"INSERT OR REPLACE INTO {table} ({','.join(keys)}) VALUES ({ph})",
                    tuple(data[k] for k in keys),
                )

            ucols, ocols = await cols("users"), await cols("orders")
            tcols, dcols = await cols("transactions"), await cols("deposits")
            for p in users_files.values():
                if p.get("user"):
                    await upsert("users", p["user"], ucols)
                    stats["users"] += 1
                for o in p.get("orders", []):
                    await upsert("orders", o, ocols)
                    stats["orders"] += 1
                for t in p.get("transactions", []):
                    await upsert("transactions", t, tcols)
                    stats["transactions"] += 1
                for d in p.get("deposits", []):
                    await upsert("deposits", d, dcols)

            if meta:
                for k, v in (meta.get("settings") or {}).items():
                    if not str(k).startswith(("gh_", "bk_", "lolz_token", "lzt_token")):
                        await self.db.execute(
                            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                            (str(k), str(v)),
                        )
                for a in meta.get("admins") or []:
                    await self.db.execute(
                        "INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (int(a),)
                    )
                if "services" in meta:
                    scols = await cols("services")
                    await self.db.execute("DELETE FROM services")
                    for s_ in meta["services"]:
                        await upsert("services", s_, scols)
                pcols, pucols = await cols("promo_codes"), await cols("promo_uses")
                for p_ in meta.get("promo_codes", []):
                    await upsert("promo_codes", p_, pcols)
                for u_ in meta.get("promo_uses", []):
                    await upsert("promo_uses", u_, pucols)
                icols = await cols("inventory_items")
                for it in meta.get("inventory_items", []):
                    await upsert("inventory_items", it, icols)
                    stats["inventory"] += 1

        all_files = await self.db.collect_backup_data()
        for p, d in all_files.items():
            await self.db.execute(
                "INSERT OR REPLACE INTO backup_state (key, hash) VALUES (?, ?)",
                (p, self.db.payload_hash(d)),
            )
        await self.db.set_setting("bk_last_msg", f"Restored {stats['users']} users")
        return stats
