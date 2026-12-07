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
BOT_NAME: str = "Leo"
BOT_USERNAME: str = ""
LAST_GROUP_REPLY: Dict[int, float] = {}


def is_owner(user_id: int) -> bool:
    return config.OWNER_ID == 0 or user_id == config.OWNER_ID


async def build_panel_text() -> str:
    groups = await db.get_groups()
    auto_chat = await db.get_auto_chat()
    status_icon = "ON" if auto_chat else "OFF"
    warn_line = f"\n- **Last AI Warning:** `{ai_engine.LAST_AI_ERROR[:180]}`" if ai_engine.LAST_AI_ERROR else ""
    return (
        f"**{BOT_NAME} — AI Group Chat Control Panel**\n\n"
        f"- **Bot Mode:** Official Bot Token (Zero ID Ban Risk)\n"
        f"- **Connected Groups:** `{len(groups)}`\n"
        f"- **Real AI Group Chat:** `{status_icon}` ({ai_engine.get_engine_status()})\n"
        f"- **Database:** `{'MongoDB Permanent' if db.use_mongo else 'Local JSON'}`"
        f"{warn_line}\n\n"
        "Neeche buttons se control karein:"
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
            [InlineKeyboardButton("Refresh Panel", callback_data="refresh_panel")],
        ]
    )


@app.on_message(filters.command(["start", "panel", "help"]))
async def cmd_panel(_, message: Message):
    if message.chat.type != ChatType.PRIVATE:
        await message.reply_text(f"Main `{BOT_NAME}` hoon! Group mein mujhe tag ya reply karo, main baat karunga.")
        return
    if message.from_user and not is_owner(message.from_user.id):
        await message.reply_text("Yeh bot sirf owner ke control mein hai.")
        return
    await message.reply_text(await build_panel_text(), reply_markup=await build_panel_kb())


@app.on_callback_query()
async def on_panel_cb(_, query: CallbackQuery):
    if query.from_user and not is_owner(query.from_user.id):
        await query.answer("Sirf owner use kar sakta hai.", show_alert=True)
        return

    data = query.data
    if data == "toggle_chat":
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


@app.on_message(filters.group & ~filters.me)
async def group_ai_chat(_, message: Message):
    chat = message.chat
    if not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    title = chat.title or f"Group {chat.id}"
    await db.register_group(chat.id, title)

    if not message.text or message.text.startswith("/"):
        return

    sender_name = (
        message.from_user.first_name
        if message.from_user and message.from_user.first_name
        else "Member"
    )

    # Record every group message permanently in MongoDB
    history = await db.append_chat_message(chat.id, f"{sender_name}: {message.text}")

    if not await db.get_auto_chat():
        return

    is_replied = bool(
        message.reply_to_message
        and message.reply_to_message.from_user
        and message.reply_to_message.from_user.id == BOT_ID
    )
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
    BOT_NAME = me.first_name or "Leo"
    BOT_USERNAME = me.username or ""
    logger.info(f"Started {BOT_NAME} (@{BOT_USERNAME}) [ID: {BOT_ID}]")
    await asyncio.Event().wait()


if __name__ == "__main__":
    app.run(main())
