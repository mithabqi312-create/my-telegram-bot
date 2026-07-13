# -*- coding: utf-8 -*-
import asyncio
import os
import tempfile
import requests
import datetime
from ddgs import DDGS
from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession
from telethon.tl.functions.account import UpdateProfileRequest, UpdateNotifySettingsRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.functions.photos import UploadProfilePhotoRequest
from telethon.tl.types import InputNotifyPeer, InputPeerNotifySettings

# --- Configuration ---
API_ID         = int(os.environ["TG_API_ID"])
API_HASH       = os.environ["TG_API_HASH"]
BOT_TOKEN      = os.environ["TG_BOT_TOKEN"]
STRING_SESSION = os.environ["TG_STRING_SESSION"]
OWNER_ID       = int(os.environ["TG_OWNER_ID"])

# --- Clients ---
user_client = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH)
bot_client  = TelegramClient("bot/bot_session", API_ID, API_HASH)

# --- State ---
broadcasting      = False
steal_media       = False
interval_seconds  = 30
target_groups     = []

imp_active        = False
imp_target        = None
imp_target_name   = ""
original_profile  = {}

music_mode        = False
star_music        = False
star_song         = "The Weeknd Blinding Lights"

groups_muted      = False
muted_users: dict = {}
muted_users_global: set = set()   # مكتومون في كل مكان (خاص + مجموعات)

save_ttl          = False

auto_reply        = False
auto_reply_text   = "مرحبا - انا غير متاح الان، سارد عليك لاحقا."
_replied_users: set = set()

_start_msgs: dict = {}   # chat_id -> msg_id لرسالة /start (للتحديث التلقائي)

bio_clock         = False   # تحديث البايو بالوقت تلقائياً

# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------
def _now_iraq() -> str:
    """الوقت الحالي بتوقيت العراق UTC+3 — بدون أي إضافات."""
    now = datetime.datetime.utcnow() + datetime.timedelta(hours=3)
    return now.strftime("%H:%M")


def main_menu():
    imp_label   = "الانتحال [مفعل]"  if imp_active   else "الانتحال [معطل]"
    steal_label = "سرقة الوسائط [on]" if steal_media  else "سرقة الوسائط [off]"
    bc_label    = "البث [on]"         if broadcasting else "البث [off]"
    music_label = "الاغاني [on]"      if music_mode   else "الاغاني [off]"
    star_label  = "نجمة [on]"         if star_music   else "نجمة [off]"
    ttl_label   = "صور مؤقتة [on]"    if save_ttl     else "صور مؤقتة [off]"
    ar_label    = "رد تلقائي [on]"    if auto_reply   else "رد تلقائي [off]"
    mute_label  = "كتم المجموعات [on]" if groups_muted else "كتم المجموعات [off]"
    bio_label   = "وقت البايو [on]"   if bio_clock   else "وقت البايو [off]"

    time_label = _now_iraq()

    return [
        [Button.inline("بدء البث", b"start_pub"), Button.inline("ايقاف البث", b"stop_pub")],
        [Button.inline(imp_label, b"imp"),         Button.inline(steal_label, b"toggle_steal")],
        [Button.inline(music_label, b"toggle_music"), Button.inline(star_label, b"toggle_star")],
        [Button.inline("اسم اغنية نجمة", b"set_star_song"), Button.inline(ttl_label, b"toggle_ttl")],
        [Button.inline(ar_label, b"toggle_ar"),    Button.inline("نص الرد", b"set_ar_text")],
        [Button.inline(mute_label, b"toggle_mute"), Button.inline("اضافة مجموعة", b"add")],
        [Button.inline("السوبرات", b"groups"),     Button.inline(bc_label, b"status")],
        [Button.inline(bio_label, b"toggle_bio"),  Button.inline(time_label, b"refresh_time")],
    ]


async def save_original_profile():
    global original_profile
    me   = await user_client.get_me()
    full = await user_client(GetFullUserRequest("me"))
    original_profile = {
        "first_name": me.first_name or "",
        "last_name":  me.last_name  or "",
        "about":      full.full_user.about or "",
        "photo":      await user_client.download_profile_photo("me", file=bytes),
    }


async def restore_original_profile():
    if not original_profile:
        return
    await user_client(UpdateProfileRequest(
        first_name=original_profile.get("first_name", ""),
        last_name=original_profile.get("last_name",  ""),
        about=original_profile.get("about", ""),
    ))
    photo = original_profile.get("photo")
    if photo:
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".jpg")
        try:
            os.close(tmp_fd)
            with open(tmp_path, "wb") as f:
                f.write(photo)
            uploaded = await user_client.upload_file(tmp_path)
            await user_client(UploadProfilePhotoRequest(file=uploaded))
        except Exception:
            pass
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)


