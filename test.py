# test.py
# pip install -U discord.py
# Optional (for IP verify web add-on): pip install flask

import os
import json
import time
import asyncio
import secrets
import random
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List

import discord
from discord.ext import commands

# ========= HARD-CODED CONFIG =========
PREFIX = ","
DEFAULT_VERIFY_EMOJI = "✅"
DATA_FILE = "data.json"
IP_DB_FILE = "ip_db.json"          # optional web add-on writes here (hashed IPs only)
IP_TOKENS_FILE = "ip_tokens.json"  # tokens for web verification flow

# Hardcode these. Do NOT include "Bot " before the token.
WEB_VERIFY_URL = None  # or "https://your.domain" if you run the optional IP verification site
TOKEN = "MTQxMTY3ODU0MDM5NDUyODg4OQ.G3vf5V.xZCiMvPA2zNzBqRqGFZWpSAcsknLLIyKUHMGbs"

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True
intents.reactions = True
intents.voice_states = True
intents.presences = True  # REQUIRED for status recognition

bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None)
start_time = time.time()

# ========= SIMPLE PERSISTENCE =========

def load_json(path: str, default: Any):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except Exception:
            return default

def save_json(path: str, data: Any):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)

data: Dict[str, Any] = load_json(DATA_FILE, {})
ip_db: Dict[str, Any] = load_json(IP_DB_FILE, {"entries": []})  # Only read here; written by Flask add-on
ip_tokens: Dict[str, Any] = load_json(IP_TOKENS_FILE, {"tokens": {}})

def gkey(guild_id: int) -> str:
    return str(guild_id)

def ensure_guild(guild: discord.Guild) -> Dict[str, Any]:
    gid = gkey(guild.id)
    if gid not in data:
        data[gid] = {
            # stats
            "message_counts": {},        # user_id -> int
            "server_message_count": 0,

            # verify + roles
            "unverified_role_id": None,  # only sees verify channel
            "verified_role_id": None,    # general access
            "verify_channel_id": None,   # channel unverified can see to verify
            "verify_messages": [],       # message_ids using reaction verify

            # perms policy
            "protected_channels": [],    # mod/staff channels to exclude verified access
            "auto_unverified": True,     # auto-assign unverified on join (default ON)
            "auto_no_access": True,      # legacy alias

            # tickets & settings
            "mod_role_id": None,
            "ticket_category_id": None,
            "log_channel_id": None,

            # reaction roles
            "reaction_roles": {},        # message_id -> {emoji_str: role_id}

            # J2C VC
            "j2c_channel_id": None,
            "spawned_vcs": {},           # child_voice_id -> owner_user_id
            "vc_owner_of": {},           # owner_user_id -> child_voice_id

            # warns
            "warns": {},                 # user_id -> [ {mod_id, reason, ts} ]

            # automod
            "automod": {
                "enabled": True,
                "bypass_mods": True,  # members w/ Manage Messages bypass
                "action": "delete_warn",
                "categories": {"racial": False, "homophobia": False},
                "patterns": {"racial": [], "homophobia": [], "custom": []}
            },

            # media system
            "media_role_id": None,
            "media_keyword": "snipez",

            # ping mute
            "ping_protect_role_id": None,
            "ping_mute_secs": 1800,

            # AFK system
            "afk": {}  # user_id(str) -> {reason, since, old_nick}
        }
    return data[gid]

def save_data():
    save_json(DATA_FILE, data)

def save_ip_tokens():
    save_json(IP_TOKENS_FILE, ip_tokens)

def reload_ip_db():
    global ip_db
    ip_db = load_json(IP_DB_FILE, {"entries": []})

# ========= UTILS =========

def fmt_dt(dt: Optional[datetime]) -> str:
    if not dt:
        return "N/A"
    return dt.strftime("%Y-%m-%d %H:%M:%S")

def uptime_str() -> str:
    sec = int(time.time() - start_time)
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d: parts.append(f"{d}d")
    if h: parts.append(f"{h}h")
    if m: parts.append(f"{m}m")
    parts.append(f"{s}s")
    return " ".join(parts)

def get_role(guild: discord.Guild, role_id: Optional[int]) -> Optional[discord.Role]:
    if not role_id:
        return None
    return guild.get_role(role_id)

def get_verified_role(guild: discord.Guild) -> Optional[discord.Role]:
    gdata = ensure_guild(guild)
    return get_role(guild, gdata.get("verified_role_id"))

def get_unverified_role(guild: discord.Guild) -> Optional[discord.Role]:
    gdata = ensure_guild(guild)
    return get_role(guild, gdata.get("unverified_role_id"))

def get_media_role(guild: discord.Guild) -> Optional[discord.Role]:
    gdata = ensure_guild(guild)
    return get_role(guild, gdata.get("media_role_id"))

async def get_or_create_verified_role(guild: discord.Guild) -> Optional[discord.Role]:
    role = get_verified_role(guild)
    if role:
        return role
    gdata = ensure_guild(guild)
    role = discord.utils.get(guild.roles, name="Verified")
    if role is None:
        try:
            role = await guild.create_role(name="Verified", mentionable=True, reason="Create Verified role for verification system")
        except discord.Forbidden:
            return None
    gdata["verified_role_id"] = role.id
    save_data()
    return role

def get_log_channel(guild: discord.Guild) -> Optional[discord.TextChannel]:
    gdata = ensure_guild(guild)
    ch = guild.get_channel(gdata.get("log_channel_id") or 0)
    return ch if isinstance(ch, discord.TextChannel) else None

async def log_action(guild: discord.Guild, content: str):
    ch = get_log_channel(guild)
    if ch:
        try:
            await ch.send(content)
        except discord.Forbidden:
            pass

async def apply_verified_access(member: discord.Member):
    guild = member.guild
    vrole = get_verified_role(guild)
    nrole = get_unverified_role(guild)
    tasks = []
    if vrole and vrole not in member.roles:
        tasks.append(member.add_roles(vrole, reason="Verified"))
    if nrole and nrole in member.roles:
        tasks.append(member.remove_roles(nrole, reason="Verified"))
    if tasks:
        try:
            await asyncio.gather(*tasks)
        except discord.Forbidden:
            pass

async def revoke_verified_access(member: discord.Member):
    guild = member.guild
    vrole = get_verified_role(guild)
    nrole = get_unverified_role(guild)
    tasks = []
    if vrole and vrole in member.roles:
        tasks.append(member.remove_roles(vrole, reason="Unverified"))
    if nrole and nrole not in member.roles:
        tasks.append(member.add_roles(nrole, reason="Unverified"))
    if tasks:
        try:
            await asyncio.gather(*tasks)
        except discord.Forbidden:
            pass

def is_text(ch: discord.abc.GuildChannel) -> bool:
    return isinstance(ch, discord.TextChannel) or isinstance(ch, discord.ForumChannel) or isinstance(ch, discord.Thread)

def is_voice(ch: discord.abc.GuildChannel) -> bool:
    return isinstance(ch, discord.VoiceChannel) or isinstance(ch, discord.StageChannel)

async def set_role_overwrites(ch: discord.abc.GuildChannel, role: discord.Role, view: Optional[bool], send: Optional[bool], connect: Optional[bool]):
    kwargs = {}
    if view is not None:
        kwargs["view_channel"] = view
    if is_text(ch) or isinstance(ch, discord.TextChannel) or isinstance(ch, discord.ForumChannel):
        if send is not None:
            kwargs["send_messages"] = send
    if is_voice(ch):
        if connect is not None:
            kwargs["connect"] = connect
    try:
        await ch.set_permissions(role, **kwargs)
    except discord.Forbidden:
        pass

async def apply_perms_on_guild(guild: discord.Guild) -> int:
    gdata = ensure_guild(guild)
    verify_ch_id = gdata.get("verify_channel_id")
    unv = get_unverified_role(guild)
    ver = get_verified_role(guild)
    protected = set(gdata.get("protected_channels") or [])
    if not verify_ch_id or not unv or not ver:
        return -1

    changed = 0
    for ch in guild.channels:
        if isinstance(ch, (discord.CategoryChannel, discord.TextChannel, discord.VoiceChannel, discord.StageChannel, discord.ForumChannel)):
            if ch.id == verify_ch_id:
                await set_role_overwrites(ch, unv, view=True, send=True, connect=True)
            else:
                await set_role_overwrites(ch, unv, view=False, send=False, connect=False)

            if ch.id in protected:
                try:
                    await ch.set_permissions(ver, overwrite=None)
                except discord.Forbidden:
                    pass
            else:
                await set_role_overwrites(ch, ver, view=True, send=True, connect=True)

            changed += 1
            await asyncio.sleep(0.15)
    return changed

def ago(ts: int) -> str:
    secs = max(0, int(time.time()) - ts)
    if secs < 60:
        return f"{secs}s"
    mins, s = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {s}s"
    hrs, m = divmod(mins, 60)
    if hrs < 24:
        return f"{hrs}h {m}m"
    days, h = divmod(hrs, 24)
    return f"{days}d {h}h"

# ---- Duration parsing for timeout

def parse_duration_to_seconds(s: str) -> Optional[int]:
    s = (s or "").strip().lower().replace(" ", "")
    if not s:
        return None
    if s.isdigit():
        return int(s) * 60
    if len(s) >= 2 and s[0] in "smh" and s[1:].isdigit():
        s = s[1:] + s[0]
    import re
    total = 0
    matched = False
    for m in re.finditer(r'(\d+)([smh])', s):
        val = int(m.group(1))
        unit = m.group(2)
        if unit == "s":
            total += val
        elif unit == "m":
            total += val * 60
        elif unit == "h":
            total += val * 3600
        matched = True
    return total if matched else None

def humanize_seconds(n: int) -> str:
    if n < 60:
        return f"{n} second{'s' if n != 1 else ''}"
    if n < 3600:
        m, s = divmod(n, 60)
        return f"{m} minute{'s' if m != 1 else ''}" if s == 0 else f"{m}m {s}s"
    h, rem = divmod(n, 3600)
    m, s = divmod(rem, 60)
    parts = [f"{h}h"]
    if m: parts.append(f"{m}m")
    if s: parts.append(f"{s}s")
    return " ".join(parts)

# ---- Automod helpers

