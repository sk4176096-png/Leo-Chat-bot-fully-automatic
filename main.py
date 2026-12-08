import asyncio
import logging
import os
import random
import re
import tempfile
import time
from typing import Dict, Tuple
from pyrogram import Client, filters
from pyrogram.enums import ChatAction, ChatType
from pyrogram.errors import FloodWait
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
import ai_engine
import config
from database import db

try:
    import edge_tts
except ImportError:
    edge_tts = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("LeoAIChatBot")

if not config.API_ID or not config.API_HASH or not config.BOT_TOKEN:
    raise RuntimeError("API_ID, API_HASH, and BOT_TOKEN must be set in Railway Variables!")

app = Client(
    name="LeoAIChatBot",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
)

BOT_ID: int = 0
BOT_NAME: str = os.getenv("BOT_NAME", "Keo").strip() or "Keo"
BOT_USERNAME: str = ""
LAST_GROUP_REPLY: Dict[int, float] = {}

# Tracks last user the bot replied to in each group: chat_id -> (user_id, timestamp)
LAST_TARGETED_USER: Dict[int, Tuple[int, float]] = {}

# Tracks per-user cooldown so bot never double-replies back-to-back to the same user's rapid messages
LAST_USER_REPLY: Dict[Tuple[int, int], float] = {}

# Tracks only users who abused the bot directly: user_id -> expiry timestamp
RUDE_USER_UNTIL: Dict[int, float] = {}

UPDATES_URL = os.getenv("UPDATES_URL", "https://t.me/Telegram").strip()
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/Telegram").strip()

# Realistic sweet & expressive female voice settings
VOICE_NAME = os.getenv("TTS_VOICE", "en-IN-NeerjaExpressiveNeural").strip()
VOICE_PITCH = os.getenv("TTS_PITCH", "+18Hz").strip()
VOICE_RATE = os.getenv("TTS_RATE", "+4%").strip()

# Natural human pacing without double-reply spam
PERFECT_COOLDOWN = float(os.getenv("CHAT_COOLDOWN", "4.5"))
PER_USER_COOLDOWN = float(os.getenv("PER_USER_COOLDOWN", "14.0"))
PERFECT_REPLY_CHANCE = float(os.getenv("CHAT_REPLY_CHANCE", "0.38"))


def is_owner(user_id: int) -> bool:
    return config.OWNER_ID != 0 and user_id == config.OWNER_ID


def build_start_text(user_mention: str) -> str:
    return (
        f"**Hey {user_mention}, I'm {BOT_NAME}.**\n\n"
        f"**Tell me about your day, or bring your friends to any group for a round of fun chat. "
        f"We can pick up our chat here whenever you like.**\n\n"
        f"**I reply with sweet vibes, realistic female voice notes, sticker scans & fun games! /panel manages admin controls.**"
    )


def build_start_kb(user_id: int) -> InlineKeyboardMarkup:
    bot_user = BOT_USERNAME or "AkshuBot"
    row2 = [InlineKeyboardButton("All commands", callback_data="all_commands")]
    if is_owner(user_id):
        row2.append(InlineKeyboardButton("Admin Panel", callback_data="open_panel"))
    else:
        row2.append(InlineKeyboardButton("How to use", callback_data="how_to_use"))

    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(f"Chat with {BOT_NAME}", callback_data="chat_with_me")],
            row2,
            [
                InlineKeyboardButton(
                    "Add to a group",
                    url=f"https://t.me/{bot_user}?startgroup=true",
                )
            ],
            [
                InlineKeyboardButton("Updates", url=UPDATES_URL),
                InlineKeyboardButton("Support", url=SUPPORT_URL),
            ],
        ]
    )


