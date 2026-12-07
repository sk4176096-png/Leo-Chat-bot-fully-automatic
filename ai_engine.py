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

OWNER_FALLBACK_REPLIES = [
    "haan bolo Leo, kya kaam hai ab?",
    "uff babu, kitna bolte ho tum",
    "achha theek hai Leo, zyada mat bano",
    "hmm sun rahi hoon babu, aage bolo",
    "kya scene hai Leo, aaj badi yaad aa rahi hai?",
    "haan haan samajh gayi babu",
]

GROUP_FALLBACK_REPLIES = [
    "haan toh? mujhe kyun bata rahe ho",
    "zyada dimaag mat lagao apna",
    "achha ji, aur kuch?",
    "mujhe mat sikhao samjhe",
    "hmm theek hai, ab chup raho",
    "kya bakwas chal rahi hai yahan",
]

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
        return ["hmm bolo"]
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
    memory_note: str = "",
) -> str:
    persona = os.getenv("AI_PERSONA") or config.AI_PERSONA
    if is_owner_msg:
        role_rule = (
            "4. SPECIAL OWNER RULE: Yeh message tumhare khas bande 'Leo' ne bheja hai. "
            "Isse thode nakhre, khadoos-cute girlfriend attitude mein baat karo aur isse hamesha 'Leo' ya 'babu' bulao. "
            "Isse KABHI BHI 'bhai', 'bro', 'yaar' ya 'dost' mat bolna.\n"
        )
    elif is_jealous_alert:
        role_rule = (
            "4. POSSESSIVE / JEALOUSY RULE: Group mein koi tumhare bande 'Leo' ke baare mein baat kar raha hai ya usse chipakne ki koshish kar raha hai! "
            "Turant jealous aur possessive ladki bankar usko savage warning do ki Leo sirf tumhara hai. 'bhai' mat bolna.\n"
        )
    else:
        role_rule = (
            "4. GROUP ATTITUDE RULE: Baaki sab logo se thodi khadoos, attitude wali aur nakhre dikhane wali ladki ki tarah baat karo. "
            "Kisi ko bhi 'bhai' ya 'bro' mat bolna.\n"
        )

    mem_line = f"5. USER MEMORY (Is insaan ke baare mein purani baat jo tumhe yaad hai): {memory_note}\n" if memory_note else ""

    return (
        f"Tumhara naam '{bot_name}' hai aur tum '{group_title}' Telegram group mein ho. "
        f"{persona}\n\n"
        "STRICT RULES:\n"
        "1. Chhote, natural aur sharp Hinglish replies do (max 15-20 words). Agar 2 chhote messages mein baat karni ho toh beech mein '||' lagao (jaise: 'achha ji? || zyada smart mat bano').\n"
        "2. Hamesha Hinglish (Roman Hindi + English mix) mein baat karo.\n"
        "3. EMOJI RULE: Zyada tar replies bina emoji ke plain text mein do. Kabhi-kabhi sirf 1 emoji lagao — 😕, 😭, ✨, 🥺, 💀 bilkul use mat karo.\n"
        f"{role_rule}"
        f"{mem_line}"
        "6. Kabhi bhi AI ya assistant jaisa mat bolo."
    )


def guess_mood_from_emoji(emoji: str) -> str:
    if not emoji:
        return "attitude"
    for ch in emoji:
        if ch in EMOJI_MOOD_MAP:
            return EMOJI_MOOD_MAP[ch]
    return "attitude"


async def scan_sticker_or_photo(
    image_bytes: bytes,
    mime_type: str = "image/webp",
    emoji: str = "",
    bot_name: str = "Akshu",
    is_owner_msg: bool = False,
) -> Tuple[str, str, str]:
    global LAST_AI_ERROR
    fallback_mood = guess_mood_from_emoji(emoji)
    default_reply = "uff babu kya bhej rahe ho" if is_owner_msg else "zyada attitude mat dikhao"
    g_keys = _ready_keys(get_gemini_keys())
    if not g_keys or not image_bytes:
        return fallback_mood, f"Sticker {emoji}".strip(), default_reply

    target_note = (
        "Yeh sticker tumhare bande Leo ne bheja hai, thode nakhre aur pyar se 'Leo' ya 'babu' bol kar reply do"
        if is_owner_msg
        else "Thodi khadoos aur savage ladki bankar reply do, 'bhai' bilkul mat bolna"
    )
    b64_data = base64.b64encode(image_bytes).decode("utf-8")
    prompt = (
        f"Is Telegram sticker/meme image ko scan karo. {target_note}. "
        f"Sirf valid JSON format mein jawab do:\n"
        f'{{"mood": "attitude|funny|roast|love|sad|angry|greeting", '
        f'"desc": "sticker mein kya likha/dikha hai (max 6 words)", '
        f'"reply": "{bot_name} ka chhota Hinglish reply (max 15 words, bina emoji ke)"}}'
    )

    for idx, key in enumerate(g_keys, start=1):
        try:
            url = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"gemini-3.5-flash-lite:generateContent?key={key}"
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
            async with httpx.AsyncClient(timeout=15.0) as client:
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
            LAST_AI_ERROR = f"Vision Key #{idx}: {e}"
            logger.warning(LAST_AI_ERROR)
            continue

    return fallback_mood, f"Sticker {emoji}".strip(), default_reply


