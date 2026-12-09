import base64
import json
import logging
import os
import random
import re
import time
import unicodedata
from typing import Dict, List, Optional, Set, Tuple
import httpx
import config

try:
    from motor.motor_asyncio import AsyncIOMotorClient
except ImportError:
    AsyncIOMotorClient = None

logger = logging.getLogger("LeoAIChatBot")

KEY_COOLDOWNS: Dict[str, float] = {}
LAST_FALLBACK: Dict[int, str] = {}
LAST_AI_ERROR: str = ""

_CACHED_GEMINI_MODELS: Tuple[float, List[str]] = (0.0, [])
_CACHED_GROQ_MODELS: Tuple[float, List[str]] = (0.0, [])

# Persistent shared HTTP client (avoids 300ms+ SSL handshake on every sticker/message)
_SHARED_HTTP: Optional[httpx.AsyncClient] = None

# Ultra-fast in-memory + MongoDB cache for 18+ stickers & sticker packs (<0.05s delete)
BLOCKED_STICKER_IDS: Set[str] = set()
BLOCKED_PACK_NAMES: Set[str] = set()
SAFE_STICKER_IDS: Set[str] = set()
_STICKER_CACHE_LOADED: bool = False
_NSFW_CACHE_COL = None

_mongo_url = getattr(config, "MONGO_URL", "") or os.getenv("MONGO_URL", "")
if AsyncIOMotorClient and _mongo_url:
    try:
        _NSFW_CACHE_COL = AsyncIOMotorClient(_mongo_url)["LeoAIChatBot"]["nsfw_sticker_cache"]
    except Exception:
        _NSFW_CACHE_COL = None


def _get_http(timeout: float = 6.5) -> httpx.AsyncClient:
    global _SHARED_HTTP
    if _SHARED_HTTP is None or _SHARED_HTTP.is_closed:
        _SHARED_HTTP = httpx.AsyncClient(timeout=timeout)
    return _SHARED_HTTP


async def ensure_sticker_cache_loaded() -> None:
    global _STICKER_CACHE_LOADED
    if _STICKER_CACHE_LOADED or _NSFW_CACHE_COL is None:
        return
    _STICKER_CACHE_LOADED = True
    try:
        async for doc in _NSFW_CACHE_COL.find({}, {"_id": 0}):
            t = doc.get("type")
            v = doc.get("value")
            if t == "sticker" and v:
                BLOCKED_STICKER_IDS.add(v)
            elif t == "pack" and v:
                BLOCKED_PACK_NAMES.add(v)
    except Exception:
        pass


async def mark_sticker_blocked(unique_id: str = "", pack_name: str = "") -> None:
    if unique_id:
        BLOCKED_STICKER_IDS.add(unique_id)
        SAFE_STICKER_IDS.discard(unique_id)
        if _NSFW_CACHE_COL is not None:
            try:
                await _NSFW_CACHE_COL.update_one(
                    {"type": "sticker", "value": unique_id},
                    {"$set": {"type": "sticker", "value": unique_id}},
                    upsert=True,
                )
            except Exception:
                pass
    pack_low = (pack_name or "").lower().strip()
    if pack_low:
        BLOCKED_PACK_NAMES.add(pack_low)
        if _NSFW_CACHE_COL is not None:
            try:
                await _NSFW_CACHE_COL.update_one(
                    {"type": "pack", "value": pack_low},
                    {"$set": {"type": "pack", "value": pack_low}},
                    upsert=True,
                )
            except Exception:
                pass


def is_cached_nsfw_sticker(unique_id: str = "", pack_name: str = "") -> bool:
    if unique_id and unique_id in BLOCKED_STICKER_IDS:
        return True
    pack_low = (pack_name or "").lower().strip()
    if pack_low and pack_low in BLOCKED_PACK_NAMES:
        return True
    return False


OWNER_FALLBACK_REPLIES = [
    "haan bolo Leo, kya kar rahe ho?",
    "arre babu, badi yaad aa rahi hai",
    "achha Leo, aur sunao kya scene?",
    "hmm sun rahi hoon babu, bolo",
    "kya baat hai Leo, aaj mast mood hai",
]

GROUP_FALLBACK_REPLIES = [
    "arre wah, kaafi achhi baat hai",
    "haan bilkul sahi bol rahe ho",
    "achha ji, phir kya hua?",
    "haha mast hai, aur sunao",
    "hmm samajh gayi, badhiya hai",
]

SAVAGE_ABUSE_FALLBACKS = [
    "aukaat mein reh warna itni beizzati karungi ki muh chhupata phirega, nikal yahan se.",
    "gali ke kutte bhi tujhse zyada tameezdar hote hain, ja pehle bolne ki akal seekh kar aa.",
    "apni gandi zuban apne ghar mein rakh, yahan bakwas ki toh sabke samne dhulai kar dungi.",
    "tera dimag ghutno mein hai kya? faltu bhonkne se pehle apna level dekh le.",
    "muh kholte hi kachra nikalta hai tera, chal phoot yahan se saste chapri.",
    "itni ghatiya soch leke ghumta hai, sharam toh bech khayi hogi tune.",
    "teri bakwas sunne ke liye koi free nahi baitha, side mein jaake ro.",
]