async def build_panel_text() -> str:
    groups = await db.get_groups()
    sticker_total = await db.count_stickers()
    auto_chat = await db.get_auto_chat()
    status_icon = "ON" if auto_chat else "OFF"
    warn_line = f"\n- **Last AI Warning:** `{ai_engine.LAST_AI_ERROR[:180]}`" if ai_engine.LAST_AI_ERROR else ""
    return (
        f"**{BOT_NAME} — AI Group Chat Control Panel**\n\n"
        f"- **Bot Mode:** Official Bot Token (Zero ID Ban Risk)\n"
        f"- **Connected Groups:** `{len(groups)}`\n"
        f"- **Saved Sticker Bank:** `{sticker_total}` stickers\n"
        f"- **Voice Note Engine:** `{'Realistic Female (' + VOICE_NAME + ')' if edge_tts else 'Disabled'}`\n"
        f"- **Reply Style:** `Short 1-Line Natural ({PERFECT_COOLDOWN}s group / {PER_USER_COOLDOWN}s user gap)`\n"
        f"- **Real AI Group Chat:** `{status_icon}` ({ai_engine.get_engine_status()})\n"
        f"- **Database:** `{'MongoDB Permanent' if db.use_mongo else 'Local JSON'}`"
        f"{warn_line}\n\n"
        "**Neeche buttons se control karein:**"
    )


async def build_panel_kb() -> InlineKeyboardMarkup:
    auto_chat = await db.get_auto_chat()
    toggle_label = "Auto AI Chat: ON" if auto_chat else "Auto AI Chat: OFF"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(toggle_label, callback_data="toggle_chat")],
            [
                InlineKeyboardButton("Test AI", callback_data="test_ai"),
                InlineKeyboardButton("Groups List", callback_data="list_groups"),
            ],
            [
                InlineKeyboardButton("Refresh Panel", callback_data="refresh_panel"),
                InlineKeyboardButton("Back to Start", callback_data="back_start"),
            ],
        ]
    )


async def _human_typing(chat_id: int, text_hint: str = "") -> None:
    """Shows a subtle, realistic human typing indicator before replying."""
    try:
        await app.send_chat_action(chat_id, ChatAction.TYPING)
        word_count = max(1, len(text_hint.split()))
        delay = min(2.6, max(1.1, 0.9 + word_count * 0.12 + random.uniform(0.15, 0.4)))
        await asyncio.sleep(delay)
    except Exception:
        pass


def _prepare_natural_speech(text: str) -> str:
    """Cleans symbols/emojis and adds natural micro-pauses for realistic human speech."""
    clean = text.replace("||", "... ").strip()
    clean = re.sub(r"[*_`~#]", "", clean)
    clean = re.sub(
        r"[\U00010000-\U0010ffff\u2600-\u27bf\u200d\ufe0f]",
        "",
        clean,
        flags=re.UNICODE,
    )
    replacements = {
        r"\bnhi\b": "nahi",
        r"\bkyu\b": "kyun",
        r"\bkya\b": "kyaa",
        r"\bplz\b": "please",
        r"\bu\b": "tum",
        r"\br\b": "ho",
        r"\bmsg\b": "message",
        r"\bgf\b": "girlfriend",
        r"\bbf\b": "boyfriend",
    }
    for pattern, repl in replacements.items():
        clean = re.sub(pattern, repl, clean, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", clean).strip()


async def _send_female_voice_reply(message: Message, text: str) -> bool:
    """Converts Hinglish reply into a realistic, natural female voice note."""
    if not edge_tts or not text:
        return False
    speech_text = _prepare_natural_speech(text)
    if not speech_text:
        return False
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".ogg") as tmp:
            tmp_path = tmp.name
        communicate = edge_tts.Communicate(
            speech_text,
            VOICE_NAME,
            pitch=VOICE_PITCH,
            rate=VOICE_RATE,
        )
        await communicate.save(tmp_path)
        await app.send_chat_action(message.chat.id, ChatAction.RECORD_AUDIO)
        await asyncio.sleep(1.1)
        await message.reply_voice(tmp_path)
        return True
    except Exception as e:
        logger.debug(f"Voice TTS skipped: {e}")
        return False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


async def _maybe_react(message: Message, is_owner_msg: bool) -> None:
    if random.random() > 0.22:
        return
    emoji = random.choice(["❤️", "😘"]) if is_owner_msg else random.choice(["😊", "😂", "❤️"])
    try:
        await app.send_reaction(message.chat.id, message.id, emoji)
    except Exception:
        pass


async def _send_split_reply(message: Message, raw_reply: str, chat_id: int) -> None:
    parts = ai_engine.split_two_part_reply(raw_reply)
    for part in parts[:1]:
        if part.lower().startswith(f"{BOT_NAME.lower()}:"):
            part = part.split(":", 1)[1].strip()
        if not part:
            continue
        await message.reply_text(part)
        await db.append_chat_message(chat_id, f"{BOT_NAME}: {part}")


