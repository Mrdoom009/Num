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
# Persistent State (Target Chat/Topic, Numbering, Subject/Batch, Lectures)
# ------------------------------------------------------------------------------
STATE_FILE = "course_state.json"
state_lock = asyncio.Lock()

DEFAULT_STATE = {
    "batch_name": "",
    "subject_name": "",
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

# Per-user draft & dynamic single-panel tracking
drafts: dict[int, dict] = {}
user_locks: dict[int, asyncio.Lock] = {}
refresh_tasks: dict[int, asyncio.Task] = {}


def get_user_lock(user_id: int) -> asyncio.Lock:
    if user_id not in user_locks:
        user_locks[user_id] = asyncio.Lock()
    return user_locks[user_id]


def get_draft(user_id: int) -> dict:
    if user_id not in drafts:
        drafts[user_id] = {
            "title": "",
            "video": None,          # file_id
            "pdfs": [],             # list of file_ids
            "topics": [],           # optional expandable topics
            "panel_msg_id": None,   # single live dynamic panel message ID in DM
        }
    return drafts[user_id]


def is_authorized(user_id: int | None) -> bool:
    if OWNER_ID == 0:
        return True
    return user_id == OWNER_ID


def escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def extract_clean_title(caption: str | None, file_name: str | None = None) -> str:
    """Extract a clean, readable title — skips decorative borders and unbalanced parens."""
    raw_candidate = ""

    if caption:
        lines = [ln.strip() for ln in caption.splitlines() if ln.strip()]
        for ln in lines:
            m = re.search(r"(?i)(?:title|topic|class|lecture)\s*[:\-]\s*(.+)", ln)
            if m:
                raw_candidate = m.group(1).strip()
                break

        if not raw_candidate:
            for ln in lines:
                cleaned = re.sub(r"[╭╮╰╯─━│┃═╔╗╚╝╠╣╦╩╬▪▫•★☆➤►▶]+", " ", ln).strip()
                if len(cleaned) >= 2 and re.search(r"[A-Za-z0-9\u0900-\u097F]", cleaned):
                    raw_candidate = cleaned
                    break

    if not raw_candidate and file_name:
        raw_candidate = os.path.splitext(file_name)[0]
        raw_candidate = re.sub(r"[_\-]+", " ", raw_candidate)

    if not raw_candidate:
        return ""

    # Remove trailing watermarks after '||' or borders
    raw_candidate = re.split(r"\|\||[╰╯╭╮═━─]{3,}", raw_candidate)[0].strip()

    # Handle patterns like "Medieval Indian History) (6 Medieval History Imp Departments"
    if ") (" in raw_candidate:
        parts = [p.strip(" ()[]-–—") for p in raw_candidate.split(") (") if p.strip(" ()[]-–—")]
        if len(parts) >= 2:
            # Prefer the more specific lecture part, stripping leading number like "6 "
            specific = re.sub(r"^\d+[\.\)\-\s]+", "", parts[-1]).strip()
            raw_candidate = specific or parts[-1]

    # Clean leading/trailing unmatched brackets, numbers, and whitespace
    raw_candidate = raw_candidate.strip("•|:-–—_★☆[]() ")
    raw_candidate = re.sub(r"\s+", " ", raw_candidate)
    return raw_candidate[:95]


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


def build_styled_video_caption(num_str: str, title: str, topics: list[str]) -> str:
    """
    Sleek, professional Telegram HTML caption (zero bot dependency):
    - Blockquote with monospace lecture badge + clean title
    - Optional compact subject/batch subtitle line if configured
    - Optional collapsible topics list if /topics was provided
    """
    safe_title = escape_html(title)
    lines = [f"<blockquote><b><code>{num_str}</code> ┃ {safe_title}</b></blockquote>"]

    meta_parts = []
    if state.get("subject_name"):
        meta_parts.append(f"🏷 <b>{escape_html(state['subject_name'])}</b>")
    if state.get("batch_name"):
        meta_parts.append(f"<i>{escape_html(state['batch_name'])}</i>")
    if meta_parts:
        lines.append("  •  ".join(meta_parts))

    if topics:
        topic_lines = "\n".join(f"▸ {escape_html(t)}" for t in topics)
        lines.append(f"<blockquote expandable><b>Topics Covered</b>\n{topic_lines}</blockquote>")

    return "\n".join(lines)


def build_draft_panel(draft: dict, lecture_num: int):
    """Single dynamic Richpyro control panel for the admin DM."""
    num_str = str(lecture_num).zfill(3)
    vid_status = "Ready ✅" if draft["video"] else "Waiting..."
    pdf_count = len(draft["pdfs"])
    title_preview = draft["title"] or "(Send video or /title)"

    target = state["target_chat_id"]
    topic_id = state["target_topic_id"]
    target_str = f"{target}" + (f" (Topic {topic_id})" if topic_id else "") if target else "Not set (/here)"

    blocks = [
        rp.heading(f"⚡ Live Draft — #{num_str}", size=3),
        rp.para("Title: ", rp.bold(title_preview)),
        rp.para("Video: ", rp.bold(vid_status), "   |   PDFs: ", rp.bold(str(pdf_count))),
    ]
    if state.get("subject_name") or state.get("batch_name"):
        tag = " • ".join(x for x in [state.get("subject_name"), state.get("batch_name")] if x)
        blocks.append(rp.para("Tag: ", rp.italic(tag)))
    if draft["topics"]:
        blocks.append(rp.para("Topics: ", rp.bold(str(len(draft["topics"]))), " added"))

    blocks.extend([
        rp.divider(),
        rp.para("Target: ", rp.code(target_str)),
        rp.buttons(
            rp.btn("🚀 Publish Now", "publish_draft", style=rp.Style.SUCCESS),
            rp.btn("🗑️ Clear", "clear_draft", style=rp.Style.DANGER),
        ),
        rp.footer("Send Video + PDFs (even together) — this single panel updates live."),
    ])
    return rp.message(*blocks)


async def refresh_dynamic_panel(client: Client, user_id: int, move_to_bottom: bool = False):
    """
    Keep ONLY ONE live panel message in the user's DM.
    - move_to_bottom=False: edits the existing panel in place (zero new messages).
    - move_to_bottom=True: deletes the old panel and posts 1 fresh panel at the bottom
      so the Publish button stays right below newly forwarded files.
    """
    lock = get_user_lock(user_id)
    async with lock:
        draft = get_draft(user_id)
        panel_card = build_draft_panel(draft, state["current_number"])
        old_id = draft.get("panel_msg_id")

        if old_id and not move_to_bottom:
            try:
                await rp.edit(client, user_id, old_id, panel_card)
                return
            except Exception:
                pass  # Message unchanged or deleted; fall through to recreate

        if old_id and move_to_bottom:
            try:
                await client.delete_messages(user_id, old_id)
            except Exception:
                pass
            draft["panel_msg_id"] = None

        sent = await rp.send(client, user_id, panel_card)
        draft["panel_msg_id"] = sent.id


def schedule_panel_refresh(client: Client, user_id: int, delay: float = 0.65, move_to_bottom: bool = True):
    """
    Debounce rapid multi-file forwards (e.g., forwarding 1 video + 2 PDFs at once)
    so the bot replies ONLY ONCE with a single updated dynamic panel.
    """
    existing = refresh_tasks.get(user_id)
    if existing and not existing.done():
        existing.cancel()

    async def _delayed():
        try:
            await asyncio.sleep(delay)
            await refresh_dynamic_panel(client, user_id, move_to_bottom=move_to_bottom)
        except asyncio.CancelledError:
            pass

    refresh_tasks[user_id] = asyncio.create_task(_delayed())


# ------------------------------------------------------------------------------
# Commands
# ------------------------------------------------------------------------------
@bot.on_message(filters.command("start") & filters.private)
async def cmd_start(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    card = rp.message(
        rp.heading("Course Publisher Bot", size=3),
        rp.para("Crisp 16:9 ", rp.bold("Video (Styled Blockquote Badge)"), " + ", rp.bold("Direct Captionless PDFs"), " — zero bot dependency for students."),
        rp.divider(),
        rp.para("1. Channel / Topic me ", rp.code("/here"), " bhejein (ya ", rp.code("/settarget <chat_id> [topic_id]"), ")."),
        rp.para("2. DM me ", rp.bold("Video + PDFs"), " ek saath forward karein — sirf ", rp.bold("1 live panel"), " aayega."),
        rp.para("3. Optional: ", rp.code("/title <Name>"), " • ", rp.code("/sub <Subject>"), " • ", rp.code("/setbatch <Batch>"), " • ", rp.code("/topics A | B")),
        rp.para("4. ", rp.bold("🚀 Publish Now"), " dabayein (ya ", rp.code("/post"), ")."),
        rp.divider(),
        rp.para("Other: ", rp.code("/set <num>"), " • ", rp.code("/reset"), " • ", rp.code("/index"), " • ", rp.code("/clear")),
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
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


@bot.on_message(filters.command("setbatch") & filters.private)
async def cmd_setbatch(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    name = message.text.partition(" ")[2].strip()
    async with state_lock:
        state["batch_name"] = name  # Pass empty '/setbatch' to clear
        save_state(state)
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


@bot.on_message(filters.command("sub") & filters.private)
async def cmd_sub(client: Client, message: Message):
    """Set or clear optional subject tag (e.g. /sub Medieval History)."""
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    sub = message.text.partition(" ")[2].strip()
    async with state_lock:
        state["subject_name"] = sub
        save_state(state)
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


@bot.on_message(filters.command("title") & filters.private)
async def cmd_title(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    title = message.text.partition(" ")[2].strip()
    if not title:
        await rp.reply(message, rp.text("Usage: /title Delhi Sultanate — Imp Departments"))
        return
    draft = get_draft(message.from_user.id)
    draft["title"] = title
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


@bot.on_message(filters.command("topics") & filters.private)
async def cmd_topics(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    raw = message.text.partition(" ")[2].strip()
    draft = get_draft(message.from_user.id)
    draft["topics"] = [t.strip() for t in raw.split("|") if t.strip()] if raw else []
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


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
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


@bot.on_message(filters.command("reset") & filters.private)
async def cmd_reset(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    async with state_lock:
        state["current_number"] = 1
        save_state(state)
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


@bot.on_message(filters.command("clear") & filters.private)
async def cmd_clear(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    draft = get_draft(message.from_user.id)
    draft["title"] = ""
    draft["video"] = None
    draft["pdfs"] = []
    draft["topics"] = []
    await refresh_dynamic_panel(client, message.from_user.id, move_to_bottom=False)


@bot.on_message(filters.command("post") & filters.private)
async def cmd_post(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    await publish_user_draft(client, message.from_user.id)


@bot.on_message(filters.command("index") & filters.private)
async def cmd_index(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    target_chat = state["target_chat_id"]
    if not target_chat:
        await rp.reply(message, rp.text("❌ Target set nahi hai. Group/Channel me /here bhejein."))
        return

    lectures = state.get("lectures", [])
    heading_title = state.get("batch_name") or "Course Master Index"
    blocks = [
        rp.heading(f"📚 {heading_title}", size=3),
        rp.divider(),
    ]
    if lectures:
        for item in lectures[-40:]:
            num_str = str(item["num"]).zfill(3)
            if item.get("link"):
                blocks.append(rp.para(rp.code(num_str), " ┃ ", rp.link(item["title"], item["link"])))
            else:
                blocks.append(rp.para(rp.code(num_str), f" ┃ {item['title']}"))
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
# Media Intake (Debounced Single Dynamic Panel — Zero Reply Spam!)
# ------------------------------------------------------------------------------
@bot.on_message(filters.private & (filters.video | filters.document))
async def handle_private_media(client: Client, message: Message):
    user_id = message.from_user.id if message.from_user else None
    if not is_authorized(user_id):
        return

    lock = get_user_lock(user_id)
    async with lock:
        draft = get_draft(user_id)

        if message.video:
            draft["video"] = message.video.file_id
            if not draft["title"]:
                draft["title"] = extract_clean_title(message.caption, message.video.file_name)
        elif message.document:
            is_pdf = (
                message.document.mime_type == "application/pdf"
                or (message.document.file_name or "").lower().endswith(".pdf")
            )
            if not is_pdf:
                return
            draft["pdfs"].append(message.document.file_id)
            if not draft["title"]:
                draft["title"] = extract_clean_title(message.caption, message.document.file_name)

    # Debounced refresh: forwarding Video + 2 PDFs together produces ONLY 1 panel reply!
    schedule_panel_refresh(client, user_id, delay=0.65, move_to_bottom=True)


# ------------------------------------------------------------------------------
# Publish: Styled Blockquote Video + Direct Captionless Grouped PDFs
# ------------------------------------------------------------------------------
async def publish_user_draft(client: Client, user_id: int, callback: CallbackQuery | None = None):
    lock = get_user_lock(user_id)
    async with lock:
        draft = get_draft(user_id)
        if not draft["video"] and not draft["pdfs"]:
            if callback:
                await callback.answer("❌ Draft khali hai! Pehle Video ya PDF bhejein.", show_alert=True)
            return

        target_chat = state["target_chat_id"]
        if not target_chat:
            if callback:
                await callback.answer("❌ Target set nahi hai! Channel/Topic me /here bhejein.", show_alert=True)
            return

        async with state_lock:
            num = state["current_number"]
            num_str = str(num).zfill(3)
            title = draft["title"] or f"Lecture {num_str}"
            topic_id = state["target_topic_id"]
            styled_caption = build_styled_video_caption(num_str, title, draft["topics"])

            sent_main = None
            try:
                # 1. Crisp 16:9 Video with sleek Blockquote Badge caption (no buttons)
                if draft["video"]:
                    vid_kwargs = {
                        "chat_id": int(target_chat),
                        "video": draft["video"],
                        "caption": styled_caption,
                        "parse_mode": enums.ParseMode.HTML,
                    }
                    if topic_id:
                        vid_kwargs["message_thread_id"] = int(topic_id)
                    sent_main = await client.send_video(**vid_kwargs)

                # 2. Direct PDFs WITHOUT caption (tightly grouped in 1 bubble if 2+)
                if draft["pdfs"]:
                    if len(draft["pdfs"]) == 1:
                        doc_kwargs = {
                            "chat_id": int(target_chat),
                            "document": draft["pdfs"][0],
                            "caption": "" if draft["video"] else styled_caption,
                            "parse_mode": enums.ParseMode.HTML,
                        }
                        if topic_id:
                            doc_kwargs["message_thread_id"] = int(topic_id)
                        sent_pdf = await client.send_document(**doc_kwargs)
                        if not sent_main:
                            sent_main = sent_pdf
                    else:
                        media_group = []
                        for i, fid in enumerate(draft["pdfs"][:10]):
                            cap = styled_caption if (not draft["video"] and i == len(draft["pdfs"]) - 1) else ""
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
                if callback:
                    await callback.answer("Publish failed!", show_alert=True)
                await rp.send(client, user_id, rp.text(f"❌ Publish failed: {e}"))
                return

            link = get_permanent_message_link(sent_main, topic_id) if sent_main else ""
            state["lectures"].append({"num": num, "title": title, "link": link})
            state["current_number"] = num + 1
            save_state(state)

        panel_id = draft.get("panel_msg_id")
        # Reset draft fields for the next class
        draft["title"] = ""
        draft["video"] = None
        draft["pdfs"] = []
        draft["topics"] = []
        draft["panel_msg_id"] = None

        done_msg = rp.message(
            rp.para("✅ ", rp.bold(f"{num_str} ┃ {title}"), " publish ho gaya!"),
            rp.para("Next lecture: ", rp.code(f"{state['current_number']:03d}")),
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
        if panel_id:
            try:
                await rp.edit(client, user_id, panel_id, done_msg)
                return
            except Exception:
                pass
        await rp.send(client, user_id, done_msg)


@bot.on_callback_query()
async def handle_callbacks(client: Client, query: CallbackQuery):
    data = query.data or ""
    user_id = query.from_user.id
    if not is_authorized(user_id):
        await query.answer("Not authorized.", show_alert=True)
        return

    if data == "publish_draft":
        await publish_user_draft(client, user_id, callback=query)
    elif data == "clear_draft":
        draft = get_draft(user_id)
        draft["title"] = ""
        draft["video"] = None
        draft["pdfs"] = []
        draft["topics"] = []
        await query.answer("Draft cleared!", show_alert=False)
        await refresh_dynamic_panel(client, user_id, move_to_bottom=False)


# ------------------------------------------------------------------------------
# Start Bot
# ------------------------------------------------------------------------------
if __name__ == "__main__":
    bot.run()