# ---------------------------------------------------------------------------
# IMPERSONATION
# ---------------------------------------------------------------------------
async def _apply_photo_background(target):
    """Download and set target photo in background (non-blocking)."""
    try:
        photo_bytes = await user_client.download_profile_photo(target, file=bytes)
        if not photo_bytes:
            return
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".jpg")
        try:
            os.close(tmp_fd)
            with open(tmp_path, "wb") as f:
                f.write(photo_bytes)
            uploaded = await user_client.upload_file(tmp_path)
            await user_client(UploadProfilePhotoRequest(file=uploaded))
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
    except Exception:
        pass


@user_client.on(events.NewMessage(outgoing=True))
async def trigger_impersonation(event):
    global imp_active, imp_target, imp_target_name
    if not event.raw_text or event.raw_text.strip() != "\u0627\u0646\u062a\u062d\u0627\u0644":
        return
    reply = await event.get_reply_message()
    if not reply:
        return
    try:
        target = await user_client.get_entity(reply.sender_id)
    except Exception:
        return

    if not imp_active:
        await save_original_profile()

    first = getattr(target, "first_name", "") or ""
    last  = getattr(target, "last_name",  "") or ""
    imp_target      = reply.sender_id
    imp_target_name = (first + " " + last).strip()
    imp_active      = True

    # Instant: delete command + change name at the same time
    await asyncio.gather(
        event.delete(),
        user_client(UpdateProfileRequest(first_name=first, last_name=last)),
    )

    # Photo change runs in background — no waiting
    asyncio.get_event_loop().create_task(_apply_photo_background(target))


@bot_client.on(events.CallbackQuery(data=b"imp"))
async def handle_imp_button(event):
    global imp_active, imp_target, imp_target_name
    if event.sender_id != OWNER_ID:
        return
    if imp_active:
        await restore_original_profile()
        imp_active      = False
        imp_target      = None
        imp_target_name = ""
        await event.answer("تم الغاء الانتحال وارجاع ملفك الشخصي")
    else:
        await event.answer("رد على رسالة شخص واكتب: انتحال", alert=True)
    await event.edit(buttons=main_menu())


# ---------------------------------------------------------------------------
# MUTE / UNMUTE  (userbot — يشتغل بدون أدمن)
# ---------------------------------------------------------------------------
# كتم  = \u0643\u062a\u0645
# رفع الكتم = \u0631\u0641\u0639 \u0627\u0644\u0643\u062a\u0645

@user_client.on(events.NewMessage(outgoing=True))
async def cmd_mute(event):
    if not event.raw_text or event.raw_text.strip() != "\u0643\u062a\u0645":
        return
    reply = await event.get_reply_message()
    if not reply:
        return
    target_id = reply.sender_id
    muted_users_global.add(target_id)

    # كتم الإشعارات عبر API تيليغرام
    try:
        target_entity = await user_client.get_entity(target_id)
        await user_client(UpdateNotifySettingsRequest(
            peer=InputNotifyPeer(target_entity),
            settings=InputPeerNotifySettings(mute_until=2147483647),
        ))
    except Exception:
        pass

    await event.delete()


@user_client.on(events.NewMessage(outgoing=True))
async def cmd_unmute(event):
    if not event.raw_text or event.raw_text.strip() != "\u0631\u0641\u0639 \u0627\u0644\u0643\u062a\u0645":
        return
    reply = await event.get_reply_message()
    if not reply:
        return
    target_id = reply.sender_id
    muted_users_global.discard(target_id)

    # رفع كتم الإشعارات
    try:
        target_entity = await user_client.get_entity(target_id)
        await user_client(UpdateNotifySettingsRequest(
            peer=InputNotifyPeer(target_entity),
            settings=InputPeerNotifySettings(mute_until=0),
        ))
    except Exception:
        pass

    await event.delete()


@user_client.on(events.NewMessage(incoming=True))
async def handle_muted_messages(event):
    """حذف رسائل المكتومين — يشتغل في الخاص دائماً، وفي المجموعات إذا في صلاحيات."""
    if event.sender_id not in muted_users_global:
        return
    try:
        await event.delete()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# FOOTBALL IMAGES — pre-cached for instant response
# ---------------------------------------------------------------------------
import random
import yt_dlp