def cat_alias_to_key(name: str) -> Optional[str]:
    n = name.lower()
    trans = str.maketrans({"0": "o", "4": "a", "1": "i", "3": "e", "5": "s", "7": "t", "@":"a", "$":"s"})
    n = n.translate(trans)
    if n in ("racial", "racist", "race"):
        return "racial"
    if n in ("homophobia", "homo", "homophobic", "homophobe"):
        return "homophobia"
    if n in ("custom", "misc", "other"):
        return "custom"
    return None

def normalize_text(s: str) -> str:
    s = s.lower()
    trans = str.maketrans({"0": "o", "4": "a", "1": "i", "3": "e", "5": "s", "7": "t", "@": "a", "$": "s", "!":"i"})
    s = s.translate(trans)
    return "".join(ch for ch in s if ch.isalnum())

def active_patterns_for(gdata: Dict[str, Any]) -> List[str]:
    am = gdata.get("automod", {})
    pats = []
    cats = am.get("categories", {})
    pmap = am.get("patterns", {})
    for key, enabled in cats.items():
        if enabled:
            for p in pmap.get(key, []):
                if isinstance(p, str) and p.strip():
                    pats.append(p.strip())
    for p in pmap.get("custom", []):
        if isinstance(p, str) and p.strip():
            pats.append(p.strip())
    return pats

def should_bypass(member: discord.Member, gdata: Dict[str, Any]) -> bool:
    am = gdata.get("automod", {})
    if not am.get("bypass_mods", True):
        return False
    perms = member.guild_permissions
    return perms.manage_messages or perms.administrator

def check_automod_trigger(message: discord.Message, gdata: Dict[str, Any]) -> Optional[str]:
    am = gdata.get("automod", {})
    if not am.get("enabled", True):
        return None
    if not any(am.get("categories", {}).values()) and not gdata.get("automod", {}).get("patterns", {}).get("custom"):
        return None
    content = message.content or ""
    if not content:
        return None
    norm = normalize_text(content)
    if not norm:
        return None
    for pat in active_patterns_for(gdata):
        np = normalize_text(pat)
        if not np:
            continue
        if np in norm:
            return pat
    return None

# ---- Media perms helpers

async def ensure_media_role(guild: discord.Guild) -> Optional[discord.Role]:
    gdata = ensure_guild(guild)
    role = get_media_role(guild)
    if role:
        return role
    role = discord.utils.get(guild.roles, name="Media")
    if role is None:
        try:
            role = await guild.create_role(
                name="Media",
                permissions=discord.Permissions(attach_files=True, embed_links=True),
                hoist=False,
                mentionable=False,
                reason="Create Media role"
            )
        except discord.Forbidden:
            role = None
    if role:
        gdata["media_role_id"] = role.id
        save_data()
    return role

async def enforce_media_role_flags(guild: discord.Guild):
    """
    Role-level enforcement:
    - @everyone: remove Attach Files + Embed Links
    - Verified: remove Attach Files + Embed Links
    - Media: grant Attach Files + Embed Links
    Note: role-level perms are additive; removing from @everyone makes Media the gatekeeper.
    """
    media = await ensure_media_role(guild)
    if media is None:
        return
    verified = get_verified_role(guild)
    everyone = guild.default_role

    try:
        base = discord.Permissions(everyone.permissions.value)
        base.update(attach_files=False, embed_links=False)
        await everyone.edit(permissions=base, reason="Media policy: remove media perms from @everyone")
    except discord.Forbidden:
        pass

    if verified:
        try:
            pv = discord.Permissions(verified.permissions.value)
            pv.update(attach_files=False, embed_links=False)
            await verified.edit(permissions=pv, reason="Media policy: remove media perms from Verified")
        except discord.Forbidden:
            pass

    try:
        pm = discord.Permissions(media.permissions.value)
        pm.update(attach_files=True, embed_links=True)
        await media.edit(permissions=pm, reason="Media policy: grant media perms to Media")
    except discord.Forbidden:
        pass

# ========= RUNTIME MEMORY (snipes) =========
snipes: Dict[int, Dict[str, Any]] = {}       # channel_id -> {"content":..., "author_id":..., "ts":..., "attachments":[...]}
editsnipes: Dict[int, Dict[str, Any]] = {}   # channel_id -> {"before":..., "after":..., "author_id":..., "ts":...}

# ========= COMMAND USAGE/EXAMPLE EMBEDS =========

COMMAND_EXAMPLES: Dict[str, str] = {
    "ban": f"{PREFIX}ban @user Advertising scam links",
    "unban": f"{PREFIX}unban 123456789012345678",
    "kick": f"{PREFIX}kick @user Being disruptive",
    "timeout": f"{PREFIX}timeout 30m @user Spamming",
    "untimeout": f"{PREFIX}untimeout @user Apologized",
    "warn": f"{PREFIX}warn @user Please follow the rules",
    "warnings": f"{PREFIX}warnings @user",
    "clearwarnings": f"{PREFIX}clearwarnings @user",
    "purge": f"{PREFIX}purge 50",
    "slowmode": f"{PREFIX}slowmode 10",
    "say": f"{PREFIX}say Hello everyone",
    "poll": f'{PREFIX}poll "Best color?" Blue|Red|Green',
    "setunverifiedrole": f"{PREFIX}setunverifiedrole @Unverified",
    "setverifiedrole": f"{PREFIX}setverifiedrole @Verified",
    "setverifychannel": f"{PREFIX}setverifychannel 123456789012345678",
    "emojiverify": f"{PREFIX}emojiverify 123456789012345678",
    "verifyip": f"{PREFIX}verifyip 123456789012345678 web",
    "checkip": f"{PREFIX}checkip @user",
    "reactrole": f"{PREFIX}reactrole add 123456789012345678 ✅ @Role",
    "createticket": f"{PREFIX}createticket 123456789012345678",
    "ticket": f"{PREFIX}ticket 123456789012345678",
    "setticketcategory": f"{PREFIX}setticketcategory 123456789012345678",
    "setlogchannel": f"{PREFIX}setlogchannel 123456789012345678",
    "pingmute": f"{PREFIX}pingmute @NoPing 30m",
    "setmediakeyword": f"{PREFIX}setmediakeyword snipez",
    "applymediaperms": f"{PREFIX}applymediaperms",
    "setuproles": f"{PREFIX}setuproles",
    "makeaj2c": f"{PREFIX}makeaj2c",
    "vcname": f"{PREFIX}vcname My Hangout",
    "vclimit": f"{PREFIX}vclimit 10",
    "vckick": f"{PREFIX}vckick @user",
    "vcpermit": f"{PREFIX}vcpermit @user",
    "vcdeny": f"{PREFIX}vcdeny @user",
    "automod": f"{PREFIX}automod racial on",
    "amadd": f"{PREFIX}amadd custom somebadword",
    "amrm": f"{PREFIX}amrm custom somebadword",
    "amlist": f"{PREFIX}amlist custom",
    "setmodrole": f"{PREFIX}setmodrole @Moderator",
    "roleinfo": f"{PREFIX}roleinfo @Role",
    "r": f"{PREFIX}r @user @Role",
    "addrole": f"{PREFIX}addrole @user @Role",
    "removerole": f"{PREFIX}removerole @user @Role",
    "afk": f"{PREFIX}afk grabbing food",
    "zzz": f"{PREFIX}zzz out for lunch",
    "sleep": f"{PREFIX}sleep see y'all tomorrow",
}

def _auto_example(cmd: commands.Command) -> str:
    if not cmd:
        return ""
    if cmd.name in COMMAND_EXAMPLES:
        return COMMAND_EXAMPLES[cmd.name]
    parts = [f"{PREFIX}{cmd.qualified_name}"]
    for pname, p in cmd.clean_params.items():
        n = pname.lower()
        placeholder = None
        ann = p.annotation
        optional = p.default is not p.empty
        if "duration" in n:
            placeholder = "30m"
        elif "member" in n or ann is discord.Member:
            placeholder = "@user"
        elif "role" in n or ann is discord.Role:
            placeholder = "@Role"
        elif "channel" in n:
            placeholder = "#channel" if "id" not in n else "123456789012345678"
        elif "message_id" in n or "category_id" in n or "user_id" in n or ann is int:
            placeholder = "123456789012345678"
        elif "emoji" in n:
            placeholder = "✅"
        elif "reason" in n:
            placeholder = "your reason here"
        elif "text" in n or "message" in n or ann is str:
            placeholder = "your text here"
        else:
            placeholder = pname
        if optional:
            parts.append(f"[{placeholder}]")
        else:
            parts.append(placeholder)
    return " ".join(parts)

def build_usage_embed(ctx: commands.Context, err_title: str = "Missing or invalid arguments") -> discord.Embed:
    cmd = ctx.command
    usage = f"{PREFIX}{cmd.qualified_name} {cmd.signature}".strip() if cmd else "N/A"
    example = _auto_example(cmd)
    emb = discord.Embed(
        title=f"{cmd.qualified_name} — how to use it" if cmd else err_title,
        description=f"{err_title}",
        colour=discord.Colour.red()
    )
    emb.add_field(name="Syntax", value=f"`{usage}`", inline=False)
    if example:
        emb.add_field(name="Example", value=f"`{example}`", inline=False)
    if cmd and cmd.aliases:
        emb.add_field(name="Aliases", value=", ".join(f"`{PREFIX}{a}`" for a in cmd.aliases), inline=False)
    try:
        emb.set_author(name=str(ctx.author), icon_url=ctx.author.display_avatar.url)
    except Exception:
        pass
    if ctx.guild and ctx.guild.icon:
        try:
            emb.set_thumbnail(url=ctx.guild.icon.url)
        except Exception:
            pass
    emb.set_footer(text="Use .help for a full command list.")
    return emb

async def safe_dm(user: discord.User, embed: discord.Embed) -> bool:
    try:
        await user.send(embed=embed)
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False