async def _call_gemini(prompt_text: str, system_prompt: str, api_key: str) -> str:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-3.5-flash-lite:generateContent?key={api_key}"
    )
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
        "generationConfig": {"temperature": 0.9, "maxOutputTokens": 100},
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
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
    return ""


async def _call_groq(prompt_text: str, system_prompt: str, api_key: str) -> str:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    models = [
        "llama-3.3-70b-versatile",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "qwen/qwen3-32b",
    ]
    last_err = None
    async with httpx.AsyncClient(timeout=15.0) as client:
        for model in models:
            try:
                payload = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt_text},
                    ],
                    "temperature": 0.9,
                    "max_tokens": 100,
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
    memory_note: str = "",
) -> str:
    system_prompt = _build_system_prompt(
        bot_name,
        group_title,
        is_owner_msg=is_owner_msg,
        is_jealous_alert=is_jealous_alert,
        memory_note=memory_note,
    )
    recent_chat = "\n".join(history[-10:])
    reply_note = f"(Is message par reply kiya gaya hai: '{replied_context}')\n" if replied_context else ""
    caller_label = "Leo (tumhara babu)" if is_owner_msg else sender_name
    prompt_text = (
        f"Group ki recorded recent chat:\n{recent_chat}\n\n"
        f"{reply_note}"
        f"Ab {caller_label} ne likha: \"{user_text}\"\n"
        f"{bot_name} bankar ek natural chhota reply likho:"
    )

    ans = await _run_ai(prompt_text, system_prompt)
    if ans:
        return ans

    pool = OWNER_FALLBACK_REPLIES if is_owner_msg else GROUP_FALLBACK_REPLIES
    last = LAST_FALLBACK.get(chat_id, "")
    choices = [r for r in pool if r != last]
    chosen = random.choice(choices) if choices else random.choice(pool)
    LAST_FALLBACK[chat_id] = chosen
    return chosen


async def generate_game_reply(mode: str, target1: str, target2: str = "", bot_name: str = "Akshu") -> str:
    sys_p = (
        f"Tum {bot_name} ho — thodi khadoos, witty aur savage Indian ladki. "
        "Hinglish mein chhota, funny aur mast jawab do (max 25 words, bina emoji ke, 'bhai' bilkul mat bolna)."
    )
    if mode == "roast":
        p = f"'{target1}' ki ek mast savage aur funny beizzati (roast) karo."
    elif mode == "ship":
        pct = random.randint(12, 99)
        p = f"'{target1}' aur '{target2}' ka love meter {pct}% aaya hai. Is par ek funny aur savage commentary likho (percentage zaroor likhna)."
    else:
        p = f"'{target1}' ke liye ek spicy aur interesting Truth ya Dare question do."

    ans = await _run_ai(p, sys_p)
    if ans:
        return _limit_emojis(ans)
    if mode == "roast":
        return f"{target1}, shakal aur baatein dono dekh kar lagta hai dimaag chhutti par gaya hai."
    if mode == "ship":
        return f"{target1} + {target2} = {random.randint(20, 95)}% match! Bhagwan hi bachaye ab dono ko."
    return f"{target1}, sach batao group mein sabse zyada kis par crush hai?"


async def generate_welcome_bye(event_type: str, member_name: str, bot_name: str = "Akshu") -> str:
    sys_p = (
        f"Tum {bot_name} ho — attitude aur nakhre wali ladki. "
        "Hinglish mein sirf 1 chhoti line likho (max 15 words, bina emoji ke, 'bhai' mat bolna)."
    )
    if event_type == "welcome":
        p = f"Group mein naya member '{member_name}' aaya hai. Apne khadoos attitude mein uska welcome karo."
    else:
        p = f"Group se '{member_name}' chhod kar chala gaya. Apne khadoos attitude mein ek line bolo."

    ans = await _run_ai(p, sys_p)
    if ans:
        return _limit_emojis(ans)
    if event_type == "welcome":
        return f"Lo {member_name} bhi aa gaya, ab group mein shanti rakhna."
    return f"Chalo achha hua {member_name} chala gaya, bheed kam hui."
