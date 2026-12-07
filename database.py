import json
import os
from typing import Any, Dict, List
import config

try:
    from motor.motor_asyncio import AsyncIOMotorClient
except ImportError:
    AsyncIOMotorClient = None


class Database:
    """Stores allowed groups, permanent chat history, and bot settings in MongoDB or JSON."""

    def __init__(self, json_path: str = "data.json"):
        self.json_path = json_path
        self.use_mongo = bool(config.MONGO_URI and AsyncIOMotorClient)
        if self.use_mongo:
            self.client = AsyncIOMotorClient(config.MONGO_URI)
            self.db = self.client["LeoAIChatBot"]
            self.groups_col = self.db["groups"]
            self.history_col = self.db["chat_history"]
            self.settings_col = self.db["settings"]
        else:
            self._ensure_json()

    def _ensure_json(self):
        if not os.path.exists(self.json_path):
            with open(self.json_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "groups": [],
                        "chat_history": {},
                        "settings": {"auto_chat": config.AUTO_CHAT_DEFAULT},
                    },
                    f,
                    indent=2,
                )

    def _read_json(self) -> Dict[str, Any]:
        self._ensure_json()
        with open(self.json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("groups", [])
        data.setdefault("chat_history", {})
        data.setdefault("settings", {"auto_chat": config.AUTO_CHAT_DEFAULT})
        return data

    def _write_json(self, data: Dict[str, Any]):
        with open(self.json_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    async def get_auto_chat(self) -> bool:
        if self.use_mongo:
            doc = await self.settings_col.find_one({"key": "auto_chat"})
            if doc is not None:
                return bool(doc.get("value", config.AUTO_CHAT_DEFAULT))
            return config.AUTO_CHAT_DEFAULT
        return bool(self._read_json()["settings"].get("auto_chat", config.AUTO_CHAT_DEFAULT))

    async def set_auto_chat(self, enabled: bool) -> None:
        if self.use_mongo:
            await self.settings_col.update_one(
                {"key": "auto_chat"}, {"$set": {"value": enabled}}, upsert=True
            )
        else:
            data = self._read_json()
            data["settings"]["auto_chat"] = enabled
            self._write_json(data)

    async def register_group(self, chat_id: int, title: str) -> None:
        doc = {"chat_id": chat_id, "title": title}
        if self.use_mongo:
            await self.groups_col.update_one(
                {"chat_id": chat_id}, {"$set": doc}, upsert=True
            )
        else:
            data = self._read_json()
            data["groups"] = [g for g in data["groups"] if g["chat_id"] != chat_id]
            data["groups"].append(doc)
            self._write_json(data)

    async def get_groups(self) -> List[Dict[str, Any]]:
        if self.use_mongo:
            return await self.groups_col.find({}, {"_id": 0}).to_list(length=2000)
        return self._read_json().get("groups", [])

    async def append_chat_message(self, chat_id: int, line: str, max_len: int = 20) -> List[str]:
        if self.use_mongo:
            await self.history_col.update_one(
                {"chat_id": chat_id},
                {"$push": {"messages": {"$each": [line], "$slice": -max_len}}},
                upsert=True,
            )
            doc = await self.history_col.find_one({"chat_id": chat_id}, {"_id": 0, "messages": 1})
            return doc.get("messages", []) if doc else [line]

        data = self._read_json()
        key = str(chat_id)
        msgs = data["chat_history"].get(key, [])
        msgs.append(line)
        data["chat_history"][key] = msgs[-max_len:]
        self._write_json(data)
        return data["chat_history"][key]


db = Database()
