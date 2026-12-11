import asyncio
import logging
import os
import re
import sys
import types
from typing import Any, Dict, List, Optional, Tuple

from pyrogram import Client
from pyrogram.errors import FloodWait, InviteHashExpired, UserAlreadyParticipant
import pyrogram.errors as _pyro_errors
from pyrogram.errors import RPCError as _PyroRPCError

# Compatibility shim: py-tgcalls 2.x imports legacy Groupcall* error classes removed in newer Pyrogram
for _legacy_err in (
    "GroupcallForbidden",
    "GroupcallNotModified",
    "GroupcallAlreadyStarted",
    "GroupcallInvalid",
    "GroupcallJoinMissing",
):
    if not hasattr(_pyro_errors, _legacy_err):
        setattr(_pyro_errors, _legacy_err, type(_legacy_err, (_PyroRPCError,), {}))

import pyrogram.raw.functions.phone as _pyro_raw_phone
import pyrogram.raw.types as _pyro_raw_types
from pyrogram.raw.core import TLObject as _PyroTLObject


def _make_compat_tl_class(cls_name: str, base_cls: Any = _PyroTLObject):
    slots_tuple = tuple(getattr(base_cls, "__slots__", ()))
    need_dict = "__dict__" not in slots_tuple

    def _tl_init(self, *args, **kwargs):
        for idx, val in enumerate(args):
            setattr(self, f"_arg{idx}", val)
        for k, v in kwargs.items():
            setattr(self, k, v)
        if not hasattr(self, "block"):
            try:
                setattr(self, "block", None)
            except AttributeError:
                pass

    ns: Dict[str, Any] = {
        "__init__": _tl_init,
        "write": lambda self, *a, **kw: b"",
    }
    if need_dict:
        ns["__slots__"] = ("__dict__", "block")

    return type(f"_Compat_{cls_name}", (base_cls,), ns)


class _CompatRawModule(types.ModuleType):
    """Dynamically synthesizes or wraps Telegram raw TL classes imported by py-tgcalls."""

    def __init__(self, real_mod: types.ModuleType):
        super().__init__(real_mod.__name__)
        self.__dict__.update(real_mod.__dict__)
        self._real_mod = real_mod

    def __getattr__(self, name: str):
        if hasattr(self._real_mod, name):
            val = getattr(self._real_mod, name)
            if isinstance(val, type):
                wrapped = _make_compat_tl_class(name, val)
                setattr(self._real_mod, name, wrapped)
                setattr(self, name, wrapped)
                return wrapped
            return val
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        synth_cls = _make_compat_tl_class(name)
        setattr(self._real_mod, name, synth_cls)
        setattr(self, name, synth_cls)
        return synth_cls


if not isinstance(sys.modules.get("pyrogram.raw.functions.phone"), _CompatRawModule):
    _pyro_raw_phone = _CompatRawModule(_pyro_raw_phone)
    sys.modules["pyrogram.raw.functions.phone"] = _pyro_raw_phone
if not isinstance(sys.modules.get("pyrogram.raw.types"), _CompatRawModule):
    _pyro_raw_types = _CompatRawModule(_pyro_raw_types)
    sys.modules["pyrogram.raw.types"] = _pyro_raw_types


def _apply_raw_phone_compat():
    import pyrogram.raw.functions as _raw_funcs_pkg

    phone_mod = sys.modules.get("pyrogram.raw.functions.phone")
    if phone_mod is None:
        return

    real_mod = getattr(phone_mod, "_real_mod", phone_mod)
    for _cls_name in (
        "JoinGroupCall",
        "LeaveGroupCall",
        "CreateGroupCall",
        "EditGroupCallTitle",
        "GetGroupCallChainBlocks",
        "InviteConferenceCallParticipant",
        "CreateConferenceCall",
    ):
        _cls = getattr(real_mod, _cls_name, None) or getattr(phone_mod, _cls_name, None)
        if isinstance(_cls, type):
            wrapped = _make_compat_tl_class(_cls_name, _cls)
            setattr(real_mod, _cls_name, wrapped)
            setattr(phone_mod, _cls_name, wrapped)

    setattr(_raw_funcs_pkg, "phone", phone_mod)


