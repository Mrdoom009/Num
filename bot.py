import os
import json
import asyncio
from threading import Thread
from flask import Flask
from pyrogram import Client, filters
from pyrogram.types import Message, CallbackQuery
import richpyro as rp

# ------------------------------------------------------------------------------
# Configuration (Environment Variables)
# ------------------------------------------------------------------------------
API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH", "")
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID", "0"))  # Optional: restrict admin commands to your Telegram user ID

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
# Persistent State (Batch Settings, Numbering, Published Lectures)
# ------------------------------------------------------------------------------
STATE_FILE = "course_state.json"
state_lock = asyncio.Lock()

DEFAULT_STATE = {
    "batch_name": "My Course Batch 2026",
    "target_chat_id": None,
    "target_topic_id": None,
    "current_number": 1,
    "index_link": "",
    "doubt_link": "",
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

# Per-user draft storage in memory: {user_id: {title, video, pdfs, topics, tip, password}}
drafts: dict[int, dict] = {}


def get_draft(user_id: int) -> dict:
    if user_id not in drafts:
        drafts[user_id] = {
            "title": "",
            "video": None,      # {"file_id", "duration", "width", "height"}
            "pdfs": [],         # [{"file_id", "file_name"}]
            "topics": [],       # list of strings
            "tip": "",
            "password": "",
        }
    return drafts[user_id]


def is_authorized(user_id: int | None) -> bool:
    if OWNER_ID == 0:
        return True
    return user_id == OWNER_ID


def build_message_link(chat_id: int, message_id: int, topic_id: int | None = None) -> str:
    chat_str = str(chat_id)
    if chat_str.startswith("-100"):
        internal_id = chat_str[4:]
        if topic_id:
            return f"https://t.me/c/{internal_id}/{topic_id}/{message_id}"
        return f"https://t.me/c/{internal_id}/{message_id}"
    return ""


async def send_rich_to_target(client: Client, chat_id: int, rich_msg, topic_id: int | None = None):
    """Send a rich message to a channel, group, or specific forum topic."""
    if topic_id:
        try:
            return await client.send_rich_message(
                chat_id=int(chat_id),
                rich_message=rich_msg,
                message_thread_id=int(topic_id),
            )
        except TypeError:
            # Fallback if kurigram version uses positional rich_message or different kwargs
            return await rp.send(client, int(chat_id), rich_msg)
    return await rp.send(client, int(chat_id), rich_msg)


def build_class_card(draft: dict, lecture_num: int) -> object:
    """Assemble the All-in-One Rich Class Card using richpyro."""
    num_str = str(lecture_num).zfill(3)
    title = draft["title"] or f"Lecture {num_str}"
    batch_name = state["batch_name"]

    blocks = [
        rp.heading(f"Lecture {num_str} — {title}", size=2),
    ]

    # 1. Video Block
    if draft["video"]:
        vid = draft["video"]
        blocks.append(
            rp.video_block(
                rp.video_media(
                    vid["file_id"],
                    duration=vid.get("duration", 0),
                    width=vid.get("width", 0),
                    height=vid.get("height", 0),
                    supports_streaming=True,
                ),
                cap=rp.caption(f"🎬 {title}", credit=batch_name),
            )
        )

    # 2. Divider + PDF Document Blocks
    if draft["pdfs"]:
        blocks.append(rp.divider())
        for idx, pdf in enumerate(draft["pdfs"], start=1):
            label = pdf["file_name"] or f"Class Notes PDF {idx}"
            blocks.append(
                rp.document_block(
                    rp.document_media(pdf["file_id"]),
                    cap=rp.caption(f"📄 {label}"),
                )
            )

    # 3. Collapsible "Topics Covered" Section
    if draft["topics"]:
        topic_blocks = [rp.para("• ", t) for t in draft["topics"]]
        blocks.append(rp.details("📋 Topics Covered in This Class", *topic_blocks))

    # 4. Highlighted Key Point / Tip Quote
    if draft["tip"]:
        blocks.append(rp.expandable_quote(draft["tip"], credit="Important Note"))

    # 5. Colored Action Buttons
    row1 = [
        rp.btn("✅ Mark Completed", f"done_{num_str}", style=rp.Style.SUCCESS),
    ]
    if draft["password"]:
        row1.append(
            rp.copy_btn("🔑 Copy PDF Password", draft["password"], style=rp.Style.PRIMARY)
        )
    blocks.append(rp.buttons(*row1))

    row2 = []
    if state.get("doubt_link"):
        row2.append(rp.url_btn("💬 Ask Doubt", state["doubt_link"], style=rp.Style.PRIMARY))
    if state.get("index_link"):
        row2.append(rp.url_btn("📚 Main Index", state["index_link"], style=rp.Style.LINK))
    if row2:
        blocks.append(rp.buttons(*row2))

    # 6. Footer Branding
    blocks.append(rp.footer(f"{batch_name} • Lecture {num_str}"))

    return rp.message(*blocks)


def build_draft_preview_controls(draft: dict, lecture_num: int):
    """Build a Rich status card for the admin DM showing current draft items."""
    num_str = str(lecture_num).zfill(3)
    vid_status = "Added ✅" if draft["video"] else "Not added"
    pdf_count = len(draft["pdfs"])
    topics_count = len(draft["topics"])
    tip_status = "Added ✅" if draft["tip"] else "None"
    pass_status = "Set ✅" if draft["password"] else "None"
    target = state["target_chat_id"]
    topic_id = state["target_topic_id"]
    target_str = f"{target}" + (f" (Topic {topic_id})" if topic_id else "") if target else "Not set! Use /here in group/channel"

    return rp.message(
        rp.heading(f"Draft — Lecture {num_str}", size=3),
        rp.para("Title: ", rp.bold(draft["title"] or "(Auto from video/PDF)")),
        rp.para("Video: ", rp.bold(vid_status), "  |  PDFs: ", rp.bold(str(pdf_count))),
        rp.para("Topics: ", rp.bold(str(topics_count)), "  |  Tip: ", rp.bold(tip_status), "  |  Password: ", rp.bold(pass_status)),
        rp.divider(),
        rp.para("Target: ", rp.code(target_str)),
        rp.buttons(
            rp.btn("🚀 Publish Class Card", "publish_draft", style=rp.Style.SUCCESS),
            rp.btn("🗑️ Clear Draft", "clear_draft", style=rp.Style.DANGER),
        ),
        rp.footer("Send more PDFs, or use /title, /topics, /tip, /pass before publishing."),
    )


# ------------------------------------------------------------------------------
# Commands
# ------------------------------------------------------------------------------
@bot.on_message(filters.command("start") & filters.private)
async def cmd_start(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    card = rp.message(
        rp.heading("Rich Course Batch Organizer", size=2),
        rp.para("Apne Telegram course videos aur PDFs ko ek ", rp.bold("All-in-One Professional Class Card"), " me publish karein."),
        rp.divider(),
        rp.para(rp.bold("Step 1 — Target Set Karein:")),
        rp.para("Apne Group/Topic me ", rp.code("/here"), " bhejein, ya DM me ", rp.code("/settarget <chat_id> [topic_id]"), " use karein."),
        rp.para(rp.bold("Step 2 — Batch Setup (Optional):")),
        rp.para(rp.code("/setbatch <Name>"), " • ", rp.code("/setindex <URL>"), " • ", rp.code("/setdoubt <URL>")),
        rp.para(rp.bold("Step 3 — Class Card Banayein:")),
        rp.para("Mujhe DM me ", rp.bold("Video"), " aur uske ", rp.bold("PDFs"), " bhejein. Optional: ", rp.code("/title"), ", ", rp.code("/topics"), ", ", rp.code("/tip"), ", ", rp.code("/pass"), "."),
        rp.para("Phir ", rp.bold("🚀 Publish Class Card"), " button dabayein ya ", rp.code("/post"), " bhejein."),
        rp.divider(),
        rp.para(rp.bold("Extra Commands: "), rp.code("/set <num>"), " • ", rp.code("/reset"), " • ", rp.code("/index"), " • ", rp.code("/clear")),
        rp.footer("Powered by richpyro"),
    )
    await rp.reply(message, card)


@bot.on_message(filters.command("here"))
async def cmd_here(client: Client, message: Message):
    """Run /here inside your target group, topic, or channel to set it automatically."""
    if message.from_user and not is_authorized(message.from_user.id):
        return
    topic_id = getattr(message, "message_thread_id", None)
    async with state_lock:
        state["target_chat_id"] = message.chat.id
        state["target_topic_id"] = topic_id
        save_state(state)
    info = f"Chat ID: {message.chat.id}" + (f" | Topic ID: {topic_id}" if topic_id else "")
    await rp.reply(
        message,
        rp.message(
            rp.para("✅ ", rp.bold("Target set ho gaya!")),
            rp.para(rp.code(info)),
            rp.footer("Ab bot ke DM me Video + PDF bhejkar /post karein."),
        ),
    )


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

    await rp.reply(
        message,
        rp.text(f"✅ Target set: {chat_id}" + (f" (Topic {topic_id})" if topic_id else "")),
    )


@bot.on_message(filters.command("setbatch") & filters.private)
async def cmd_setbatch(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    name = message.text.partition(" ")[2].strip()
    if not name:
        await rp.reply(message, rp.text("Usage: /setbatch Complete Batch 2026"))
        return
    async with state_lock:
        state["batch_name"] = name
        save_state(state)
    await rp.reply(message, rp.text(f"✅ Batch name updated to: {name}"))


@bot.on_message(filters.command("setindex") & filters.private)
async def cmd_setindex(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    url = message.text.partition(" ")[2].strip()
    async with state_lock:
        state["index_link"] = url
        save_state(state)
    await rp.reply(message, rp.text("✅ Main Index link updated." if url else "✅ Main Index button removed."))


@bot.on_message(filters.command("setdoubt") & filters.private)
async def cmd_setdoubt(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    url = message.text.partition(" ")[2].strip()
    async with state_lock:
        state["doubt_link"] = url
        save_state(state)
    await rp.reply(message, rp.text("✅ Doubt Group link updated." if url else "✅ Doubt button removed."))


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
    await rp.reply(message, rp.text(f"✅ Next lecture number set to: {state['current_number']:03d}"))


@bot.on_message(filters.command("reset") & filters.private)
async def cmd_reset(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    async with state_lock:
        state["current_number"] = 1
        save_state(state)
    await rp.reply(message, rp.text("✅ Lecture numbering reset to 001."))


@bot.on_message(filters.command("title") & filters.private)
async def cmd_title(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    title = message.text.partition(" ")[2].strip()
    if not title:
        await rp.reply(message, rp.text("Usage: /title Introduction & Basic Concepts"))
        return
    draft = get_draft(message.from_user.id)
    draft["title"] = title
    await rp.reply(message, build_draft_preview_controls(draft, state["current_number"]))


@bot.on_message(filters.command("topics") & filters.private)
async def cmd_topics(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    raw = message.text.partition(" ")[2].strip()
    if not raw:
        await rp.reply(message, rp.text("Usage: /topics Topic 1 | Topic 2 | Topic 3"))
        return
    draft = get_draft(message.from_user.id)
    draft["topics"] = [t.strip() for t in raw.split("|") if t.strip()]
    await rp.reply(message, build_draft_preview_controls(draft, state["current_number"]))


@bot.on_message(filters.command("tip") & filters.private)
async def cmd_tip(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    tip = message.text.partition(" ")[2].strip()
    draft = get_draft(message.from_user.id)
    draft["tip"] = tip
    await rp.reply(message, build_draft_preview_controls(draft, state["current_number"]))


@bot.on_message(filters.command("pass") & filters.private)
async def cmd_pass(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    pwd = message.text.partition(" ")[2].strip()
    draft = get_draft(message.from_user.id)
    draft["password"] = pwd
    await rp.reply(message, build_draft_preview_controls(draft, state["current_number"]))


@bot.on_message(filters.command("clear") & filters.private)
async def cmd_clear(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    drafts.pop(message.from_user.id, None)
    await rp.reply(message, rp.text("🗑️ Current draft cleared."))


@bot.on_message(filters.command("post") & filters.private)
async def cmd_post(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    await publish_user_draft(client, message.from_user.id, reply_to=message)


@bot.on_message(filters.command("index") & filters.private)
async def cmd_index(client: Client, message: Message):
    """Publish a Master Course Dashboard card to the target channel/group."""
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    target_chat = state["target_chat_id"]
    if not target_chat:
        await rp.reply(message, rp.text("❌ Target set nahi hai. Pehle group/topic me /here bhejein ya /settarget use karein."))
        return

    lectures = state.get("lectures", [])
    blocks = [
        rp.heading(f"📚 {state['batch_name']} — Master Index", size=1),
        rp.para("Total Published Classes: ", rp.bold(str(len(lectures)))),
        rp.divider(),
    ]

    if lectures:
        for item in lectures[-30:]:
            num_str = str(item["num"]).zfill(3)
            if item.get("link"):
                blocks.append(rp.para(f"● Lecture {num_str} — ", rp.link(item["title"], item["link"])))
            else:
                blocks.append(rp.para(f"● Lecture {num_str} — {item['title']}"))
    else:
        blocks.append(rp.para("Abhi koi class publish nahi hui hai."))

    blocks.append(rp.divider())

    action_btns = []
    if lectures and lectures[0].get("link"):
        action_btns.append(rp.url_btn("▶️ Start from Class 1", lectures[0]["link"], style=rp.Style.SUCCESS))
    if state.get("doubt_link"):
        action_btns.append(rp.url_btn("💬 Doubt Group", state["doubt_link"], style=rp.Style.PRIMARY))
    action_btns.append(rp.disabled_btn("📝 Mock Test (Soon)", style=rp.Style.DEFAULT))
    blocks.append(rp.buttons(*action_btns))
    blocks.append(rp.footer(f"Pinned Index • {state['batch_name']}"))

    dashboard = rp.message(*blocks)
    try:
        sent = await send_rich_to_target(client, target_chat, dashboard, state["target_topic_id"])
        link = build_message_link(target_chat, sent.id, state["target_topic_id"])
        if link:
            async with state_lock:
                state["index_link"] = link
                save_state(state)
        await rp.reply(
            message,
            rp.text(f"✅ Master Index publish ho gaya!" + (f" (Auto-saved as Main Index link: {link})" if link else "")),
        )
    except Exception as e:
        await rp.reply(message, rp.text(f"❌ Index publish error: {e}"))


# ------------------------------------------------------------------------------
# Media Intake (Video & PDFs sent to Bot DM)
# ------------------------------------------------------------------------------
@bot.on_message(filters.private & (filters.video | filters.document))
async def handle_private_media(client: Client, message: Message):
    if not is_authorized(message.from_user.id if message.from_user else None):
        return
    draft = get_draft(message.from_user.id)

    if message.video:
        draft["video"] = {
            "file_id": message.video.file_id,
            "duration": message.video.duration or 0,
            "width": message.video.width or 0,
            "height": message.video.height or 0,
        }
        if not draft["title"]:
            if message.caption:
                draft["title"] = message.caption.splitlines()[0].strip()[:100]
            elif message.video.file_name:
                draft["title"] = os.path.splitext(message.video.file_name)[0][:100]
        await rp.reply(message, build_draft_preview_controls(draft, state["current_number"]))

    elif message.document:
        is_pdf = (
            message.document.mime_type == "application/pdf"
            or (message.document.file_name or "").lower().endswith(".pdf")
        )
        if not is_pdf:
            await rp.reply(message, rp.text("ℹ️ Sirf Video aur PDF files support hain."))
            return
        file_name = message.document.file_name or f"Notes_{len(draft['pdfs']) + 1}.pdf"
        draft["pdfs"].append({
            "file_id": message.document.file_id,
            "file_name": file_name,
        })
        if not draft["title"] and message.caption:
            draft["title"] = message.caption.splitlines()[0].strip()[:100]
        await rp.reply(message, build_draft_preview_controls(draft, state["current_number"]))


# ------------------------------------------------------------------------------
# Publish Helper & Callback Queries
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
        err = "❌ Target chat set nahi hai! Group/Topic me /here bhejein ya /settarget use karein."
        if callback:
            await callback.answer(err, show_alert=True)
        elif reply_to:
            await rp.reply(reply_to, rp.text(err))
        return

    async with state_lock:
        num = state["current_number"]
        card = build_class_card(draft, num)
        try:
            sent = await send_rich_to_target(client, target_chat, card, state["target_topic_id"])
        except Exception as e:
            err = f"❌ Publish failed: {e}"
            if callback:
                await callback.answer("Publish failed! Check DM.", show_alert=True)
                await rp.send(client, user_id, rp.text(err))
            elif reply_to:
                await rp.reply(reply_to, rp.text(err))
            return

        link = build_message_link(target_chat, sent.id, state["target_topic_id"])
        title = draft["title"] or f"Lecture {num:03d}"
        state["lectures"].append({"num": num, "title": title, "link": link})
        state["current_number"] = num + 1
        save_state(state)

    drafts.pop(user_id, None)
    done_msg = rp.message(
        rp.para("✅ ", rp.bold(f"Lecture {num:03d} — {title}"), " publish ho gaya!"),
        rp.para("Next lecture number: ", rp.bold(f"{state['current_number']:03d}")),
        rp.buttons(
            *(
                [rp.url_btn("🔗 View Published Card", link, style=rp.Style.PRIMARY)]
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
    if data.startswith("done_"):
        lec_num = data.split("_", 1)[1]
        await query.answer(f"✅ Lecture {lec_num} marked as completed! Great going!", show_alert=True)
    elif data == "publish_draft":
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
        await rp.edit(client, query.message.chat.id, query.message.id, rp.text("🗑️ Draft clear kar diya gaya hai."))


# ------------------------------------------------------------------------------
# Start Bot
# ------------------------------------------------------------------------------
if __name__ == "__main__":
    bot.run()