def action_dm_embed(action: str, guild: discord.Guild, moderator: discord.Member, reason: str, duration_text: Optional[str] = None) -> discord.Embed:
    colors = {
        "warned": discord.Colour.orange(),
        "muted": discord.Colour.purple(),
        "kicked": discord.Colour.orange(),
        "banned": discord.Colour.red(),
    }
    color = colors.get(action.lower(), discord.Colour.blurple())
    title = f"You were {action} in {guild.name}"
    desc = f"Reason: {reason}"
    emb = discord.Embed(title=title, description=desc, colour=color, timestamp=datetime.now(timezone.utc))
    try:
        emb.set_author(name=str(moderator), icon_url=moderator.display_avatar.url)
    except Exception:
        emb.set_author(name=str(moderator))
    if duration_text:
        emb.add_field(name="Duration", value=duration_text, inline=True)
    try:
        if guild.icon:
            emb.set_thumbnail(url=guild.icon.url)
    except Exception:
        pass
    return emb

def mod_public_action_embed(title: str, target: discord.Member, reason: str, dm_ok: Optional[bool] = None, duration_text: Optional[str] = None, color: discord.Colour = discord.Colour.orange()) -> discord.Embed:
    desc = f"Target: {target.mention}\nReason: {reason}"
    if duration_text:
        desc += f"\nDuration: {duration_text}"
    if dm_ok is not None:
        desc += f"\nDM sent: {'✅' if dm_ok else '❌ (blocked/off)'}"
    emb = discord.Embed(title=title, description=desc, colour=color, timestamp=datetime.now(timezone.utc))
    try:
        emb.set_thumbnail(url=target.display_avatar.url)
    except Exception:
        pass
    return emb

# ========= AFK HELPERS =========

async def set_afk(member: discord.Member, reason: str):
    gdata = ensure_guild(member.guild)
    afk = gdata.setdefault("afk", {})
    uid = str(member.id)
    if uid in afk:
        return
    old_nick = None
    try:
        old_nick = member.nick
        new_name = member.display_name
        if not new_name.startswith("[AFK] "):
            await member.edit(nick=f"[AFK] {new_name[:28]}", reason="Set AFK")
    except discord.Forbidden:
        old_nick = None
    afk[uid] = {"reason": reason, "since": int(time.time()), "old_nick": old_nick}
    save_data()

async def clear_afk(member: discord.Member):
    gdata = ensure_guild(member.guild)
    afk = gdata.setdefault("afk", {})
    uid = str(member.id)
    info = afk.pop(uid, None)
    if info:
        try:
            if info.get("old_nick") is not None and member.guild.me.guild_permissions.manage_nicknames:
                await member.edit(nick=info["old_nick"], reason="Clear AFK")
            elif member.nick and member.nick.startswith("[AFK] "):
                await member.edit(nick=member.nick.replace("[AFK] ", "", 1), reason="Clear AFK")
        except discord.Forbidden:
            pass
        save_data()
    return info

# ========= EVENTS =========

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print("------")

@bot.event
async def on_member_join(member: discord.Member):
    gdata = ensure_guild(member.guild)
    auto = gdata.get("auto_unverified", True) or gdata.get("auto_no_access", True)
    role = get_unverified_role(member.guild)
    if auto and role:
        try:
            await member.add_roles(role, reason="Auto unverified on join")
        except discord.Forbidden:
            pass
        vrole = get_verified_role(member.guild)
        if vrole and vrole in member.roles:
            try:
                await member.remove_roles(vrole, reason="Reset to unverified on join")
            except discord.Forbidden:
                pass

@bot.event
async def on_presence_update(before: discord.Member, after: discord.Member):
    # Status recognition for "snipez" (or configured keyword)
    if after.bot or not after.guild:
        return
    gdata = ensure_guild(after.guild)
    keyword = (gdata.get("media_keyword") or "snipez").lower()
    if not keyword.strip():
        return
    has = False
    activities = getattr(after, "activities", []) or []
    for a in activities:
        try:
            text = ""
            if isinstance(a, discord.CustomActivity):
                text = (a.name or a.state or "") or ""
            else:
                text = (a.name or "") or ""
            if keyword in (text or "").lower():
                has = True
                break
        except Exception:
            continue

    media_role = await ensure_media_role(after.guild)
    if media_role is None:
        return
    if has:
        if media_role not in after.roles:
            try:
                await after.add_roles(media_role, reason=f"Status contains '{keyword}'")
            except discord.Forbidden:
                pass
    else:
        if media_role in after.roles:
            try:
                await after.remove_roles(media_role, reason=f"Status no longer contains '{keyword}'")
            except discord.Forbidden:
                pass

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    if not message.guild:
        return
    gdata = ensure_guild(message.guild)

    # Clear AFK if author was AFK
    afk_map = gdata.setdefault("afk", {})
    uid = str(message.author.id)
    if uid in afk_map and not message.content.strip().startswith(PREFIX):
        info = await clear_afk(message.author)
        if info:
            try:
                emb = discord.Embed(
                    description=f"Welcome back {message.author.mention}! AFK removed. You were AFK for {ago(info['since'])}.",
                    colour=discord.Colour.green()
                )
                await message.channel.send(embed=emb)
            except Exception:
                pass

    # Notify if pinging AFK user
    if message.mentions:
        notified = False
        for m in message.mentions:
            if m.bot:
                continue
            afk_info = afk_map.get(str(m.id))
            if afk_info and not notified:
                since_ts = afk_info.get("since", int(time.time()))
                rsn = afk_info.get("reason", "AFK")
                try:
                    emb = discord.Embed(
                        description=f"{m.mention} is AFK — {rsn}",
                        colour=discord.Colour.orange(),
                        timestamp=datetime.fromtimestamp(since_ts, tz=timezone.utc)
                    )
                    emb.set_footer(text="AFK since")
                    await message.reply(embed=emb, mention_author=False)
                except Exception:
                    pass
                notified = True

    # Ping-mute check (before automod)
    prot_role_id = gdata.get("ping_protect_role_id")
    mute_secs = int(gdata.get("ping_mute_secs") or 0)
    if prot_role_id and mute_secs > 0 and message.mentions:
        prot_role = message.guild.get_role(prot_role_id)
        if prot_role:
            for target in message.mentions:
                if isinstance(target, discord.Member) and prot_role in target.roles:
                    if not should_bypass(message.author, gdata):
                        try:
                            until = datetime.now(timezone.utc) + timedelta(seconds=mute_secs)
                            await message.author.timeout(until, reason=f"Ping-mute: pinged {target}")
                            await message.channel.send(f"{message.author.mention} who pinged {target.mention} has been muted for {humanize_seconds(mute_secs)}")
                            await log_action(message.guild, f"🔕 PingMute: {message.author} muted {humanize_seconds(mute_secs)} for pinging {target}")
                            # DM the muted user too
                            emb = action_dm_embed(
                                "muted",
                                message.guild,
                                message.guild.me,
                                f"Pinged a protected member: {target}",
                                humanize_seconds(mute_secs)
                            )
                            await safe_dm(message.author, emb)
                        except discord.Forbidden:
                            pass
                    break  # apply once per message

    # Automod (skip commands)
    if not message.content.strip().startswith(PREFIX) and not should_bypass(message.author, gdata):
        hit = check_automod_trigger(message, gdata)
        if hit:
            try:
                await message.delete()
            except discord.Forbidden:
                pass
            warn = await message.channel.send(f"AutoMod: {message.author.mention}, your message was removed. (matched: {hit})")
            await log_action(message.guild, f"🛡️ AutoMod removed a message by {message.author} in {message.channel.mention} (pattern: {hit})")
            try:
                await asyncio.sleep(5)
                await warn.delete()
            except discord.HTTPException:
                pass
            return

    # stats
    gdata["server_message_count"] = gdata.get("server_message_count", 0) + 1
    uid = str(message.author.id)
    gdata["message_counts"][uid] = gdata["message_counts"].get(uid, 0) + 1
    save_data()

    await bot.process_commands(message)

