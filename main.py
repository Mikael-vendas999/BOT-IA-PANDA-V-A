import asyncio
import json
import os
import re
import sqlite3
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv


DB_PATH = "bot_apostas.sqlite3"
PREFIX = "!bot"

EMOJIS = {
    "ok": "<:verificado:1503859725127778355>",
    "check": "<:v_:1503858700597858475>",
    "ice": "<:gelo:1503858349261721850>",
    "x": "<:x_:1503855567972733019>",
    "mark": "<:ump:1503855657500147722>",
    "emu": "<:emu:1503855694992900267>",
}

DEFAULT_SECURITY = {
    "enabled": True,
    "anti_spam": True,
    "anti_flood": True,
    "anti_link": False,
    "anti_invite": True,
    "anti_repeat": True,
    "anti_mention": True,
    "anti_raid": False,
    "max_messages": 7,
    "window_seconds": 6,
    "max_mentions": 5,
    "mute_minutes": 10,
    "ban_enabled": False,
    "blocked_words": [],
    "ignored_roles": [],
    "ignored_channels": [],
}

load_dotenv()

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True
intents.messages = True

bot = commands.Bot(command_prefix="!", intents=intents)
user_windows = defaultdict(lambda: deque(maxlen=30))
user_strikes = defaultdict(int)
last_user_message = {}


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id INTEGER PRIMARY KEY,
                owner_role_id INTEGER,
                ia_channel_id INTEGER,
                log_channel_id INTEGER,
                daily_channel_id INTEGER,
                ia_enabled INTEGER DEFAULT 1,
                maintenance INTEGER DEFAULT 0,
                security_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS ia_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                keywords TEXT NOT NULL,
                image_url TEXT
            );

            CREATE TABLE IF NOT EXISTS daily_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                image_url TEXT,
                send_time TEXT NOT NULL DEFAULT '12:00',
                timezone TEXT NOT NULL DEFAULT 'America/Sao_Paulo',
                enabled INTEGER DEFAULT 1,
                last_message_id INTEGER,
                last_sent_date TEXT
            );
            """
        )


def ensure_guild(guild_id: int):
    with db() as con:
        row = con.execute("SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,)).fetchone()
        if not row:
            con.execute(
                "INSERT INTO guild_config (guild_id, security_json) VALUES (?, ?)",
                (guild_id, json.dumps(DEFAULT_SECURITY)),
            )


def get_config(guild_id: int):
    ensure_guild(guild_id)
    with db() as con:
        row = con.execute("SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,)).fetchone()
    data = dict(row)
    security = DEFAULT_SECURITY.copy()
    try:
        security.update(json.loads(data.get("security_json") or "{}"))
    except json.JSONDecodeError:
        pass
    data["security"] = security
    return data


def set_config(guild_id: int, **values):
    ensure_guild(guild_id)
    if not values:
        return
    columns = ", ".join(f"{key} = ?" for key in values)
    with db() as con:
        con.execute(
            f"UPDATE guild_config SET {columns} WHERE guild_id = ?",
            [*values.values(), guild_id],
        )


def set_security(guild_id: int, security: dict):
    set_config(guild_id, security_json=json.dumps(security))


def clean_text(text: str):
    return re.sub(r"\s+", " ", text.lower()).strip()


def neutral_embed(title: str, description: str = "", color=0x2B2D31):
    embed = discord.Embed(title=title, description=description, color=color)
    embed.set_footer(text="Bot Apostas Pro • painel administrativo")
    return embed


def is_image_url(url: str | None):
    if not url:
        return False
    return url.startswith(("http://", "https://")) and url.lower().split("?")[0].endswith(
        (".png", ".jpg", ".jpeg", ".webp", ".gif")
    )


async def send_log(guild: discord.Guild, text: str):
    cfg = get_config(guild.id)
    channel_id = cfg.get("log_channel_id")
    channel = guild.get_channel(channel_id) if channel_id else None
    if channel and channel.permissions_for(guild.me).send_messages:
        await channel.send(embed=neutral_embed(f"{EMOJIS['ice']} Registro", text))


def has_owner_power(member: discord.Member):
    cfg = get_config(member.guild.id)
    role_id = cfg.get("owner_role_id")
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    return bool(role_id and any(role.id == role_id for role in member.roles))


async def require_owner(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message("Use este comando dentro de um servidor.", ephemeral=True)
        return False
    if has_owner_power(interaction.user):
        return True
    await interaction.response.send_message(
        embed=neutral_embed(
            f"{EMOJIS['x']} Acesso negado",
            "Este painel é reservado para o dono, administrador ou cargo dono configurado.",
        ),
        ephemeral=True,
    )
    return False


async def safe_respond(interaction: discord.Interaction, **kwargs):
    if interaction.response.is_done():
        await interaction.followup.send(**kwargs)
    else:
        await interaction.response.send_message(**kwargs)


class OwnerRoleView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(OwnerRoleSelect())


class OwnerRoleSelect(discord.ui.RoleSelect):
    def __init__(self):
        super().__init__(placeholder="Selecione o cargo dono do bot", min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        role = self.values[0]
        set_config(interaction.guild.id, owner_role_id=role.id)
        await interaction.response.edit_message(
            embed=neutral_embed(
                f"{EMOJIS['ok']} Cargo dono definido",
                f"Cargo autorizado: {role.mention}\nAgora os painéis importantes ficam protegidos.",
            ),
            view=None,
        )
        await send_log(interaction.guild, f"{interaction.user.mention} definiu o cargo dono como {role.mention}.")


class ChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, target: str, placeholder: str):
        super().__init__(
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            placeholder=placeholder,
            min_values=1,
            max_values=1,
        )
        self.target = target

    async def callback(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        channel = self.values[0]
        set_config(interaction.guild.id, **{self.target: channel.id})
        names = {
            "ia_channel_id": "canal do IA Bot",
            "daily_channel_id": "canal dos avisos diários",
            "log_channel_id": "canal de logs",
        }
        await interaction.response.edit_message(
            embed=neutral_embed(f"{EMOJIS['ok']} Canal definido", f"{names[self.target]}: {channel.mention}"),
            view=None,
        )


class SimpleChannelView(discord.ui.View):
    def __init__(self, target: str, placeholder: str):
        super().__init__(timeout=180)
        self.add_item(ChannelSelect(target, placeholder))


class IAMessageModal(discord.ui.Modal, title="Criar mensagem IA"):
    msg_title = discord.ui.TextInput(label="Título", max_length=120, placeholder="Ex: Como apostar")
    body = discord.ui.TextInput(
        label="Mensagem",
        style=discord.TextStyle.paragraph,
        max_length=1800,
        placeholder="Escreva a resposta. Pode pular linha.",
    )
    keywords = discord.ui.TextInput(
        label="Palavras-chave separadas por vírgula",
        style=discord.TextStyle.paragraph,
        max_length=500,
        placeholder="apostar, como apostar, aposta, jogar",
    )
    image_url = discord.ui.TextInput(
        label="Imagem opcional por link .png/.jpg",
        required=False,
        max_length=400,
        placeholder="https://site.com/imagem.png",
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        image = str(self.image_url.value).strip() or None
        if image and not is_image_url(image):
            await safe_respond(
                interaction,
                embed=neutral_embed(f"{EMOJIS['x']} Link inválido", "Use um link direto terminando em .png, .jpg, .webp ou .gif."),
                ephemeral=True,
            )
            return
        with db() as con:
            con.execute(
                "INSERT INTO ia_messages (guild_id, title, body, keywords, image_url) VALUES (?, ?, ?, ?, ?)",
                (interaction.guild.id, str(self.msg_title.value), str(self.body.value), str(self.keywords.value), image),
            )
        await safe_respond(
            interaction,
            embed=neutral_embed(
                f"{EMOJIS['ok']} Mensagem criada",
                f"**{self.msg_title.value}** foi cadastrada para respostas automáticas.",
            ),
            ephemeral=True,
        )


class DailyMessageModal(discord.ui.Modal, title="Criar aviso diário"):
    msg_title = discord.ui.TextInput(label="Título do aviso", max_length=120, placeholder="Ex: Aviso das filas")
    body = discord.ui.TextInput(
        label="Texto do aviso",
        style=discord.TextStyle.paragraph,
        max_length=1800,
        placeholder="Mensagem que será enviada todos os dias.",
    )
    send_time = discord.ui.TextInput(label="Horário diário", max_length=5, placeholder="21:00")
    timezone = discord.ui.TextInput(label="Fuso horário", max_length=50, default="America/Sao_Paulo")
    image_url = discord.ui.TextInput(
        label="Imagem opcional por link .png/.jpg",
        required=False,
        max_length=400,
        placeholder="https://site.com/imagem.png",
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        if not re.fullmatch(r"[0-2]\d:[0-5]\d", str(self.send_time.value)) or int(str(self.send_time.value)[:2]) > 23:
            await safe_respond(interaction, embed=neutral_embed(f"{EMOJIS['x']} Horário inválido", "Use o formato 24h, exemplo: 21:00."), ephemeral=True)
            return
        try:
            ZoneInfo(str(self.timezone.value))
        except Exception:
            await safe_respond(interaction, embed=neutral_embed(f"{EMOJIS['x']} Fuso inválido", "Exemplo válido: America/Sao_Paulo."), ephemeral=True)
            return
        image = str(self.image_url.value).strip() or None
        if image and not is_image_url(image):
            await safe_respond(interaction, embed=neutral_embed(f"{EMOJIS['x']} Link inválido", "Use um link direto de imagem."), ephemeral=True)
            return
        with db() as con:
            con.execute(
                "INSERT INTO daily_messages (guild_id, title, body, image_url, send_time, timezone) VALUES (?, ?, ?, ?, ?, ?)",
                (interaction.guild.id, str(self.msg_title.value), str(self.body.value), image, str(self.send_time.value), str(self.timezone.value)),
            )
        await safe_respond(interaction, embed=neutral_embed(f"{EMOJIS['ok']} Aviso criado", "O aviso diário foi salvo e será enviado no horário configurado."), ephemeral=True)


class WordsModal(discord.ui.Modal, title="Palavras bloqueadas"):
    words = discord.ui.TextInput(
        label="Palavras separadas por vírgula",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=1000,
        placeholder="palavra1, palavra2, link suspeito",
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        cfg = get_config(interaction.guild.id)
        sec = cfg["security"]
        sec["blocked_words"] = [w.strip().lower() for w in str(self.words.value).split(",") if w.strip()]
        set_security(interaction.guild.id, sec)
        await safe_respond(interaction, embed=neutral_embed(f"{EMOJIS['ok']} Lista atualizada", f"{len(sec['blocked_words'])} palavra(s) bloqueada(s)."), ephemeral=True)


class SecurityLimitsModal(discord.ui.Modal, title="Limites de segurança"):
    max_messages = discord.ui.TextInput(label="Máximo de mensagens", default="7", max_length=3)
    window_seconds = discord.ui.TextInput(label="Janela em segundos", default="6", max_length=3)
    max_mentions = discord.ui.TextInput(label="Máximo de menções", default="5", max_length=3)
    mute_minutes = discord.ui.TextInput(label="Mute em minutos", default="10", max_length=4)

    async def on_submit(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        try:
            values = [int(self.max_messages.value), int(self.window_seconds.value), int(self.max_mentions.value), int(self.mute_minutes.value)]
        except ValueError:
            await safe_respond(interaction, embed=neutral_embed(f"{EMOJIS['x']} Valor inválido", "Use apenas números."), ephemeral=True)
            return
        cfg = get_config(interaction.guild.id)
        sec = cfg["security"]
        sec["max_messages"], sec["window_seconds"], sec["max_mentions"], sec["mute_minutes"] = values
        set_security(interaction.guild.id, sec)
        await safe_respond(interaction, embed=neutral_embed(f"{EMOJIS['ok']} Limites salvos", "As regras de segurança foram atualizadas."), ephemeral=True)


class IAView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=240)

    @discord.ui.button(label="Criar mensagem", style=discord.ButtonStyle.secondary, emoji="📝")
    async def create(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_modal(IAMessageModal())

    @discord.ui.button(label="Canal IA", style=discord.ButtonStyle.secondary, emoji="💬")
    async def channel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_message(
                embed=neutral_embed("Canal do IA Bot", "Selecione o canal onde o comando `!bot` será usado."),
                view=SimpleChannelView("ia_channel_id", "Selecione o canal do IA Bot"),
                ephemeral=True,
            )

    @discord.ui.button(label="Listar", style=discord.ButtonStyle.secondary, emoji="📋")
    async def list_items(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await require_owner(interaction):
            return
        with db() as con:
            rows = con.execute("SELECT id, title, keywords FROM ia_messages WHERE guild_id = ? ORDER BY id DESC LIMIT 15", (interaction.guild.id,)).fetchall()
        desc = "\n".join(f"`#{r['id']}` **{r['title']}**\nPalavras: `{r['keywords']}`" for r in rows) or "Nenhuma mensagem cadastrada."
        await interaction.response.send_message(embed=neutral_embed("Mensagens IA", desc), ephemeral=True)

    @discord.ui.button(label="Remover", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await require_owner(interaction):
            return
        await interaction.response.send_message(embed=neutral_embed("Remover mensagem IA", "Escolha a mensagem que deseja remover."), view=RemoveIAView(interaction.guild.id), ephemeral=True)

    @discord.ui.button(label="Ativar/Desativar", style=discord.ButtonStyle.secondary, emoji="⚙️")
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await require_owner(interaction):
            return
        cfg = get_config(interaction.guild.id)
        new_value = 0 if cfg["ia_enabled"] else 1
        set_config(interaction.guild.id, ia_enabled=new_value)
        await interaction.response.send_message(embed=neutral_embed(f"{EMOJIS['ok']} IA Bot atualizado", f"Status: **{'Ativado' if new_value else 'Desativado'}**"), ephemeral=True)


class RemoveIAView(discord.ui.View):
    def __init__(self, guild_id: int):
        super().__init__(timeout=180)
        with db() as con:
            rows = con.execute("SELECT id, title FROM ia_messages WHERE guild_id = ? ORDER BY id DESC LIMIT 25", (guild_id,)).fetchall()
        if rows:
            self.add_item(RemoveSelect("ia", [(str(r["id"]), r["title"]) for r in rows]))


class RemoveDailyView(discord.ui.View):
    def __init__(self, guild_id: int):
        super().__init__(timeout=180)
        with db() as con:
            rows = con.execute("SELECT id, title FROM daily_messages WHERE guild_id = ? ORDER BY id DESC LIMIT 25", (guild_id,)).fetchall()
        if rows:
            self.add_item(RemoveSelect("daily", [(str(r["id"]), r["title"]) for r in rows]))


class RemoveSelect(discord.ui.Select):
    def __init__(self, kind: str, items: list[tuple[str, str]]):
        options = [discord.SelectOption(label=title[:100], value=item_id) for item_id, title in items]
        super().__init__(placeholder="Selecione para remover", options=options, min_values=1, max_values=1)
        self.kind = kind

    async def callback(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        table = "ia_messages" if self.kind == "ia" else "daily_messages"
        with db() as con:
            con.execute(f"DELETE FROM {table} WHERE guild_id = ? AND id = ?", (interaction.guild.id, int(self.values[0])))
        await interaction.response.edit_message(embed=neutral_embed(f"{EMOJIS['ok']} Removido", "Item removido com sucesso."), view=None)


class ConfigBotView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=240)

    @discord.ui.button(label="Criar aviso", style=discord.ButtonStyle.secondary, emoji="📝")
    async def create_daily(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_modal(DailyMessageModal())

    @discord.ui.button(label="Canal avisos", style=discord.ButtonStyle.secondary, emoji="📢")
    async def daily_channel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_message(
                embed=neutral_embed("Canal de avisos", "Selecione onde o bot enviará os avisos diários."),
                view=SimpleChannelView("daily_channel_id", "Selecione o canal dos avisos"),
                ephemeral=True,
            )

    @discord.ui.button(label="Listar avisos", style=discord.ButtonStyle.secondary, emoji="📋")
    async def list_daily(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await require_owner(interaction):
            return
        with db() as con:
            rows = con.execute("SELECT id, title, send_time, timezone, enabled FROM daily_messages WHERE guild_id = ? ORDER BY id DESC LIMIT 15", (interaction.guild.id,)).fetchall()
        desc = "\n".join(f"`#{r['id']}` **{r['title']}** • {r['send_time']} • `{r['timezone']}` • {'Ativo' if r['enabled'] else 'Off'}" for r in rows) or "Nenhum aviso cadastrado."
        await interaction.response.send_message(embed=neutral_embed("Avisos diários", desc), ephemeral=True)

    @discord.ui.button(label="Remover aviso", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def remove_daily(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_message(embed=neutral_embed("Remover aviso", "Escolha o aviso que deseja remover."), view=RemoveDailyView(interaction.guild.id), ephemeral=True)

    @discord.ui.button(label="Manutenção", style=discord.ButtonStyle.secondary, emoji="🧊")
    async def maintenance(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await require_owner(interaction):
            return
        cfg = get_config(interaction.guild.id)
        new_value = 0 if cfg["maintenance"] else 1
        set_config(interaction.guild.id, maintenance=new_value)
        await interaction.response.send_message(embed=neutral_embed("Modo manutenção", f"Status: **{'Ativado' if new_value else 'Desativado'}**"), ephemeral=True)


class SecurityView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=240)

    @discord.ui.button(label="Proteções", style=discord.ButtonStyle.secondary, emoji="🛡️")
    async def protections(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_message(embed=neutral_embed("Escolher proteções", "Ative ou desative módulos de segurança."), view=SecurityToggleView(interaction.guild.id), ephemeral=True)

    @discord.ui.button(label="Limites", style=discord.ButtonStyle.secondary, emoji="⏱️")
    async def limits(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_modal(SecurityLimitsModal())

    @discord.ui.button(label="Palavras", style=discord.ButtonStyle.secondary, emoji="🚫")
    async def words(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_modal(WordsModal())

    @discord.ui.button(label="Cargos ignorados", style=discord.ButtonStyle.secondary, emoji="👥")
    async def roles(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_message(embed=neutral_embed("Cargos ignorados", "Selecione cargos confiáveis que não serão punidos."), view=IgnoredRolesView(), ephemeral=True)

    @discord.ui.button(label="Canais ignorados", style=discord.ButtonStyle.secondary, emoji="💬")
    async def channels(self, interaction: discord.Interaction, button: discord.ui.Button):
        if await require_owner(interaction):
            await interaction.response.send_message(embed=neutral_embed("Canais ignorados", "Selecione canais onde a segurança não age."), view=IgnoredChannelsView(), ephemeral=True)


class SecurityToggleView(discord.ui.View):
    def __init__(self, guild_id: int):
        super().__init__(timeout=180)
        cfg = get_config(guild_id)
        sec = cfg["security"]
        options = [
            ("enabled", "Segurança geral"),
            ("anti_spam", "Anti-spam"),
            ("anti_flood", "Anti-flood"),
            ("anti_link", "Anti-link"),
            ("anti_invite", "Anti-convite"),
            ("anti_repeat", "Anti-repetição"),
            ("anti_mention", "Anti-menção"),
            ("anti_raid", "Anti-raid"),
            ("ban_enabled", "Ban automático"),
        ]
        self.add_item(SecurityToggleSelect(options, sec))


class SecurityToggleSelect(discord.ui.Select):
    def __init__(self, options_map, sec):
        options = [
            discord.SelectOption(
                label=label,
                value=key,
                description="Ativado" if sec.get(key) else "Desativado",
                emoji="✅" if sec.get(key) else "❌",
            )
            for key, label in options_map
        ]
        super().__init__(placeholder="Escolha uma proteção para alternar", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        cfg = get_config(interaction.guild.id)
        sec = cfg["security"]
        key = self.values[0]
        sec[key] = not sec.get(key, False)
        set_security(interaction.guild.id, sec)
        await interaction.response.edit_message(embed=neutral_embed(f"{EMOJIS['ok']} Segurança atualizada", f"`{key}` agora está **{'ativado' if sec[key] else 'desativado'}**."), view=None)


class IgnoredRolesView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(IgnoredRoleSelect())


class IgnoredRoleSelect(discord.ui.RoleSelect):
    def __init__(self):
        super().__init__(placeholder="Selecione até 10 cargos", min_values=0, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        cfg = get_config(interaction.guild.id)
        sec = cfg["security"]
        sec["ignored_roles"] = [role.id for role in self.values]
        set_security(interaction.guild.id, sec)
        await interaction.response.edit_message(embed=neutral_embed(f"{EMOJIS['ok']} Cargos salvos", f"{len(self.values)} cargo(s) ignorado(s)."), view=None)


class IgnoredChannelsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(IgnoredChannelSelect())


class IgnoredChannelSelect(discord.ui.ChannelSelect):
    def __init__(self):
        super().__init__(channel_types=[discord.ChannelType.text, discord.ChannelType.news], placeholder="Selecione até 10 canais", min_values=0, max_values=10)

    async def callback(self, interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        cfg = get_config(interaction.guild.id)
        sec = cfg["security"]
        sec["ignored_channels"] = [channel.id for channel in self.values]
        set_security(interaction.guild.id, sec)
        await interaction.response.edit_message(embed=neutral_embed(f"{EMOJIS['ok']} Canais salvos", f"{len(self.values)} canal(is) ignorado(s)."), view=None)


def ia_panel_embed(guild_id: int):
    cfg = get_config(guild_id)
    with db() as con:
        total = con.execute("SELECT COUNT(*) total FROM ia_messages WHERE guild_id = ?", (guild_id,)).fetchone()["total"]
    channel = f"<#{cfg['ia_channel_id']}>" if cfg.get("ia_channel_id") else "Não definido"
    return neutral_embed(
        f"{EMOJIS['ok']} Painel IA Bot",
        f"**Status:** {'Ativado' if cfg['ia_enabled'] else 'Desativado'}\n"
        f"**Canal:** {channel}\n"
        f"**Respostas cadastradas:** {total}\n\n"
        "Crie respostas automáticas com título, texto, palavras-chave e imagem opcional.",
    )


def config_panel_embed(guild_id: int):
    cfg = get_config(guild_id)
    with db() as con:
        total = con.execute("SELECT COUNT(*) total FROM daily_messages WHERE guild_id = ?", (guild_id,)).fetchone()["total"]
    channel = f"<#{cfg['daily_channel_id']}>" if cfg.get("daily_channel_id") else "Não definido"
    return neutral_embed(
        f"{EMOJIS['ice']} Painel Config Bot",
        f"**Canal dos avisos:** {channel}\n"
        f"**Avisos cadastrados:** {total}\n"
        f"**Manutenção:** {'Ativada' if cfg['maintenance'] else 'Desativada'}\n\n"
        "Configure avisos diários com horário, fuso e imagem opcional.",
    )


def security_embed(guild_id: int):
    sec = get_config(guild_id)["security"]
    active = [k for k, v in sec.items() if isinstance(v, bool) and v]
    return neutral_embed(
        f"{EMOJIS['mark']} Painel de Segurança",
        f"**Status geral:** {'Ativado' if sec['enabled'] else 'Desativado'}\n"
        f"**Limite:** {sec['max_messages']} mensagens em {sec['window_seconds']}s\n"
        f"**Mute:** {sec['mute_minutes']} minuto(s)\n"
        f"**Ban automático:** {'Ativado' if sec['ban_enabled'] else 'Desativado'}\n"
        f"**Proteções ativas:** {len(active)}\n\n"
        "Configure as proteções sem ativar punições pesadas por acidente.",
    )


async def send_welcome(guild: discord.Guild):
    ensure_guild(guild.id)
    for channel in guild.text_channels:
        perms = channel.permissions_for(guild.me)
        if perms.send_messages and perms.embed_links:
            embed = neutral_embed(
                f"{EMOJIS['ok']} Bot Apostas Pro conectado",
                "Central profissional para respostas automáticas, avisos diários e segurança do servidor.\n\n"
                "**Primeiros passos:**\n"
                "`/dono` define o cargo dono do bot.\n"
                "`/iabot` configura respostas por palavras-chave.\n"
                "`/configbot` configura avisos diários.\n"
                "`/seguranca` abre as proteções anti-spam.\n"
                "`/ajuda` mostra todos os comandos.",
            )
            await channel.send(embed=embed)
            break


@bot.event
async def on_ready():
    init_db()
    if not daily_scheduler.is_running():
        daily_scheduler.start()
    synced = await bot.tree.sync()
    print(f"Bot online como {bot.user} | {len(synced)} comandos sincronizados")


@bot.event
async def on_guild_join(guild: discord.Guild):
    await send_welcome(guild)


@bot.event
async def on_message(message: discord.Message):
    if not message.guild or message.author.bot or not isinstance(message.author, discord.Member):
        return
    ensure_guild(message.guild.id)
    await handle_security(message)
    if message.content.lower().startswith(PREFIX):
        await handle_iabot(message)
    await bot.process_commands(message)


async def handle_iabot(message: discord.Message):
    cfg = get_config(message.guild.id)
    if not cfg["ia_enabled"]:
        return
    if cfg.get("maintenance"):
        await message.reply(embed=neutral_embed("Atendimento em manutenção", "O atendimento automático está em manutenção no momento."), mention_author=False)
        return
    if cfg.get("ia_channel_id") and message.channel.id != cfg["ia_channel_id"]:
        return
    query = clean_text(message.content.removeprefix(PREFIX))
    if not query:
        await message.reply(embed=neutral_embed("IA Bot", "Envie sua dúvida depois de `!bot`. Exemplo: `!bot como apostar`."), mention_author=False)
        return
    with db() as con:
        rows = con.execute("SELECT * FROM ia_messages WHERE guild_id = ?", (message.guild.id,)).fetchall()
    best = None
    best_score = 0
    for row in rows:
        words = [clean_text(w) for w in row["keywords"].split(",") if clean_text(w)]
        score = sum(1 for word in words if word in query)
        if score > best_score:
            best = row
            best_score = score
    if best:
        embed = neutral_embed(f"{EMOJIS['check']} {best['title']}", best["body"])
        if is_image_url(best["image_url"]):
            embed.set_image(url=best["image_url"])
        await message.reply(embed=embed, mention_author=False)
    else:
        await message.reply(embed=neutral_embed("Dúvida não encontrada", "Não achei uma resposta cadastrada para isso. Abra um ticket se precisar de ajuda."), mention_author=False)


async def handle_security(message: discord.Message):
    cfg = get_config(message.guild.id)
    sec = cfg["security"]
    if not sec.get("enabled"):
        return
    if message.channel.id in sec.get("ignored_channels", []):
        return
    if any(role.id in sec.get("ignored_roles", []) for role in message.author.roles):
        return
    if has_owner_power(message.author):
        return

    content = message.content or ""
    lowered = clean_text(content)
    reasons = []
    now = time.time()
    key = (message.guild.id, message.author.id)
    user_windows[key].append((now, message.channel.id, lowered))
    recent = [item for item in user_windows[key] if now - item[0] <= sec["window_seconds"]]

    if sec.get("anti_spam") and len(recent) > sec["max_messages"]:
        reasons.append("spam de mensagens")
    if sec.get("anti_flood") and len({channel_id for _, channel_id, _ in recent}) >= 4 and len(recent) >= 5:
        reasons.append("flood em vários canais")
    if sec.get("anti_link") and re.search(r"https?://|www\.", lowered):
        reasons.append("link bloqueado")
    if sec.get("anti_invite") and re.search(r"discord(?:\.gg|\.com/invite)/", lowered):
        reasons.append("convite Discord")
    if sec.get("anti_repeat") and last_user_message.get(key) == lowered and lowered:
        reasons.append("mensagem repetida")
    if sec.get("anti_mention") and (len(message.mentions) >= sec["max_mentions"] or message.mention_everyone):
        reasons.append("spam de menções")
    if any(word and word in lowered for word in sec.get("blocked_words", [])):
        reasons.append("palavra bloqueada")

    last_user_message[key] = lowered
    if reasons:
        await punish(message, reasons, sec)


async def punish(message: discord.Message, reasons: list[str], sec: dict):
    key = (message.guild.id, message.author.id)
    user_strikes[key] += 1
    strike = user_strikes[key]
    try:
        await message.delete()
    except discord.HTTPException:
        pass
    reason = ", ".join(reasons)
    if strike == 1:
        try:
            await message.channel.send(f"{message.author.mention}, evite {reason}.", delete_after=8)
        except discord.HTTPException:
            pass
    elif strike >= 3:
        try:
            until = discord.utils.utcnow() + timedelta(minutes=sec["mute_minutes"])
            await message.author.timeout(until, reason=f"Segurança automática: {reason}")
        except Exception:
            pass
    if strike >= 4 and sec.get("ban_enabled"):
        try:
            await message.author.ban(reason=f"Segurança automática: {reason}", delete_message_days=1)
        except Exception:
            pass
    await send_log(message.guild, f"{message.author.mention} recebeu infração `{strike}` por **{reason}** em {message.channel.mention}.")


@tasks.loop(minutes=1)
async def daily_scheduler():
    await bot.wait_until_ready()
    with db() as con:
        rows = con.execute("SELECT * FROM daily_messages WHERE enabled = 1").fetchall()
    for row in rows:
        guild = bot.get_guild(row["guild_id"])
        if not guild:
            continue
        cfg = get_config(guild.id)
        channel_id = cfg.get("daily_channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        if not channel:
            continue
        try:
            now = datetime.now(ZoneInfo(row["timezone"]))
        except Exception:
            now = datetime.now(ZoneInfo("America/Sao_Paulo"))
        today = now.strftime("%Y-%m-%d")
        if now.strftime("%H:%M") != row["send_time"] or row["last_sent_date"] == today:
            continue
        if row["last_message_id"]:
            try:
                old = await channel.fetch_message(row["last_message_id"])
                await old.delete()
            except Exception:
                pass
        embed = neutral_embed(f"{EMOJIS['ice']} {row['title']}", row["body"])
        if is_image_url(row["image_url"]):
            embed.set_image(url=row["image_url"])
        sent = await channel.send(embed=embed)
        with db() as con:
            con.execute("UPDATE daily_messages SET last_message_id = ?, last_sent_date = ? WHERE id = ?", (sent.id, today, row["id"]))
        await send_log(guild, f"Aviso diário **{row['title']}** enviado em {channel.mention}.")


@bot.tree.command(name="dono", description="Define o cargo dono do bot.")
async def dono(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=neutral_embed("Configurar dono", "Selecione o cargo que poderá usar os painéis importantes."), view=OwnerRoleView(), ephemeral=True)


@bot.tree.command(name="iabot", description="Painel de respostas automáticas por palavras-chave.")
async def iabot(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=ia_panel_embed(interaction.guild.id), view=IAView(), ephemeral=True)


@bot.tree.command(name="configbot", description="Painel de avisos diários automáticos.")
async def configbot(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=config_panel_embed(interaction.guild.id), view=ConfigBotView(), ephemeral=True)


@bot.tree.command(name="seguranca", description="Painel profissional de segurança anti-spam.")
async def seguranca(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=security_embed(interaction.guild.id), view=SecurityView(), ephemeral=True)


@bot.tree.command(name="antispam", description="Atalho para o painel de segurança anti-spam.")
async def antispam(interaction: discord.Interaction):
    await seguranca.callback(interaction)


@bot.tree.command(name="logs", description="Configura o canal de logs do bot.")
async def logs(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=neutral_embed("Canal de logs", "Selecione onde serão registrados avisos, punições e alterações."), view=SimpleChannelView("log_channel_id", "Selecione o canal de logs"), ephemeral=True)


@bot.tree.command(name="canalbot", description="Configura o canal do IA Bot.")
async def canalbot(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=neutral_embed("Canal do IA Bot", "Selecione onde o comando `!bot` deve funcionar."), view=SimpleChannelView("ia_channel_id", "Selecione o canal do IA Bot"), ephemeral=True)


@bot.tree.command(name="canallogs", description="Atalho para configurar logs.")
async def canallogs(interaction: discord.Interaction):
    await logs.callback(interaction)


@bot.tree.command(name="cargos", description="Configura cargos ignorados pela segurança.")
async def cargos(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=neutral_embed("Cargos ignorados", "Selecione cargos confiáveis."), view=IgnoredRolesView(), ephemeral=True)


@bot.tree.command(name="canaisignorados", description="Configura canais ignorados pela segurança.")
async def canaisignorados(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=neutral_embed("Canais ignorados", "Selecione canais onde a segurança não deve agir."), view=IgnoredChannelsView(), ephemeral=True)


@bot.tree.command(name="cargosignorados", description="Configura cargos ignorados pela segurança.")
async def cargosignorados(interaction: discord.Interaction):
    await cargos.callback(interaction)


@bot.tree.command(name="palavrasbloqueadas", description="Configura palavras bloqueadas.")
async def palavrasbloqueadas(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_modal(WordsModal())


@bot.tree.command(name="avisos", description="Abre o painel de avisos diários.")
async def avisos(interaction: discord.Interaction):
    await configbot.callback(interaction)


@bot.tree.command(name="listaravisos", description="Lista avisos diários cadastrados.")
async def listaravisos(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    with db() as con:
        rows = con.execute("SELECT id, title, send_time, timezone FROM daily_messages WHERE guild_id = ?", (interaction.guild.id,)).fetchall()
    desc = "\n".join(f"`#{r['id']}` **{r['title']}** • {r['send_time']} • `{r['timezone']}`" for r in rows) or "Nenhum aviso cadastrado."
    await interaction.response.send_message(embed=neutral_embed("Avisos cadastrados", desc), ephemeral=True)


@bot.tree.command(name="removeraviso", description="Remove um aviso diário por seleção.")
async def removeraviso(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=neutral_embed("Remover aviso", "Escolha o aviso que deseja remover."), view=RemoveDailyView(interaction.guild.id), ephemeral=True)


@bot.tree.command(name="manutencao", description="Ativa ou desativa o modo manutenção do IA Bot.")
async def manutencao(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    cfg = get_config(interaction.guild.id)
    value = 0 if cfg["maintenance"] else 1
    set_config(interaction.guild.id, maintenance=value)
    await interaction.response.send_message(embed=neutral_embed("Modo manutenção", f"Status: **{'Ativado' if value else 'Desativado'}**"), ephemeral=True)


@bot.tree.command(name="statusbot", description="Mostra o status geral do bot.")
async def statusbot(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    cfg = get_config(interaction.guild.id)
    with db() as con:
        ia_total = con.execute("SELECT COUNT(*) total FROM ia_messages WHERE guild_id = ?", (interaction.guild.id,)).fetchone()["total"]
        daily_total = con.execute("SELECT COUNT(*) total FROM daily_messages WHERE guild_id = ?", (interaction.guild.id,)).fetchone()["total"]
    owner_role = f"<@&{cfg['owner_role_id']}>" if cfg.get("owner_role_id") else "Não definido"
    ia_channel = f"<#{cfg['ia_channel_id']}>" if cfg.get("ia_channel_id") else "Não definido"
    daily_channel = f"<#{cfg['daily_channel_id']}>" if cfg.get("daily_channel_id") else "Não definido"
    log_channel = f"<#{cfg['log_channel_id']}>" if cfg.get("log_channel_id") else "Não definido"
    embed = neutral_embed(
        f"{EMOJIS['ok']} Status Bot",
        f"**Cargo dono:** {owner_role}\n"
        f"**Canal IA:** {ia_channel}\n"
        f"**Canal avisos:** {daily_channel}\n"
        f"**Canal logs:** {log_channel}\n"
        f"**Respostas IA:** {ia_total}\n"
        f"**Avisos diários:** {daily_total}\n"
        f"**Segurança:** {'Ativada' if cfg['security']['enabled'] else 'Desativada'}",
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="backup", description="Mostra um backup das configurações em JSON.")
async def backup(interaction: discord.Interaction):
    if not await require_owner(interaction):
        return
    cfg = get_config(interaction.guild.id)
    with db() as con:
        ia = [dict(r) for r in con.execute("SELECT title, body, keywords, image_url FROM ia_messages WHERE guild_id = ?", (interaction.guild.id,))]
        daily = [dict(r) for r in con.execute("SELECT title, body, image_url, send_time, timezone, enabled FROM daily_messages WHERE guild_id = ?", (interaction.guild.id,))]
    payload = json.dumps({"config": cfg, "ia_messages": ia, "daily_messages": daily}, indent=2, ensure_ascii=False)
    if len(payload) > 1800:
        payload = payload[:1800] + "\n..."
    await interaction.response.send_message(f"```json\n{payload}\n```", ephemeral=True)


@bot.tree.command(name="testemensagem", description="Testa uma mensagem IA ou aviso simples.")
async def testemensagem(interaction: discord.Interaction, titulo: str = "Teste", texto: str = "Mensagem de teste do bot."):
    if not await require_owner(interaction):
        return
    await interaction.response.send_message(embed=neutral_embed(f"{EMOJIS['check']} {titulo}", texto), ephemeral=True)


@bot.tree.command(name="ajuda", description="Mostra a central de comandos.")
async def ajuda(interaction: discord.Interaction):
    embed = neutral_embed(
        f"{EMOJIS['ok']} Central de comandos",
        "`/dono` definir cargo dono\n"
        "`/iabot` respostas por palavras-chave\n"
        "`/configbot` avisos diários\n"
        "`/seguranca` proteções anti-spam\n"
        "`/antispam` atalho de segurança\n"
        "`/logs` definir canal de logs\n"
        "`/canalbot` definir canal do IA Bot\n"
        "`/statusbot` status geral\n"
        "`/backup` backup em JSON\n"
        "`/manutencao` alternar manutenção\n"
        "`/palavrasbloqueadas` configurar palavras\n"
        "`/cargosignorados` ignorar cargos\n"
        "`/canaisignorados` ignorar canais\n"
        "`/avisos` painel de avisos\n"
        "`/listaravisos` listar avisos\n"
        "`/removeraviso` remover aviso\n"
        "`/testemensagem` testar embed\n\n"
        f"Usuários usam `{PREFIX} sua dúvida` no canal configurado.",
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


if __name__ == "__main__":
    init_db()
    token = os.getenv("DISCORD_TOKEN")
    if not token or token == "COLOQUE_SEU_TOKEN_AQUI":
        raise RuntimeError("Coloque o token do bot no arquivo .env em DISCORD_TOKEN.")
    bot.run(token)