async def _extract_image_bytes(message: Message) -> tuple[bytes, str]:
    try:
        if message.sticker:
            if not message.sticker.is_animated and not message.sticker.is_video:
                bio = await app.download_media(message.sticker.file_id, in_memory=True)
                if bio:
                    return bytes(bio.getbuffer()), "image/webp"
            elif message.sticker.thumbs:
                bio = await app.download_media(message.sticker.thumbs[0].file_id, in_memory=True)
                if bio:
                    return bytes(bio.getbuffer()), "image/jpeg"
        elif message.photo:
            bio = await app.download_media(message.photo.file_id, in_memory=True)
            if bio:
                return bytes(bio.getbuffer()), "image/jpeg"
    except Exception as e:
        logger.debug(f"Media download skipped: {e}")
    return b"", ""


async def _process_and_reply_media(
    message: Message, sender_name: str, should_reply: bool, is_owner_msg: bool
) -> None:
    emoji = message.sticker.emoji if (message.sticker and message.sticker.emoji) else ""
    unique_id = message.sticker.file_unique_id if message.sticker else ""
    file_id = message.sticker.file_id if message.sticker else ""

    if not should_reply:
        if file_id and unique_id:
            quick_mood = ai_engine.guess_mood_from_emoji(emoji)
            await db.save_sticker(unique_id, file_id, quick_mood, f"Sticker {emoji}".strip())
        return

    img_bytes, mime_type = await _extract_image_bytes(message)
    mood, desc, witty_reply = await ai_engine.scan_sticker_or_photo(
        image_bytes=img_bytes,
        mime_type=mime_type,
        emoji=emoji,
        bot_name=BOT_NAME,
        is_owner_msg=is_owner_msg,
    )

    if file_id and unique_id:
        await db.save_sticker(unique_id, file_id, mood, desc)

    await db.append_chat_message(
        message.chat.id,
        f"{sender_name}: [Sticker/Photo: {desc or mood}]",
    )

    matched_sticker_id = await db.get_matching_sticker(mood, exclude_unique_id=unique_id)
    try:
        if matched_sticker_id:
            await asyncio.sleep(1.0)
            await message.reply_sticker(matched_sticker_id)
            await db.append_chat_message(message.chat.id, f"{BOT_NAME}: [Sent {mood} sticker]")
        else:
            await _human_typing(message.chat.id, witty_reply)
            await message.reply_text(witty_reply)
            await db.append_chat_message(message.chat.id, f"{BOT_NAME}: {witty_reply}")
    except FloodWait as fw:
        await asyncio.sleep(fw.value + 1)
    except Exception as e:
        logger.debug(f"Media reply skipped: {e}")


@app.on_message(filters.command("start"))
async def cmd_start(_, message: Message):
    if message.chat.type != ChatType.PRIVATE:
        await message.reply_text(
            f"**Hey! Main {BOT_NAME} hoon — group mein mujhe mention ya reply karo, main baat karungi!**"
        )
        return

    user = message.from_user
    mention = user.mention if user else "Dost"
    uid = user.id if user else 0
    await message.reply_text(
        build_start_text(mention),
        reply_markup=build_start_kb(uid),
        disable_web_page_preview=True,
    )


@app.on_message(filters.command(["panel", "help"]))
async def cmd_panel(_, message: Message):
    if message.chat.type != ChatType.PRIVATE:
        await message.reply_text(f"**Main {BOT_NAME} hoon! Group mein mujhe tag ya reply karo.**")
        return
    if message.from_user and not is_owner(message.from_user.id):
        await message.reply_text(
            f"**{BOT_NAME} Commands:**\n"
            "**• /start — Main menu kholein**\n"
            "**• /roast — Light-hearted funny joke**\n"
            "**• /ship — Love meter check karein**\n"
            "**• /td — Truth ya Dare khelein**"
        )
        return
    await message.reply_text(await build_panel_text(), reply_markup=await build_panel_kb())


@app.on_message(filters.command(["roast", "ship", "td"]))
async def cmd_fun_games(_, message: Message):
    cmd = message.command[0].lower()
    sender = message.from_user.first_name if message.from_user else "Tum"
    target1 = sender
    target2 = "Group Member"

    if message.reply_to_message and message.reply_to_message.from_user:
        target1 = message.reply_to_message.from_user.first_name or target1
    elif len(message.command) >= 2:
        target1 = message.command[1]
        if len(message.command) >= 3:
            target2 = message.command[2]

    await _human_typing(message.chat.id, "game reply")
    reply = await ai_engine.generate_game_reply(cmd, target1, target2, bot_name=BOT_NAME)
    await message.reply_text(reply)