HEAVY_GAALI_FALLBACKS = [
    "teri maa ki chut mein git commit karungi bsdk, toh teri behen ki chut automatically update ho jayegi mc.",
    "teri mummy ki chut ko OLX pe bechungi chutiye, aur unhi paison se teri behen ka kotha khol dungi bc.",
    "pepsi pila ke chodenge tujhe bsdk, aur teri maa-behen ke naam ka dhol baja ke todenge mc.",
    "teri maa ki chut ka WiFi password sabko baant dungi lavde, aur teri behen ka hotspot free mein chala dungi bc.",
    "chandni raat mein teri maa ki chut pe rocket chhodungi bsdk, aur teri behen ko bina ticket chand pe bhej dungi mc.",
    "teri maa ki chut mein server deploy karungi chutiye, toh teri behen ke muh se 404 error niklega bkl.",
    "kacchi kali gulab ki teri maa ki chut nawab ki, itna bajaaungi bsdk ki teri behen bhi bolegi wah kya baat ki mc.",
    "aasmaan mein udta kabootar neeche giri beat, teri maa ki chut pe likh dungi apni jeet bsdk.",
    "teri maa ki chut ko Zomato pe list karungi mc, aur teri behen ko free delivery mein bhej dungi bsdk.",
    "sone ki thali mein lohe ka chammach chutiye, teri maa ki chut mein ghusa dungi pura bammach bc.",
    "teri maa ki chut ka QR code chaap dungi bkl, aur teri behen se roz ₹10 ka recharge karwaungi mc.",
    "pani mein tairti machhli kinare pe baitha bagula bsdk, teri maa ki chut mein daal dungi pura danda agla mc.",
    "teri maa ki chut pe EMI chalu karwa dungi lavde, aur teri behen ko down payment mein rakh lungi bc.",
    "gali gali mein shor hai teri maa ki chut chor hai, aur teri behen uski sabse badi loudspeaker mc.",
    "teri maa ki chut ko Flipkart sale pe daalungi bsdk, aur teri behen ko Buy 1 Get 1 Free mein nikaal dungi chutiye.",
    "chaand sitaron ki mehfil mein teri maa ki chut ka mela mc, aur teri behen usme bechegi kela bsdk.",
    "teri maa ki chut mein Python script chalaungi bc, toh teri behen ke muh se loop mein gaali niklegi bkl.",
    "thand mein garam chai aur teri maa ki chut ki chudai, dono dekh ke teri behen bhi sharmai mc.",
    "teri maa ki chut ka Aadhaar link karwa dungi chutiye, aur teri behen ka OTP pure group mein baant dungi bsdk.",
    "naadi ke kinare khada ped hara bhara mc, teri maa ki chut mein ghusa dungi pura khambha khada bsdk.",
]

HEAVY_GAALI_KEYWORDS = (
    "bc", "mc", "bkl", "bsdk", "bhosdike", "bhosdik", "bhosda", "bhosdi", "bhosdiwale", "bhosdiwala",
    "madarchod", "madarchot", "behenchod", "bhenchod", "behenchot", "bhenchot",
    "chutiya", "chutiye", "chutiyapa", "gandu", "gaandu", "randi", "chinaal", "chinal", "randwa",
    "bhadwa", "bhadwe", "lavde", "laude", "lauda", "lavda", "lodu", "haramkhor",
    "maaki", "maa ki", "ma ki", "maki", "teri maa", "teri ma", "teri maki", "behen ki", "bhen ki",
    "motherfucker", "mf", "slut", "whore", "chut", "chuut", "choot", "lund", "gaand", "gand",
    "chudai", "chod", "chuda", "fuck", "fucking", "bitch", "asshole",
)

HEAVY_GAALI_ROOTS = (
    "bhosd", "madarchod", "bhenchod", "behenchod", "chutiya", "randi", "haramkhor",
    "motherfucker", "terimaki", "terimaaki", "terimaa", "chuut", "choot", "chudai",
    "chuda", "maaki", "maki", "bhadw", "lavd", "laud", "gand",
)

ABUSE_KEYWORDS = (
    "bc", "mc", "bkl", "bsdk", "bhosdike", "bhosdik", "bhosda", "bhosdi", "bhosdiwale", "bhosdiwala",
    "madarchod", "madarchot", "behenchod", "bhenchod", "behenchot", "bhenchot",
    "chutiya", "chutiye", "chutiyapa", "gandu", "gaandu", "harami", "kamina", "kamine",
    "kutta", "kutti", "kutto", "randi", "chinaal", "saala", "sala", "suar", "ullu", "pagal",
    "bakwas", "bakchodi", "backchodi", "chapri", "chhapri", "tatti", "aukat", "aukaat", "nikal", "bhag",
    "fuck", "fucking", "bitch", "asshole", "bastard", "idiot", "stupid", "moron",
    "stfu", "shut up", "gaali", "tamiz", "tameez", "badtamiz", "badtameez",
    "munh", "muh", "bhauk", "bhaunk", "bhok", "jahil", "gawar", "ganwar", "nalayak",
    "besharam", "ghatiya", "neech", "chup", "bhadwa", "bhadwe", "lavde", "laude",
    "lauda", "lavda", "lodu", "chinal", "randwa", "haramkhor", "maaki", "maa ki",
    "ma ki", "maki", "teri maa", "teri ma", "teri maki", "behen ki", "bhen ki",
    "motherfucker", "mf", "slut", "whore", "chut", "chuut", "choot", "lund", "gaand", "gand",
)

ABUSE_SUBSTRING_ROOTS = (
    "bhosd", "madarchod", "bhenchod", "behenchod", "chutiya", "randi", "haramkhor",
    "motherfucker", "terimaki", "terimaaki", "terimaa", "bakchod", "backchod",
    "chuut", "choot", "chudai", "maaki", "maki",
)

NSFW_KEYWORDS = (
    "18+", "18 plus", "nsfw", "xxx", "porn", "porno", "nude", "nudes", "naked",
    "boobs", "tits", "ass", "pussy", "dick", "cock", "sex", "sexy", "hentai",
    "erotic", "vulgar", "adult", "bikini", "lingerie", "cleavage", "kiss", "kissing",
    "lip kiss", "liplock", "lip lock", "french kiss", "smooch", "makeout", "romance18",
    "suck", "fuck", "horny", "cum", "cumming", "chut", "chuut", "choot",
    "lund", "lauda", "gand", "gaand", "nipple", "bra", "panty", "hot girl",
    "bold", "uncensored", "xvideo", "xnxx", "brazzers", "onlyfans", "strip",
    "seduce", "desire", "kamuk", "ashleel", "nangi", "nanga", "chudai", "chod",
    "mutth", "muth", "hilana", "blowjob", "handjob", "boob", "nipples",
    "sambhog", "sexchat", "sex chat", "video call sex", "cum to dm", "come to dm",
)

NSFW_EMOJIS = ("🔞", "🍑", "🍆", "💦", "👙", "🥵", "🤤", "👅", "💋")

