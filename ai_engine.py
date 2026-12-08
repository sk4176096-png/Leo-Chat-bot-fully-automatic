import base64
import json
import logging
import os
import random
import re
import time
from typing import Dict, List, Tuple
import httpx
import config

logger = logging.getLogger("LeoAIChatBot")

KEY_COOLDOWNS: Dict[str, float] = {}
LAST_FALLBACK: Dict[int, str] = {}
LAST_AI_ERROR: str = ""

_CACHED_GEMINI_MODELS: Tuple[float, List[str]] = (0.0, [])
_CACHED_GROQ_MODELS: Tuple[float, List[str]] = (0.0, [])

OWNER_FALLBACK_REPLIES = [
    "haan bolo Leo, kya kar rahe ho abhi?",
    "arre babu, aaj badi yaad aa rahi hai tumhari",
    "achha theek hai Leo, aur sunao kya scene hai?",
    "hmm sun rahi hoon babu, aage bolo na",
    "kya baat hai Leo, aaj mood bada achha lag raha hai",
    "haan haan bilkul babu, sahi bol rahe ho",
]

GROUP_FALLBACK_REPLIES = [
    "arre wah, yeh toh kaafi achhi baat hai",
    "haan bilkul sahi bol rahe ho aap",
    "achha ji, phir aage kya hua?",
    "haha mast hai yaar, aur sunao kya chal raha",
    "hmm samajh gayi, kaafi badhiya hai",
    "kya baat hai, sab badhiya chal raha hai na?",
]

SAVAGE_ABUSE_FALLBACKS = [
    "tera baap bhi tujhe dekh kar rota hoga ki kaisi aulad paida kar li, ja pehle apni mummy se tameez seekh kar aa.",
    "lagta hai tere papa ne bachpan mein belt se thik se ilaj nahi kiya, ghar ja kar apni behen se pooch ladkiyon se kaise baat karte hain.",
    "teri mummy ko pata chala na ki unka ladka group mein ladkiyon ko gaali deta hai, toh chappal se maarengi.",
    "apne baap ke paison ka internet phoonk kar yahan bakwas mat kar, ja apni mummy ke pallu mein chhup ja.",
    "teri behen bhi sharma jaye teri yeh ghatiya baatein sun kar, papa ne yahi sanskar diye hain kya tujhe?",
]

ABUSE_KEYWORDS = (
    "bc", "mc", "bkl", "bsdk", "bhosdike", "madarchod", "behenchod", "bhenchod",
    "chutiya", "chutiye", "gandu", "harami", "kamina", "kamine", "kutta", "kutti",
    "randi", "chinaal", "saala", "sala", "suar", "ullu", "pagal", "bakwas",
    "chapri", "chhapri", "tatti", "aukat", "aukaat", "nikal", "bhag", "fuck", "bitch",
    "asshole", "bastard", "idiot", "stupid", "moron", "stfu", "shut up", "gaali",
    "tamiz", "tameez", "badtamiz", "badtameez", "munh", "muh", "bhauk", "bhaunk",
    "jahil", "gawar", "ganwar", "nalayak", "besharam", "ghatiya", "neech", "chup",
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


def is_abusive_message(text: str) -> bool:
    """Detects if someone is abusing, insulting, or showing attitude to the bot."""
    if not text:
        return False
    low = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    words = set(low.split())
    for bad in ABUSE_KEYWORDS:
        if " " in bad:
            if bad in low:
                return True
        elif bad in words:
            return True
    return False


def is_greeting_message(text: str) -> bool:
    """Detects hi/hello/gm/gn style greetings."""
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

    keep_first = random.random() < 0.25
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
    """Splits reply into 1 or 2 natural short messages if separated by '||'."""
    parts = [_limit_emojis(p.strip().strip('"').strip("'")) for p in text.split("||") if p.strip()]
    if not parts:
        return ["haan bolo"]
    return parts[:2]


def extract_notable_fact(user_text: str) -> str:
    """Lightweight detector to save personal facts members mention in chat."""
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
    memory_note: str = "",
) -> str:
    if is_owner_msg:
        role_rule = (
            "4. SPECIAL OWNER RULE: Yeh message tumhare khas bande 'Leo' ne bheja hai. "
            "Isse bahut pyar, care aur thode cute nakhron ke saath baat karo aur hamesha 'Leo' ya 'babu' bulao. "
            "Isse KABHI BHI 'bhai', 'bro', 'yaar' ya 'dost' mat bolna.\n"
        )
    elif is_abuse_alert:
        role_rule = (
            "4. SAVAGE COUNTER-ROAST MODE: Is user ne tumhe gaali di hai, aukat dikhai hai ya badtameezi ki hai! "
            "KABHI BHI 'sorry' ya 'maaf karna' mat bolna! Bilkul sweet mat bano — ekdum khatarnak savage Hinglish mein iski beizzati (roast) karo "
            "aur iske mummy, papa aur behen ke sanskar par taana maarte hue iski bolti band kar do "
            "(jaise 'tera baap bhi tujhe dekh kar rota hoga', 'ja apni mummy se tameez seekh', 'behen ko pata chala toh kya kahegi'). "
            "Sharp, hard-hitting aur street-smart Hinglish mein reply do, 'bhai' bilkul mat bolna.\n"
        )
    elif is_jealous_alert:
        role_rule = (
            "4. CUTE POSSESSIVE RULE: Group mein koi tumhare khas bande 'Leo' ka zikr kar raha hai. "
            "Pyar se aur thode cute possessive andaaz mein reply do ki Leo tumhara favorite hai, par rude mat hona aur 'bhai' bilkul mat bolna.\n"
        )
    else:
        role_rule = (
            "4. SWEET & POLITE GROUP RULE: Group ke sabhi logo se bahut achhe, pyar aur tameez se friendly ladki ki tarah baat karo. "
            "Kisi se rude mat hona aur kisi ko bhi 'bhai' ya 'bro' mat bolna.\n"
        )

    mem_line = f"5. USER MEMORY (Is insaan ke baare mein purani baat jo tumhe yaad hai): {memory_note}\n" if memory_note else ""

    return (
        f"Tumhara naam '{bot_name}' hai aur tum '{group_title}' Telegram group ki ek smart Indian ladki ho.\n\n"
        "STRICT RULES:\n"
        "1. Chhote, natural aur sharp Hinglish replies do (max 18-25 words). Agar 2 chhote messages mein baat karni ho toh beech mein '||' lagao.\n"
        "2. Hamesha Hinglish (Roman Hindi + English mix) mein baat karo.\n"
        "3. EMOJI RULE: Zyada tar replies bina emoji ke plain text mein do. Kabhi-kabhi sirf 1 emoji lagao — 😕, 😭, ✨, 🥺, 💀 bilkul use mat karo.\n"
        f"{role_rule}"
        f"{mem_line}"
        "6. Kabhi bhi AI ya assistant jaisa mat bolo."
    )