@app.on_message(filters.group & filters.new_chat_members)
async def on_member_join(_, message: Message):
    if not await db.get_auto_chat():
        return
    for member in message.new_chat_members:
        if member.id == BOT_ID:
            await message.reply_text(f"Hello sabko! Main {BOT_NAME} aa gayi hoon, ab mast baatein karenge.")
            return
        name = member.first_name or "Naya Member"
        msg = await ai_engine.generate_welcome_bye("welcome", name, bot_name=BOT_NAME)
        await _human_typing(message.chat.id, msg)
        await message.reply_text(msg)
        break


@app.on_message(filters.group & filters.left_chat_member)
async def on_member_left(_, message: Message):
    if not await db.get_auto_chat() or not message.left_chat_member:
        return
    if message.left_chat_member.id == BOT_ID:
        return
    name = message.left_chat_member.first_name or "Member"
    msg = await ai_engine.generate_welcome_bye("bye", name, bot_name=BOT_NAME)
    await _human_typing(message.chat.id, msg)
    await message.reply_text(msg)


@app.on_callback_query()
async def on_panel_cb(_, query: CallbackQuery):
    data = query.data
    user = query.from_user
    uid = user.id if user else 0
    mention = user.mention if user else "Dost"

    if data == "chat_with_me":
        await query.answer(f"{BOT_NAME} ready hai!")
        greet = (
            f"**Haan babu {mention}, bolo kya haal hai? Kuch bhi likho ya voice bhejo!**"
            if is_owner(uid)
            else f"**Haan {mention}, bolo kya haal hai? Kuch likho ya sticker bhejo, achhe se baat karenge!**"
        )
        await query.message.reply_text(greet)
        return

    if data == "all_commands":
        await query.answer()
        cmd_text = (
            f"**{BOT_NAME} — All Commands**\n\n"
            "**• /start — Start screen & menu**\n"
            "**• /roast @user — Funny joke**\n"
            "**• /ship @u1 @u2 — Love compatibility**\n"
            "**• /td — Truth or Dare**\n"
            "**• /panel — Admin control panel**\n"
            "**• /broadcast <msg> — Broadcast to all groups**\n\n"
            "**Tip: 'bol kar sunao' likho ya voice note bhejo, main female voice note mein jawab dungi!**"
        )
        await query.message.edit_text(
            cmd_text,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("Back", callback_data="back_start")]]
            ),
        )
        return

    if data == "how_to_use":
        await query.answer()
        await query.message.edit_text(
            f"**How to use {BOT_NAME}:**\n\n"
            "**1. Add to a group button par click karke mujhe apne group mein add karein.**\n"
            "**2. Group mein normal baat karein, voice note bhejein ya sticker bhejein — main khud reply karungi!**",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("Back", callback_data="back_start")]]
            ),
        )
        return

    if data == "back_start":
        await query.answer()
        await query.message.edit_text(
            build_start_text(mention),
            reply_markup=build_start_kb(uid),
            disable_web_page_preview=True,
        )
        return

    if not is_owner(uid):
        await query.answer("Sirf Leo use kar sakta hai.", show_alert=True)
        return

    if data == "open_panel":
        await query.answer()
        await query.message.edit_text(await build_panel_text(), reply_markup=await build_panel_kb())
    elif data == "toggle_chat":
        curr = await db.get_auto_chat()
        await db.set_auto_chat(not curr)
        await query.answer(f"Auto AI Chat {'OFF' if curr else 'ON'} kar diya gaya!")
        await query.message.edit_text(await build_panel_text(), reply_markup=await build_panel_kb())
    elif data == "test_ai":
        await query.answer("AI test ho raha hai...")
        sample = await ai_engine.generate_reply(
            history=["Rahul: aaj mausam mast hai"],
            sender_name="Leo",
            user_text="kya kar rahi ho?",
            bot_name=BOT_NAME,
            group_title="Test Group",
            chat_id=0,
            is_owner_msg=True,
        )
        status = (
            f"Warning: `{ai_engine.LAST_AI_ERROR[:180]}`"
            if ai_engine.LAST_AI_ERROR
            else "Status: Real AI 100% Working!"
        )
        await query.message.reply_text(f"**AI Sample Reply:** {sample}\n\n{status}")
    elif data == "list_groups":
        groups = await db.get_groups()
        if not groups:
            await query.answer("Abhi koi group connected nahi hai.", show_alert=True)
            return
        lines = [f"{i}. {g['title']} (`{g['chat_id']}`)" for i, g in enumerate(groups[:30], 1)]
        await query.message.reply_text("**Connected Groups:**\n\n" + "\n".join(lines))
        await query.answer()
    elif data == "refresh_panel":
        await query.message.edit_text(await build_panel_text(), reply_markup=await build_panel_kb())
        await query.answer("Updated!")