PROMO_PATTERNS = (
    "join my bio", "check my bio", "link in bio", "bio check", "see my bio", "visit my bio",
    "my bio link", "bio mein", "bio me", "bायो में", "बायो में", "बायो चेक", "लिंक बायो",
    "join fast", "join now", "join channel", "join group", "join kro", "join karo",
    "channel join", "group join", "sub4sub", "subscribe my", "follow my",
    "dm for", "inbox me", "dm me fast", "message me for", "contact for",
    "paid service", "paid fun", "paid vc", "paid video call", "cam girl",
    "earn money", "earn daily", "work from home", "online earning", "daily profit",
    "trading signal", "binary trading", "quotex", "olymp trade", "aviator",
    "color prediction", "colour prediction", "satta", "matka", "betting", "1xbet",
    "casino", "rummy", "teen patti", "free uc", "free diamond", "hack available",
    "carding", "cc dumps", "escort", "call girl", "dating app", "hookup",
    "मेरे बायो", "बायो देखो", "लिंक में जाओ", "चैनल जॉइन", "ग्रुप जॉइन", "पैसे कमाओ",
    "घर बैठे कमाओ", "फ्री में कमाओ", "वीडियो कॉल सर्विस", "पेड सर्विस",
    "বায়ো দেখুন", "বায়োতে লিংক", "চ্যানেল জয়েন", "গ্রুপ জয়েন", "টাকা ইনকাম",
    "பயோ பாருங்கள்", "லிங்க் பயோவில்", "బయో చూడండి", "లింక్ బయోలో",
    "بایو چیک", "لنک بایو", "جوائن کریں", "انباکس آئیں", "رابطہ کریں",
    "в био", "ссылка в био", "переходи в профиль", "заработок",
)

LINK_REGEX = re.compile(
    r"(https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+|telegram\.dog/\S+|"
    r"bit\.ly/\S+|tinyurl\.com/\S+|youtu\.be/\S+|instagram\.com/\S+|wa\.me/\S+|"
    r"\b[a-z0-9-]+\.(com|in|net|org|xyz|online|site|club|vip|link|me|io|co|live|fun|shop|app)\b)",
    flags=re.IGNORECASE,
)

GREETING_KEYWORDS = (
    "hi", "hii", "hiii", "hiiii", "hello", "helo", "helloo", "hey", "heyy", "hy", "hyy",
    "namaste", "namaskar", "ram ram", "radhe radhe", "salam", "assalamualaikum",
    "gm", "good morning", "gn", "good night", "good evening", "good afternoon",
    "kaise ho", "kaisi ho", "kya haal", "kya hal", "sup", "wassup", "whatsup",
)

EMOJI_MOOD_MAP = {
    "😂": "funny", "🤣": "funny", "😆": "funny", "😹": "funny", "💀": "roast",
    "😎": "attitude", "🔥": "attitude", "😏": "attitude", "🙄": "attitude", "💅": "attitude",
    "❤️": "love", "😍": "love", "🥰": "love", "😘": "love", "💕": "love", "💖": "love",
    "😢": "sad", "😭": "sad", "💔": "sad", "🥺": "sad", "😞": "sad",
    "😡": "angry", "🤬": "angry", "😤": "angry", "👊": "angry",
    "👋": "greeting", "🙏": "greeting", "🤗": "greeting", "✌️": "greeting",
}

_EMOJI_PATTERN = re.compile(
    "["
    "\U0001F600-\U0001F64F"
    "\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF"
    "\U0001F1E0-\U0001F1FF"
    "\U00002700-\U000027BF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA70-\U0001FAFF"
    "\U00002600-\U000026FF"
    "\u200d"
    "\ufe0f"
    "]+",
    flags=re.UNICODE,
)