def guess_mood_from_emoji(emoji: str) -> str:
    if not emoji:
        return "funny"
    for ch in emoji:
        if ch in EMOJI_MOOD_MAP:
            return EMOJI_MOOD_MAP[ch]
    return "funny"


async def _get_active_gemini_models(client: httpx.AsyncClient, api_key: str) -> List[str]:
    """Auto-discovers active Gemini chat/vision models from Google API so 404 never happens."""
    global _CACHED_GEMINI_MODELS
    now = time.time()
    if _CACHED_GEMINI_MODELS[1] and (now - _CACHED_GEMINI_MODELS[0]) < 3600:
        return _CACHED_GEMINI_MODELS[1]

    fallback = [
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite-preview",
        "gemini-2.5-pro",
    ]
    try:
        resp = await client.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
            timeout=10.0,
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
                    s += 10
                if "3.1" in nl:
                    s += 40
                elif "3" in nl:
                    s += 35
                elif "2.5" in nl:
                    s += 20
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
    """Auto-discovers active Groq text chat models from Groq API so 404 never happens."""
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
            timeout=10.0,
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


async def scan_sticker_or_photo(
    image_bytes: bytes,
    mime_type: str = "image/webp",
    emoji: str = "",
    bot_name: str = "Keo",
    is_owner_msg: bool = False,
) -> Tuple[str, str, str]:
    global LAST_AI_ERROR
    fallback_mood = guess_mood_from_emoji(emoji)
    default_reply = "aww babu kitna cute sticker bheja hai" if is_owner_msg else "haha bahut mast sticker bheja hai"
    g_keys = _ready_keys(get_gemini_keys())
    if not g_keys or not image_bytes:
        return fallback_mood, f"Sticker {emoji}".strip(), default_reply

    target_note = (
        "Yeh sticker tumhare khas bande Leo ne bheja hai, pyar se 'Leo' ya 'babu' bol kar reply do"
        if is_owner_msg
        else "Ek sweet aur friendly ladki bankar achhe se reply do, 'bhai' bilkul mat bolna"
    )
    b64_data = base64.b64encode(image_bytes).decode("utf-8")
    prompt = (
        f"Is Telegram sticker/meme image ko scan karo. {target_note}. "
        f"Sirf valid JSON format mein jawab do:\n"
        f'{{"mood": "attitude|funny|roast|love|sad|angry|greeting", '
        f'"desc": "sticker mein kya likha/dikha hai (max 6 words)", '
        f'"reply": "{bot_name} ka chhota Hinglish reply (max 15 words, bina emoji ke)"}}'
    )

    async with httpx.AsyncClient(timeout=15.0) as client:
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
                        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 120},
                    }
                    resp = await client.post(url, json=payload)
                    if resp.status_code == 429:
                        KEY_COOLDOWNS[key] = time.time() + 180.0
                        raise RuntimeError("HTTP 429 Rate Limit")
                    if resp.status_code != 200:
                        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:140]}")
                    data = resp.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        raw_text = candidates[0]["content"]["parts"][0]["text"].strip()
                        clean_json = raw_text.replace("```json", "").replace("```", "").strip()
                        parsed = json.loads(clean_json)
                        mood = str(parsed.get("mood", fallback_mood)).lower().strip()
                        desc = str(parsed.get("desc", "")).strip()
                        reply = _limit_emojis(str(parsed.get("reply", "")).strip())
                        LAST_AI_ERROR = ""
                        return mood or fallback_mood, desc, reply or default_reply
                except Exception as e:
                    LAST_AI_ERROR = f"Vision Key #{idx} ({model_name}): {e}"
                    logger.warning(LAST_AI_ERROR)
                    if "429" in str(e):
                        break
                    continue

    return fallback_mood, f"Sticker {emoji}".strip(), default_reply