@bot.event
async def on_message_delete(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    snipes[message.channel.id] = {
        "content": message.content,
        "author_id": message.author.id,
        "ts": int(time.time()),
        "attachments": [a.url for a in message.attachments] if message.attachments else []
    }

@bot.event
async def on_message_edit(before: discord.Message, after: discord.Message):
    if not before.guild or before.author.bot:
        return
    editsnipes[before.channel.id] = {
        "before": before.content,
        "after": after.content,
        "author_id": before.author.id,
        "ts": int(time.time())
    }

@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    if bot.user and payload.user_id == bot.user.id:
        return
    if payload.guild_id is None:
        return
    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return
    gid = gkey(guild.id)
    gdata = data.get(gid) or {}
    emoji_str = str(payload.emoji)

    # Reaction Verify
    if int(payload.message_id) in gdata.get("verify_messages", []) and emoji_str == DEFAULT_VERIFY_EMOJI:
        member = guild.get_member(payload.user_id)
        if member:
            role = await get_or_create_verified_role(guild)
            if role:
                try:
                    await member.add_roles(role, reason="Reaction verify")
                except discord.Forbidden:
                    pass
                await apply_verified_access(member)
        return

    # Reaction Roles
    rr = gdata.get("reaction_roles", {}).get(str(payload.message_id))
    if rr and emoji_str in rr:
        member = guild.get_member(payload.user_id)
        role = guild.get_role(rr[emoji_str]) if member else None
        if member and role:
            try:
                await member.add_roles(role, reason="Reaction role")
            except discord.Forbidden:
                pass

@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    if payload.guild_id is None:
        return
    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return
    gid = gkey(guild.id)
    gdata = data.get(gid) or {}
    emoji_str = str(payload.emoji)

    # Reaction Verify remove
    if int(payload.message_id) in gdata.get("verify_messages", []) and emoji_str == DEFAULT_VERIFY_EMOJI:
        member = guild.get_member(payload.user_id)
        role_id = gdata.get("verified_role_id")
        role = guild.get_role(role_id) if role_id else None
        if member and role:
            try:
                await member.remove_roles(role, reason="Reaction unverify")
            except discord.Forbidden:
                pass
            await revoke_verified_access(member)
        return

    # Reaction Roles remove
    rr = gdata.get("reaction_roles", {}).get(str(payload.message_id))
    if rr and emoji_str in rr:
        member = guild.get_member(payload.user_id)
        role = guild.get_role(rr[emoji_str]) if member else None
        if member and role:
            try:
                await member.remove_roles(role, reason="Reaction role remove")
            except discord.Forbidden:
                pass

@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if not member.guild:
        return
    gdata = ensure_guild(member.guild)
    j2c_id = gdata.get("j2c_channel_id")
    spawned_vcs = gdata.get("spawned_vcs", {})
    vc_owner_of = gdata.get("vc_owner_of", {})

    if after.channel and j2c_id and after.channel.id == j2c_id:
        category = after.channel.category
        name = f"{member.display_name}'s VC"
        overwrites = {
            member.guild.default_role: discord.PermissionOverwrite(connect=True, view_channel=True),
            member: discord.PermissionOverwrite(manage_channels=True, connect=True, speak=True, mute_members=True, move_members=True),
            member.guild.me: discord.PermissionOverwrite(connect=True, manage_channels=True, view_channel=True)
        }
        new_vc = await member.guild.create_voice_channel(name=name, category=category, overwrites=overwrites, reason="Join to Create VC")
        try:
            await member.move_to(new_vc)
        except discord.HTTPException:
            pass
        spawned_vcs[str(new_vc.id)] = member.id
        vc_owner_of[str(member.id)] = new_vc.id
        gdata["spawned_vcs"] = spawned_vcs
        gdata["vc_owner_of"] = vc_owner_of
        save_data()

    if before.channel and str(before.channel.id) in spawned_vcs:
        ch = before.channel
        if len(ch.members) == 0:
            owner_id = spawned_vcs.get(str(ch.id))
            try:
                await ch.delete(reason="Auto-delete empty J2C VC")
            except discord.HTTPException:
                pass
            spawned_vcs.pop(str(ch.id), None)
            if owner_id and str(owner_id) in vc_owner_of and vc_owner_of[str(owner_id)] == ch.id:
                vc_owner_of.pop(str(owner_id), None)
            gdata["spawned_vcs"] = spawned_vcs
            gdata["vc_owner_of"] = vc_owner_of
            save_data()

# ========= VIEWS (Buttons) =========

class TicketCreateView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, timeout: Optional[float]=None):
        super().__init__(timeout=timeout)
        self.bot = bot
        self.guild_id = guild_id

    @discord.ui.button(label="Create Ticket", style=discord.ButtonStyle.green, emoji="🎫")
    async def create_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = self.bot.get_guild(self.guild_id)
        if not guild:
            return await interaction.response.send_message("Guild not found.", ephemeral=True)
        gdata = ensure_guild(guild)

        mod_role_id = gdata.get("mod_role_id")
        mod_role = guild.get_role(mod_role_id) if mod_role_id else None
        if not mod_role:
            return await interaction.response.send_message("No mod role set. Admins: use .setmodrole @role", ephemeral=True)

        cat_id = gdata.get("ticket_category_id")
        category = guild.get_channel(cat_id) if cat_id else None
        if not isinstance(category, discord.CategoryChannel):
            category = None

        uname = interaction.user.display_name.lower().replace(" ", "-")
        base_name = f"ticket-{uname}"
        name = base_name
        suffix = 1
        while discord.utils.get(guild.channels, name=name):
            suffix += 1
            name = f"{base_name}-{suffix}"

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(read_messages=False),
            interaction.user: discord.PermissionOverwrite(read_messages=True, send_messages=True, attach_files=True, embed_links=True),
            mod_role: discord.PermissionOverwrite(read_messages=True, send_messages=True, manage_messages=True)
        }
        ch = await guild.create_text_channel(name=name, category=category, overwrites=overwrites, reason="New ticket")

        close_view = TicketCloseView(ch.id)
        await ch.send(f"{interaction.user.mention} Ticket created. A moderator will assist you shortly.", view=close_view)
        await interaction.response.send_message(f"Ticket created: {ch.mention}", ephemeral=True)

class TicketCloseView(discord.ui.View):
    def __init__(self, channel_id: int, timeout: Optional[float]=None):
        super().__init__(timeout=timeout)
        self.channel_id = channel_id

    @discord.ui.button(label="Close", style=discord.ButtonStyle.red, emoji="🔒")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild:
            return
        ch = interaction.guild.get_channel(self.channel_id)
        if not ch:
            return await interaction.response.send_message("Channel not found.", ephemeral=True)
        await interaction.response.send_message("Closing ticket in 3 seconds...", ephemeral=True)
        await asyncio.sleep(3)
        try:
            await ch.delete(reason=f"Ticket closed by {interaction.user}")
        except discord.Forbidden:
            await interaction.followup.send("I don't have permission to delete this channel.", ephemeral=True)

class VerifyRoleView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, mode: str = "role", timeout: Optional[float]=None):
        super().__init__(timeout=timeout)
        self.bot = bot
        self.guild_id = guild_id
        self.mode = mode  # "role" or "web"

    @discord.ui.button(label="Verify", style=discord.ButtonStyle.blurple, emoji="✅")
    async def verify_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = self.bot.get_guild(self.guild_id)
        if not guild:
            return await interaction.response.send_message("Guild not found.", ephemeral=True)

        if self.mode == "web":
            if not WEB_VERIFY_URL:
                return await interaction.response.send_message("IP verify is not configured. Ask an admin to set WEB_VERIFY_URL.", ephemeral=True)
            token = secrets.token_urlsafe(16)
            ip_tokens["tokens"][token] = {"user_id": interaction.user.id, "guild_id": guild.id, "created_at": int(time.time())}
            save_ip_tokens()
            link = f"{WEB_VERIFY_URL.rstrip('/')}/verify?token={token}&u={interaction.user.id}&g={guild.id}"
            desc = "Click the link to verify. This uses a website you control to record a salted hash of your IP for duplicate-account checks."
            await interaction.response.send_message(f"{desc}\nLink: {link}\nThis link expires in 10 minutes.", ephemeral=True)
        else:
            role = await get_or_create_verified_role(guild)
            if not role:
                return await interaction.response.send_message("Couldn't create or find the Verified role.", ephemeral=True)
            try:
                await interaction.user.add_roles(role, reason="Button verify (no IP)")
            except discord.Forbidden:
                return await interaction.response.send_message("I don't have permission to give you the role.", ephemeral=True)
            await apply_verified_access(interaction.user)
            await interaction.response.send_message("You are now verified.", ephemeral=True)

# ========= COMMANDS =========

@bot.command(name="help")
async def help_cmd(ctx: commands.Context):
    lines = [
        "Commands:",
        "- Core: .help, .ping, .uptime, .botstats, .serverinfo, .userinfo [@user], .avatar [@user], .invite",
        "- Messages: .totalmsg [@user], .totalservermsg, .purge <n>, .slowmode <secs>, .lock, .unlock, .say <msg>, .poll \"Q\" opt1|opt2",
        "- Mod: .ban @u [r], .unban <id>, .kick @u [r], .timeout <dur> @u [r], .untimeout @u, .warn @u [r], .warnings [@u], .clearwarnings @u",
        "- Verify: .emojiverify <message_id>, .verifyip <channel_id> [role|web], .checkip [@user]",
        "- Access: .setunverifiedrole @role, .setverifiedrole @role, .setverifychannel <channel_id>, .applyperms, .protectchannel add|remove <channel_id>, .listprotected",
        "- Roles: .setuproles",
        "- Media: .setmediarole @role, .setmediakeyword <word>, .applymediaperms, .m caption \"text\" (reply to an image)",
        "- PingMute: .pingmute @role <dur> | .pingmute off",
        "- J2C VC: .makeaj2c, .vclock, .vcunlock, .vcname <name>, .vclimit <n>, .vckick @user, .vcpermit @user, .vcdeny @user",
        "- Reaction Roles: .reactrole add <message_id> <emoji> @role | remove <message_id> <emoji> | list <message_id>",
        "- Fun: .coinflip, .roll [NdM], .8ball [question]",
        "- Snipe: .snipe (alias .s), .cs",
        "- Utility: .r @user @role (give role)",
        "- Tickets: .ticket <channel> | .createticket <channel_id>, .setmodrole @role, .setticketcategory <category_id>",
        "- AFK: .afk <reason>, .zzz <reason>, .sleep <reason>",
        "Tip: set 'snipez' in your custom status to auto-get the Media role.",
    ]
    await ctx.reply("\n".join(lines))

@bot.command()
async def ping(ctx: commands.Context):
    await ctx.reply(f"Pong! {round(bot.latency * 1000)}ms")

@bot.command()
async def uptime(ctx: commands.Context):
    await ctx.reply(f"Uptime: {uptime_str()}")

@bot.command()
async def botstats(ctx: commands.Context):
    guilds = len(bot.guilds)
    users = sum(g.member_count or 0 for g in bot.guilds)
    await ctx.reply(f"Guilds: {guilds} | Users: {users} | Uptime: {uptime_str()}")

# ---- message stats
@bot.command()
async def totalmsg(ctx: commands.Context, member: Optional[discord.Member] = None):
    member = member or ctx.author
    gdata = ensure_guild(ctx.guild)
    count = gdata["message_counts"].get(str(member.id), 0)
    await ctx.reply(f"{member.display_name} has {count} tracked messages.")

@bot.command()
async def totalservermsg(ctx: commands.Context):
    gdata = ensure_guild(ctx.guild)
    await ctx.reply(f"Server message count (since bot started tracking): {gdata.get('server_message_count', 0)}")

# ---- Access control system (unverified/verified)
async def _configure_unverified_role(ctx: commands.Context, role: discord.Role):
    gdata = ensure_guild(ctx.guild)
    gdata["unverified_role_id"] = role.id
    gdata["auto_unverified"] = True
    gdata["auto_no_access"] = True
    save_data()
    msg = [f"Unverified role set to {role.mention}. Auto-assign on join: ON."]
    if gdata.get("verify_channel_id") and gdata.get("verified_role_id"):
        await ctx.reply("Applying permission policy across channels... This may take a bit.")
        count = await apply_perms_on_guild(ctx.guild)
        if count >= 0:
            msg.append(f"Applied to {count} channels.")
    await ctx.reply(" ".join(msg))

async def _configure_verified_role(ctx: commands.Context, role: discord.Role):
    gdata = ensure_guild(ctx.guild)
    gdata["verified_role_id"] = role.id
    save_data()
    msg = [f"Verified role set to {role.mention}."]
    if gdata.get("verify_channel_id") and gdata.get("unverified_role_id"):
        await ctx.reply("Applying permission policy across channels... This may take a bit.")
        count = await apply_perms_on_guild(ctx.guild)
        if count >= 0:
            msg.append(f"Applied to {count} channels.")
    await ctx.reply(" ".join(msg))