@app.on_message(filters.command("testai") & filters.private)
async def cmd_testai(_, message: Message):
    if message.from_user and not is_owner(message.from_user.id):
        return
    sample = await ai_engine.generate_reply(
        history=["Rahul: aaj mausam mast hai"],
        sender_name="Leo",
        user_text="kya kar rahi ho?",
        bot_name=BOT_NAME,
        group_title="Test Group",
        chat_id=0,
        is_owner_msg=True,
    )
    status = (
        f"Warning: `{ai_engine.LAST_AI_ERROR[:180]}`"
        if ai_engine.LAST_AI_ERROR
        else "Status: Real AI 100% Working!"
    )
    await message.reply_text(f"**AI Sample Reply:** {sample}\n\n{status}")


@app.on_message(filters.command("broadcast") & filters.private)
async def cmd_broadcast(_, message: Message):
    if message.from_user and not is_owner(message.from_user.id):
        return
    if not message.reply_to_message and len(message.command) < 2:
        await message.reply_text("Usage: `/broadcast Hello sabko!` ya kisi message par reply karke `/broadcast` likhein.")
        return

    groups = await db.get_groups()
    if not groups:
        await message.reply_text("Abhi koi group registered nahi hai.")
        return

    status_msg = await message.reply_text(f"Broadcasting to {len(groups)} groups...")
    sent, failed = 0, 0
    text_to_send = message.text.split(None, 1)[1] if len(message.command) > 1 else ""

    for g in groups:
        cid = g["chat_id"]
        try:
            if message.reply_to_message:
                await message.reply_to_message.copy(cid)
            else:
                await app.send_message(cid, text_to_send)
            sent += 1
            await asyncio.sleep(config.BROADCAST_DELAY)
        except FloodWait as fw:
            await asyncio.sleep(fw.value + 1)
        except Exception:
            failed += 1

    await status_msg.edit_text(f"Broadcast Complete!\n- Sent: `{sent}`\n- Failed: `{failed}`")


@app.on_message(filters.private & (filters.sticker | filters.photo))
async def private_sticker_or_photo(_, message: Message):
    uid = message.from_user.id if message.from_user else 0
    sender_name = message.from_user.first_name if (message.from_user and message.from_user.first_name) else "Dost"
    await _process_and_reply_media(message, sender_name, should_reply=True, is_owner_msg=is_owner(uid))


@app.on_message(filters.private & filters.voice)
async def private_voice_reply(_, message: Message):
    uid = message.from_user.id if message.from_user else 0
    owner_flag = is_owner(uid)
    sender_name = "Leo" if owner_flag else (message.from_user.first_name if message.from_user else "Dost")
    reply_text = await ai_engine.generate_reply(
        history=[],
        sender_name=sender_name,
        user_text="Ek voice message bheja hai",
        bot_name=BOT_NAME,
        group_title="Private DM",
        chat_id=message.chat.id,
        is_owner_msg=owner_flag,
    )
    sent_voice = await _send_female_voice_reply(message, reply_text)
    if not sent_voice:
        await _human_typing(message.chat.id, reply_text)
        await _send_split_reply(message, reply_text, message.chat.id)


