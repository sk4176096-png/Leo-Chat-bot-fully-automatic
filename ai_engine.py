import base64
import json
import logging
import os
import random
import time
from typing import Dict, List, Tuple
import httpx
import config

logger = logging.getLogger("LeoAIChatBot")

KEY_COOLDOWNS: Dict[str, float] = {}
LAST_FALLBACK: Dict[int, str] = {}
LAST_AI_ERROR: str = ""

FALLBACK_REPLIES = [
    "haan bhai sahi bol raha hai",
    "arre wah, aur sunao kya chal raha",
    "accha aisa kya, mast hai yaar",
    "haha sahi hai bilkul",
    "aur batao kya scene hai aaj?",
    "hmm samajh gaya bhai",
    "kya baat hai, badhiya!",
    "achha ji, phir kya hua?",
    "ekdam sahi bola yaar",
    "haan haan bilkul",
]

EMOJI_MOOD_MAP = {
    "😂": "funny", "🤣": "funny", "😆": "funny", "😹": "funny", "💀": "roast",
    "😎": "attitude", "🔥": "attitude", "😏": "attitude", "🙄": "attitude", "💅": "attitude",
    "❤️": "love", "😍": "love", "🥰": "love", "😘": "love", "💕": "love", "💖": "love",
    "😢": "sad", "😭": "sad", "💔": "sad", "🥺": "sad", "😞": "sad",
    "😡": "angry", "🤬": "angry", "😤": "angry", "👊": "angry",
    "👋": "greeting", "🙏": "greeting", "🤗": "greeting", "✌️": "greeting",
}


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


def _build_system_prompt(bot_name: str, group_title: str) -> str:
    persona = os.getenv("AI_PERSONA") or config.AI_PERSONA
    return (
        f"Tumhara naam '{bot_name}' hai aur tum '{group_title}' Telegram group ke ek friendly Indian dost ho. "
        f"{persona}\n\n"
        "STRICT RULES:\n"
        "1. Ekdam real insaan ki tarah chhote, natural aur casual replies do (sirf 1 se 2 chhoti lines, max 15-20 words).\n"
        "2. Hamesha Hinglish (Roman Hindi + English mix) mein baat karo jaise normal Indian dost Telegram par chat karte hain (jaise: 'haan bhai', 'kya scene hai', 'sahi hai yaar', 'mast', 'arre', 'badhiya').\n"
        "3. Kabhi bhi robotic assistant jaisa mat bolo ('Main aapki kaise madad kar sakta hoon' bilkul mat likhna).\n"
        "4. Har baar alag aur natural jawab do jo pichli chat aur user ke message se directly juda ho."
    )


def guess_mood_from_emoji(emoji: str) -> str:
    if not emoji:
        return "funny"
    for ch in emoji:
        if ch in EMOJI_MOOD_MAP:
            return EMOJI_MOOD_MAP[ch]
    return "funny"


async def scan_sticker_or_photo(
    image_bytes: bytes,
    mime_type: str = "image/webp",
    emoji: str = "",
    bot_name: str = "Akshu",
) -> Tuple[str, str, str]:
    """
    Scans a sticker or photo using Gemini Vision.
    Returns (mood, short_description, witty_hinglish_reply).
    """
    global LAST_AI_ERROR
    fallback_mood = guess_mood_from_emoji(emoji)
    g_keys = _ready_keys(get_gemini_keys())
    if not g_keys or not image_bytes:
        return fallback_mood, f"Sticker {emoji}".strip(), "haha mast sticker hai yaar 😂"

    b64_data = base64.b64encode(image_bytes).decode("utf-8")
    prompt = (
        f"Is Telegram sticker/meme image ko dhyan se scan karo (is par likha text aur expression padho). "
        f"Sirf valid JSON format mein jawab do, koi extra text nahi:\n"
        f'{{"mood": "attitude|funny|roast|love|sad|angry|greeting", '
        f'"desc": "sticker mein kya likha/dikha hai (max 6 words)", '
        f'"reply": "{bot_name} bankar is sticker ka ek savage/funny chhota Hinglish reply (max 15 words)"}}'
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
                    reply = str(parsed.get("reply", "")).strip()
                    LAST_AI_ERROR = ""
                    return mood or fallback_mood, desc, reply or "haha kya baat hai 😂"
        except Exception as e:
            LAST_AI_ERROR = f"Vision Key #{idx}: {e}"
            logger.warning(LAST_AI_ERROR)
            continue

    return fallback_mood, f"Sticker {emoji}".strip(), "haha sahi sticker bheja hai 😂"


async def _call_gemini(prompt_text: str, system_prompt: str, api_key: str) -> str:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-3.5-flash-lite:generateContent?key={api_key}"
    )
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
        "generationConfig": {"temperature": 0.9, "maxOutputTokens": 90},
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
                    "max_tokens": 90,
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


async def generate_reply(
    history: List[str],
    sender_name: str,
    user_text: str,
    bot_name: str,
    group_title: str,
    replied_context: str = "",
    chat_id: int = 0,
) -> str:
    global LAST_AI_ERROR
    system_prompt = _build_system_prompt(bot_name, group_title)
    recent_chat = "\n".join(history[-10:])
    reply_note = f"(Is message par reply kiya gaya hai: '{replied_context}')\n" if replied_context else ""
    prompt_text = (
        f"Group ki recorded recent chat:\n{recent_chat}\n\n"
        f"{reply_note}"
        f"Ab {sender_name} ne likha: \"{user_text}\"\n"
        f"{bot_name} bankar ek natural chhota reply likho:"
    )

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

    last = LAST_FALLBACK.get(chat_id, "")
    choices = [r for r in FALLBACK_REPLIES if r != last]
    chosen = random.choice(choices) if choices else random.choice(FALLBACK_REPLIES)
    LAST_FALLBACK[chat_id] = chosen
    return chosen