NATIONAL_TEAMS = [
    "France national football team player action",
    "England national football team player action",
    "Brazil national football team player action",
    "Argentina national football team player action",
    "Germany national football team player action",
    "Spain national football team player action",
    "Portugal national football team player action",
    "Netherlands national football team player action",
    "Belgium national football team player action",
    "Italy national football team player action",
    "Croatia national football team player action",
    "Morocco national football team player action",
    "Japan national football team player action",
    "Uruguay national football team player action",
    "Colombia national football team player action",
    "Senegal national football team player action",
]

# In-memory cache of ready-downloaded image file paths
_img_cache: list = []
_cache_lock = asyncio.Lock()


def _ddg_search(query: str, count: int = 4):
    results = []
    try:
        with DDGS() as ddgs:
            for r in ddgs.images(query, max_results=count * 3):
                url = r.get("image", "")
                if url and url.startswith("http"):
                    results.append(url)
                if len(results) >= count:
                    break
    except Exception:
        pass
    return results


async def _download_to_tmp(url: str):
    try:
        loop = asyncio.get_event_loop()
        resp = await loop.run_in_executor(
            None,
            lambda: requests.get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        )
        if resp.status_code == 200 and len(resp.content) > 5000:
            tmp_fd, tmp_path = tempfile.mkstemp(suffix=".jpg")
            os.close(tmp_fd)
            with open(tmp_path, "wb") as f:
                f.write(resp.content)
            return tmp_path
    except Exception:
        pass
    return None


async def _fill_cache():
    """Background task: pre-download images into _img_cache."""
    global _img_cache
    loop = asyncio.get_event_loop()
    print("Prefetching football images...")
    teams = NATIONAL_TEAMS.copy()
    random.shuffle(teams)
    for team in teams:
        urls = await loop.run_in_executor(None, lambda t=team: _ddg_search(t, 4))
        for url in urls:
            path = await _download_to_tmp(url)
            if path:
                async with _cache_lock:
                    _img_cache.append(path)
        await asyncio.sleep(0.3)
    print(f"Cache ready: {len(_img_cache)} images")


@user_client.on(events.NewMessage(outgoing=True))
async def send_football_images(event):
    if not event.raw_text or event.raw_text.strip() != "\u0635\u0648\u0631":
        return

    await event.delete()

    # Pick from cache first (instant), fall back to live search
    async with _cache_lock:
        if _img_cache:
            path = random.choice(_img_cache)
            _img_cache.remove(path)
        else:
            path = None

    if path and os.path.exists(path):
        try:
            await user_client.send_file(event.chat_id, path)
        except Exception:
            pass
        finally:
            try:
                os.remove(path)
            except Exception:
                pass
        # Refill cache in background
        asyncio.get_event_loop().create_task(_fill_cache())
        return

    # Cache empty — live fallback
    loop = asyncio.get_event_loop()
    team = random.choice(NATIONAL_TEAMS)
    urls = await loop.run_in_executor(None, lambda: _ddg_search(team, 6))
    random.shuffle(urls)
    for url in urls:
        path = await _download_to_tmp(url)
        if path:
            try:
                await user_client.send_file(event.chat_id, path)
            except Exception:
                pass
            finally:
                try:
                    os.remove(path)
                except Exception:
                    pass
            break


# ---------------------------------------------------------------------------
# STAR — أغاني أجنبية عشوائية صوتية بدون كتابة
# ---------------------------------------------------------------------------
_SONGS = [
    "عمرو دياب حبيبي",
    "عمرو دياب نور العين",
    "عمرو دياب تملي معاك",
    "عمرو دياب وهيبدا النسيان",
    "عمرو دياب كل حياتي",
    "عمرو دياب قمر",
    "عمرو دياب امال حياتي",
    "عمرو دياب المصاري",
    "عمرو دياب اه من الهوى",
    "عمرو دياب زي الهوا",
    "عمرو دياب خليني معاك",
    "عمرو دياب طبيبي",
    "عمرو دياب مشتاق",
    "عمرو دياب عيشني",
    "عمرو دياب الليلة",
    "عمرو دياب بتبانلي",
    "عمرو دياب مسافرين",
    "عمرو دياب انا عيشت",
    "عمرو دياب اللي بيحب",
    "عمرو دياب سواح",
    "عمرو دياب دهب",
    "عمرو دياب علبال",
    "عمرو دياب شرط ايه",
    "عمرو دياب لو معاك",
    "عمرو دياب عايزك",
    "عمرو دياب بلال",
    "عمرو دياب هيبقى في ايه",
    "عمرو دياب روح",
    "عمرو دياب ولا عارف",
    "عمرو دياب اكتر واحد",
]

