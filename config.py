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
    "whatsapp": ("5974439408705740185", "💬"),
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
    "ID": "5224405893960969756",
    "NP": "5294458756178924088",
    "PH": "5291798075478661634",
    "GH": "5294347396266873249",
    "IL": "5294069056616289553",
    "MM": "5294254478944393569",
    "TR": "5293993400767367408",
    "AF": "5291937511591925566",
    "CO": "5294010206974397371",
    "DO": "5294522197140857947",
    "EG": "5293992082212409502",
    "NG": "5294456308047563965",
    "PK": "5291825606219029010",
    "UG": "5294192317882716626",
    "VE": "5294476442854247878",
    "YE": "5294058972033076492",
    "MA": "5292108962391414885",
    "SO": "5294058817414255960",
    "AR": "5292208210495689627",
    "BR": "5291892229751723900",
    "CV": "5292203503211535593",
    "CG": "5294035229453865597",
    "MX": "5294535073452809778",
    "ZA": "5294325281480266304",
    "LK": "5292102670264328257",
    "TZ": "5292146096678658977",
    "TH": "5293994384314882755",
    "ET": "5292245976143124155",
    "HN": "5291901034434682297",
    "DZ": "5294048127240655242",
    "AO": "5294516785482062829",
    "CA": "5292290347450259214",
    "EC": "5292083733753517221",
    "JP": "5291799063321139445",
    "JO": "5291988613112814801",
    "KE": "5292111852904416801",
    "MG": "5291991568050312348",
    "MW": "5294241881805312589",
    "MZ": "5294086708931874940",
    "PA": "5291959935616178405",
    "PT": "5294436555492973610",
    "SN": "5292087023698466689",
    "ZM": "5294100109229838880",
    "ZW": "5294422158762592930",
    "CL": "5294231037012888049",
    "IR": "5294220170745630736",
    "CI": "5293991322003200135",
    "LB": "5294193108156699621",
    "NI": "5294240825243358100",
    "RW": "5294191265615729158",
    "UZ": "5294217645304864345",
    "CM": "5291997306126626950",
    "CU": "5291963947115631526",
    "CD": "5224398158724871677",
    "MY": "5291858351049696702",
    "ML": "5292086972158858331",
    "MU": "5294127824653797277",
    "TN": "5294484680601521871",
    "GT": "5294336633078831209",
    "HT": "5292045130587462814",
    "TG": "5294097669688415562",
    "TM": "5294098958178603764",
    "BJ": "5293984969746566866",
    "BF": "5294153164960848949",
    "IQ": "5294325010897327367",
    "NA": "5292021761670404922",
    "SD": "5294177148058228060",
    "SY": "5294013428199869487",
    "BO": "5294201479047957700",
    "GE": "5294349389131697267",
    "RO": "5294107724206856227",
    "BW": "5294026179957772585",
    "CR": "5292063805105263554",
    "DJ": "5294127214768468283",
    "GA": "5294321325815389139",
    "GN": "5291892096607739008",
    "IT": "5291826830284709120",
    "LY": "5291858711826946840",
    "NE": "5291809418487290691",
    "PE": "5292099427564018941",
    "SA": "5294163983983463099",
    "VN": "5294235963340379688",
    "BI": "5294051631933967760",
    "KH": "5294225191562400452",
    "GM": "5294399820637688352",
    "LA": "5291981530711746037",
    "MV": "5292004203844097218",
    "MQ": "5281027792148909351",
    "MR": "5294429743674840973",
    "MN": "5294316532631883496",
    "PG": "5291917995260533077",
    "PY": "5294525611639852679",
    "PR": "5292121516580820347",
    "ES": "5294513087515216901",
    "SR": "5294396668131692138",
    "TJ": "5294120269806328883",
    "UY": "5291928449210932974",
    "LC": "5222000927023577045",
    "SS": "5224618146949773268",
    "BS": "5294031587321600012",
    "TD": "5291780728105753403",
    "SZ": "5294312482477724867",
    "JM": "5294505107465982830",
    "LR": "5291793810576137439",
    "NL": "5291917797692042265",
    "AE": "5294314831824835370",
    "BB": "5294526187165471742",
    "KM": "5294351381996521508",
    "SV": "5294337307388695687",
    "FJ": "5221962676044838178",
    "FR": "5291817660529533837",
    "GD": "5222234560359577687",
    "GW": "5294409819321550432",
    "GY": "5292062692708736193",
    "KZ": "5294227175837290463",
    "KG": "5292091954320922577",
    "LS": "5292040693886247604",
    "OM": "5291813666209946812",
    "PS": "5294289826525238172",
    "SC": "5291891186074672309",
    "SL": "5294494314213167952",
    "TW": "5294095745543069603",
    "TT": "5294362935458548705",
    "GQ": "5292170045416297012",
    "AU": "5294444247779399477",
    "BG": "5294308947719640437",
    "FI": "5294049961191690629",
    "PL": "5292190970496963836",
    "SE": "5291737091238026321",
    "CF": "5294210571493724819",
    "DK": "5294531860817268837",
    "IE": "5294471971793293647",
    "RS": "5294458584380230360",
    "CH": "5291791748991835084",
    "AL": "5294202819077756005",
    "AT": "5291975174160145850",
    "AZ": "5294323533428579078",
    "EE": "5291951143818123103",
    "HK": "5292166459118606932",
    "XK": "5222197129719592160",
    "AD": "5294215205763434181",
    "AM": "5291978717508164018",
    "BE": "5291774466043435275",
    "HR": "5291999676948569127",
    "CZ": "5294242852467923382",
    "DE": "5292013274815028523",
    "GR": "5291948395039054764",
    "HU": "5294229581018975260",
    "LT": "5294343084119708700",
    "LU": "5294423709245787718",
    "MD": "5294158486425325375",
    "MK": "5294023611567332075",
    "QA": "5292166360334357676",
    "UA": "5294263837678131580",
    "KW": "5292066437920218075",
    "NO": "5291761718580502030",
    "SI": "5294279359689938006",
    "NZ": "5294189019347833274",
    "BA": "5224496092569155254",
    "SG": "5294451304410663668",
    "BN": "5292098293692650297",
    "ST": "5292183188016222701",
    "SK": "5294538440707166931",
    "BT": "5294121983498277263",
    "LV": "5292236016113966127",
    "CY": "5294062721539526918",
    "DM": "5294485513825178032",
    "BH": "5294108398516720753",
    "KR": "5294408281723262763",
    "TO": "5294283689016973348",
    "VU": "5294448585696368047",
    "MT": "5294532213004588353",
    "TL": "5224515905253291409",
    "IS": "5294354358408859664",
    "VC": "5224541228380467535",
    "KI": "5294538934628405146",
    "BZ": "5294171848068584842",
    "MC": "5294378161117614233",
    "WS": "5224660353593387686",
    "ME": "5224463399278096980",
    "AG": "5294005972136647964",
    "AW": "5294007002928798927",
    "GI": "5292055799286224027",
    "BY": "5294134426018536120",
    "ER": "5291922054004625949",
    "IM": "5294318478252070646",
    "LI": "5292048742654957785",
    "MH": "5294180730060954484",
    "FM": "5291838156113470124",
    "NR": "5294463274484521342",
    "KP": "5294193812531333564",
    "RU": "5294335323113807278",
    "SM": "5292147350809106831",
    "SB": "5294283890880433237",
    "VA": "5222420266155520507",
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