@bot.command()
@commands.has_permissions(manage_roles=True)
async def setunverifiedrole(ctx: commands.Context, role: discord.Role):
    await _configure_unverified_role(ctx, role)

@bot.command()
@commands.has_permissions(manage_roles=True)
async def setverifiedrole(ctx: commands.Context, role: discord.Role):
    await _configure_verified_role(ctx, role)

# Aliases for compatibility
@bot.command()
@commands.has_permissions(manage_roles=True)
async def setnoaccessrole(ctx: commands.Context, role: discord.Role):
    await _configure_unverified_role(ctx, role)

@bot.command()
@commands.has_permissions(manage_roles=True)
async def setverifiedpermsrole(ctx: commands.Context, role: discord.Role):
    await _configure_verified_role(ctx, role)

@bot.command()
@commands.has_permissions(manage_channels=True)
async def setverifychannel(ctx: commands.Context, channel_id: int):
    ch = ctx.guild.get_channel(channel_id)
    if not isinstance(ch, (discord.TextChannel, discord.ForumChannel)):
        return await ctx.reply("Invalid channel id.")
    gdata = ensure_guild(ctx.guild)
    gdata["verify_channel_id"] = ch.id
    save_data()
    await ctx.reply(f"Verify channel set to {ch.mention}")
    if gdata.get("unverified_role_id") and gdata.get("verified_role_id"):
        await ctx.reply("Applying permission policy across channels... This may take a bit.")
        count = await apply_perms_on_guild(ctx.guild)
        if count >= 0:
            await ctx.reply(f"Applied to {count} channels.")

@bot.command()
@commands.has_permissions(manage_guild=True, manage_channels=True)
async def applyperms(ctx: commands.Context):
    count = await apply_perms_on_guild(ctx.guild)
    if count == -1:
        return await ctx.reply("Need .setunverifiedrole, .setverifiedrole and .setverifychannel configured first.")
    await ctx.reply(f"Applied permission policy to {count} channels.")

# ---- Media commands

@bot.command()
@commands.has_permissions(manage_roles=True)
async def setmediarole(ctx: commands.Context, role: discord.Role):
    gdata = ensure_guild(ctx.guild)
    gdata["media_role_id"] = role.id
    save_data()
    await ctx.reply(f"Media role set to {role.mention}. Enforcing media permissions...")
    await enforce_media_role_flags(ctx.guild)
    await ctx.reply("Media permissions enforced (Attach Files + Embed Links only for Media).")

@bot.command()
@commands.has_permissions(manage_guild=True)
async def setmediakeyword(ctx: commands.Context, *, word: str):
    gdata = ensure_guild(ctx.guild)
    gdata["media_keyword"] = word.strip() or "snipez"
    save_data()
    await ctx.reply(f"Media status keyword set to: {gdata['media_keyword']}")

@bot.command()
@commands.has_permissions(manage_roles=True)
async def applymediaperms(ctx: commands.Context):
    await enforce_media_role_flags(ctx.guild)
    await ctx.reply("Applied media role permissions to roles (@everyone off, Verified off, Media on).")

@bot.command(name="m")
async def media_cmd(ctx: commands.Context, sub: Optional[str] = None, *, text: Optional[str] = None):
    # Require Media role
    gdata = ensure_guild(ctx.guild)
    mrole = await ensure_media_role(ctx.guild)
    if not mrole:
        return await ctx.reply("Media role isn't set up.")
    if mrole not in ctx.author.roles and not ctx.author.guild_permissions.manage_messages:
        return await ctx.reply(f"You need the {mrole.mention} role (set your status to include '{gdata.get('media_keyword') or 'snipez'}').")

    if sub is None or sub.lower() != "caption":
        return await ctx.reply('Usage: reply to an image then do: .m caption "your caption"')

    if not ctx.message.reference or not ctx.message.reference.resolved:
        return await ctx.reply("Reply to a message that has an image/attachment.")

    try:
        ref_msg = ctx.message.reference.resolved
    except Exception:
        return await ctx.reply("I couldn't fetch the referenced message.")

    files = []
    images = []
    # attachments
    for a in getattr(ref_msg, "attachments", []):
        if a.content_type and a.content_type.startswith("image/"):
            images.append(a)
        elif a.filename.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
            images.append(a)
        if len(images) >= 4:
            break

    if images:
        for a in images:
            try:
                f = await a.to_file()
                files.append(f)
            except Exception:
                pass
        if not files:
            return await ctx.reply("Couldn't download the image from the replied message.")
        try:
            await ctx.message.delete()
        except Exception:
            pass
        await ctx.channel.send(content=text or "", files=files)
        return

    # fallback: embed image url
    img_url = None
    for e in getattr(ref_msg, "embeds", []):
        if e.image and e.image.url:
            img_url = e.image.url
            break
        if e.thumbnail and e.thumbnail.url:
            img_url = e.thumbnail.url
            break
    if img_url:
        try:
            await ctx.message.delete()
        except Exception:
            pass
        emb = discord.Embed(description=text or "", colour=discord.Colour.blurple())
        emb.set_image(url=img_url)
        await ctx.channel.send(embed=emb)
        return

    await ctx.reply("No image found on the replied message.")

# ---- Ping-mute

@bot.command()
@commands.has_permissions(moderate_members=True)
async def pingmute(ctx: commands.Context, role_or_toggle: str, duration: Optional[str] = None):
    gdata = ensure_guild(ctx.guild)
    if role_or_toggle.lower() == "off":
        gdata["ping_protect_role_id"] = None
        gdata["ping_mute_secs"] = 0
        save_data()
        return await ctx.reply("Ping-mute disabled.")
    # else expect a role mention/object and duration
    role = None
    if ctx.message.role_mentions:
        role = ctx.message.role_mentions[0]
    elif isinstance(role_or_toggle, str):
        try:
            rid = int(role_or_toggle)
            role = ctx.guild.get_role(rid)
        except Exception:
            pass
    if not role or duration is None:
        return await ctx.reply("Usage: .pingmute @role <duration>  (e.g., .pingmute @NoPing 30m)")
    secs = parse_duration_to_seconds(duration)
    if not secs or secs <= 0:
        return await ctx.reply("Invalid duration. Examples: 30m, 2h, s10")
    gdata["ping_protect_role_id"] = role.id
    gdata["ping_mute_secs"] = secs
    save_data()
    await ctx.reply(f"Pinging members with {role.mention} will auto-timeout the pinger for {humanize_seconds(secs)}.")

# ---- Roles setup

async def ensure_role(guild: discord.Guild, name: str,
                      permissions: Optional[discord.Permissions] = None,
                      colour: Optional[discord.Colour] = None,
                      hoist: Optional[bool] = None,
                      mentionable: Optional[bool] = None,
                      reason: Optional[str] = None) -> discord.Role:
    role = next((r for r in guild.roles if r.name.lower() == name.lower()), None)
    try:
        if role is None:
            role = await guild.create_role(
                name=name,
                permissions=permissions or discord.Permissions.none(),
                colour=colour or discord.Colour.default(),
                hoist=bool(hoist),
                mentionable=bool(mentionable),
                reason=reason or "Setup roles"
            )
            await asyncio.sleep(0.2)
        else:
            edits = {}
            if hoist is not None and role.hoist != hoist:
                edits["hoist"] = hoist
            if mentionable is not None and role.mentionable != mentionable:
                edits["mentionable"] = mentionable
            if edits:
                await role.edit(**edits, reason=(reason or "Setup roles: adjust"))
                await asyncio.sleep(0.15)
    except discord.Forbidden:
        pass
    return role

@bot.command()
@commands.has_permissions(manage_roles=True, manage_guild=True)
async def setuproles(ctx: commands.Context):
    guild = ctx.guild
    me = guild.me
    top_pos = me.top_role.position

    owner_perms = discord.Permissions(administrator=True)
    admin_perms = discord.Permissions(manage_guild=True, manage_roles=True, manage_channels=True, ban_members=True, kick_members=True, moderate_members=True, manage_messages=True, view_audit_log=True)
    mod_perms = discord.Permissions(manage_messages=True, kick_members=True, moderate_members=True, move_members=True)

    owner_r = await ensure_role(guild, "Owner", permissions=owner_perms, colour=discord.Colour.gold(), hoist=True, mentionable=False)
    admin_r = await ensure_role(guild, "Admin", permissions=admin_perms, colour=discord.Colour.blue(), hoist=True, mentionable=False)
    mod_r   = await ensure_role(guild, "Moderator", permissions=mod_perms, colour=discord.Colour.green(), hoist=True, mentionable=False)
    ver_r   = await ensure_role(guild, "Verified", permissions=discord.Permissions.none(), colour=discord.Colour.from_rgb(46, 204, 113), hoist=True, mentionable=False)
    unv_r   = await ensure_role(guild, "Unverified", permissions=discord.Permissions.none(), colour=discord.Colour.light_grey(), hoist=True, mentionable=False)
    media_r = await ensure_media_role(guild)

    gdata = ensure_guild(guild)
    gdata["verified_role_id"] = ver_r.id
    gdata["unverified_role_id"] = unv_r.id
    if media_r:
        gdata["media_role_id"] = media_r.id
    save_data()

    level_roles: List[discord.Role] = []
    for i in range(1, 51):
        name = f"Level {i}"
        role = next((r for r in guild.roles if r.name.lower() == name.lower()), None)
        if role is None:
            role = await ensure_role(guild, name, permissions=discord.Permissions.none(), colour=None, hoist=False, mentionable=False)
        else:
            if role.hoist:
                try:
                    await role.edit(hoist=False, reason="Setup roles: keep level roles non-hoisted")
                    await asyncio.sleep(0.1)
                except discord.Forbidden:
                    pass
        level_roles.append(role)

    try:
        if guild.owner and owner_r not in guild.owner.roles:
            await guild.owner.add_roles(owner_r, reason="Setup roles: owner")
    except discord.Forbidden:
        pass

    order_roles = [owner_r, admin_r, mod_r, ver_r, unv_r] + (([media_r] if media_r else [])) + list(reversed(level_roles))
    base = max(1, top_pos - 1)
    mapping = {}
    for idx, role in enumerate(order_roles):
        if role:
            mapping[role] = max(1, base - idx)

    try:
        await guild.edit_role_positions(positions=mapping)
    except discord.Forbidden:
        await ctx.reply("I couldn't reorder roles (my top role must be above the roles I'm moving).")

    await enforce_media_role_flags(guild)

    await ctx.reply("Setup complete. Core roles ensured and media permissions enforced.")