@app.on_message(filters.private & filters.text & ~filters.command(["start", "panel", "help", "testai", "broadcast", "roast", "ship", "td"]))
async def private_ai_chat(_, message: Message):
    if not message.text:
        return
    chat_id = message.chat.id
    uid = message.from_user.id if message.from_user else 0
    owner_flag = is_owner(uid)
    sender_name = "Leo" if owner_flag else (message.from_user.first_name if message.from_user else "Dost")

    fact = ai_engine.extract_notable_fact(message.text)
    if fact and uid:
        await db.add_user_memory(uid, sender_name, fact)
    mem_text = await db.get_user_memory_text(uid) if uid else ""

    history = await db.append_chat_message(chat_id, f"{sender_name}: {message.text}")
    replied_context = ""
    if message.reply_to_message and message.reply_to_message.text:
        replied_context = message.reply_to_message.text[:120]

    reply_text = await ai_engine.generate_reply(
        history=history,
        sender_name=sender_name,
        user_text=message.text,
        bot_name=BOT_NAME,
        group_title="Private DM",
        replied_context=replied_context,
        chat_id=chat_id,
        is_owner_msg=owner_flag,
        memory_note=mem_text,
    )

    low = message.text.lower()
    wants_voice = any(w in low for w in ("bol kar", "voice", "awaaz", "audio", "sunao"))
    if wants_voice and await _send_female_voice_reply(message, reply_text):
        await db.append_chat_message(chat_id, f"{BOT_NAME}: [Voice Note]")
        return

    try:
        await _human_typing(chat_id, reply_text)
        await _send_split_reply(message, reply_text, chat_id)
    except Exception as e:
        logger.debug(f"DM reply skipped: {e}")


