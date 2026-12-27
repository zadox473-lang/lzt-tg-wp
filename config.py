"""White-label configuration, tier definitions, LZT Market API settings, and Telegram custom emojis."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _resolve_path(raw: str, default_name: str) -> str:
    val = (raw or default_name).strip()
    p = Path(val)
    if not p.is_absolute():
        p = BASE_DIR / p
    return str(p)


def _parse_int_set(raw: str) -> set[int]:
    out: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        p = part.strip()
        if p.lstrip("-").isdigit():
            out.add(int(p))
    return out


def _parse_csv(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


@dataclass(frozen=True)
class PlanTier:
    key: str
    name: str
    badge: str
    days: int
    stars_price: int
    inr_price: float
    discount_pct: float
    priority_support: bool


PLAN_TIERS: dict[str, PlanTier] = {
    "free": PlanTier(
        key="free",
        name="Standard",
        badge="Standard",
        days=0,
        stars_price=0,
        inr_price=0.0,
        discount_pct=0.0,
        priority_support=False,
    ),
    "vip_monthly": PlanTier(
        key="vip_monthly",
        name="Verified VIP (30d)",
        badge="Verified VIP",
        days=30,
        stars_price=150,
        inr_price=199.0,
        discount_pct=5.0,
        priority_support=True,
    ),
    "pro_quarter": PlanTier(
        key="pro_quarter",
        name="Enterprise Pro (90d)",
        badge="Enterprise Pro",
        days=90,
        stars_price=390,
        inr_price=499.0,
        discount_pct=10.0,
        priority_support=True,
    ),
}


# Curated Telegram custom emoji IDs (100% premium animated emojis)
PREMIUM_EMOJIS: dict[str, tuple[str, str]] = {
    "diamond": ("6325717349257187998", "💎"),
    "wave": ("6206254612035409256", "👋"),
    "money": ("6325444137797554944", "💰"),
    "uid": ("6325655265504923619", "🆔"),
    "bolt": ("6325415120998502570", "⚡"),
    "warn": ("6206174450765796040", "⚠️"),
    "cross": ("6325844463109280731", "❌"),
    "card": ("5445353829304387411", "💳"),
    "sparkle": ("6325413811033477368", "✨"),
    "user": ("6307777408300753473", "👤"),
    "calendar": ("5274055917766202507", "📅"),
    "stats": ("6325667390197600621", "📊"),
    "check": ("6325382986053193737", "✅"),
    "phone": ("6325330308279308485", "📲"),
    "coin": ("5377505475015235101", "🪙"),
    "binance": ("6307313006371936255", "🔶"),
    "fx": ("5312441427764989435", "💱"),
    "bag": ("5294167145079395967", "🛍️"),
    "cart": ("5312361253610475399", "🛒"),
    "box": ("5445221832074483553", "📦"),
    "empty": ("6206112371308500200", "📭"),
    "spent": ("6206405459876779229", "💸"),
    "globe": ("6325529375718510567", "🌐"),
    "star": ("6325615025956328299", "⭐"),
    "fire": ("6206041890895172990", "🔥"),
    "ban": ("6206285149252883826", "⛔"),
    "shield": ("6325790127478018778", "🛡️"),
    "trash": ("6206108815075579644", "🗑️"),
    "idcard": ("6325618702448332955", "🪪"),
    "gift": ("6206027872121918710", "🎁"),
    "crown": ("6325564362522104416", "👑"),
    "channel": ("6206080502651164081", "📢"),
    "back": ("6206505206197261313", "↩️"),
    "back_alt": ("5409284148491726576", "↩️"),
    "support": ("6206495649895028694", "💬"),
    "search": ("6206446249181189526", "🔍"),
    "refresh": ("6325541629260206557", "🔄"),
    "filter": ("6325849814638531007", "🎛️"),
    "orders_s2": ("5444856076954520455", "🧾"),
    "next": ("6206325217002788818", "➡️"),
    "page_dot": ("6206306078628517653", "•"),
    "upi_manual": ("6325538094502123136", "📲"),
    "deposit_done": ("5409029658794537988", "✅"),
    "note": ("5197269100878907942", "📝"),
    "down": ("6204177183598974956", "👇"),
}

COUNTRY_FLAG_EMOJI_IDS: dict[str, str] = {
    "IN": "5291933173674957761",
    "BD": "5291824687096027834",
    "US": "5294244076533600593",
    "GB": "5293993521026453119",
    "ID": "5294378161117614233",
    "NP": "5294458756178924088",
    "PH": "5291798075478661634",
    "BR": "5291892229751723900",
    "CA": "5292290347450259214",
    "EG": "5293992082212409502",
    "GH": "5294347396266873249",
    "NG": "5294456308047563965",
    "PK": "5291825606219029010",
    "YE": "5294058972033076492",
    "MY": "5291858351049696702",
    "MX": "5294535073452809778",
    "MM": "5294254478944393569",
    "TH": "5293994384314882755",
    "CL": "5294231037012888049",
    "CD": "5294035229453865597",
}


def country_emoji_id(code: str) -> str | None:
    return COUNTRY_FLAG_EMOJI_IDS.get((code or "").upper())


def tg_flag_emoji(code: str) -> str:
    iso = (code or "").upper()
    fb = flag_emoji(iso)
    eid = COUNTRY_FLAG_EMOJI_IDS.get(iso)
    if eid:
        return f'<tg-emoji emoji-id="{eid}">{fb}</tg-emoji>'
    return fb


def tg_emoji(key: str) -> str:
    """Return HTML <tg-emoji> tag with plain Unicode fallback."""
    entry = PREMIUM_EMOJIS.get(key)
    if not entry:
        return ""
    eid, fallback = entry
    return f'<tg-emoji emoji-id="{eid}">{fallback}</tg-emoji>'


def emoji_id(key: str) -> str | None:
    entry = PREMIUM_EMOJIS.get(key)
    return entry[0] if entry else None


def emoji_fallback(key: str) -> str:
    entry = PREMIUM_EMOJIS.get(key)
    return entry[1] if entry else ""


COUNTRY_ISO_DATA = (
    "afghanistan:AF;albania:AL;algeria:DZ;andorra:AD;angola:AO;anguilla:AI;"
    "antigua and barbuda:AG;argentina:AR;armenia:AM;aruba:AW;australia:AU;austria:AT;"
    "azerbaijan:AZ;bahamas:BS;bahrain:BH;bangladesh:BD;barbados:BB;belarus:BY;belgium:BE;"
    "belize:BZ;benin:BJ;bhutan:BT;bolivia:BO;bosnia:BA;botswana:BW;brazil:BR;brunei:BN;"
    "bulgaria:BG;burkina faso:BF;burundi:BI;cambodia:KH;cameroon:CM;canada:CA;cape verde:CV;"
    "cayman islands:KY;central african republic:CF;car:CF;chad:TD;chile:CL;china:CN;"
    "colombia:CO;comoros:KM;congo:CG;dr congo:CD;costa rica:CR;ivory coast:CI;"
    "cote d'ivoire:CI;croatia:HR;cuba:CU;cyprus:CY;czech republic:CZ;czech:CZ;denmark:DK;"
    "djibouti:DJ;dominica:DM;dominican republic:DO;dominican:DO;ecuador:EC;egypt:EG;"
    "salvador:SV;el salvador:SV;england:GB;united kingdom:GB;uk:GB;equatorial guinea:GQ;"
    "eritrea:ER;estonia:EE;ethiopia:ET;fiji:FJ;finland:FI;france:FR;french guiana:GF;"
    "gabon:GA;gambia:GM;georgia:GE;germany:DE;ghana:GH;greece:GR;grenada:GD;guadeloupe:GP;"
    "guatemala:GT;guinea:GN;guinea-bissau:GW;guyana:GY;haiti:HT;honduras:HN;hong kong:HK;"
    "hungary:HU;iceland:IS;india:IN;indonesia:ID;iran:IR;iraq:IQ;ireland:IE;israel:IL;"
    "italy:IT;jamaica:JM;japan:JP;jordan:JO;kazakhstan:KZ;kenya:KE;kosovo:XK;kuwait:KW;"
    "kyrgyzstan:KG;laos:LA;latvia:LV;lebanon:LB;lesotho:LS;liberia:LR;libya:LY;lithuania:LT;"
    "luxembourg:LU;macao:MO;macau:MO;madagascar:MG;malawi:MW;malaysia:MY;maldives:MV;"
    "mali:ML;mauritania:MR;mauritius:MU;mexico:MX;moldova:MD;monaco:MC;mongolia:MN;"
    "montenegro:ME;montserrat:MS;morocco:MA;mozambique:MZ;myanmar:MM;namibia:NA;nepal:NP;"
    "netherlands:NL;new caledonia:NC;new zealand:NZ;nicaragua:NI;niger:NE;nigeria:NG;"
    "north macedonia:MK;northern macedonia:MK;macedonia:MK;norway:NO;oman:OM;pakistan:PK;"
    "palestine:PS;panama:PA;papua:PG;papua new guinea:PG;paraguay:PY;peru:PE;philippines:PH;"
    "poland:PL;portugal:PT;puerto rico:PR;qatar:QA;reunion:RE;romania:RO;russia:RU;"
    "rwanda:RW;saint kitts and nevis:KN;saint lucia:LC;saint vincent:VC;sao tome:ST;"
    "saudi arabia:SA;senegal:SN;serbia:RS;seychelles:SC;sierra leone:SL;singapore:SG;"
    "slovakia:SK;slovenia:SI;somalia:SO;south africa:ZA;south korea:KR;south sudan:SS;"
    "spain:ES;sri lanka:LK;sudan:SD;suriname:SR;swaziland:SZ;eswatini:SZ;sweden:SE;"
    "switzerland:CH;syria:SY;taiwan:TW;tajikistan:TJ;tanzania:TZ;thailand:TH;"
    "timor-leste:TL;togo:TG;trinidad and tobago:TT;trinidad:TT;tunisia:TN;turkey:TR;"
    "turkmenistan:TM;uganda:UG;ukraine:UA;united arab emirates:AE;uae:AE;uruguay:UY;"
    "usa:US;united states:US;uzbekistan:UZ;venezuela:VE;vietnam:VN;yemen:YE;zambia:ZM;"
    "zimbabwe:ZW"
)

NAME_TO_ISO: dict[str, str] = {}
for _pair in COUNTRY_ISO_DATA.split(";"):
    _n, _c = _pair.rsplit(":", 1)
    NAME_TO_ISO[_n.strip()] = _c.strip()
ISO_KEYS_LONGEST = sorted(NAME_TO_ISO, key=len, reverse=True)


def flag_emoji(code: str) -> str:
    if not code or len(str(code)) != 2 or not code.isalpha():
        return "🌐"
    try:
        return "".join(chr(ord(c.upper()) + 127397) for c in str(code))
    except Exception:
        return "🌐"


def iso_from_name(name: str) -> str:
    if not name:
        return ""
    norm = " ".join(name.lower().strip().split())
    if norm in NAME_TO_ISO:
        return NAME_TO_ISO[norm]
    if "congo" in norm:
        return "CD" if ("dem" in norm or "kinshasa" in norm) else "CG"
    for key in ISO_KEYS_LONGEST:
        if len(key) >= 5 and key in norm:
            return NAME_TO_ISO[key]
    return ""


ISO_TO_NAME: dict[str, str] = {}
for _name_k, _iso_v in NAME_TO_ISO.items():
    if _iso_v not in ISO_TO_NAME or len(_name_k) > len(ISO_TO_NAME[_iso_v]):
        ISO_TO_NAME[_iso_v] = _name_k.title()
ISO_TO_NAME.update({"US": "USA", "GB": "United Kingdom", "AE": "UAE", "CD": "DR Congo"})


def country_name_from_iso(code: str, fallback: str = "") -> str:
    iso = (code or "").upper().strip()
    if iso in ISO_TO_NAME:
        return ISO_TO_NAME[iso]
    return fallback or iso or "Unknown"


@dataclass
class Settings:
    bot_token: str = ""
    bot_name: str = "Revulet Digital Store"
    bot_tagline: str = "Your premium destination for fast, reliable, and automated account purchases."
    brand_handle: str = "@REVULET"
    owner_url: str = "https://t.me/REVULET"
    support_contact: str = "@REVULET"
    updates_url: str = "https://t.me/Geniunes"
    about_url: str = "https://revulet.cv"
    reputation_line: str = (
        "Strategic Oversight of Digital Ventures & Enterprises: @Eswins | "
        "Presence: revulet.cv | Reputation: @Geniunes | @cretie"
    )
    store_banner_url: str = ""
    admin_banner_url: str = ""
    tos_url: str = "https://revulet.cv"
    admin_ids: set[int] = field(default_factory=set)

    # Optional OTP provider (Server 1)
    sms_api_key: str = ""
    sms_base_url: str = "https://api.tiger-sms.com/stubs/handler_api.php"

    # LZT Market API (https://prod-api.lzt.market /telegram?order_by=price_to_up)
    lzt_token: str = ""
    lzt_api_url: str = "https://prod-api.lzt.market"
    lzt_default_order: str = "price_to_up"
    lzt_status_url: str = "https://status.lolz.live"
    lzt_ssl_verify: bool = True
    default_rub_to_inr: float = 1.15
    default_lzt_margin_pct: float = 15.0

    # Defaults for payment methods
    default_usd_to_inr: float = 100.0
    default_margin_inr: float = 8.0
    default_qr1: str = ""
    default_qr2: str = ""
    default_upi_id: str = ""
    stars_enabled: bool = False

    # Force join channels
    force_join_chats: list[str] = field(default_factory=list)
    force_join_links: list[str] = field(default_factory=list)

    # Database & Security
    db_path: str = str(BASE_DIR / "store_bot.db")
    encryption_key: str = ""
    key_file: str = str(BASE_DIR / ".secret.key")
    command_cooldown_sec: float = 0.7

    # GitHub private backup (optional)
    github_token: str = ""
    github_repo: str = ""
    backup_interval_min: int = 10

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            bot_name=os.getenv("BOT_NAME", "Revulet Digital Store").strip(),
            bot_tagline=os.getenv(
                "BOT_TAGLINE",
                "Your premium destination for fast, reliable, and automated account purchases.",
            ).strip(),
            brand_handle=os.getenv("BRAND_HANDLE", "@REVULET").strip(),
            owner_url=os.getenv("OWNER_URL", "https://t.me/REVULET").strip(),
            support_contact=os.getenv("SUPPORT_CONTACT", "@REVULET").strip(),
            updates_url=os.getenv("UPDATES_URL", "https://t.me/Geniunes").strip(),
            about_url=os.getenv("ABOUT_URL", "https://revulet.cv").strip(),
            reputation_line=os.getenv(
                "REPUTATION_LINE",
                "Strategic Oversight of Digital Ventures & Enterprises: @Eswins | "
                "Presence: revulet.cv | Reputation: @Geniunes | @cretie",
            ).strip(),
            store_banner_url=os.getenv("STORE_BANNER_URL", "").strip(),
            admin_banner_url=os.getenv("ADMIN_BANNER_URL", "").strip(),
            tos_url=os.getenv("TOS_URL", "https://revulet.cv").strip(),
            admin_ids=_parse_int_set(os.getenv("ADMIN_IDS", "")),
            sms_api_key=os.getenv("SMS_API_KEY", "").strip(),
            sms_base_url=os.getenv(
                "SMS_BASE_URL", "https://api.tiger-sms.com/stubs/handler_api.php"
            ).strip(),
            lzt_token=os.getenv("LZT_MARKET_TOKEN", os.getenv("LOLZ_TOKEN", "")).strip(),
            lzt_api_url=os.getenv("LZT_MARKET_API_URL", "https://prod-api.lzt.market").strip().rstrip("/"),
            lzt_default_order=os.getenv("LZT_DEFAULT_ORDER", "price_to_up").strip() or "price_to_up",
            lzt_status_url=os.getenv("LZT_STATUS_URL", "https://status.lolz.live").strip().rstrip("/"),
            lzt_ssl_verify=os.getenv("LZT_SSL_VERIFY", "1").strip() not in ("0", "false", "False"),
            default_rub_to_inr=float(os.getenv("DEFAULT_RUB_TO_INR", "1.15") or 1.15),
            default_lzt_margin_pct=float(os.getenv("DEFAULT_LZT_MARGIN_PCT", "15") or 15),
            default_usd_to_inr=float(os.getenv("DEFAULT_USD_TO_INR", "100") or 100),
            default_margin_inr=float(os.getenv("DEFAULT_MARGIN_INR", "8") or 8),
            default_qr1=os.getenv("DEFAULT_QR1", "").strip(),
            default_qr2=os.getenv("DEFAULT_QR2", "").strip(),
            default_upi_id=os.getenv("DEFAULT_UPI_ID", "").strip(),
            stars_enabled=False,
            force_join_chats=_parse_csv(os.getenv("FORCE_JOIN_CHATS", "")),
            force_join_links=_parse_csv(os.getenv("FORCE_JOIN_LINKS", "")),
            db_path=_resolve_path(os.getenv("DB_PATH", "store_bot.db"), "store_bot.db"),
            encryption_key=os.getenv("SESSION_ENCRYPTION_KEY", "").strip(),
            key_file=_resolve_path(os.getenv("ENCRYPTION_KEY_FILE", ".secret.key"), ".secret.key"),
            command_cooldown_sec=float(os.getenv("COMMAND_COOLDOWN_SEC", "0.7") or 0.7),
            github_token=os.getenv("GITHUB_TOKEN", "").strip(),
            github_repo=os.getenv("GITHUB_REPO", "").strip().strip("/"),
            backup_interval_min=max(2, int(os.getenv("BACKUP_INTERVAL_MIN", "10") or 10)),
        )


def format_tos(settings: Settings) -> str:
    return (
        f"{tg_emoji('shield')} <b>TERMS OF SERVICE</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{tg_emoji('ban')} <b>NO REFUNDS</b>\n"
        f"All delivered orders are final. Failed market purchases or timed-out OTPs are auto-refunded.\n\n"
        f"{tg_emoji('warn')} <b>SUB-₹14 / HIGH-RISK RULE</b>\n"
        f"Low-cost accounts priced below ₹14 carry no warranty for login failures or logouts.\n\n"
        f"{tg_emoji('shield')} <b>NO RE-LOGINS</b>\n"
        f"Sessions are delivered once. Secure your purchased session or reset authorizations promptly.\n\n"
        f"{tg_emoji('bolt')} <b>SUPPORT</b>\n"
        f"Contact {settings.support_contact} ({settings.about_url}) for help.\n\n"
        f"<i>{settings.reputation_line}</i>"
    )
