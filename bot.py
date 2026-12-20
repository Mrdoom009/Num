import os
import re
import json
import asyncio
from threading import Thread
from flask import Flask
from pyrogram import Client, filters, enums
from pyrogram.types import Message, CallbackQuery, InputMediaDocument
import richpyro as rp

# ------------------------------------------------------------------------------
# Configuration (Environment Variables)
# ------------------------------------------------------------------------------
API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))  # Optional: restrict bot to your Telegram user ID

if not API_ID or not API_HASH or not BOT_TOKEN:
    raise ValueError("API_ID, API_HASH, or BOT_TOKEN is missing! Set them in your environment variables.")

# ------------------------------------------------------------------------------
# Initialize Kurigram (Pyrogram) Bot Client
# ------------------------------------------------------------------------------
bot = Client("rich_course_bot", bot_token=BOT_TOKEN, api_id=API_ID, api_hash=API_HASH)

# ------------------------------------------------------------------------------
# Flask Health Check (for Render / Koyeb / Railway / Docker)
# ------------------------------------------------------------------------------
health_app = Flask(__name__)


@health_app.route("/")
@health_app.route("/health")
def health_check():
    return "OK", 200


def run_flask():
    port = int(os.getenv("PORT", "8000"))
    health_app.run(port=port, host="0.0.0.0")


flask_thread = Thread(target=run_flask, daemon=True)
flask_thread.start()

# ------------------------------------------------------------------------------
# Persistent State (Target Chat/Topic, Numbering, Published Lectures)
# ------------------------------------------------------------------------------
STATE_FILE = "course_state.json"
state_lock = asyncio.Lock()

DEFAULT_STATE = {
    "batch_name": "My Course Batch 2026",
    "target_chat_id": None,
    "target_topic_id": None,
    "current_number": 1,
    "lectures": [],
}


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                merged = DEFAULT_STATE.copy()
                merged.update(data)
                return merged
        except Exception:
            pass
    return DEFAULT_STATE.copy()


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


state = load_state()

# Per-user draft storage in memory: {user_id: {title, video, pdfs}}
drafts: dict[int, dict] = {}


def get_draft(user_id: int) -> dict:
    if user_id not in drafts:
        drafts[user_id] = {
            "title": "",
            "video": None,  # file_id
            "pdfs": [],     # list of file_ids
        }
    return drafts[user_id]


def is_authorized(user_id: int | None) -> bool:
    if OWNER_ID == 0:
        return True
    return user_id == OWNER_ID


def extract_clean_title(caption: str | None, file_name: str | None = None) -> str:
    """Skip decorative border lines and extract a clean 1-line lecture title."""
    if caption:
        lines = [ln.strip() for ln in caption.splitlines() if ln.strip()]
        for ln in lines:
            m = re.search(r"(?i)(?:title|topic|class|lecture)\s*[:\-]\s*(.+)", ln)
            if m:
                candidate = m.group(1).strip()
                candidate = re.split(r"\|\||[╰╯╭╮═━─]{3,}", candidate)[0].strip()
                candidate = candidate.strip("•|:-–—_★☆[]() ")
                if re.search(r"[A-Za-z0-9\u0900-\u097F]", candidate):
                    return candidate[:90]

        for ln in lines:
            cleaned = re.sub(r"[╭╮╰╯─━│┃═╔╗╚╝╠╣╦╩╬▪▫•★☆➤►▶]+", " ", ln).strip()
            cleaned = re.sub(r"\s+", " ", cleaned).strip(" |:-–—_")
            if len(cleaned) >= 2 and re.search(r"[A-Za-z0-9\u0900-\u097F]", cleaned):
                return cleaned[:90]

    if file_name:
        base = os.path.splitext(file_name)[0]
        base = re.sub(r"[_\-]+", " ", base)
        base = re.sub(r"\s+", " ", base).strip()
        if base:
            return base[:90]

    return ""


def get_permanent_message_link(msg: Message, topic_id: int | None = None) -> str:
    username = getattr(msg.chat, "username", None)
    if username:
        if topic_id:
            return f"https://t.me/{username}/{topic_id}/{msg.id}"
        return f"https://t.me/{username}/{msg.id}"

    chat_str = str(msg.chat.id)
    if chat_str.startswith("-100"):
        internal_id = chat_str[4:]
        if topic_id:
            return f"https://t.me/c/{internal_id}/{topic_id}/{msg.id}"
        return f"https://t.me/c/{internal_id}/{msg.id}"
    return ""