# ---- VC, Verify, Reaction roles, Snipe, Automod, Mod, Fun, Utility

@bot.command()
@commands.has_permissions(manage_channels=True)
async def makeaj2c(ctx: commands.Context, *, name: str = "➕ Create VC"):
    gdata = ensure_guild(ctx.guild)
    if gdata.get("j2c_channel_id"):
        vc = ctx.guild.get_channel(gdata["j2c_channel_id"])
        if vc:
            return await ctx.reply(f"J2C already exists: {vc.mention}")
        else:
            gdata["j2c_channel_id"] = None

    category = ctx.channel.category
    vc = await ctx.guild.create_voice_channel(name=name, category=category, reason="Create Join-to-Create voice")
    gdata["j2c_channel_id"] = vc.id
    save_data()
    await ctx.reply(f"Created Join-to-Create VC: {vc.mention}. Joining it will spawn a personal VC.")

@bot.command()
async def vclock(ctx: commands.Context):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.reply("You must be in a voice channel.")
    ch: discord.VoiceChannel = ctx.author.voice.channel
    gdata = ensure_guild(ctx.guild)
    spawned_vcs = gdata.get("spawned_vcs", {})
    owner_id = spawned_vcs.get(str(ch.id))
    if owner_id != ctx.author.id and not ctx.author.guild_permissions.manage_channels:
        return await ctx.reply("You must be the owner of this VC or have Manage Channels.")
    await ch.set_permissions(ctx.guild.default_role, connect=False)
    await ctx.reply(f"Locked {ch.name}. Others cannot connect.")

@bot.command()
async def vcunlock(ctx: commands.Context):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.reply("You must be in a voice channel.")
    ch: discord.VoiceChannel = ctx.author.voice.channel
    gdata = ensure_guild(ctx.guild)
    spawned_vcs = gdata.get("spawned_vcs", {})
    owner_id = spawned_vcs.get(str(ch.id))
    if owner_id != ctx.author.id and not ctx.author.guild_permissions.manage_channels:
        return await ctx.reply("You must be the owner of this VC or have Manage Channels.")
    await ch.set_permissions(ctx.guild.default_role, connect=True)
    await ctx.reply(f"Unlocked {ch.name}. Everyone can connect now.")

@bot.command()
async def vcname(ctx: commands.Context, *, name: str):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.reply("You must be in your personal VC.")
    ch: discord.VoiceChannel = ctx.author.voice.channel
    gdata = ensure_guild(ctx.guild)
    spawned_vcs = gdata.get("spawned_vcs", {})
    if spawned_vcs.get(str(ch.id)) != ctx.author.id:
        return await ctx.reply("You can only rename your own J2C VC.")
    await ch.edit(name=name, reason=f"VC rename by {ctx.author}")
    await ctx.reply(f"Renamed VC to {name}")

@bot.command()
async def vclimit(ctx: commands.Context, limit: int):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.reply("You must be in your personal VC.")
    if limit < 0 or limit > 99:
        return await ctx.reply("Limit must be between 0-99.")
    ch: discord.VoiceChannel = ctx.author.voice.channel
    gdata = ensure_guild(ctx.guild)
    spawned_vcs = gdata.get("spawned_vcs", {})
    if spawned_vcs.get(str(ch.id)) != ctx.author.id:
        return await ctx.reply("You can only set limit for your own J2C VC.")
    await ch.edit(user_limit=limit, reason=f"VC limit by {ctx.author}")
    await ctx.reply(f"User limit set to {limit}")

@bot.command()
async def vckick(ctx: commands.Context, member: discord.Member):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.reply("You must be in a voice channel.")
    ch: discord.VoiceChannel = ctx.author.voice.channel
    if not member.voice or member.voice.channel != ch:
        return await ctx.reply("That user is not in your current VC.")
    gdata = ensure_guild(ctx.guild)
    spawned_vcs = gdata.get("spawned_vcs", {})
    owner_id = spawned_vcs.get(str(ch.id))
    if owner_id != ctx.author.id and not ctx.author.guild_permissions.move_members:
        return await ctx.reply("You must be the VC owner or have Move Members.")
    try:
        await member.move_to(None, reason=f"VC kick by {ctx.author}")
        await ctx.reply(f"Removed {member.display_name} from {ch.name}")
    except discord.Forbidden:
        await ctx.reply("I don't have permission to move that user.")

@bot.command()
async def vcpermit(ctx: commands.Context, member: discord.Member):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.reply("Join a VC first.")
    ch: discord.VoiceChannel = ctx.author.voice.channel
    await ch.set_permissions(member, connect=True, view_channel=True)
    await ctx.reply(f"Permitted {member.display_name} to join {ch.name}")

@bot.command()
async def vcdeny(ctx: commands.Context, member: discord.Member):
    if not ctx.author.voice or not ctx.author.voice.channel:
        return await ctx.reply("Join a VC first.")
    ch: discord.VoiceChannel = ctx.author.voice.channel
    await ch.set_permissions(member, connect=False)
    await ctx.reply(f"Denied {member.display_name} from {ch.name}")

# ---- Reaction verify
@bot.command()
@commands.has_permissions(manage_roles=True)
async def emojiverify(ctx: commands.Context, message_id: int):
    try:
        msg = await ctx.channel.fetch_message(message_id)
    except discord.NotFound:
        return await ctx.reply("Message not found in this channel. Run the command in the same channel as the message.")
    await msg.add_reaction(DEFAULT_VERIFY_EMOJI)
    gdata = ensure_guild(ctx.guild)
    if message_id not in gdata["verify_messages"]:
        gdata["verify_messages"].append(message_id)
    await get_or_create_verified_role(ctx.guild)
    save_data()
    await ctx.reply(f"Reaction verify enabled on message {message_id} with {DEFAULT_VERIFY_EMOJI}")

# ---- Ticket
@bot.command()
@commands.has_permissions(manage_channels=True)
async def createticket(ctx: commands.Context, channel: discord.TextChannel):
    view = TicketCreateView(bot, ctx.guild.id)
    await channel.send("Press the button to create a ticket.", view=view)
    await ctx.reply(f"Ticket button sent in {channel.mention}")

@bot.command(name="ticket")
@commands.has_permissions(manage_channels=True)
async def ticket_cmd(ctx: commands.Context, channel: discord.TextChannel):
    view = TicketCreateView(bot, ctx.guild.id)
    emb = discord.Embed(
        title="Support Ticket",
        description="Press the button below to create a ticket.\nA moderator will assist you shortly.",
        colour=discord.Colour.green()
    )
    await channel.send(embed=emb, view=view)
    await ctx.reply(f"Ticket message sent in {channel.mention}")

# ---- Verify IP (or role)
@bot.command()
@commands.has_permissions(manage_roles=True)
async def verifyip(ctx: commands.Context, channel_id: int, mode: Optional[str] = None):
    ch = ctx.guild.get_channel(channel_id)
    if not isinstance(ch, discord.TextChannel):
        return await ctx.reply("Invalid channel id.")
    gdata = ensure_guild(ctx.guild)
    if not gdata.get("verify_channel_id"):
        gdata["verify_channel_id"] = ch.id
        save_data()

    mode = (mode or ("web" if WEB_VERIFY_URL else "role")).lower()
    if mode not in ("web", "role"):
        mode = "role"
    view = VerifyRoleView(bot, ctx.guild.id, mode=mode)
    msg = "Verify to gain access."
    if mode == "web":
        msg += "\nThis will open a link to verify. We store only a salted hash of your IP for duplicate checks."
    await ch.send(msg, view=view)
    await ctx.reply(f"Verify button sent to {ch.mention} (mode={mode})")

# ---- Check IP matches (needs web add-on)
@bot.command()
@commands.has_permissions(manage_guild=True)
async def checkip(ctx: commands.Context, member: Optional[discord.Member] = None):
    if not WEB_VERIFY_URL:
        return await ctx.reply("IP verification add-on not configured.")
    reload_ip_db()
    member = member or ctx.author
    gid = ctx.guild.id
    uid = member.id

    hashes = set()
    for e in ip_db.get("entries", []):
        if e.get("guild_id") == gid and e.get("user_id") == uid:
            hashes.add(e.get("hash"))
    if not hashes:
        return await ctx.reply("No IP verification record found for this user.")
    dup_users = set()
    for e in ip_db.get("entries", []):
        if e.get("guild_id") == gid and e.get("hash") in hashes and e.get("user_id") != uid:
            dup_users.add(e.get("user_id"))
    if dup_users:
        mentions = ", ".join(f"<@{i}>" for i in dup_users)
        await ctx.reply(f"User shares IP hash with: {mentions}")
    else:
        await ctx.reply("No other users share IP hash with this member.")

# ---- Reaction Roles
@bot.command()
@commands.has_permissions(manage_roles=True)
async def reactrole(ctx: commands.Context, subcommand: str, message_id: int, emoji: Optional[str] = None, role: Optional[discord.Role] = None):
    sub = subcommand.lower()
    gdata = ensure_guild(ctx.guild)
    mm = gdata.get("reaction_roles") or {}
    msg_map = mm.get(str(message_id), {})

    if sub == "add":
        if not emoji or not role:
            return await ctx.reply("Usage: .reactrole add <message_id> <emoji> @role")
        try:
            msg = await ctx.channel.fetch_message(message_id)
            await msg.add_reaction(emoji)
        except Exception:
            pass
        msg_map[str(emoji)] = role.id
        mm[str(message_id)] = msg_map
        gdata["reaction_roles"] = mm
        save_data()
        return await ctx.reply(f"Reaction role added: {emoji} -> {role.mention} on message {message_id}")

    if sub == "remove":
        if not emoji:
            return await ctx.reply("Usage: .reactrole remove <message_id> <emoji>")
        if str(emoji) in msg_map:
            msg_map.pop(str(emoji))
            if msg_map:
                mm[str(message_id)] = msg_map
            else:
                mm.pop(str(message_id), None)
            gdata["reaction_roles"] = mm
            save_data()
            return await ctx.reply(f"Removed reaction role for {emoji} on message {message_id}")
        else:
            return await ctx.reply("No such emoji mapping on that message.")

    if sub == "list":
        if not msg_map:
            return await ctx.reply("No reaction roles mapped for that message.")
        pairs = [f"{e} -> <@&{rid}>" for e, rid in msg_map.items()]
        return await ctx.reply("Reaction roles:\n" + "\n".join(pairs))

    await ctx.reply("Subcommands: add | remove | list")