_apply_raw_phone_compat()

from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config

logger = logging.getLogger("LeoAIChatBot.VC")

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

_PYTGCALLS_VER = 0
PyTgCalls = None
MediaStream = None
AudioQuality = None
AudioPiped = None
StreamAudioEnded = None


def _ensure_pytgcalls_loaded() -> bool:
    global _PYTGCALLS_VER, PyTgCalls, MediaStream, AudioQuality, AudioPiped, StreamAudioEnded
    if _PYTGCALLS_VER != 0 and PyTgCalls is not None:
        return True
    try:
        from pytgcalls import PyTgCalls as _PyTgCalls
        from pytgcalls.types import MediaStream as _MediaStream, AudioQuality as _AudioQuality
        PyTgCalls = _PyTgCalls
        MediaStream = _MediaStream
        AudioQuality = _AudioQuality
        _PYTGCALLS_VER = 2
        try:
            from pytgcalls.types import Update as _TgUpdate
            StreamAudioEnded = _TgUpdate
        except Exception:
            StreamAudioEnded = None
        return True
    except ImportError:
        try:
            from pytgcalls import PyTgCalls as _PyTgCalls
            from pytgcalls.types.input_stream import AudioPiped as _AudioPiped
            from pytgcalls.types.stream import StreamAudioEnded as _StreamAudioEnded
            PyTgCalls = _PyTgCalls
            AudioPiped = _AudioPiped
            StreamAudioEnded = _StreamAudioEnded
            _PYTGCALLS_VER = 1
            return True
        except ImportError:
            _PYTGCALLS_VER = 0
            return False


assistant: Optional[Client] = None
call_py: Optional[Any] = None
_bot_client: Optional[Client] = None
ASSISTANT_READY: bool = False
ASSISTANT_INFO: str = "Not Configured"

VC_QUEUES: Dict[int, List[Dict[str, str]]] = {}
VC_ACTIVE: Dict[int, bool] = {}


def _prepare_cookies_file() -> Optional[str]:
    cookie_path = "cookies.txt"
    env_cookies = os.getenv("YT_COOKIES", "").strip()
    if env_cookies:
        if "\\n" in env_cookies and "\n" not in env_cookies:
            env_cookies = env_cookies.replace("\\n", "\n")
        if env_cookies.startswith('"') and env_cookies.endswith('"'):
            env_cookies = env_cookies[1:-1]
        try:
            with open(cookie_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(env_cookies.strip() + "\n")
            logger.info("Wrote cookies.txt from YT_COOKIES environment variable.")
        except Exception as e:
            logger.warning(f"Could not write cookies.txt: {e}")
    return cookie_path if os.path.exists(cookie_path) and os.path.getsize(cookie_path) > 20 else None


def vc_controls_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⏸ Pause", callback_data="vc_pause"),
                InlineKeyboardButton("▶️ Resume", callback_data="vc_resume"),
            ],
            [
                InlineKeyboardButton("⏭ Skip", callback_data="vc_skip"),
                InlineKeyboardButton("⏹ Stop", callback_data="vc_stop"),
            ],
        ]
    )