_song_queue:  list = []
_song_cache:  list = []
_song_lock        = asyncio.Lock()
_CACHE_TARGET     = 3          # عدد الأغاني المحملة جاهزة


def _next_song() -> str:
    global _song_queue
    if not _song_queue:
        _song_queue = _SONGS.copy()
        random.shuffle(_song_queue)
    return _song_queue.pop()


def _yt_download(query: str) -> str | None:
    tmpdir = tempfile.mkdtemp()
    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(tmpdir, "%(id)s.%(ext)s"),
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "128",
        }],
        "default_search": "ytsearch1:",
        "quiet": True,
        "no_warnings": True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.extract_info(query, download=True)
        files = os.listdir(tmpdir)
        if files:
            return os.path.join(tmpdir, files[0])
    except Exception:
        pass
    return None


async def _fill_song_cache():
    """تحميل أغاني مسبقاً في الخلفية حتى يكون الكاش جاهزاً."""
    loop = asyncio.get_event_loop()
    while True:
        async with _song_lock:
            needed = _CACHE_TARGET - len(_song_cache)
        if needed <= 0:
            await asyncio.sleep(5)
            continue
        for _ in range(needed):
            song = _next_song()
            path = await loop.run_in_executor(None, lambda s=song: _yt_download(s))
            if path and os.path.exists(path):
                async with _song_lock:
                    _song_cache.append(path)
        await asyncio.sleep(2)


@user_client.on(events.NewMessage(outgoing=True))
async def star_song_handler(event):
    if not event.raw_text or event.raw_text.strip() != "*":
        return

    await event.delete()

    # خذ من الكاش فوراً إن وُجد
    async with _song_lock:
        path = _song_cache.pop(0) if _song_cache else None

    # فولباك مباشر إن الكاش فارغ
    if not path or not os.path.exists(path):
        loop = asyncio.get_event_loop()
        path = await loop.run_in_executor(None, lambda: _yt_download(_next_song()))

    if not path or not os.path.exists(path):
        return

    try:
        await user_client.send_file(
            event.chat_id,
            path,
            voice_note=True,
            caption="",
        )
    except Exception:
        pass
    finally:
        try:
            os.remove(path)
        except Exception:
            pass


@bot_client.on(events.CallbackQuery(data=b"toggle_star"))
async def handle_toggle_star(event):
    global star_music
    if event.sender_id != OWNER_ID:
        return
    star_music = not star_music
    await event.answer("نجمة مفعلة ✅" if star_music else "نجمة معطلة ❌")
    await event.edit(buttons=main_menu())


# ---------------------------------------------------------------------------
# MAHABEES GAME — لعبة المحابيس (user_client فقط، بدون bot)
# ---------------------------------------------------------------------------
# محابيس = \u0645\u062d\u0627\u0628\u064a\u0633
# انضم   = \u0627\u0646\u0636\u0645
# ابدأ   = \u0627\u0628\u062f\u0623
# الغ    = \u0627\u0644\u063a

_games: dict = {}


def _get_name(user) -> str:
    """أجلب الاسم الحقيقي — الاسم الأول + الأخير، بدون يوزر."""
    first = getattr(user, "first_name", "") or ""
    last  = getattr(user, "last_name",  "") or ""
    name  = (first + " " + last).strip()
    if not name or name.startswith("+"):
        name = getattr(user, "username", "") or "\u0644\u0627\u0639\u0628"
    return name


def _lobby_text(chat_id: int) -> str:
    g = _games[chat_id]
    names = "\n".join(f"  {i+1}. {n}" for i, (_, n) in enumerate(g["players"]))
    return (
        "🎮 لعبة المحابيس!\n\n"
        f"المشاركون ({len(g['players'])}):\n{names}\n\n"
        "للانضمام: اضغط رد على هذه الرسالة واكتب تم\n"
        "لبدء اللعبة: اكتب يلا (٣ لاعبين على الأقل)\n"
        "للإلغاء: اكتب وقف"
    )