# ---- Snipe (nice embed)

@bot.command(name="snipe", aliases=["s"])
async def snipe_cmd(ctx: commands.Context):
    s = snipes.get(ctx.channel.id)
    if not s:
        return await ctx.reply("Nothing to snipe.")
    author = ctx.guild.get_member(s["author_id"]) or await bot.fetch_user(s["author_id"])
    content = s.get("content") or "*[no content]*"
    atts = s.get("attachments") or []
    desc = content
    if len(desc) > 2000:
        desc = desc[:2000] + "..."
    emb = discord.Embed(description=desc, colour=discord.Colour.orange(),
                        timestamp=datetime.fromtimestamp(s["ts"], tz=timezone.utc))
    try:
        icon_url = author.display_avatar.url if hasattr(author, "display_avatar") else None
    except Exception:
        icon_url = None
    emb.set_author(name=f"{getattr(author, 'display_name', author)}", icon_url=icon_url)
    emb.set_footer(text=f"Deleted {ago(s['ts'])} ago • #{ctx.channel.name}")
    if atts:
        img_ext = (".png", ".jpg", ".jpeg", ".gif", ".webp")
        if any(atts[0].lower().endswith(ext) for ext in img_ext):
            emb.set_image(url=atts[0])
        links = "\n".join(f"[Attachment {i+1}]({url})" for i, url in enumerate(atts[:5]))
        emb.add_field(name="Attachments", value=links, inline=False)
    await ctx.reply(embed=emb)

@bot.command(name="cs")
@commands.has_permissions(manage_messages=True)
async def clear_snipe(ctx: commands.Context):
    snipes.pop(ctx.channel.id, None)
    editsnipes.pop(ctx.channel.id, None)
    await ctx.reply("Snipe cleared for this channel.")

# ---- Automod commands

@bot.command()
@commands.has_permissions(manage_guild=True)
async def automod(ctx: commands.Context, category: Optional[str] = None, toggle: Optional[str] = None):
    gdata = ensure_guild(ctx.guild)
    am = gdata["automod"]

    if not category:
        return await ctx.reply("Usage: .automod <category> [on|off] | categories: racial, homophobia | see also: .amstatus, .amadd, .amrm, .amlist")

    if category.lower() in ("on", "off"):
        am["enabled"] = (category.lower() == "on")
        save_data()
        return await ctx.reply(f"Automod is now {'ON' if am['enabled'] else 'OFF'}")

    key = cat_alias_to_key(category)
    if not key:
        return await ctx.reply("Unknown category. Use: racial, homophobia, custom")

    if toggle is None:
        current = am["categories"].get(key, False)
        am["categories"][key] = not current
        save_data()
        return await ctx.reply(f"Automod {key}: {'ON' if am['categories'][key] else 'OFF'}")

    t = toggle.lower() in ("on", "true", "yes", "1", "enable", "enabled")
    am["categories"][key] = t
    save_data()
    await ctx.reply(f"Automod {key}: {'ON' if t else 'OFF'}")

@bot.command()
@commands.has_permissions(manage_guild=True)
async def amstatus(ctx: commands.Context):
    gdata = ensure_guild(ctx.guild)
    am = gdata["automod"]
    cats = am.get("categories", {})
    lines = [
        f"Automod: {'ON' if am.get('enabled', True) else 'OFF'} (action: {am.get('action', 'delete_warn')})",
        f"Bypass mods: {'ON' if am.get('bypass_mods', True) else 'OFF'}",
        "Categories:"
    ]
    for k in ("racial", "homophobia"):
        lines.append(f"- {k}: {'ON' if cats.get(k, False) else 'OFF'} | {len(am.get('patterns', {}).get(k, []))} terms")
    lines.append(f"- custom: {len(am.get('patterns', {}).get('custom', []))} terms")
    await ctx.reply("\n".join(lines))

@bot.command()
@commands.has_permissions(manage_guild=True)
async def amadd(ctx: commands.Context, category: str, *, pattern: str):
    gdata = ensure_guild(ctx.guild)
    key = cat_alias_to_key(category)
    if not key:
        return await ctx.reply("Unknown category. Use: racial, homophobia, custom")
    am = gdata["automod"]
    lst = am["patterns"].setdefault(key, [])
    if pattern in lst:
        return await ctx.reply("That pattern is already in the list.")
    lst.append(pattern)
    save_data()
    await ctx.reply(f"Added pattern to {key}. Total now: {len(lst)}")

@bot.command()
@commands.has_permissions(manage_guild=True)
async def amrm(ctx: commands.Context, category: str, *, pattern: str):
    gdata = ensure_guild(ctx.guild)
    key = cat_alias_to_key(category)
    if not key:
        return await ctx.reply("Unknown category. Use: racial, homophobia, custom")
    am = gdata["automod"]
    lst = am["patterns"].setdefault(key, [])
    try:
        lst.remove(pattern)
        save_data()
        await ctx.reply(f"Removed pattern from {key}. Total now: {len(lst)}")
    except ValueError:
        await ctx.reply("Pattern not found.")

@bot.command()
@commands.has_permissions(manage_guild=True)
async def amlist(ctx: commands.Context, category: Optional[str] = None):
    gdata = ensure_guild(ctx.guild)
    am = gdata["automod"]
    if category:
        key = cat_alias_to_key(category)
        if not key:
            return await ctx.reply("Unknown category. Use: racial, homophobia, custom")
        lst = am["patterns"].get(key, [])
        if not lst:
            return await ctx.reply(f"No patterns in {key}.")
        out = "\n".join(f"- {p}" for p in lst[:100])
        return await ctx.reply(f"{key} patterns ({len(lst)}):\n{out}")
    total = sum(len(v) for v in am["patterns"].values())
    await ctx.reply(f"Totals — racial:{len(am['patterns'].get('racial',[]))} homophobia:{len(am['patterns'].get('homophobia',[]))} custom:{len(am['patterns'].get('custom',[]))} | overall:{total}")

# ---- Settings
@bot.command()
@commands.has_permissions(manage_roles=True)
async def setmodrole(ctx: commands.Context, role: discord.Role):
    gdata = ensure_guild(ctx.guild)
    gdata["mod_role_id"] = role.id
    save_data()
    await ctx.reply(f"Mod role set to {role.mention}")

@bot.command()
@commands.has_permissions(manage_channels=True)
async def setticketcategory(ctx: commands.Context, category_id: int):
    cat = ctx.guild.get_channel(category_id)
    if not isinstance(cat, discord.CategoryChannel):
        return await ctx.reply("Invalid category id.")
    gdata = ensure_guild(ctx.guild)
    gdata["ticket_category_id"] = cat.id
    save_data()
    await ctx.reply(f"Ticket category set to {cat.name}")

@bot.command()
@commands.has_permissions(manage_channels=True)
async def setlogchannel(ctx: commands.Context, channel_id: int):
    ch = ctx.guild.get_channel(channel_id)
    if not isinstance(ch, discord.TextChannel):
        return await ctx.reply("Invalid channel id.")
    gdata = ensure_guild(ctx.guild)
    gdata["log_channel_id"] = ch.id
    save_data()
    await ctx.reply(f"Log channel set to {ch.mention}")

# ---- Moderation + utility

@bot.command()
@commands.has_permissions(manage_messages=True)
async def purge(ctx: commands.Context, count: int):
    count = max(1, min(200, count))
    await ctx.message.delete()
    deleted = await ctx.channel.purge(limit=count)
    msg = await ctx.channel.send(f"Deleted {len(deleted)} messages.")
    await asyncio.sleep(3)
    await msg.delete()

@bot.command()
@commands.has_permissions(manage_channels=True)
async def slowmode(ctx: commands.Context, seconds: int):
    seconds = max(0, min(21600, seconds))
    await ctx.channel.edit(slowmode_delay=seconds)
    await ctx.reply(f"Slowmode set to {seconds}s")

@bot.command()
@commands.has_permissions(manage_channels=True)
async def lock(ctx: commands.Context):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=False)
    await ctx.reply("Channel locked.")

@bot.command()
@commands.has_permissions(manage_channels=True)
async def unlock(ctx: commands.Context):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=True)
    await ctx.reply("Channel unlocked.")