async def start_assistant(bot_app: Client) -> bool:
    global assistant, call_py, _bot_client, ASSISTANT_READY, ASSISTANT_INFO
    _bot_client = bot_app

    raw_session = (
        os.getenv("STRING_SESSION", "")
        or os.getenv("ASSISTANT_SESSION", "")
        or getattr(config, "STRING_SESSION", "")
    )
    session_str = re.sub(r"\s+", "", raw_session).strip('"').strip("'")
    if not session_str:
        ASSISTANT_READY = False
        ASSISTANT_INFO = "STRING_SESSION not set"
        logger.info("VC Assistant skipped: STRING_SESSION not set in Railway Variables.")
        return False

    if not _ensure_pytgcalls_loaded() or PyTgCalls is None:
        ASSISTANT_READY = False
        ASSISTANT_INFO = "py-tgcalls not installed"
        logger.warning("VC Assistant skipped: py-tgcalls library is not installed.")
        return False

    if yt_dlp is None:
        ASSISTANT_READY = False
        ASSISTANT_INFO = "yt-dlp not installed"
        logger.warning("VC Assistant skipped: yt-dlp library is not installed.")
        return False

    _prepare_cookies_file()

    try:
        assistant = Client(
            name="KeoVCAssistant",
            api_id=config.API_ID,
            api_hash=config.API_HASH,
            session_string=session_str,
            in_memory=True,
        )
        _apply_raw_phone_compat()
        call_py = PyTgCalls(assistant)

        if _PYTGCALLS_VER == 2:
            @call_py.on_update()
            async def _on_stream_update(_, update):
                cls_name = type(update).__name__
                if "StreamAudioEnded" in cls_name or "StreamEnded" in cls_name:
                    cid = getattr(update, "chat_id", None)
                    if cid:
                        await _play_next_in_queue(cid)
        elif _PYTGCALLS_VER == 1 and StreamAudioEnded is not None:
            @call_py.on_stream_end()
            async def _on_stream_end_v1(_, update):
                cid = getattr(update, "chat_id", None)
                if cid:
                    await _play_next_in_queue(cid)

        await assistant.start()
        await call_py.start()
        _apply_raw_phone_compat()
        me = await assistant.get_me()
        ASSISTANT_READY = True
        ASSISTANT_INFO = f"Active ({me.first_name} | ID: {me.id})"
        logger.info(f"VC Assistant started successfully: {ASSISTANT_INFO}")
        return True
    except Exception as e:
        ASSISTANT_READY = False
        ASSISTANT_INFO = f"Error: {e}"
        logger.error(f"Failed to start VC Assistant: {e}")
        return False


def detect_vc_command(text: str, allow_without_vc: bool = False) -> Optional[Tuple[str, str]]:
    if not text:
        return None
    raw = text.strip()
    if len(raw) > 160:
        return None
    low = raw.lower()
    has_vc_word = bool(re.search(r"\b(vc|voice\s*chat|voicechat|call)\b", low))
    has_music_noun = bool(re.search(r"\b(song|songs|gaana|gana|music|track|dj)\b", low))
    if not has_vc_word and not allow_without_vc:
        bot_addressed = bool(re.search(r"^\s*(hey\s+|oye\s+|arre\s+)?keo\b", low))
        if not (bot_addressed and has_music_noun):
            return None

    if re.search(r"\b(stop|band|ruk|end|leave|nikal)\b", low) and (has_vc_word or has_music_noun):
        return ("stop", "")
    if re.search(r"\b(skip|next|agla|badlo|change)\b", low) and (has_vc_word or has_music_noun):
        return ("skip", "")
    if re.search(r"\b(pause|roko|rukja)\b", low) and (has_vc_word or has_music_noun):
        return ("pause", "")
    if re.search(r"\b(resume|unpause|wapas\s*chalao|continue)\b", low) and (has_vc_word or has_music_noun):
        return ("resume", "")

    has_play_word = bool(re.search(r"\b(play|bajao|baja|chalao|chala|sunao|suna|lagao|laga)\b", low))
    if not has_play_word:
        return None
    if not has_vc_word and not (has_music_noun or re.search(r"\b(play|bajao|chalao|lagao)\b", low)):
        return None

    cleaned = re.sub(r"@[A-Za-z0-9_]+", " ", raw)
    cleaned = re.sub(r"^\s*(hey\s+|oye\s+|arre\s+|ji\s+)?keo\b[,:\s-]*", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"\b(on\s+the\s+vc|in\s+the\s+vc|on\s+vc|in\s+vc|vc\s+par|vc\s+per|vc\s+pe|vc\s+mein|vc\s+me|voice\s*chat\s*(par|per|pe|mein|me)?|vc)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(please|pls|plz|zara|ek|koi|achha|accha|badhiya|mast|new|naya|sa|si|yeh|ye|wo|woh|wala|wali|"
        r"song|songs|gaana|gana|music|audio|track|dj|"
        r"play|kar\s*do|kardo|kar\s*de|karde|karna|karo|kariye|bajao|baja\s*do|bajado|baja\s*de|"
        r"chalao|chala\s*do|chalado|sunao|suna\s*do|lagao|laga\s*do)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    song_query = re.sub(r"\s{2,}", " ", cleaned).strip(" ,.!?-")
    return ("play", song_query) if len(song_query) >= 2 else None


def _pick_best_media_url(info: Dict[str, Any]) -> str:
    direct = info.get("url")
    if isinstance(direct, str) and direct.startswith(("http://", "https://")):
        return direct
    for key in ("requested_formats", "formats"):
        items = info.get(key)
        if isinstance(items, list):
            for fmt in reversed(items):
                u = fmt.get("url")
                if isinstance(u, str) and u.startswith(("http://", "https://")) and fmt.get("acodec") != "none":
                    return u
            for fmt in reversed(items):
                u = fmt.get("url")
                if isinstance(u, str) and u.startswith(("http://", "https://")):
                    return u
    return ""


def _resolve_search_target(query: str, cookie_file: Optional[str]) -> Tuple[str, str, int]:
    q = query.strip()
    if re.match(r"^https?://", q, flags=re.IGNORECASE):
        return q, q, 0
    search_opts: Dict[str, Any] = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
    }
    if cookie_file:
        search_opts["cookiefile"] = cookie_file

    for sq in (f"ytsearch1:{q}", f"ytsearch1:{q} song audio"):
        try:
            with yt_dlp.YoutubeDL(search_opts) as ydl:
                res = ydl.extract_info(sq, download=False)
                if isinstance(res, dict) and res.get("entries"):
                    entry = res["entries"][0]
                    vid_id = entry.get("id") or ""
                    w_url = entry.get("url") or entry.get("webpage_url") or ""
                    if vid_id and (not w_url or not w_url.startswith("http")):
                        w_url = f"https://www.youtube.com/watch?v={vid_id}"
                    if w_url:
                        return w_url, entry.get("title") or q, int(entry.get("duration") or 0)
        except Exception:
            continue
    return f"ytsearch1:{q}", q, 0