def _board_text(chat_id: int, note: str = "") -> str:
    g = _games[chat_id]
    t1 = "، ".join(n for _, n in g["team1"])
    t2 = "، ".join(n for _, n in g["team2"])
    choices = "\n".join(
        f"  {i+1}. {n}"
        for i, (_, n) in enumerate(g["team1"])
        if i not in g["wrong"]
    )
    remaining = len(g["team1"]) - len(g["wrong"])
    text = (
        "🎮 المحابيس — جارية!\n\n"
        f"🔵 الفريق الخابي: {t1}\n"
        f"🔴 الفريق المخمّن: {t2}\n\n"
        f"💍 خمّنوا من عنده الخاتم — ردوا برقم ({remaining} خيار):\n"
        f"{choices}"
    )
    if note:
        text += f"\n\n{note}"
    return text


@user_client.on(events.NewMessage(outgoing=True))
async def mahabees_trigger(event):
    if not event.raw_text or event.raw_text.strip() != "\u0645\u062d\u0627\u0628\u064a\u0633":
        return
    chat_id = event.chat_id
    await event.delete()
    if chat_id in _games:
        return
    me = await user_client.get_me()
    my_name = _get_name(me)
    _games[chat_id] = {
        "phase": "waiting",
        "starter": me.id,
        "players": [(me.id, my_name)],
        "team1": [], "team2": [],
        "ring_idx": 0, "wrong": set(),
        "lobby_id": 0, "board_id": 0,
    }
    msg = await user_client.send_message(chat_id, _lobby_text(chat_id))
    _games[chat_id]["lobby_id"] = msg.id