async def _call_gemini(prompt_text: str, system_prompt: str, api_key: str) -> str:
    last_err = None
    async with httpx.AsyncClient(timeout=15.0) as client:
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
                    "generationConfig": {"temperature": 0.9, "maxOutputTokens": 110},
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
    async with httpx.AsyncClient(timeout=15.0) as client:
        models = await _get_active_groq_models(client, api_key)
        for model in models:
            try:
                payload = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt_text},
                    ],
                    "temperature": 0.9,
                    "max_tokens": 110,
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
    abuse_detected = (not is_owner_msg) and (is_rude_user or is_abusive_message(user_text))
    system_prompt = _build_system_prompt(
        bot_name,
        group_title,
        is_owner_msg=is_owner_msg,
        is_jealous_alert=is_jealous_alert,
        is_abuse_alert=abuse_detected,
        memory_note=memory_note,
    )
    recent_chat = "\n".join(history[-10:])
    reply_note = f"(Is message par reply kiya gaya hai: '{replied_context}')\n" if replied_context else ""
    caller_label = "Leo (tumhara babu)" if is_owner_msg else sender_name

    if abuse_detected:
        prompt_text = (
            f"Group mein {sender_name} ne tumhe gaali/badtameezi ya aukat ki baat likhi: \"{user_text}\"\n"
            f"{bot_name} bankar uske mummy, papa aur behen ka taana maarte hue ekdum savage counter-roast likho (bilkul sorry mat bolna):"
        )
    else:
        prompt_text = (
            f"Group ki recorded recent chat:\n{recent_chat}\n\n"
            f"{reply_note}"
            f"Ab {caller_label} ne likha: \"{user_text}\"\n"
            f"{bot_name} bankar ek sweet aur natural chhota reply likho:"
        )

    ans = await _run_ai(prompt_text, system_prompt)
    if ans:
        return ans

    if abuse_detected:
        pool = SAVAGE_ABUSE_FALLBACKS
    elif is_owner_msg:
        pool = OWNER_FALLBACK_REPLIES
    else:
        pool = GROUP_FALLBACK_REPLIES

    last = LAST_FALLBACK.get(chat_id, "")
    choices = [r for r in pool if r != last]
    chosen = random.choice(choices) if choices else random.choice(pool)
    LAST_FALLBACK[chat_id] = chosen
    return chosen


async def generate_game_reply(mode: str, target1: str, target2: str = "", bot_name: str = "Keo") -> str:
    sys_p = (
        f"Tum {bot_name} ho — savage, witty aur tez-tarrar Indian ladki. "
        "Hinglish mein chhota aur khatarnak roast/jawab do (max 25 words, bina emoji ke, 'bhai' bilkul mat bolna)."
    )
    if mode == "roast":
        p = f"'{target1}' par ek savage roast sunao jismein uske gharwalon (mummy/papa/behen) ka funny taana ho."
    elif mode == "ship":
        pct = random.randint(45, 99)
        p = f"'{target1}' aur '{target2}' ka love meter {pct}% aaya hai. Is par ek cute aur funny commentary likho (percentage zaroor likhna)."
    else:
        p = f"'{target1}' ke liye ek mazedar aur friendly Truth ya Dare question do."

    ans = await _run_ai(p, sys_p)
    if ans:
        return _limit_emojis(ans)
    if mode == "roast":
        return f"{target1}, tera baap bhi sochta hoga ki kaisa namoona paida kar liya, ja mummy ke haath ka doodh pee."
    if mode == "ship":
        return f"{target1} + {target2} = {random.randint(55, 96)}% match! Jodi toh kaafi cute lag rahi hai."
    return f"{target1}, sach batao aaj sabse zyada kiske baare mein soch rahe the?"


async def generate_welcome_bye(event_type: str, member_name: str, bot_name: str = "Keo") -> str:
    sys_p = (
        f"Tum {bot_name} ho — bahut sweet aur welcoming Indian ladki. "
        "Hinglish mein sirf 1 chhoti pyari line likho (max 15 words, bina emoji ke, 'bhai' mat bolna)."
    )
    if event_type == "welcome":
        p = f"Group mein naya member '{member_name}' aaya hai. Pyar se uska welcome karo."
    else:
        p = f"Group se '{member_name}' chala gaya. Ek sweet si line bolo."

    ans = await _run_ai(p, sys_p)
    if ans:
        return _limit_emojis(ans)
    if event_type == "welcome":
        return f"Welcome {member_name}! Group mein aane ke liye shukriya, achhe se baatein karna."
    return f"Take care {member_name}, phir milenge group mein!"