@bot.command()
@commands.has_permissions(moderate_members=True)
async def warn(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
    gdata = ensure_guild(ctx.guild)
    w = gdata["warns"].get(str(member.id), [])
    w.append({"mod_id": ctx.author.id, "reason": reason, "ts": int(time.time())})
    gdata["warns"][str(member.id)] = w
    save_data()

    # DM target
    dm_embed = action_dm_embed("warned", ctx.guild, ctx.author, reason)
    dm_ok = await safe_dm(member, dm_embed)

    # Public confirm
    pub = mod_public_action_embed("User warned", member, reason, dm_ok=dm_ok, color=discord.Colour.orange())
    await ctx.reply(embed=pub)
    await log_action(ctx.guild, f"⚠️ {ctx.author} warned {member} | {reason} | DM sent: {dm_ok}")

@bot.command()
@commands.has_permissions(moderate_members=True)
async def warnings(ctx: commands.Context, member: Optional[discord.Member] = None):
    member = member or ctx.author
    gdata = ensure_guild(ctx.guild)
    w = gdata["warns"].get(str(member.id), [])
    if not w:
        return await ctx.reply(f"{member.display_name} has no warnings.")
    lines = [f"{i+1}. <@{item['mod_id']}> | {item['reason']} | <t:{item['ts']}:R>" for i, item in enumerate(w)]
    await ctx.reply("Warnings:\n" + "\n".join(lines))

@bot.command()
@commands.has_permissions(moderate_members=True)
async def clearwarnings(ctx: commands.Context, member: discord.Member):
    gdata = ensure_guild(ctx.guild)
    gdata["warns"].pop(str(member.id), None)
    save_data()
    await ctx.reply(f"Cleared warnings for {member.mention}")

@bot.command()
@commands.has_permissions(kick_members=True)
async def kick(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
    dm = action_dm_embed("kicked", ctx.guild, ctx.author, reason)
    dm_ok = await safe_dm(member, dm)
    try:
        await member.kick(reason=f"{reason} | by {ctx.author}")
        pub = mod_public_action_embed("User kicked", member, reason, dm_ok=dm_ok, color=discord.Colour.orange())
        await ctx.reply(embed=pub)
        await log_action(ctx.guild, f"👢 {ctx.author} kicked {member} | {reason} | DM sent: {dm_ok}")
    except discord.Forbidden:
        await ctx.reply("I can't kick that user.")

@bot.command()
@commands.has_permissions(ban_members=True)
async def ban(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
    dm = action_dm_embed("banned", ctx.guild, ctx.author, reason)
    dm_ok = await safe_dm(member, dm)  # DM before ban
    try:
        await member.ban(reason=f"{reason} | by {ctx.author}")
        pub = mod_public_action_embed("User banned", member, reason, dm_ok=dm_ok, color=discord.Colour.red())
        await ctx.reply(embed=pub)
        await log_action(ctx.guild, f"🔨 {ctx.author} banned {member} | {reason} | DM sent: {dm_ok}")
    except discord.Forbidden:
        await ctx.reply("I can't ban that user.")

@bot.command()
@commands.has_permissions(ban_members=True)
async def unban(ctx: commands.Context, user_id: int):
    user = await bot.fetch_user(user_id)
    try:
        await ctx.guild.unban(user, reason=f"Unban by {ctx.author}")
        await ctx.reply(f"Unbanned {user}")
        await log_action(ctx.guild, f"♻️ {ctx.author} unbanned {user}")
    except discord.NotFound:
        await ctx.reply("User not banned.")

# Updated timeout with duration parsing
@bot.command()
@commands.has_permissions(moderate_members=True)
async def timeout(ctx: commands.Context, duration: str, member: discord.Member, *, reason: str = "No reason provided"):
    secs = parse_duration_to_seconds(duration)
    if not secs or secs <= 0:
        return await ctx.reply("Usage: .timeout <duration> @user [reason]\nExamples: .timeout s10 @user Spamming | .timeout 15m @user | .timeout 2h @user")
    max_secs = 28 * 24 * 3600  # Discord max (28 days)
    secs = min(secs, max_secs)
    until = datetime.now(timezone.utc) + timedelta(seconds=secs)
    try:
        await member.timeout(until, reason=f"{reason} | by {ctx.author}")
        dur_text = humanize_seconds(secs)
        dm = action_dm_embed("muted", ctx.guild, ctx.author, reason, dur_text)
        dm_ok = await safe_dm(member, dm)
        pub = mod_public_action_embed("User timed out", member, reason, dm_ok=dm_ok, duration_text=dur_text, color=discord.Colour.purple())
        await ctx.reply(embed=pub)
        await log_action(ctx.guild, f"⏳ {ctx.author} timed out {member} for {secs}s | {reason} | DM sent: {dm_ok}")
    except discord.Forbidden:
        await ctx.reply("I can't timeout that user.")

@bot.command()
@commands.has_permissions(moderate_members=True)
async def untimeout(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
    try:
        await member.timeout(None, reason=f"Untimeout by {ctx.author}: {reason}")
        await ctx.reply(f"Removed timeout for {member.mention}.")
        await log_action(ctx.guild, f"✅ {ctx.author} removed timeout for {member} | {reason}")
    except discord.Forbidden:
        await ctx.reply("I can't remove that timeout.")

@bot.command()
async def serverinfo(ctx: commands.Context):
    g = ctx.guild
    await ctx.reply(f"{g.name} | Members: {g.member_count} | Created: {fmt_dt(g.created_at)} | Owner: {g.owner}")

@bot.command()
async def userinfo(ctx: commands.Context, member: Optional[discord.Member] = None):
    m = member or ctx.author
    roles = [r.mention for r in m.roles if r != ctx.guild.default_role]
    await ctx.reply(f"{m} | ID: {m.id} | Joined: {fmt_dt(m.joined_at)} | Created: {fmt_dt(m.created_at)} | Roles: {', '.join(roles) or 'None'}")

@bot.command()
async def avatar(ctx: commands.Context, member: Optional[discord.Member] = None):
    m = member or ctx.author
    await ctx.reply(m.display_avatar.url)

@bot.command()
@commands.has_permissions(manage_messages=True)
async def say(ctx: commands.Context, *, message: str):
    await ctx.message.delete()
    await ctx.send(message)

@bot.command()
async def poll(ctx: commands.Context, question: str, *, options: str):
    opts = [o.strip() for o in options.split("|") if o.strip()]
    if len(opts) < 2 or len(opts) > 10:
        return await ctx.reply('Provide 2-10 options like: .poll "Your question" option1|option2|option3')
    emojis = ["1️⃣","2️⃣","3️⃣","4️⃣","5️⃣","6️⃣","7️⃣","8️⃣","9️⃣","🔟"]
    lines = [f"📊 {question}"] + [f"{emojis[i]} {opt}" for i, opt in enumerate(opts)]
    msg = await ctx.send("\n".join(lines))
    for i in range(len(opts)):
        await msg.add_reaction(emojis[i])

# ---- Fun
@bot.command()
async def coinflip(ctx: commands.Context):
    await ctx.reply(f"{random.choice(['Heads', 'Tails'])}")

@bot.command(name="roll")
async def roll_cmd(ctx: commands.Context, dice: str = "1d6"):
    try:
        parts = dice.lower().split("d")
        n = int(parts[0]) if parts[0] else 1
        m = int(parts[1])
        if n < 1 or n > 50 or m < 2 or m > 1000:
            return await ctx.reply("Keep it reasonable (1-50 dice, sides 2-1000).")
        rolls = [random.randint(1, m) for _ in range(n)]
        await ctx.reply(f"Rolled {dice}: {rolls} = {sum(rolls)}")
    except Exception:
        await ctx.reply("Usage: .roll NdM (e.g., .roll 2d6)")

@bot.command(name="8ball")
async def eightball(ctx: commands.Context, *, question: Optional[str] = None):
    responses = [
        "It is certain.", "Without a doubt.", "Yes – definitely.", "You may rely on it.",
        "As I see it, yes.", "Most likely.", "Outlook good.", "Yes.",
        "Reply hazy, try again.", "Ask again later.", "Better not tell you now.",
        "Cannot predict now.", "Concentrate and ask again.",
        "Don't count on it.", "My reply is no.", "Outlook not so good.", "Very doubtful."
    ]
    await ctx.reply(random.choice(responses))

@bot.command()
async def invite(ctx: commands.Context):
    app_id = bot.user.id if bot.user else "YOUR_CLIENT_ID"
    url = f"https://discord.com/api/oauth2/authorize?client_id={app_id}&permissions=8&scope=bot%20applications.commands"
    await ctx.reply(url)

# ---- Role mgmt utility

@bot.command(name="r")
@commands.has_permissions(manage_roles=True)
async def give_role(ctx: commands.Context, member: discord.Member, role: discord.Role):
    try:
        await member.add_roles(role, reason=f"Role given by {ctx.author}")
        await ctx.reply(f"Gave {role.mention} to {member.mention}")
    except discord.Forbidden:
        await ctx.reply("I can't add that role (position/permissions issue).")

@bot.command()
@commands.has_permissions(manage_roles=True)
async def addrole(ctx: commands.Context, member: discord.Member, role: discord.Role):
    try:
        await member.add_roles(role, reason=f"Add role by {ctx.author}")
        await ctx.reply(f"Added {role.mention} to {member.mention}")
    except discord.Forbidden:
        await ctx.reply("I can't add that role.")

@bot.command()
@commands.has_permissions(manage_roles=True)
async def removerole(ctx: commands.Context, member: discord.Member, role: discord.Role):
    try:
        await member.remove_roles(role, reason=f"Remove role by {ctx.author}")
        await ctx.reply(f"Removed {role.mention} from {member.mention}")
    except discord.Forbidden:
        await ctx.reply("I can't remove that role.")

@bot.command()
async def roleinfo(ctx: commands.Context, role: discord.Role):
    await ctx.reply(f"{role.name} | ID: {role.id} | Members: {len(role.members)} | Color: {role.color}")

# ---- AFK commands (.afk, .zzz, .sleep)

@bot.command(name="afk", aliases=["zzz", "sleep"])
async def afk_cmd(ctx: commands.Context, *, reason: Optional[str] = None):
    reason = (reason or "AFK").strip()
    await set_afk(ctx.author, reason)
    emb = discord.Embed(
        title="AFK enabled",
        description=f"{ctx.author.mention} is now AFK — {reason}",
        colour=discord.Colour.orange(),
        timestamp=datetime.now(timezone.utc)
    )
    try:
        emb.set_author(name=str(ctx.author), icon_url=ctx.author.display_avatar.url)
    except Exception:
        pass
    await ctx.reply(embed=emb)

# ========= ERROR HANDLERS =========

@makeaj2c.error
async def makeaj2c_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.reply("You need Manage Channels permission.")

@purge.error
async def purge_error(ctx, error):
    await ctx.reply("Usage: .purge <number up to 200>")

@bot.event
async def on_command_error(ctx, error):
    # Suppress CommandNotFound
    if isinstance(error, commands.CommandNotFound):
        return

    if isinstance(error, commands.MissingPermissions):
        emb = discord.Embed(
            title="Permission denied",
            description="You don't have permission to use that command.",
            colour=discord.Colour.red()
        )
        try:
            emb.set_author(name=str(ctx.author), icon_url=ctx.author.display_avatar.url)
        except Exception:
            pass
        return await ctx.reply(embed=emb)
    
    if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument, commands.TooManyArguments, commands.ArgumentParsingError)):
        emb = build_usage_embed(ctx, err_title="Missing or invalid arguments")
        return await ctx.reply(embed=emb)
    

if __name__ == "__main__":
    bot.run(TOKEN)