def _extract_yt_stream_sync(query: str) -> Dict[str, str]:
    if yt_dlp is None:
        raise RuntimeError("yt-dlp installed nahi hai.")
    cookie_file = _prepare_cookies_file()
    target_url, fallback_title, fallback_dur = _resolve_search_target(query, cookie_file)

    base_opts: Dict[str, Any] = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "source_address": "0.0.0.0",
        "ignore_no_formats_error": True,
    }
    cookie_modes: List[Optional[str]] = ([cookie_file] if cookie_file else []) + [None]
    client_sets = [["web_safari"], ["tv_embedded"], ["mweb"], ["android_vr"], ["ios"], ["android", "web"]]

    attempts: List[Dict[str, Any]] = []
    for ck in cookie_modes:
        ck_opt = {"cookiefile": ck} if ck else {}
        for clients in client_sets:
            attempts.append({
                **base_opts,
                **ck_opt,
                "format": "bestaudio/best/best/worst",
                "extractor_args": {"youtube": {"player_client": clients}},
            })

    last_err: Optional[Exception] = None
    for opts in attempts:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target_url, download=False)
                if isinstance(info, dict) and info.get("entries"):
                    info = info["entries"][0]
                if not isinstance(info, dict):
                    continue
                stream_url = _pick_best_media_url(info)
                if not stream_url:
                    last_err = RuntimeError("Playable stream URL nahi mila.")
                    continue
                dur_sec = int(info.get("duration") or fallback_dur or 0)
                mins, secs = divmod(dur_sec, 60)
                return {
                    "title": info.get("title") or fallback_title or query,
                    "url": stream_url,
                    "webpage_url": info.get("webpage_url") or target_url,
                    "duration": f"{mins}:{secs:02d}" if dur_sec else "Live",
                }
        except Exception as e:
            last_err = e
            continue

    raise RuntimeError(str(last_err) if last_err else "Audio stream URL nahi mil paya.")


async def _warm_peer_cache(chat_id: int) -> None:
    """Populates Pyrogram peer cache (access_hash) for bot and assistant clients."""
    for client_obj in (_bot_client, assistant):
        if not client_obj:
            continue
        try:
            await client_obj.get_chat(chat_id)
        except Exception:
            pass
        if hasattr(client_obj, "resolve_peer"):
            try:
                await client_obj.resolve_peer(chat_id)
            except Exception:
                pass