@user_client.on(events.NewMessage(outgoing=True))
async def mahabees_owner_cmd(event):
    chat_id = event.chat_id
    g = _games.get(chat_id)
    if not g or not event.raw_text:
        return
    text = event.raw_text.strip()

    # يلا — بدء اللعبة
    if text == "\u064a\u0644\u0627" and g["phase"] == "waiting":
        await event.delete()
        if len(g["players"]) < 3:
            tmp = await user_client.send_message(chat_id, "⚠️ يلزم ٣ لاعبين على الأقل!")
            await asyncio.sleep(4)
            await tmp.delete()
            return
        players = g["players"].copy()
        random.shuffle(players)
        half = max(1, len(players) // 2)
        g["team1"] = players[:half]
        g["team2"] = players[half:]
        if not g["team2"]:
            g["team2"] = [g["team1"].pop()]
        g["ring_idx"] = random.randint(0, len(g["team1"]) - 1)
        g["wrong"]    = set()
        g["phase"]    = "guessing"
        ring_holder   = g["team1"][g["ring_idx"]]
        # أبلغ الفريق الخابي بالخاص عبر اليوزربوت
        for uid, uname in g["team1"]:
            try:
                if uid == ring_holder[0]:
                    await user_client.send_message(uid,
                        f"💍 أنت تملك الخاتم يا {uname}! أخفه جيداً 🤫")
                else:
                    await user_client.send_message(uid,
                        f"💍 الخاتم مع {ring_holder[1]} — ساعده! 🤫")
            except Exception:
                pass
        board = await user_client.send_message(chat_id, _board_text(chat_id))
        g["board_id"] = board.id
        # احذف رسالة اللوبي
        try:
            await user_client.delete_messages(chat_id, g["lobby_id"])
        except Exception:
            pass

    # وقف — إلغاء اللعبة
    elif text == "\u0648\u0642\u0641":
        await event.delete()
        _games.pop(chat_id, None)
        tmp = await user_client.send_message(chat_id, "❌ تم إلغاء لعبة المحابيس.")
        await asyncio.sleep(4)
        await tmp.delete()


@user_client.on(events.NewMessage(incoming=True))
async def mahabees_incoming(event):
    chat_id = event.chat_id
    g = _games.get(chat_id)
    if not g or not event.raw_text:
        return

    text    = event.raw_text.strip()
    uid     = event.sender_id
    reply_to = getattr(event, "reply_to_msg_id", None)

    # --- انضم (رد على رسالة اللوبي) ---
    if (g["phase"] == "waiting"
            and text == "\u062a\u0645"
            and reply_to == g["lobby_id"]):
        if any(p[0] == uid for p in g["players"]):
            return
        try:
            sender = await event.get_sender()
            name = _get_name(sender)
        except Exception:
            name = "\u0644\u0627\u0639\u0628"
        g["players"].append((uid, name))
        try:
            await user_client.edit_message(chat_id, g["lobby_id"], _lobby_text(chat_id))
        except Exception:
            pass
        return

    # --- تخمين (رد على رسالة البورد برقم) ---
    if (g["phase"] == "guessing"
            and reply_to == g["board_id"]
            and any(p[0] == uid for p in g["team2"])):
        try:
            idx = int(text) - 1
        except ValueError:
            return
        if idx < 0 or idx >= len(g["team1"]) or idx in g["wrong"]:
            return

        try:
            guesser_name = _get_name(await event.get_sender())
        except Exception:
            guesser_name = "لاعب"

        ring_name   = g["team1"][g["ring_idx"]][1]
        picked_name = g["team1"][idx][1]

        if idx == g["ring_idx"]:
            _games.pop(chat_id, None)
            try:
                await user_client.edit_message(chat_id, g["board_id"],
                    f"🎉 {guesser_name} خمّن صح!\n\n"
                    f"💍 الخاتم كان مع {ring_name}\n\n"
                    "🔴 الفريق الأحمر فاز! 🏆\n\n"
                    "اكتب محابيس للعب مرة ثانية 🎮")
            except Exception:
                pass
        else:
            g["wrong"].add(idx)
            remaining = len(g["team1"]) - len(g["wrong"])
            if remaining == 0:
                _games.pop(chat_id, None)
                try:
                    await user_client.edit_message(chat_id, g["board_id"],
                        f"😄 {guesser_name} خمّن غلط!\n\n"
                        f"💍 الخاتم كان مع {ring_name}\n\n"
                        "🔵 الفريق الأزرق فاز! 🏆\n\n"
                        "اكتب محابيس للعب مرة ثانية 🎮")
                except Exception:
                    pass
            else:
                try:
                    await user_client.edit_message(
                        chat_id, g["board_id"],
                        _board_text(chat_id,
                            note=f"❌ {guesser_name} خمّن {picked_name} — غلط!"))
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# /start
# ---------------------------------------------------------------------------
@bot_client.on(events.CallbackQuery(data=b"refresh_time"))
async def handle_refresh_time(event):
    if event.sender_id != OWNER_ID:
        return
    await event.answer()
    try:
        await event.edit(buttons=main_menu())
    except Exception:
        pass


@bot_client.on(events.NewMessage(pattern="/start"))
async def start_handler(event):
    if event.sender_id != OWNER_ID:
        return
    msg = await event.respond("البوت يعمل!", buttons=main_menu())
    _start_msgs[event.chat_id] = msg.id


@bot_client.on(events.CallbackQuery(data=b"toggle_bio"))
async def handle_toggle_bio(event):
    global bio_clock
    if event.sender_id != OWNER_ID:
        return
    bio_clock = not bio_clock
    if bio_clock:
        # حدّث فوراً عند التفعيل
        try:
            me = await user_client.get_me()
            # احفظ الاسم الأخير الأصلي إذا لم يُحفظ بعد
            if "last_name" not in original_profile:
                original_profile["last_name"] = me.last_name or ""
            await user_client(UpdateProfileRequest(last_name=_now_iraq()))
        except Exception:
            pass
    else:
        # أرجع الاسم الأخير الأصلي عند الإيقاف
        try:
            original_last = original_profile.get("last_name", "")
            await user_client(UpdateProfileRequest(last_name=original_last))
        except Exception:
            pass
    await event.answer("وقت البايو مفعل ✅" if bio_clock else "وقت البايو معطل ❌")
    await event.edit(buttons=main_menu())


async def _auto_update_time():
    """تحديث الوقت في قائمة /start وفي البايو كل دقيقة تلقائياً."""
    while True:
        await asyncio.sleep(60)
        # تحديث القائمة
        for chat_id, msg_id in list(_start_msgs.items()):
            try:
                await bot_client.edit_message(
                    chat_id, msg_id, "البوت يعمل!", buttons=main_menu()
                )
            except Exception:
                _start_msgs.pop(chat_id, None)
        # تحديث البايو
        if bio_clock:
            try:
                now = _now_iraq()
                await user_client(UpdateProfileRequest(last_name=now))
            except Exception:
                pass


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------
async def main():
    print("Starting bot...")
    await user_client.connect()
    if not await user_client.is_user_authorized():
        print("ERROR: Invalid session. Check TG_STRING_SESSION.")
        return
    await bot_client.start(bot_token=BOT_TOKEN)
    print("Bot is running!")
    # Pre-fetch football images + songs in background for instant response
    asyncio.get_event_loop().create_task(_fill_cache())
    asyncio.get_event_loop().create_task(_fill_song_cache())
    asyncio.get_event_loop().create_task(_auto_update_time())
    await asyncio.gather(
        user_client.run_until_disconnected(),
        bot_client.run_until_disconnected(),
    )


if __name__ == "__main__":
    asyncio.run(main())