@app.on_message(filters.group & ~filters.me)
async def group_ai_chat(_, message: Message):
    chat = message.chat
    if not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    title = chat.title or f"Group {chat.id}"
    await db.register_group(chat.id, title)

    uid = message.from_user.id if message.from_user else 0
    owner_flag = is_owner(uid)
    sender_name = "Leo" if owner_flag else (
        message.from_user.first_name if (message.from_user and message.from_user.first_name) else "Member"
    )

    is_replied = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and message.reply_to_message.from_user.id == BOT_ID
    )

    if message.sticker or message.photo:
        auto_on = await db.get_auto_chat()
        now = time.time()
        user_gap_ok = (now - LAST_USER_REPLY.get((chat.id, uid), 0.0)) >= PER_USER_COOLDOWN
        should_reply = auto_on and (
            is_replied
            or (
                user_gap_ok
                and random.random() < (PERFECT_REPLY_CHANCE * 0.6)
                and (now - LAST_GROUP_REPLY.get(chat.id, 0.0) >= PERFECT_COOLDOWN)
            )
        )
        if should_reply:
            LAST_GROUP_REPLY[chat.id] = now
            if uid:
                LAST_TARGETED_USER[chat.id] = (uid, now)
                LAST_USER_REPLY[(chat.id, uid)] = now
        await _process_and_reply_media(message, sender_name, should_reply=should_reply, is_owner_msg=owner_flag)
        return

    if message.voice:
        if not await db.get_auto_chat():
            return
        now = time.time()
        if is_replied or (now - LAST_GROUP_REPLY.get(chat.id, 0.0) >= PERFECT_COOLDOWN):
            LAST_GROUP_REPLY[chat.id] = now
            if uid:
                LAST_TARGETED_USER[chat.id] = (uid, now)
                LAST_USER_REPLY[(chat.id, uid)] = now
            reply_text = await ai_engine.generate_reply(
                history=[],
                sender_name=sender_name,
                user_text="Group mein voice message bheja hai",
                bot_name=BOT_NAME,
                group_title=title,
                chat_id=chat.id,
                is_owner_msg=owner_flag,
            )
            if not await _send_female_voice_reply(message, reply_text):
                await _human_typing(chat.id, reply_text)
                await _send_split_reply(message, reply_text, chat.id)
        return

    if not message.text or message.text.startswith("/"):
        return

    if uid:
        fact = ai_engine.extract_notable_fact(message.text)
        if fact:
            await db.add_user_memory(uid, sender_name, fact)

    history = await db.append_chat_message(chat.id, f"{sender_name}: {message.text}")

    if not await db.get_auto_chat():
        return

    txt_lower = message.text.lower()
    is_mentioned = (
        BOT_NAME.lower() in txt_lower
        or (BOT_USERNAME and f"@{BOT_USERNAME.lower()}" in txt_lower)
    )

    now = time.time()
    last_uid, last_ts = LAST_TARGETED_USER.get(chat.id, (0, 0.0))
    in_active_convo = bool(uid and uid == last_uid and (now - last_ts) <= 90.0)
    same_user_recent = bool(uid and (now - LAST_USER_REPLY.get((chat.id, uid), 0.0)) < PER_USER_COOLDOWN)

    raw_abuse = (not owner_flag) and ai_engine.is_abusive_message(message.text)
    targeted_at_bot = is_replied or is_mentioned or in_active_convo

    # Mark user as rude if they abuse/insult the bot directly or during an ongoing conversation with the bot
    if raw_abuse and targeted_at_bot and uid:
        RUDE_USER_UNTIL[uid] = now + 900.0  # 15 mins rude mode ONLY for this user

    user_is_rude = bool(uid and RUDE_USER_UNTIL.get(uid, 0.0) > now)
    abuse_for_bot = (not owner_flag) and (
        (raw_abuse and targeted_at_bot)
        or (user_is_rude and targeted_at_bot)
    )

    # Ignore random gaali between friends if not aimed at the bot
    if raw_abuse and not targeted_at_bot:
        return

    # Prevent back-to-back double replies to the same user's rapid messages unless they explicitly replied/mentioned or abused
    if same_user_recent and not (is_replied or is_mentioned or abuse_for_bot or owner_flag):
        return

    is_greeting = ai_engine.is_greeting_message(message.text)

    replied_to_owner = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and config.OWNER_ID != 0
        and message.reply_to_message.from_user.id == config.OWNER_ID
    )
    mentions_leo = (not owner_flag) and ("leo" in txt_lower or replied_to_owner)
    is_jealous_alert = mentions_leo and (random.random() < 0.55)

    # Direct triggers (explicit reply/mention, abuse at bot, owner, greeting) vs random chat
    explicit_trigger = is_replied or is_mentioned or abuse_for_bot or owner_flag or is_jealous_alert or is_greeting

    words_count = len(message.text.strip().split())
    if not explicit_trigger and words_count < 2:
        return

    if not (explicit_trigger or random.random() < PERFECT_REPLY_CHANCE):
        return

    if not (is_replied or is_mentioned or abuse_for_bot) and (now - LAST_GROUP_REPLY.get(chat.id, 0.0) < PERFECT_COOLDOWN):
        return

    LAST_GROUP_REPLY[chat.id] = now
    if uid:
        LAST_TARGETED_USER[chat.id] = (uid, now)
        LAST_USER_REPLY[(chat.id, uid)] = now

    if not abuse_for_bot:
        asyncio.create_task(_maybe_react(message, owner_flag))

    replied_context = ""
    if message.reply_to_message and message.reply_to_message.text:
        replied_context = message.reply_to_message.text[:120]

    mem_text = await db.get_user_memory_text(uid) if uid else ""

    reply_text = await ai_engine.generate_reply(
        history=history,
        sender_name=sender_name,
        user_text=message.text,
        bot_name=BOT_NAME,
        group_title=title,
        replied_context=replied_context,
        chat_id=chat.id,
        is_owner_msg=owner_flag,
        is_jealous_alert=is_jealous_alert,
        is_rude_user=abuse_for_bot,
        memory_note=mem_text,
    )

    wants_voice = (is_mentioned or is_replied) and (not abuse_for_bot) and any(
        w in txt_lower for w in ("bol kar", "voice", "awaaz", "audio", "sunao")
    )
    if wants_voice and await _send_female_voice_reply(message, reply_text):
        await db.append_chat_message(chat.id, f"{BOT_NAME}: [Voice Note]")
        return

    try:
        await _human_typing(chat.id, reply_text)
        await _send_split_reply(message, reply_text, chat.id)
    except FloodWait as fw:
        await asyncio.sleep(fw.value + 1)
    except Exception as e:
        logger.debug(f"Reply skipped in {chat.id}: {e}")


async def main():
    global BOT_ID, BOT_NAME, BOT_USERNAME
    await app.start()
    me = await app.get_me()
    BOT_ID = me.id
    BOT_NAME = os.getenv("BOT_NAME", "Keo").strip() or me.first_name or "Keo"
    BOT_USERNAME = me.username or ""
    logger.info(f"Started {BOT_NAME} (@{BOT_USERNAME}) [ID: {BOT_ID}]")
    await asyncio.Event().wait()


if __name__ == "__main__":
    app.run(main())