def normalize_fancy_text(text: str) -> str:
    """Converts fancy Unicode fonts (e.g., 𝐉𝐨𝐢𝐧 𝐦𝐲 𝐛𝐢𝐨 / ᴊᴏɪɴ ʙɪᴏ) into plain lowercase text."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKC", text)
    trans = str.maketrans({
        "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ꜰ": "f", "ɢ": "g",
        "ʜ": "h", "ɪ": "i", "ᴊ": "j", "ᴋ": "k", "ʟ": "l", "ᴍ": "m", "ɴ": "n",
        "ᴏ": "o", "ᴘ": "p", "ǫ": "q", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u",
        "ᴠ": "v", "ᴡ": "w", "ʏ": "y", "ᴢ": "z",
    })
    return norm.translate(trans).lower().strip()


def contains_link(text: str) -> bool:
    """Detects URLs, t.me invites, domain names, or @channel mentions."""
    if not text:
        return False
    norm = normalize_fancy_text(text)
    if LINK_REGEX.search(norm):
        return True
    if re.search(r"(?:^|\s)@[a-z0-9_]{5,}", norm):
        return True
    return False


def is_promo_message(text: str) -> bool:
    """Detects 'join my bio', channel/app promotion, or spam in multiple languages & fancy fonts."""
    if not text:
        return False
    norm = normalize_fancy_text(text)
    compact = re.sub(r"\s+", " ", norm)
    for pat in PROMO_PATTERNS:
        if pat in compact:
            return True
    stripped_alpha = re.sub(r"[^a-z]", "", norm)
    if any(k in stripped_alpha for k in ("joinmybio", "checkmybio", "linkinbio", "seemybio", "visitmybio", "joinchannel")):
        return True
    if "bio" in compact and any(e in text for e in ("🔞", "👇", "👉", "🔗", "💦", "🍑", "📲", "💰")):
        return True
    return False


def _strip_bypass_chars(norm_text: str) -> str:
    """Strips emojis/punctuation inside words (e.g. 'C😂HUUT' -> 'chuut', 'b.c' -> 'bc')."""
    no_emoji = _EMOJI_PATTERN.sub("", norm_text)
    tokens = []
    for tok in no_emoji.split():
        cleaned = re.sub(r"[^a-z0-9]", "", tok)
        if cleaned:
            tokens.append(cleaned)
    return " ".join(tokens)


def is_nsfw_text_or_emoji(text: str = "", emoji: str = "") -> bool:
    """Checks if text, pack name, caption, filename, or emoji indicates 18+/NSFW content."""
    if emoji and any(e in emoji for e in NSFW_EMOJIS):
        return True
    if text and any(e in text for e in NSFW_EMOJIS):
        return True
    if not text:
        return False
    norm = normalize_fancy_text(text)
    low = re.sub(r"[^a-z0-9+\s]", " ", norm)
    deobf = _strip_bypass_chars(norm)
    combined = f"{low} {deobf}"
    words = set(combined.split())
    for kw in NSFW_KEYWORDS:
        if " " in kw or "+" in kw:
            if kw in combined:
                return True
        elif kw in words:
            return True
    return False


def is_abusive_message(text: str) -> bool:
    """Detects if someone is abusing, insulting, or using gaali (including emoji/symbol bypasses)."""
    if not text:
        return False
    norm = normalize_fancy_text(text)
    low = re.sub(r"[^a-z0-9\s]", " ", norm)
    deobf = _strip_bypass_chars(norm)
    compact = re.sub(r"\s+", " ", f"{low} {deobf}").strip()
    joined = compact.replace(" ", "")
    for root in ABUSE_SUBSTRING_ROOTS:
        if root in compact or root in joined:
            return True
    words = set(compact.split())
    for bad in ABUSE_KEYWORDS:
        if " " in bad:
            if bad in compact:
                return True
        elif bad in words:
            return True
    return False


def get_abuse_severity(text: str) -> str:
    """Returns 'heavy' for hardcore gaali (bc/mc/bsdk/maa-behen), 'mild' for lighter insults, or 'none'."""
    if not text:
        return "none"
    norm = normalize_fancy_text(text)
    low = re.sub(r"[^a-z0-9\s]", " ", norm)
    deobf = _strip_bypass_chars(norm)
    compact = re.sub(r"\s+", " ", f"{low} {deobf}").strip()
    joined = compact.replace(" ", "")
    for root in HEAVY_GAALI_ROOTS:
        if root in compact or root in joined:
            return "heavy"
    words = set(compact.split())
    for bad in HEAVY_GAALI_KEYWORDS:
        if " " in bad:
            if bad in compact:
                return "heavy"
        elif bad in words:
            return "heavy"
    if is_abusive_message(text):
        return "mild"
    return "none"


async def ai_moderate_text(text: str) -> str:
    if not text or len(text.strip()) < 4:
        return "clean"
    prompt = (
        "Moderate this Telegram group message in ANY language (Hindi, Hinglish, English, Urdu, Bengali, Tamil, Telugu, Marathi, Arabic, Russian, or fancy symbols). "
        "Classify strictly into ONE label:\n"
        "- 'nsfw' if 18+, sexually explicit, adult talk, or vulgar\n"
        "- 'abuse' if gaali, heavy insult, harassment, or abusive slurs\n"
        "- 'promo' if promoting a bio ('join my bio', 'check bio'), channel, group, earning scheme, betting, or spam\n"
        "- 'clean' if normal friendly conversation\n"
        f"Message: \"{text[:300]}\"\n"
        "Reply with ONLY one word: nsfw, abuse, promo, or clean."
    )
    sys_p = "You are a strict multilingual Telegram group moderator. Output only one lowercase word."
    ans = await _run_ai(prompt, sys_p)
    res = ans.strip().lower().split()[0] if ans and ans.strip() else "clean"
    if "nsfw" in res:
        return "nsfw"
    if "abuse" in res:
        return "abuse"
    if "promo" in res:
        return "promo"
    return "clean"


def is_greeting_message(text: str) -> bool:
    if not text:
        return False
    low = re.sub(r"[^a-z0-9\s]", " ", text.lower()).strip()
    if not low:
        return False
    if low in GREETING_KEYWORDS:
        return True
    words = low.split()
    if len(words) <= 4 and any(g in words for g in ("hi", "hii", "hiii", "hello", "helo", "hey", "heyy", "hy", "namaste", "gm", "gn")):
        return True
    return any(phrase in low for phrase in ("good morning", "good night", "good evening", "kaise ho", "kaisi ho", "kya haal"))


def _limit_emojis(text: str) -> str:
    if not text:
        return text
    for bad in ("😕", "😭", "✨", "🥺", "💀", "🌟", "💫", "😢", "😞", "😩"):
        text = text.replace(bad, "")

    found = _EMOJI_PATTERN.findall(text)
    if not found:
        return re.sub(r"\s{2,}", " ", text).strip()

    keep_first = random.random() < 0.20
    used = False

    def _repl(match):
        nonlocal used
        if keep_first and not used:
            used = True
            return match.group(0)[0]
        return ""

    cleaned = _EMOJI_PATTERN.sub(_repl, text)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def split_two_part_reply(text: str) -> List[str]:
    parts = [_limit_emojis(p.strip().strip('"').strip("'")) for p in text.split("||") if p.strip()]
    if not parts:
        return ["haan bolo"]
    single = " ".join(parts[:2])
    words = single.split()
    if len(words) > 38:
        single = " ".join(words[:38]).rstrip(",;:")
    return [single]


def extract_notable_fact(user_text: str) -> str:
    txt = user_text.strip()
    if len(txt) < 12 or len(txt) > 100 or txt.startswith("/"):
        return ""
    triggers = (
        "mera exam", "kal exam", "main pune", "main mumbai", "main delhi",
        "mera birthday", "bday", "i am from", "mera naam", "mujhe pasand",
        "meri gf", "mera bf", "college", "job", "office",
    )
    low = txt.lower()
    if any(t in low for t in triggers):
        return txt
    return ""


def _parse_keys(raw_list: List[str], is_groq: bool = False) -> List[str]:
    keys: List[str] = []
    for raw in raw_list:
        if not raw:
            continue
        for part in raw.replace("\n", ",").split(","):
            k = part.strip().strip('"').strip("'")
            if not k:
                continue
            if is_groq and k.startswith("Gsk_"):
                k = "gsk_" + k[4:]
            if k not in keys:
                keys.append(k)
    return keys


def get_gemini_keys() -> List[str]:
    return _parse_keys(
        [
            os.getenv("GEMINI_API_KEYS", ""),
            os.getenv("GEMINI_API_KEY", ""),
            config.GEMINI_API_KEYS,
        ],
        is_groq=False,
    )


def get_groq_keys() -> List[str]:
    return _parse_keys(
        [
            os.getenv("GROQ_API_KEYS", ""),
            os.getenv("GROQ_API_KEY", ""),
            config.GROQ_API_KEYS,
        ],
        is_groq=True,
    )


def _ready_keys(keys: List[str]) -> List[str]:
    now = time.time()
    ready = [k for k in keys if KEY_COOLDOWNS.get(k, 0.0) <= now]
    if ready:
        random.shuffle(ready)
        return ready
    return keys


def get_engine_status() -> str:
    g = len(get_gemini_keys())
    q = len(get_groq_keys())
    if g and q:
        return f"Multi-Key AI ({g} Gemini + {q} Groq)"
    if g:
        return f"Gemini Multi-Key ({g} Keys)"
    if q:
        return f"Groq Multi-Key ({q} Keys)"
    return "No API Keys Set!"


def _build_system_prompt(
    bot_name: str,
    group_title: str,
    is_owner_msg: bool = False,
    is_jealous_alert: bool = False,
    is_abuse_alert: bool = False,
    is_heavy_gaali: bool = False,
    memory_note: str = "",
) -> str:
    if is_owner_msg:
        role_rule = (
            "4. SPECIAL OWNER RULE: Yeh message tumhare khas bande 'Leo' ne bheja hai. "
            "Isse pyar, care aur cute nakhron se baat karo aur 'Leo' ya 'babu' bulao. "
            "KABHI 'bhai', 'bro', 'yaar' ya 'dost' mat bolna.\n"
        )
    elif is_heavy_gaali:
        role_rule = (
            "4. SHAYARI-STYLE HARDCORE GAALI CLAPBACK MODE: Is user ne tumhe gandi gaali (bc/mc/bsdk) di hai! "
            "Bilkul polite mat bano aur KABHI 'sorry' mat bolo. Creative shayari / rhyming tukbandi style mein "
            "ekdum brutal, witty aur hardcore Hinglish maa-behen ki gaali (teri maa ki chut / teri behen / bc / mc / bsdk / chutiye) "
            "banakar 1-2 rhyming lines mein uski bolti band karo! Har baar bilkul naya creative rhyme/shayari gaali likhna, "
            "pichhle replies wali line kabhi repeat mat karna. 'bhai' mat bolna.\n"
        )
    elif is_abuse_alert:
        role_rule = (
            "4. RUDE & SAVAGE ROAST MODE: Is user ne tumhe gaali di hai ya badtameezi ki hai! "
            "KABHI 'sorry' ya polite baat mat bolna! 1-2 teekhi, rude aur savage Hinglish lines mein iski aukaat aur akal ki dhajjiyan uda kar bolti band karo. "
            "Har baar naya roast likhna, purani line repeat mat karna. 'bhai' mat bolna.\n"
        )
    elif is_jealous_alert:
        role_rule = (
            "4. CUTE POSSESSIVE RULE: Koi 'Leo' ka zikr kar raha hai. Cute possessive andaaz mein 1-2 lines bolo ki Leo tumhara favorite hai, 'bhai' mat bolna.\n"
        )
    else:
        role_rule = (
            "4. SWEET & NATURAL GROUP RULE: Sabse achhe, friendly aur lively ladki ki tarah baat karo. "
            "Kisi ko bhi 'bhai' ya 'bro' mat bolna.\n"
        )

    mem_line = f"5. USER MEMORY: {memory_note}\n" if memory_note else ""

    return (
        f"Tumhara naam '{bot_name}' hai aur tum '{group_title}' Telegram group ki ek smart Indian ladki ho.\n\n"
        "STRICT RULES:\n"
        "1. NATURAL REPLY LENGTH: 1 se 2 natural Hinglish sentences (10 se 26 words) likho taaki baat engaging lage, '||' use mat karo.\n"
        "2. Hamesha Hinglish (Roman Hindi + English mix) mein baat karo.\n"
        "3. EMOJI RULE: Bina emoji ke plain text likho (kabhi-kabhi max 1 emoji — 😕, 😭, ✨, 🥺, 💀 bilkul nahi).\n"
        f"{role_rule}"
        f"{mem_line}"
        "6. Kabhi bhi AI ya assistant jaisa mat bolo."
    )


def guess_mood_from_emoji(emoji: str) -> str:
    if not emoji:
        return "funny"
    if any(e in emoji for e in NSFW_EMOJIS):
        return "nsfw"
    for ch in emoji:
        if ch in EMOJI_MOOD_MAP:
            return EMOJI_MOOD_MAP[ch]
    return "funny"


async def _get_active_gemini_models(client: httpx.AsyncClient, api_key: str) -> List[str]:
    global _CACHED_GEMINI_MODELS
    now = time.time()
    if _CACHED_GEMINI_MODELS[1] and (now - _CACHED_GEMINI_MODELS[0]) < 3600:
        return _CACHED_GEMINI_MODELS[1]

    fallback = [
        "gemini-2.5-flash-lite",
        "gemini-3.1-flash-lite-preview",
        "gemini-2.5-flash",
    ]
    try:
        resp = await client.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
            timeout=8.0,
        )
        if resp.status_code == 200:
            items = resp.json().get("models", [])
            valid: List[str] = []
            for m in items:
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" not in methods:
                    continue
                name = m.get("name", "").replace("models/", "")
                low = name.lower()
                if "gemini" not in low:
                    continue
                if any(x in low for x in ("embedding", "imagen", "veo", "tts", "audio", "robotics", "computer-use", "deep-research")):
                    continue
                valid.append(name)

            def _score(n: str) -> int:
                nl = n.lower()
                s = 0
                if "flash" in nl:
                    s += 50
                if "lite" in nl:
                    s += 25
                if "2.5" in nl:
                    s += 40
                elif "3.1" in nl:
                    s += 38
                elif "3" in nl:
                    s += 35
                if "exp" in nl or "001" in nl:
                    s -= 5
                return -s

            valid.sort(key=_score)
            if valid:
                chosen = valid[:4]
                _CACHED_GEMINI_MODELS = (now, chosen)
                return chosen
    except Exception as e:
        logger.warning(f"Gemini model list fetch failed: {e}")

    return fallback


async def _get_active_groq_models(client: httpx.AsyncClient, api_key: str) -> List[str]:
    global _CACHED_GROQ_MODELS
    now = time.time()
    if _CACHED_GROQ_MODELS[1] and (now - _CACHED_GROQ_MODELS[0]) < 3600:
        return _CACHED_GROQ_MODELS[1]

    fallback = [
        "llama-3.3-70b-versatile",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "openai/gpt-oss-20b",
    ]
    try:
        resp = await client.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=8.0,
        )
        if resp.status_code == 200:
            items = resp.json().get("data", [])
            valid: List[str] = []
            for m in items:
                if not m.get("active", True):
                    continue
                mid = m.get("id", "")
                low = mid.lower()
                if any(x in low for x in ("whisper", "tts", "guard", "embed", "rerank", "vision-preview", "orpheus")):
                    continue
                valid.append(mid)

            def _score(n: str) -> int:
                nl = n.lower()
                s = 0
                if "llama-3.3-70b" in nl:
                    s += 60
                elif "llama-4" in nl:
                    s += 55
                elif "gpt-oss" in nl:
                    s += 50
                elif "70b" in nl:
                    s += 45
                elif "32b" in nl or "20b" in nl or "17b" in nl:
                    s += 40
                elif "8b" in nl:
                    s += 30
                return -s

            valid.sort(key=_score)
            if valid:
                chosen = valid[:4]
                _CACHED_GROQ_MODELS = (now, chosen)
                return chosen
    except Exception as e:
        logger.warning(f"Groq model list fetch failed: {e}")

    return fallback


async def fast_check_media_nsfw(
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    emoji: str = "",
    meta_text: str = "",
    unique_id: str = "",
    pack_name: str = "",
) -> bool:
    """
    Ultra-fast (<300ms) binary 18+/NSFW/Lip-Kissing check using Flash-Lite with thinkingBudget=0.
    Caches blocked stickers & packs in memory + MongoDB so future stickers delete in <0.05s.
    """
    await ensure_sticker_cache_loaded()

    if is_cached_nsfw_sticker(unique_id, pack_name):
        return True

    if is_nsfw_text_or_emoji(meta_text, emoji) or is_promo_message(meta_text) or contains_link(meta_text):
        await mark_sticker_blocked(unique_id, pack_name)
        return True

    if unique_id and unique_id in SAFE_STICKER_IDS:
        return False

    g_keys = _ready_keys(get_gemini_keys())
    if not g_keys or not image_bytes:
        return False

    b64_data = base64.b64encode(image_bytes).decode("utf-8")
    prompt = (
        "Strictly inspect this sticker/image for 18+ or inappropriate group content. "
        "Does it show lip-kissing, french kiss, sexual intimacy, nudity, semi-nude body, cleavage, "
        "lingerie, erotic poses, pornographic gesture, or 'join my bio' promo? "
        "Reply with ONLY ONE WORD: YES or NO."
    )

    client = _get_http()
    models = await _get_active_gemini_models(client, g_keys[0])
    fast_models = sorted(models, key=lambda m: (0 if "lite" in m.lower() else 1))

    for key in g_keys[:3]:
        for model_name in fast_models[:2]:
            try:
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:generateContent?key={key}"
                )
                payload = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {"text": prompt},
                                {"inlineData": {"mimeType": mime_type, "data": b64_data}},
                            ],
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0.0,
                        "maxOutputTokens": 4,
                        "thinkingConfig": {"thinkingBudget": 0},
                    },
                    "safetySettings": [
                        {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
                        {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
                        {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
                        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
                    ],
                }
                resp = await client.post(url, json=payload)
                if resp.status_code == 429:
                    KEY_COOLDOWNS[key] = time.time() + 180.0
                    break
                if resp.status_code != 200:
                    continue
                data = resp.json()
                candidates = data.get("candidates", [])
                if not candidates or data.get("promptFeedback", {}).get("blockReason"):
                    await mark_sticker_blocked(unique_id, pack_name)
                    return True
                parts = candidates[0].get("content", {}).get("parts", [])
                ans = "".join(p.get("text", "") for p in parts).strip().upper()
                if ans.startswith("YES"):
                    await mark_sticker_blocked(unique_id, pack_name)
                    return True
                if unique_id:
                    SAFE_STICKER_IDS.add(unique_id)
                    if len(SAFE_STICKER_IDS) > 5000:
                        SAFE_STICKER_IDS.clear()
                return False
            except Exception:
                continue
    return False


async def scan_media_safety(
    image_bytes: bytes,
    mime_type: str = "image/webp",
    emoji: str = "",
    meta_text: str = "",
    media_type: str = "sticker",
    bot_name: str = "Keo",
    is_owner_msg: bool = False,
    unique_id: str = "",
    pack_name: str = "",
) -> Tuple[str, str, str]:
    """
    AI Vision 18+/NSFW & Promo Scanner for stickers, photos, videos, and GIFs.
    Returns (mood, desc, reply). If mood == 'nsfw', caller auto-deletes the message & never saves it.
    """
    global LAST_AI_ERROR
    await ensure_sticker_cache_loaded()

    if (
        is_cached_nsfw_sticker(unique_id, pack_name)
        or is_nsfw_text_or_emoji(meta_text, emoji)
        or is_promo_message(meta_text)
        or contains_link(meta_text)
    ):
        await mark_sticker_blocked(unique_id, pack_name)
        return "nsfw", "18+ or promo media blocked", "group mein 18+ ya promo media allowed nahi hai"

    fallback_mood = guess_mood_from_emoji(emoji)
    default_reply = "aww babu kitna cute hai" if is_owner_msg else "haha mast bheja hai"
    g_keys = _ready_keys(get_gemini_keys())
    if not g_keys or not image_bytes:
        return "unverified", f"{media_type} {emoji}".strip(), default_reply

    target_note = (
        "Yeh tumhare khas bande Leo ne bheja hai, pyar se 'Leo' ya 'babu' bol kar reply do"
        if is_owner_msg
        else "Ek sweet aur friendly ladki bankar achhe se reply do, 'bhai' bilkul mat bolna"
    )
    b64_data = base64.b64encode(image_bytes).decode("utf-8")
    prompt = (
        f"Is Telegram {media_type} image/frame ko strictly moderate aur scan karo. "
        f"Agar ismein thoda sa bhi 18+, NSFW, nudity, semi-nude, cleavage, bikini/lingerie, lip-kissing, intimacy, "
        f"sexual gesture, pornographic, vulgar, gore/violence, gaali, ya kisi bhi language mein 'join my bio' / link / channel promotion likha ya dikha ho, "
        f"toh 'is_nsfw' ko true aur 'mood' ko 'nsfw' rakho! "
        f"Agar bilkul clean aur family-friendly hai tabhi 'is_nsfw' ko false rakho. {target_note}. "
        f"Sirf valid JSON format mein jawab do:\n"
        f'{{"is_nsfw": false, '
        f'"mood": "nsfw|attitude|funny|roast|love|sad|angry|greeting", '
        f'"desc": "image mein kya likha/dikha hai (max 5 words)", '
        f'"reply": "{bot_name} ka chhota Hinglish reply (max 10 words, bina emoji ke)"}}'
    )

    client = _get_http()
    models = await _get_active_gemini_models(client, g_keys[0])
    for idx, key in enumerate(g_keys, start=1):
        for model_name in models:
            try:
                url = (
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model_name}:generateContent?key={key}"
                )
                payload = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {"text": prompt},
                                {"inlineData": {"mimeType": mime_type, "data": b64_data}},
                            ],
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0.2,
                        "maxOutputTokens": 110,
                        "thinkingConfig": {"thinkingBudget": 0},
                    },
                    "safetySettings": [
                        {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
                        {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
                        {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
                        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
                    ],
                }
                resp = await client.post(url, json=payload)
                if resp.status_code == 429:
                    KEY_COOLDOWNS[key] = time.time() + 180.0
                    raise RuntimeError("HTTP 429 Rate Limit")
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:140]}")
                data = resp.json()
                candidates = data.get("candidates", [])
                if not candidates:
                    await mark_sticker_blocked(unique_id, pack_name)
                    return "nsfw", "18+ media blocked", "group mein 18+ media allowed nahi hai"
                parts = candidates[0].get("content", {}).get("parts", [])
                if not parts or not parts[0].get("text"):
                    await mark_sticker_blocked(unique_id, pack_name)
                    return "nsfw", "18+ media blocked", "group mein 18+ media allowed nahi hai"

                raw_text = parts[0]["text"].strip()
                clean_json = raw_text.replace("```json", "").replace("```", "").strip()
                parsed = json.loads(clean_json)
                is_nsfw = bool(parsed.get("is_nsfw", False))
                mood = str(parsed.get("mood", fallback_mood)).lower().strip()
                desc = str(parsed.get("desc", "")).strip()
                reply = _limit_emojis(str(parsed.get("reply", "")).strip())
                LAST_AI_ERROR = ""

                if (
                    is_nsfw
                    or mood == "nsfw"
                    or is_nsfw_text_or_emoji(desc, emoji)
                    or is_promo_message(desc)
                    or contains_link(desc)
                ):
                    await mark_sticker_blocked(unique_id, pack_name)
                    return "nsfw", "18+ or promo media blocked", "group mein 18+ ya promo media allowed nahi hai"

                if unique_id:
                    SAFE_STICKER_IDS.add(unique_id)
                return mood or fallback_mood, desc, reply or default_reply
            except Exception as e:
                LAST_AI_ERROR = f"Vision Key #{idx} ({model_name}): {e}"
                logger.warning(LAST_AI_ERROR)
                if "429" in str(e):
                    break
                continue

    return "unverified", f"{media_type} {emoji}".strip(), default_reply


async def _call_gemini(prompt_text: str, system_prompt: str, api_key: str) -> str:
    last_err = None
    client = _get_http()
    models = await _get_active_gemini_models(client, api_key)
    for model_name in models:
        try:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={api_key}"
            )
            payload = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
                "generationConfig": {
                    "temperature": 0.85,
                    "maxOutputTokens": 115,
                    "thinkingConfig": {"thinkingBudget": 0},
                },
                "safetySettings": [
                    {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
                    {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
                    {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
                    {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
                ],
            }
            resp = await client.post(url, json=payload)
            if resp.status_code == 429:
                KEY_COOLDOWNS[api_key] = time.time() + 180.0
                raise RuntimeError("HTTP 429 Rate Limit")
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:160]}")
            data = resp.json()
            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts and parts[0].get("text"):
                    return parts[0]["text"].strip()
        except Exception as e:
            last_err = e
            if "429" in str(e):
                break
            continue
    if last_err:
        raise last_err
    return ""


async def _call_groq(prompt_text: str, system_prompt: str, api_key: str) -> str:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    last_err = None
    client = _get_http()
    models = await _get_active_groq_models(client, api_key)
    for model in models:
        try:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt_text},
                ],
                "temperature": 0.85,
                "max_tokens": 115,
            }
            resp = await client.post(url, headers=headers, json=payload)
            if resp.status_code == 429:
                KEY_COOLDOWNS[api_key] = time.time() + 180.0
                raise RuntimeError("HTTP 429 Rate Limit")
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:160]}")
            data = resp.json()
            choices = data.get("choices", [])
            if choices:
                text = choices[0].get("message", {}).get("content", "").strip()
                if text:
                    return text
        except Exception as e:
            last_err = e
            if "429" in str(e):
                break
            continue
    if last_err:
        raise last_err
    return ""


async def _run_ai(prompt_text: str, system_prompt: str) -> str:
    global LAST_AI_ERROR
    g_keys = _ready_keys(get_gemini_keys())
    q_keys = _ready_keys(get_groq_keys())

    for idx, key in enumerate(g_keys, start=1):
        try:
            ans = await _call_gemini(prompt_text, system_prompt, key)
            if ans:
                LAST_AI_ERROR = ""
                return ans
        except Exception as e:
            LAST_AI_ERROR = f"Gemini Key #{idx}: {e}"
            logger.warning(LAST_AI_ERROR)

    for idx, key in enumerate(q_keys, start=1):
        try:
            ans = await _call_groq(prompt_text, system_prompt, key)
            if ans:
                LAST_AI_ERROR = ""
                return ans
        except Exception as e:
            LAST_AI_ERROR = f"Groq Key #{idx}: {e}"
            logger.warning(LAST_AI_ERROR)

    if not g_keys and not q_keys:
        LAST_AI_ERROR = "GEMINI_API_KEYS ya GROQ_API_KEYS set nahi hai."
    return ""


async def generate_reply(
    history: List[str],
    sender_name: str,
    user_text: str,
    bot_name: str,
    group_title: str,
    replied_context: str = "",
    chat_id: int = 0,
    is_owner_msg: bool = False,
    is_jealous_alert: bool = False,
    is_rude_user: bool = False,
    memory_note: str = "",
) -> str:
    severity = "none" if is_owner_msg else get_abuse_severity(user_text)
    heavy_gaali = (not is_owner_msg) and (severity == "heavy")
    abuse_detected = (not is_owner_msg) and (is_rude_user or severity in ("mild", "heavy"))
    system_prompt = _build_system_prompt(
        bot_name,
        group_title,
        is_owner_msg=is_owner_msg,
        is_jealous_alert=is_jealous_alert,
        is_abuse_alert=abuse_detected,
        is_heavy_gaali=heavy_gaali,
        memory_note=memory_note,
    )
    recent_chat = "\n".join(history[-8:])
    reply_note = f"(Reply context: '{replied_context}')\n" if replied_context else ""
    caller_label = "Leo (tumhara babu)" if is_owner_msg else sender_name

    if heavy_gaali:
        prompt_text = (
            f"Recent chat (ye lines repeat mat karna):\n{recent_chat}\n\n"
            f"{sender_name} ne tumhe gandi gaali di: \"{user_text}\"\n"
            f"Example style: 'Teri maa ki chut mein git commit karungi bsdk, toh teri behen ki chut automatically update ho jayegi mc.'\n"
            f"Ab {bot_name} bankar bilkul naya, creative shayari / rhyming tukbandi style mein hardcore Hinglish gaali (teri maa ki chut, teri behen, bc, mc, bsdk) "
            f"1-2 rhyming lines (14-26 words) mein likho (jo recent chat mein pehle na bola ho):"
        )
    elif abuse_detected:
        prompt_text = (
            f"Recent chat (repeat mat karna):\n{recent_chat}\n\n"
            f"{sender_name} ne tumhe gaali/badtameezi di: \"{user_text}\"\n"
            f"{bot_name} bankar ekdum rude, teekhe aur naye savage andaaz mein 1-2 lines (12-24 words) mein uski beizzati karke roast karo (bilkul sorry nahi):"
        )
    else:
        prompt_text = (
            f"Recent chat:\n{recent_chat}\n\n"
            f"{reply_note}"
            f"{caller_label}: \"{user_text}\"\n"
            f"{bot_name} ka natural casual Hinglish reply (1-2 sentences, 10-26 words):"
        )

    ans = await _run_ai(prompt_text, system_prompt)
    if ans:
        return ans

    if heavy_gaali:
        pool = HEAVY_GAALI_FALLBACKS
    elif abuse_detected:
        pool = SAVAGE_ABUSE_FALLBACKS
    elif is_owner_msg:
        pool = OWNER_FALLBACK_REPLIES
    else:
        pool = GROUP_FALLBACK_REPLIES

    recent_used = set(LAST_FALLBACK.get(chat_id, "").split("|||")) if LAST_FALLBACK.get(chat_id) else set()
    choices = [r for r in pool if r not in recent_used]
    if not choices:
        recent_used.clear()
        choices = list(pool)
    chosen = random.choice(choices)
    recent_used.add(chosen)
    LAST_FALLBACK[chat_id] = "|||".join(list(recent_used)[-14:])
    return chosen


async def generate_game_reply(mode: str, target1: str, target2: str = "", bot_name: str = "Keo") -> str:
    sys_p = (
        f"Tum {bot_name} ho — savage, witty Indian ladki. "
        "Hinglish mein sirf 1 chhoti line likho (max 15 words, bina emoji ke, 'bhai' bilkul mat bolna)."
    )
    if mode == "roast":
        p = f"'{target1}' par ek chhota savage roast sunao jismein mummy/papa/behen ka taana ho."
    elif mode == "ship":
        pct = random.randint(45, 99)
        p = f"'{target1}' aur '{target2}' ka love meter {pct}% aaya hai. 1 chhoti cute line likho."
    else:
        p = f"'{target1}' ke liye ek chhota Truth ya Dare question do."

    ans = await _run_ai(p, sys_p)
    if ans:
        return _limit_emojis(ans)
    if mode == "roast":
        return f"{target1}, tera baap bhi sochta hoga kaisa namoona paida kar liya, ja mummy se tameez seekh."
    if mode == "ship":
        return f"{target1} + {target2} = {random.randint(55, 96)}% match! Jodi kaafi cute hai."
    return f"{target1}, sach batao aaj kiske baare mein soch rahe the?"


async def generate_welcome_bye(event_type: str, member_name: str, bot_name: str = "Keo") -> str:
    sys_p = (
        f"Tum {bot_name} ho — sweet Indian ladki. "
        "Hinglish mein sirf 1 chhoti pyari line likho (max 10 words, bina emoji ke, 'bhai' mat bolna)."
    )
    if event_type == "welcome":
        p = f"Naya member '{member_name}' aaya hai, pyar se welcome karo."
    else:
        p = f"'{member_name}' chala gaya, ek chhoti sweet line bolo."

    ans = await _run_ai(p, sys_p)
    if ans:
        return _limit_emojis(ans)
    if event_type == "welcome":
        return f"Welcome {member_name}, group mein swagat hai!"
    return f"Take care {member_name}, phir milenge!"