async def _ensure_assistant_in_group(chat_id: int) -> Tuple[bool, str]:
    if not assistant or not _bot_client:
        return False, "Assistant ID initialize nahi hui hai."

    await _warm_peer_cache(chat_id)

    try:
        me = await assistant.get_me()
        await _bot_client.get_chat_member(chat_id, me.id)
        await _warm_peer_cache(chat_id)
        return True, ""
    except Exception:
        pass

    try:
        invite_link = await _bot_client.export_chat_invite_link(chat_id)
        await assistant.join_chat(invite_link)
        await asyncio.sleep(1.2)
        await _warm_peer_cache(chat_id)
        return True, ""
    except UserAlreadyParticipant:
        await _warm_peer_cache(chat_id)
        return True, ""
    except FloodWait as fw:
        return False, f"Assistant par Telegram FloodWait hai ({fw.value}s baad try karein)."
    except InviteHashExpired:
        return False, "Group invite link expired hai, Assistant ko manually group mein add karein."
    except Exception as e:
        return False, (
            f"Assistant ID group mein join nahi ho paayi ({e}). "
            "Kripya Keo Bot ko 'Invite Users via Link' admin permission dein ya Assistant ko manually add karein."
        )


async def _start_stream(chat_id: int, track: Dict[str, str]) -> None:
    if not call_py:
        raise RuntimeError("PyTgCalls active nahi hai.")
    _apply_raw_phone_compat()
    await _warm_peer_cache(chat_id)
    stream_url = track["url"]
    try:
        if _PYTGCALLS_VER == 2:
            stream = MediaStream(stream_url, audio_parameters=AudioQuality.HIGH)
            await call_py.play(chat_id, stream)
        else:
            stream = AudioPiped(stream_url)
            try:
                await call_py.join_group_call(chat_id, stream)
            except Exception:
                await call_py.change_stream(chat_id, stream)
    except Exception as e:
        if "Peer id invalid" in str(e):
            await _warm_peer_cache(chat_id)
            if _PYTGCALLS_VER == 2:
                stream = MediaStream(stream_url, audio_parameters=AudioQuality.HIGH)
                await call_py.play(chat_id, stream)
            else:
                stream = AudioPiped(stream_url)
                await call_py.join_group_call(chat_id, stream)
        else:
            raise
    VC_ACTIVE[chat_id] = True


async def _play_next_in_queue(chat_id: int) -> Optional[Dict[str, str]]:
    q = VC_QUEUES.get(chat_id, [])
    if q:
        q.pop(0)
    if not q:
        VC_ACTIVE[chat_id] = False
        if call_py:
            try:
                if _PYTGCALLS_VER == 2:
                    await call_py.leave_call(chat_id)
                else:
                    await call_py.leave_group_call(chat_id)
            except Exception:
                pass
        return None

    next_track = q[0]
    try:
        await _start_stream(chat_id, next_track)
        if _bot_client:
            await _bot_client.send_message(
                chat_id,
                f"⏭ **Next Song Playing on VC:**\n"
                f"🎵 **{next_track['title']}** (`{next_track['duration']}`)\n"
                f"👤 Requested by: {next_track['requester']}",
                reply_markup=vc_controls_keyboard(),
            )
        return next_track
    except Exception as e:
        logger.warning(f"Failed playing next track in {chat_id}: {e}")
        return await _play_next_in_queue(chat_id)


