import asyncio
import logging
import os
import random
import time
from typing import Dict
from pyrogram import Client, filters
from pyrogram.enums import ChatAction, ChatType
from pyrogram.errors import FloodWait
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
import ai_engine
import config
from database import db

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
BOT_NAME: str = os.getenv("BOT_NAME", "Akshu").strip() or "Akshu"
BOT_USERNAME: str = ""
LAST_GROUP_REPLY: Dict[int, float] = {}

UPDATES_URL = os.getenv("UPDATES_URL", "https://t.me/Telegram").strip()
SUPPORT_URL = os.getenv("SUPPORT_URL", "https://t.me/Telegram").strip()


def is_owner(user_id: int) -> bool:
    return config.OWNER_ID == 0 or user_id == config.OWNER_ID


def build_start_text(user_mention: str) -> str:
    return (
        f"**Hey {user_mention}, I'm {BOT_NAME}.**\n\n"
        f"**Tell me about your day, or bring your friends to any group for a round of fun chat. "
        f"We can pick up our chat here whenever you like.**\n\n"
        f"**I can scan stickers/memes and reply with matching stickers in groups & DM! /panel manages admin controls.**"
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


async def _extract_image_bytes(message: Message) -> tuple[bytes, str]:
    """Downloads static sticker, sticker thumbnail, or photo into memory for Vision scan."""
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


async def _process_and_reply_media(message: Message, sender_name: str, should_reply: bool) -> None:
    """Scans incoming sticker/photo, saves sticker to bank, and replies with matching sticker/text."""
    emoji = message.sticker.emoji if (message.sticker and message.sticker.emoji) else ""
    unique_id = message.sticker.file_unique_id if message.sticker else ""
    file_id = message.sticker.file_id if message.sticker else ""

    # If we shouldn't reply, still save static sticker quickly using emoji mood so bank grows fast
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
            await message.reply_sticker(matched_sticker_id)
            await db.append_chat_message(message.chat.id, f"{BOT_NAME}: [Sent {mood} sticker]")
        else:
            await app.send_chat_action(message.chat.id, ChatAction.TYPING)
            await asyncio.sleep(1.0)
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
        await message.reply_text(f"**Main {BOT_NAME} hoon! Group mein mujhe tag ya reply karo, main baat karungi.**")
        return
    if message.from_user and not is_owner(message.from_user.id):
        await message.reply_text(
            f"**{BOT_NAME} Commands:**\n"
            "**• /start — Main menu kholein**\n"
            "**• Mujhe seedha message ya sticker bhejein, main usi type ka reply dungi!**"
        )
        return
    await message.reply_text(await build_panel_text(), reply_markup=await build_panel_kb())


@app.on_callback_query()
async def on_panel_cb(_, query: CallbackQuery):
    data = query.data
    user = query.from_user
    uid = user.id if user else 0
    mention = user.mention if user else "Dost"

    if data == "chat_with_me":
        await query.answer(f"{BOT_NAME} ready hai!")
        await query.message.reply_text(
            f"**Haan {mention}, bolo kya haal hai? Kuch bhi likho ya sticker bhejo, main yahin hoon!**"
        )
        return

    if data == "all_commands":
        await query.answer()
        cmd_text = (
            f"**{BOT_NAME} — All Commands**\n\n"
            "**• /start — Start screen & menu**\n"
            "**• /panel — Admin control panel**\n"
            "**• /testai — Check AI engine status**\n"
            "**• /broadcast <msg> — Send message to all groups**\n\n"
            "**Tip: Group mein sticker ya photo bhejo, main scan karke usi mood ka sticker wapas bhejungi!**"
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
            "**2. Group mein normal baat karein ya sticker bhejein — main scan karke usi type ka reply dungi!**",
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
        await query.answer("Sirf owner use kar sakta hai.", show_alert=True)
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
            sender_name="Sohail",
            user_text="aur bhai kya chal raha hai aajkal?",
            bot_name=BOT_NAME,
            group_title="Test Group",
            chat_id=0,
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
        sender_name="Sohail",
        user_text="aur bhai kya chal raha hai aajkal?",
        bot_name=BOT_NAME,
        group_title="Test Group",
        chat_id=0,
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
    sender_name = (
        message.from_user.first_name
        if message.from_user and message.from_user.first_name
        else "Dost"
    )
    await _process_and_reply_media(message, sender_name, should_reply=True)


@app.on_message(filters.private & filters.text & ~filters.command(["start", "panel", "help", "testai", "broadcast"]))
async def private_ai_chat(_, message: Message):
    if not message.text:
        return
    chat_id = message.chat.id
    sender_name = (
        message.from_user.first_name
        if message.from_user and message.from_user.first_name
        else "Dost"
    )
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
    )
    reply_text = reply_text.strip().strip('"').strip("'")
    if reply_text.lower().startswith(f"{BOT_NAME.lower()}:"):
        reply_text = reply_text.split(":", 1)[1].strip()

    try:
        await app.send_chat_action(chat_id, ChatAction.TYPING)
        await asyncio.sleep(min(2.0, max(0.6, len(reply_text) * 0.03)))
        await message.reply_text(reply_text)
        await db.append_chat_message(chat_id, f"{BOT_NAME}: {reply_text}")
    except Exception as e:
        logger.debug(f"DM reply skipped: {e}")


@app.on_message(filters.group & ~filters.me)
async def group_ai_chat(_, message: Message):
    chat = message.chat
    if not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    title = chat.title or f"Group {chat.id}"
    await db.register_group(chat.id, title)

    sender_name = (
        message.from_user.first_name
        if message.from_user and message.from_user.first_name
        else "Member"
    )

    is_replied = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and message.reply_to_message.from_user.id == BOT_ID
    )

    # Handle incoming stickers or photos in groups
    if message.sticker or message.photo:
        auto_on = await db.get_auto_chat()
        now = time.time()
        should_reply = auto_on and (
            is_replied
            or (
                random.random() < config.CHAT_REPLY_CHANCE
                and (now - LAST_GROUP_REPLY.get(chat.id, 0.0) >= config.CHAT_COOLDOWN)
            )
        )
        if should_reply:
            LAST_GROUP_REPLY[chat.id] = now
        await _process_and_reply_media(message, sender_name, should_reply=should_reply)
        return

    if not message.text or message.text.startswith("/"):
        return

    history = await db.append_chat_message(chat.id, f"{sender_name}: {message.text}")

    if not await db.get_auto_chat():
        return

    txt_lower = message.text.lower()
    is_mentioned = (
        BOT_NAME.lower() in txt_lower
        or (BOT_USERNAME and f"@{BOT_USERNAME.lower()}" in txt_lower)
    )

    now = time.time()
    if not (is_replied or is_mentioned or random.random() < config.CHAT_REPLY_CHANCE):
        return

    if not is_replied and (now - LAST_GROUP_REPLY.get(chat.id, 0.0) < config.CHAT_COOLDOWN):
        return

    LAST_GROUP_REPLY[chat.id] = now

    replied_context = ""
    if message.reply_to_message and message.reply_to_message.text:
        replied_context = message.reply_to_message.text[:120]

    reply_text = await ai_engine.generate_reply(
        history=history,
        sender_name=sender_name,
        user_text=message.text,
        bot_name=BOT_NAME,
        group_title=title,
        replied_context=replied_context,
        chat_id=chat.id,
    )

    reply_text = reply_text.strip().strip('"').strip("'")
    if reply_text.lower().startswith(f"{BOT_NAME.lower()}:"):
        reply_text = reply_text.split(":", 1)[1].strip()

    try:
        await app.send_chat_action(chat.id, ChatAction.TYPING)
        await asyncio.sleep(min(2.5, max(0.8, len(reply_text) * 0.04)))
        await message.reply_text(reply_text)
        await db.append_chat_message(chat.id, f"{BOT_NAME}: {reply_text}")
    except FloodWait as fw:
        await asyncio.sleep(fw.value + 1)
    except Exception as e:
        logger.debug(f"Reply skipped in {chat.id}: {e}")


async def main():
    global BOT_ID, BOT_NAME, BOT_USERNAME
    await app.start()
    me = await app.get_me()
    BOT_ID = me.id
    BOT_NAME = os.getenv("BOT_NAME", "Akshu").strip() or me.first_name or "Akshu"
    BOT_USERNAME = me.username or ""
    logger.info(f"Started {BOT_NAME} (@{BOT_USERNAME}) [ID: {BOT_ID}]")
    await asyncio.Event().wait()


if __name__ == "__main__":
    app.run(main())