def build_draft_preview(draft: dict, lecture_num: int):
    num_str = str(lecture_num).zfill(3)
    vid_status = "Added ✅" if draft["video"] else "Not added"
    pdf_count = len(draft["pdfs"])
    target = state["target_chat_id"]
    topic_id = state["target_topic_id"]
    target_str = f"{target}" + (f" (Topic {topic_id})" if topic_id else "") if target else "Not set (/here in group/channel)"

    return rp.message(
        rp.heading(f"Draft — {num_str}", size=3),
        rp.para("1-Line Text: ", rp.bold(f"{num_str} • {draft['title'] or '(Use /title)'}")),
        rp.para("Video: ", rp.bold(vid_status), "  |  Direct PDFs: ", rp.bold(str(pdf_count))),
        rp.divider(),
        rp.para("Target: ", rp.code(target_str)),
        rp.buttons(
            rp.btn("🚀 Publish", "publish_draft", style=rp.Style.SUCCESS),
            rp.btn("🗑️ Clear", "clear_draft", style=rp.Style.DANGER),
        ),
    )


# ------------------------------------------------------------------------------
# Commands
# ------------------------------------------------------------------------------
@bot.on_message(filters.command("start") & filters.private)
async def cmd_start(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    card = rp.message(
        rp.heading("Clean Course Publisher", size=3),
        rp.para("Crisp 16:9 ", rp.bold("Video (1-Line Title)"), " + ", rp.bold("Direct PDFs (No Caption, No Buttons)"), "."),
        rp.divider(),
        rp.para("1. Channel ya Group Topic me ", rp.code("/here"), " bhejein (ya DM me ", rp.code("/settarget <chat_id> [topic_id]"), ")."),
        rp.para("2. DM me ", rp.bold("Video"), " aur uske ", rp.bold("PDFs"), " bhejein."),
        rp.para("3. Title edit karna ho to ", rp.code("/title <Name>"), " bhejein, phir ", rp.bold("🚀 Publish"), " dabayein (ya ", rp.code("/post"), ")."),
        rp.divider(),
        rp.para("Commands: ", rp.code("/set <num>"), " • ", rp.code("/reset"), " • ", rp.code("/setbatch <Name>"), " • ", rp.code("/index")),
    )
    await rp.reply(message, card)


@bot.on_message(filters.command("here"))
async def cmd_here(client: Client, message: Message):
    if message.from_user and not is_authorized(message.from_user.id):
        return
    topic_id = getattr(message, "message_thread_id", None)
    async with state_lock:
        state["target_chat_id"] = message.chat.id
        state["target_topic_id"] = topic_id
        save_state(state)
    info = f"Chat: {message.chat.id}" + (f" | Topic: {topic_id}" if topic_id else "")
    await rp.reply(message, rp.text(f"✅ Target set: {info}"))


@bot.on_message(filters.command("settarget") & filters.private)
async def cmd_settarget(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    parts = message.text.split()
    if len(parts) < 2:
        await rp.reply(message, rp.text("Usage: /settarget -1001234567890 [optional_topic_id]"))
        return
    try:
        chat_id = int(parts[1])
        topic_id = int(parts[2]) if len(parts) >= 3 else None
    except ValueError:
        await rp.reply(message, rp.text("❌ Chat ID aur Topic ID numbers hone chahiye."))
        return
    async with state_lock:
        state["target_chat_id"] = chat_id
        state["target_topic_id"] = topic_id
        save_state(state)
    await rp.reply(message, rp.text(f"✅ Target set: {chat_id}" + (f" (Topic {topic_id})" if topic_id else "")))


@bot.on_message(filters.command("setbatch") & filters.private)
async def cmd_setbatch(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    name = message.text.partition(" ")[2].strip()
    if not name:
        await rp.reply(message, rp.text("Usage: /setbatch GK Darshan Batch"))
        return
    async with state_lock:
        state["batch_name"] = name
        save_state(state)
    await rp.reply(message, rp.text(f"✅ Batch name: {name}"))


@bot.on_message(filters.command("title") & filters.private)
async def cmd_title(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    title = message.text.partition(" ")[2].strip()
    if not title:
        await rp.reply(message, rp.text("Usage: /title Delhi Sultanate: Important Departments"))
        return
    draft = get_draft(message.from_user.id)
    draft["title"] = title
    await rp.reply(message, build_draft_preview(draft, state["current_number"]))


@bot.on_message(filters.command("set") & filters.private)
async def cmd_set_num(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    parts = message.text.split()
    if len(parts) < 2 or not parts[1].isdigit() or int(parts[1]) < 1:
        await rp.reply(message, rp.text("Usage: /set 15"))
        return
    async with state_lock:
        state["current_number"] = int(parts[1])
        save_state(state)
    await rp.reply(message, rp.text(f"✅ Next lecture number: {state['current_number']:03d}"))


@bot.on_message(filters.command("reset") & filters.private)
async def cmd_reset(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    async with state_lock:
        state["current_number"] = 1
        save_state(state)
    await rp.reply(message, rp.text("✅ Numbering reset to 001."))


@bot.on_message(filters.command("clear") & filters.private)
async def cmd_clear(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    drafts.pop(message.from_user.id, None)
    await rp.reply(message, rp.text("🗑️ Draft cleared."))


@bot.on_message(filters.command("post") & filters.private)
async def cmd_post(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    await publish_user_draft(client, message.from_user.id, reply_to=message)


@bot.on_message(filters.command("index") & filters.private)
async def cmd_index(client: Client, message: Message):
    """Publish a clean clickable Master Index card (zero bot dependency)."""
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    target_chat = state["target_chat_id"]
    if not target_chat:
        await rp.reply(message, rp.text("❌ Target set nahi hai. Group/Channel me /here bhejein."))
        return

    lectures = state.get("lectures", [])
    blocks = [
        rp.heading(f"📚 {state['batch_name']}", size=3),
        rp.divider(),
    ]
    if lectures:
        for item in lectures[-40:]:
            num_str = str(item["num"]).zfill(3)
            if item.get("link"):
                blocks.append(rp.para(f"{num_str}. ", rp.link(item["title"], item["link"])))
            else:
                blocks.append(rp.para(f"{num_str}. {item['title']}"))
    else:
        blocks.append(rp.para("Abhi koi lecture publish nahi hua hai."))

    dashboard = rp.message(*blocks)
    topic_id = state["target_topic_id"]
    try:
        if topic_id:
            await client.send_rich_message(int(target_chat), dashboard, message_thread_id=int(topic_id))
        else:
            await rp.send(client, int(target_chat), dashboard)
        await rp.reply(message, rp.text("✅ Master Index publish ho gaya!"))
    except Exception as e:
        await rp.reply(message, rp.text(f"❌ Index error: {e}"))


# ------------------------------------------------------------------------------
# Media Intake (Video & PDFs sent to Bot DM)
# ------------------------------------------------------------------------------
@bot.on_message(filters.private & (filters.video | filters.document))
async def handle_private_media(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    draft = get_draft(message.from_user.id)

    if message.video:
        draft["video"] = message.video.file_id
        if not draft["title"]:
            draft["title"] = extract_clean_title(message.caption, message.video.file_name)
        await rp.reply(message, build_draft_preview(draft, state["current_number"]))

    elif message.document:
        is_pdf = (
            message.document.mime_type == "application/pdf"
            or (message.document.file_name or "").lower().endswith(".pdf")
        )
        if not is_pdf:
            await rp.reply(message, rp.text("ℹ️ Sirf Video aur PDF files support hain."))
            return
        draft["pdfs"].append(message.document.file_id)
        if not draft["title"]:
            draft["title"] = extract_clean_title(message.caption, message.document.file_name)
        await rp.reply(message, build_draft_preview(draft, state["current_number"]))


# ------------------------------------------------------------------------------
# Publish: Crisp 16:9 Video (1-Line Caption) + Direct PDFs (No Caption, No Buttons)
# ------------------------------------------------------------------------------
async def publish_user_draft(client: Client, user_id: int, reply_to: Message | None = None, callback: CallbackQuery | None = None):
    draft = get_draft(user_id)
    if not draft["video"] and not draft["pdfs"]:
        err = "❌ Draft khali hai! Pehle Video ya PDF bhejein."
        if callback:
            await callback.answer(err, show_alert=True)
        elif reply_to:
            await rp.reply(reply_to, rp.text(err))
        return

    target_chat = state["target_chat_id"]
    if not target_chat:
        err = "❌ Target set nahi hai! Channel/Topic me /here bhejein."
        if callback:
            await callback.answer(err, show_alert=True)
        elif reply_to:
            await rp.reply(reply_to, rp.text(err))
        return

    async with state_lock:
        num = state["current_number"]
        num_str = str(num).zfill(3)
        title = draft["title"] or f"Lecture {num_str}"
        topic_id = state["target_topic_id"]
        one_line_caption = f"<b>{num_str} • {title}</b>"

        sent_main = None
        try:
            # 1. Crisp 16:9 Video with ONLY 1-line caption (no buttons)
            if draft["video"]:
                vid_kwargs = {
                    "chat_id": int(target_chat),
                    "video": draft["video"],
                    "caption": one_line_caption,
                    "parse_mode": enums.ParseMode.HTML,
                }
                if topic_id:
                    vid_kwargs["message_thread_id"] = int(topic_id)
                sent_main = await client.send_video(**vid_kwargs)

            # 2. Direct PDFs WITHOUT caption (grouped into 1 clean bubble if 2+ PDFs)
            if draft["pdfs"]:
                if len(draft["pdfs"]) == 1:
                    doc_kwargs = {
                        "chat_id": int(target_chat),
                        "document": draft["pdfs"][0],
                        "caption": "" if draft["video"] else one_line_caption,
                        "parse_mode": enums.ParseMode.HTML,
                    }
                    if topic_id:
                        doc_kwargs["message_thread_id"] = int(topic_id)
                    sent_pdf = await client.send_document(**doc_kwargs)
                    if not sent_main:
                        sent_main = sent_pdf
                else:
                    # Group multiple PDFs in one clean message bubble, zero captions
                    media_group = []
                    for i, fid in enumerate(draft["pdfs"][:10]):
                        cap = one_line_caption if (not draft["video"] and i == len(draft["pdfs"]) - 1) else ""
                        media_group.append(
                            InputMediaDocument(media=fid, caption=cap, parse_mode=enums.ParseMode.HTML)
                        )
                    mg_kwargs = {
                        "chat_id": int(target_chat),
                        "media": media_group,
                    }
                    if topic_id:
                        mg_kwargs["message_thread_id"] = int(topic_id)
                    sent_list = await client.send_media_group(**mg_kwargs)
                    if not sent_main and sent_list:
                        sent_main = sent_list[0]
        except Exception as e:
            err = f"❌ Publish failed: {e}"
            if callback:
                await callback.answer("Publish failed!", show_alert=True)
                await rp.send(client, user_id, rp.text(err))
            elif reply_to:
                await rp.reply(reply_to, rp.text(err))
            return

        link = get_permanent_message_link(sent_main, topic_id) if sent_main else ""
        state["lectures"].append({"num": num, "title": title, "link": link})
        state["current_number"] = num + 1
        save_state(state)

    drafts.pop(user_id, None)
    done_msg = rp.message(
        rp.para("✅ ", rp.bold(f"{num_str} • {title}"), " publish ho gaya!"),
        rp.buttons(
            *(
                [rp.url_btn("🔗 View Post", link, style=rp.Style.PRIMARY)]
                if link
                else [rp.disabled_btn("Published ✅", style=rp.Style.SUCCESS)]
            )
        ),
    )
    if callback:
        await callback.answer("Published!", show_alert=False)
        await rp.edit(client, callback.message.chat.id, callback.message.id, done_msg)
    elif reply_to:
        await rp.reply(reply_to, done_msg)


@bot.on_callback_query()
async def handle_callbacks(client: Client, query: CallbackQuery):
    data = query.data or ""
    if data == "publish_draft":
        if not is_authorized(query.from_user.id):
            await query.answer("Not authorized.", show_alert=True)
            return
        await publish_user_draft(client, query.from_user.id, callback=query)
    elif data == "clear_draft":
        if not is_authorized(query.from_user.id):
            await query.answer("Not authorized.", show_alert=True)
            return
        drafts.pop(query.from_user.id, None)
        await query.answer("Draft cleared!", show_alert=False)
        await rp.edit(client, query.message.chat.id, query.message.id, rp.text("🗑️ Draft cleared."))


# ------------------------------------------------------------------------------
# Start Bot
# ------------------------------------------------------------------------------
if __name__ == "__main__":
    bot.run()