async def handle_vc_play(message: Message, query: str, requester_name: str) -> None:
    chat_id = message.chat.id
    if not ASSISTANT_READY or not call_py:
        await message.reply_text(
            "⚠️ **VC Assistant ID abhi connected nahi hai!**\n"
            "Railway Variables mein `STRING_SESSION` add karein taaki Assistant ID VC join karke gaana play kar sake."
        )
        return

    status_msg = await message.reply_text(f"🔎 **Searching & connecting Assistant to VC:** `{query}`...")

    ok, err_msg = await _ensure_assistant_in_group(chat_id)
    if not ok:
        await status_msg.edit_text(f"❌ {err_msg}")
        return

    try:
        loop = asyncio.get_running_loop()
        track = await loop.run_in_executor(None, _extract_yt_stream_sync, query)
        track["requester"] = requester_name
    except Exception as e:
        await status_msg.edit_text(f"❌ **Song nahi mila ya YouTube block aaya:** `{e}`")
        return

    q = VC_QUEUES.setdefault(chat_id, [])
    if VC_ACTIVE.get(chat_id) and q:
        q.append(track)
        await status_msg.edit_text(
            f"➕ **Queue mein add kar diya (#{len(q)}):**\n"
            f"🎵 **{track['title']}** (`{track['duration']}`)\n"
            f"👤 Requested by: {requester_name}",
            reply_markup=vc_controls_keyboard(),
        )
        return

    q.clear()
    q.append(track)
    try:
        await _start_stream(chat_id, track)
        await status_msg.edit_text(
            f"🎶 **Assistant VC par Play kar rahi hai!**\n\n"
            f"🎵 **Song:** {track['title']}\n"
            f"⏱ **Duration:** `{track['duration']}`\n"
            f"👤 **Requested by:** {requester_name}",
            reply_markup=vc_controls_keyboard(),
        )
    except Exception as e:
        q.clear()
        VC_ACTIVE[chat_id] = False
        err_str = str(e)
        if "NoActiveGroupCall" in err_str or "GROUPCALL_NOT_FOUND" in err_str:
            await status_msg.edit_text(
                "❌ **Group mein abhi Voice Chat (VC) ON nahi hai!**\n"
                "Pehle group ka Voice Chat start karein, phir gaana play bolein."
            )
        elif "Peer id invalid" in err_str:
            await status_msg.edit_text(
                f"❌ **Assistant ID is group (`{chat_id}`) ka peer resolve nahi kar pa rahi hai.**\n"
                "Assistant ID ko group mein add karke ek baar group mein message/VC check karein, ya check karein ki Assistant ID group se banned/restricted na ho."
            )
        else:
            await status_msg.edit_text(f"❌ **VC par play karne mein error aaya:** `{err_str[:180]}`")


async def handle_vc_control(chat_id: int, action: str, reply_target: Optional[Message] = None) -> str:
    if not ASSISTANT_READY or not call_py:
        msg = "⚠️ VC Assistant active nahi hai (`STRING_SESSION` set nahi hai)."
        if reply_target:
            await reply_target.reply_text(msg)
        return msg

    try:
        if action == "pause":
            await call_py.pause_stream(chat_id)
            msg = "⏸ **VC Music Pause kar diya gaya hai.**"
        elif action == "resume":
            await call_py.resume_stream(chat_id)
            msg = "▶️ **VC Music Resume kar diya gaya hai.**"
        elif action == "skip":
            nxt = await _play_next_in_queue(chat_id)
            msg = f"⏭ **Skipped! Ab baj raha hai:** {nxt['title']}" if nxt else "⏹ **Queue khatam ho gayi, Assistant VC se nikal gayi.**"
        else:
            VC_QUEUES.pop(chat_id, None)
            VC_ACTIVE[chat_id] = False
            if _PYTGCALLS_VER == 2:
                await call_py.leave_call(chat_id)
            else:
                await call_py.leave_group_call(chat_id)
            msg = "⏹ **Music band kar diya aur Assistant VC se leave ho gayi.**"
    except Exception as e:
        msg = f"⚠️ VC action fail hua: `{e}`"

    if reply_target:
        await reply_target.reply_text(msg)
    return msg


async def handle_vc_callback(query: CallbackQuery) -> bool:
    data = query.data or ""
    if not data.startswith("vc_"):
        return False
    if not query.message:
        await query.answer("Invalid chat.", show_alert=True)
        return True

    action = data.replace("vc_", "", 1)
    res = await handle_vc_control(query.message.chat.id, action)
    await query.answer(res.replace("*", "").replace("`", "")[:180], show_alert=False)
    if action == "stop":
        try:
            await query.message.edit_text(res)
        except Exception:
            pass
    return True
