import asyncio
import io
import logging
import os
import random
import shutil
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
from google import genai
from PIL import Image, ImageDraw

from storage import VoiceTimeStore

load_dotenv()

DISCORD_TOKEN = os.getenv('DISCORD_TOKEN')
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')
GEMINI_MODEL = os.getenv('GEMINI_MODEL') or 'gemini-3.8-flash'
DATABASE_PATH = os.getenv('DATABASE_PATH') or str(Path(__file__).with_name('bot.db'))

REQUIRED_HOURS_FOR_CERT = 400.0
AI_TIMEOUT_SECONDS = 60
MAX_AI_MESSAGES = 5
MAX_QUEUE_LENGTH = 50
# YouTube audio links expire, so look a song up again if it waited longer than this.
STREAM_URL_MAX_AGE = 30 * 60

log = logging.getLogger('skoefiebot')


# ---------- AI helpers ----------

gemini_client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


async def ask_gemini(prompt):
    if gemini_client is None:
        raise RuntimeError('GEMINI_API_KEY is not set')
    response = await asyncio.wait_for(
        gemini_client.aio.models.generate_content(model=GEMINI_MODEL, contents=prompt),
        timeout=AI_TIMEOUT_SECONDS,
    )
    return (response.text or '').strip()


def split_message(text, limit=2000):
    """Split long text into Discord-sized pieces, on a line or word break where possible."""
    parts = []
    while len(text) > limit:
        cut = text.rfind('\n', 1, limit)
        if cut == -1:
            cut = text.rfind(' ', 1, limit)
        if cut == -1:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts


# ---------- Bot ----------

class ERPBot(commands.Bot):
    def __init__(self):
        # The default intents cover everything used here, so no privileged
        # intents have to be enabled in the Discord developer portal.
        super().__init__(
            command_prefix=commands.when_mentioned,
            help_command=None,
            intents=discord.Intents.default(),
            allowed_mentions=discord.AllowedMentions.none(),
            allowed_contexts=app_commands.AppCommandContext(guild=True),
        )
        self.tree.error(self.on_app_command_error)

    async def setup_hook(self):
        await self.add_cog(OnboardingCog(self))
        await self.add_cog(VoiceTrackingCog(self))
        await self.add_cog(AICog(self))
        await self.add_cog(WheelCog(self))
        await self.add_cog(MusicCog(self))
        await self.tree.sync()
        log.info('Commands are synced')

    async def on_ready(self):
        log.info('Logged in as %s in %d server(s)', self.user, len(self.guilds))

    async def on_app_command_error(self, interaction, error):
        if isinstance(error, app_commands.CommandOnCooldown):
            message = f'Slow down! Try again in {error.retry_after:.0f} seconds.'
        else:
            log.error('Command failed', exc_info=error)
            message = 'Something went wrong. Please try again later.'
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            log.warning('Could not send the error message to the user')


# ---------- Onboarding ----------

class ApplicationModal(discord.ui.Modal, title='Server Registration'):
    is_campus = discord.ui.TextInput(
        label='Are you from Belgium Campus? (Yes/No)',
        placeholder='Yes or No',
        required=True,
        max_length=4
    )
    genre = discord.ui.TextInput(
        label='What is your nickname genre?',
        placeholder='e.g., Household Appliances, Military, Cars',
        required=True,
        max_length=50
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        is_bc = self.is_campus.value.strip().lower() in ['yes', 'y', 'yeah']
        role_name = "KomKol" if is_bc else "Kakmerk"
        nickname = await self.generate_nickname(self.genre.value.strip())

        role = discord.utils.get(interaction.guild.roles, name=role_name)
        if role is None:
            role_message = f"I couldn't find a role called **{role_name}**, so ask an admin to create it."
        else:
            try:
                await interaction.user.add_roles(role)
                role_message = f"You've been assigned the **{role_name}** role."
            except discord.HTTPException as e:
                log.warning('Could not assign role %s: %s', role_name, e)
                role_message = (
                    f"I couldn't give you the **{role_name}** role. An admin needs to give me the "
                    "Manage Roles permission and move my role above it."
                )

        try:
            await interaction.user.edit(nick=nickname)
            name_message = f"Your autogenerated name is **{nickname}**."
        except discord.HTTPException as e:
            log.warning('Could not change nickname: %s', e)
            name_message = (
                f"I couldn't change your nickname to **{nickname}**. My role must be higher than yours "
                "(and nobody can change the server owner's nickname)."
            )

        await interaction.followup.send(f"Welcome! {role_message} {name_message}", ephemeral=True)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await interaction.client.on_app_command_error(interaction, error)

    @staticmethod
    async def generate_nickname(genre):
        ai_prompt = (
            f"Generate a single, absurd Discord nickname based on this genre: '{genre}'. "
            "It MUST sound like a highly specific appliance, vehicle, technical object, or weird item. "
            "Examples of the vibe: 'Hisense 1000W Microwave', 'Cowbell Intensifier 5000', "
            "'Renault Kwid 0.8 STD', 'Zeiss Winkel Microscope'. "
            "Return ONLY the generated name, nothing else. Maximum 30 characters."
        )
        try:
            answer = await ask_gemini(ai_prompt)
        except Exception:
            log.exception('Nickname generation failed')
            answer = ''
        # Collapse line breaks, because nicknames must be a single line.
        name = ' '.join(answer.replace('"', '').split())[:32].strip()
        return name or f"{genre[:10]} 3000"


class OnboardingCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="apply", description="Apply for your server role and autogenerated name")
    @app_commands.checks.cooldown(1, 30, key=lambda i: (i.guild_id, i.user.id))
    async def apply(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ApplicationModal())


# ---------- Voice hours ----------

class VoiceTrackingCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.store = VoiceTimeStore(DATABASE_PATH)
        # (guild_id, user_id) -> time up to which this member's voice time is saved
        self.active_sessions = {}

    async def cog_load(self):
        self.autosave.start()

    async def cog_unload(self):
        self.autosave.cancel()
        self.save_sessions()
        self.store.close()

    def save_sessions(self):
        """Save the time everyone has spent in voice since the last save."""
        now = time.monotonic()
        entries = [
            (guild_id, user_id, now - since)
            for (guild_id, user_id), since in self.active_sessions.items()
        ]
        if entries:
            self.store.add_many(entries)
            for key in self.active_sessions:
                self.active_sessions[key] = now

    # Saving every minute means a crash loses at most a minute of time.
    @tasks.loop(minutes=1)
    async def autosave(self):
        try:
            self.save_sessions()
        except Exception:
            log.exception('Could not save voice time, will retry in a minute')

    @commands.Cog.listener()
    async def on_ready(self):
        """Pick up members who joined or left voice while the bot was offline."""
        self.save_sessions()
        in_voice = set()
        for guild in self.bot.guilds:
            for channel in [*guild.voice_channels, *guild.stage_channels]:
                for user_id in channel.voice_states:
                    member = guild.get_member(user_id)
                    if member is None or not member.bot:
                        in_voice.add((guild.id, user_id))
        now = time.monotonic()
        self.active_sessions = {key: self.active_sessions.get(key, now) for key in in_voice}

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if member.bot:
            return
        key = (member.guild.id, member.id)
        if after.channel is not None:
            self.active_sessions.setdefault(key, time.monotonic())
        elif key in self.active_sessions:
            self.save_sessions()
            del self.active_sessions[key]

    @app_commands.command(name="certificate", description="Generate a certificate if you have enough VC hours")
    async def get_certificate(self, interaction: discord.Interaction):
        self.save_sessions()
        hours = self.store.get(interaction.guild_id, interaction.user.id) / 3600

        if hours < REQUIRED_HOURS_FOR_CERT:
            await interaction.response.send_message(f"You only have {hours:.1f}/{REQUIRED_HOURS_FOR_CERT} hours. Keep chatting!", ephemeral=True)
            return

        img = Image.new('RGB', (800, 600), color=(43, 45, 49))
        draw = ImageDraw.Draw(img)

        draw.text((250, 150), "CERTIFICATE OF ACTIVITY", fill=(255, 215, 0), font_size=30)
        draw.text((200, 250), f"Awarded to: {interaction.user.display_name}", fill=(255, 255, 255), font_size=40)
        draw.text((280, 400), f"For completing {hours:.1f} hours of VC", fill=(200, 200, 200), font_size=20)

        buffer = io.BytesIO()
        img.save(buffer, format='PNG')
        buffer.seek(0)

        file = discord.File(buffer, filename="certificate.png")
        await interaction.response.send_message(file=file)

    @app_commands.command(name="leaderboard", description="Show who has spent the most time in voice chat")
    async def leaderboard(self, interaction: discord.Interaction):
        self.save_sessions()
        rows = self.store.top(interaction.guild_id)
        if not rows:
            await interaction.response.send_message("No voice time recorded yet.", ephemeral=True)
            return
        lines = [
            f"**{place}.** <@{user_id}>: {seconds / 3600:.1f} hours"
            for place, (user_id, seconds) in enumerate(rows, start=1)
        ]
        embed = discord.Embed(title="🏆 Voice chat leaderboard", description="\n".join(lines), color=0xFFD700)
        await interaction.response.send_message(embed=embed)


# ---------- AI ----------

class AICog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="ask", description="Ask the server AI assistant a question")
    @app_commands.checks.cooldown(1, 10, key=lambda i: i.user.id)
    async def ask_ai(self, interaction: discord.Interaction, question: app_commands.Range[str, 1, 2000]):
        await interaction.response.defer()
        try:
            answer = await ask_gemini(question)
        except Exception:
            log.exception('Gemini request failed')
            await interaction.followup.send("I couldn't reach the AI right now. Please try again later.")
            return

        if not answer:
            await interaction.followup.send("The AI didn't have an answer for that one.")
            return
        for part in split_message(answer)[:MAX_AI_MESSAGES]:
            await interaction.followup.send(part)


# ---------- Wheel ----------

class WheelCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="spin", description="Spin a wheel! Separate options with commas")
    async def spin(self, interaction: discord.Interaction, options: app_commands.Range[str, 1, 1500]):
        choices = [choice.strip() for choice in options.split(',') if choice.strip()]
        if len(choices) < 2:
            await interaction.response.send_message("Please provide at least 2 options separated by commas.", ephemeral=True)
            return

        result = random.choice(choices)
        await interaction.response.send_message(f"🎡 **Spinning the wheel...**\n\n🎯 The wheel landed on: **{result}**!")


# ---------- Music ----------

YTDL_OPTIONS = {
    'format': 'bestaudio/best',
    'noplaylist': True,
    'playlist_items': '1',
    'quiet': True,
    # Never let yt-dlp open anything other than YouTube.
    'allowed_extractors': ['youtube.*'],
    # YouTube support needs one of these JavaScript runtimes to be installed.
    'js_runtimes': {'deno': {}, 'node': {}},
}
FFMPEG_OPTIONS = {
    'before_options': '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5',
    'options': '-vn',
}


class SongError(Exception):
    """A problem with a song that is safe to show to the user."""


@dataclass
class Song:
    title: str
    page_url: str
    stream_url: str
    found_at: float


def youtube_query(text):
    """Turn what the user typed into something yt-dlp can look up on YouTube."""
    text = text.strip()
    if not text.lower().startswith(('http://', 'https://')):
        return f'ytsearch1:{text}'
    try:
        host = (urlparse(text).hostname or '').lower()
    except ValueError:
        host = ''
    if host == 'youtu.be' or host == 'youtube.com' or host.endswith('.youtube.com'):
        return text
    raise SongError("I can only play YouTube links. You can also just type the name of a song.")


def find_song(query):
    """Look up a song. This blocks, so run it in a thread."""
    try:
        with yt_dlp.YoutubeDL(dict(YTDL_OPTIONS)) as ytdl:
            data = ytdl.extract_info(query, download=False)
    except yt_dlp.utils.YoutubeDLError as e:
        log.warning('YouTube lookup failed: %s', e)
        raise SongError("I couldn't load that from YouTube. It may be unavailable, or YouTube may be blocking me.") from e

    if data and 'entries' in data:
        data = next((entry for entry in data['entries'] if entry), None)
    if not data or not data.get('url'):
        raise SongError("I couldn't find that song.")
    return Song(
        title=data.get('title') or 'Unknown title',
        page_url=data.get('webpage_url') or query,
        stream_url=data['url'],
        found_at=time.monotonic(),
    )


class GuildMusic:
    """The queue and playback state of one server."""

    def __init__(self):
        self.queue = deque()
        self.current = None
        self.text_channel = None
        self.connect_lock = asyncio.Lock()
        self.play_lock = asyncio.Lock()


class MusicCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.states = {}

    def state(self, guild):
        return self.states.setdefault(guild.id, GuildMusic())

    async def connect(self, guild, channel):
        """Join the channel, or raise SongError with the reason we can't."""
        state = self.state(guild)
        async with state.connect_lock:
            voice_client = guild.voice_client
            if voice_client and voice_client.is_connected():
                if voice_client.channel == channel:
                    return
                if state.current or state.queue:
                    raise SongError(f"I'm already playing music in {voice_client.channel.mention}.")
                await voice_client.move_to(channel)
                return
            if voice_client:
                await voice_client.disconnect(force=True)
            state.queue.clear()
            state.current = None
            try:
                await channel.connect(timeout=20)
            except Exception as e:
                log.exception('Could not join voice')
                raise SongError("I couldn't join your voice channel. Check that I have the Connect and Speak permissions.") from e

    async def play_next(self, guild):
        """Start the next queued song, unless something is already playing."""
        state = self.state(guild)
        async with state.play_lock:
            while state.queue:
                voice_client = guild.voice_client
                if not voice_client or not voice_client.is_connected():
                    return
                if voice_client.is_playing() or voice_client.is_paused():
                    return

                song = state.queue.popleft()
                state.current = song
                try:
                    if time.monotonic() - song.found_at > STREAM_URL_MAX_AGE:
                        song = await asyncio.to_thread(find_song, song.page_url)
                        if guild.voice_client is not voice_client or not voice_client.is_connected():
                            return  # /stop was used while we were looking the song up
                        state.current = song
                    source = discord.FFmpegPCMAudio(song.stream_url, **FFMPEG_OPTIONS)
                    voice_client.play(source, after=lambda error: self.song_finished(guild, song, error))
                except (SongError, discord.DiscordException) as e:
                    log.warning('Skipping %s: %s', song.title, e)
                    state.current = None
                    await self.announce(state, f"Could not play **{song.title}**, skipping it.")
                    continue
                await self.announce(state, f"🎶 Now playing: **{song.title}**")
                return

    def song_finished(self, guild, song, error):
        # discord.py calls this from its audio thread, so hop back to the bot's loop.
        if error:
            log.error('Playback error', exc_info=error)
        if not self.bot.loop.is_closed():
            asyncio.run_coroutine_threadsafe(self.after_song(guild, song), self.bot.loop)

    async def after_song(self, guild, song):
        state = self.state(guild)
        if state.current is song:
            state.current = None
        await self.play_next(guild)

    async def announce(self, state, message):
        try:
            await state.text_channel.send(message)
        except discord.HTTPException:
            log.warning('Could not post a music message in the text channel')

    @app_commands.command(name="play", description="Play a song from YouTube, or add it to the queue")
    @app_commands.describe(song="A YouTube link or the name of a song")
    @app_commands.checks.cooldown(1, 5, key=lambda i: (i.guild_id, i.user.id))
    async def play(self, interaction: discord.Interaction, song: app_commands.Range[str, 1, 300]):
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("You must be in a voice channel first!", ephemeral=True)
            return
        if shutil.which('ffmpeg') is None:
            log.error('FFmpeg is not installed or not on the PATH')
            await interaction.response.send_message("Music isn't set up yet: FFmpeg is missing on my computer.", ephemeral=True)
            return

        guild = interaction.guild
        state = self.state(guild)
        channel = interaction.user.voice.channel
        await interaction.response.defer()
        try:
            query = youtube_query(song)
            if len(state.queue) >= MAX_QUEUE_LENGTH:
                raise SongError("The queue is full. Try again after a few songs.")
            found = await asyncio.to_thread(find_song, query)
            await self.connect(guild, channel)
        except SongError as e:
            await interaction.followup.send(str(e))
            return

        state.text_channel = interaction.channel
        state.queue.append(found)
        await interaction.followup.send(f"➕ Added to the queue: **{found.title}**")
        await self.play_next(guild)

    @app_commands.command(name="skip", description="Skip the current song")
    async def skip(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client and (voice_client.is_playing() or voice_client.is_paused()):
            voice_client.stop()  # This triggers song_finished, which starts the next song.
            await interaction.response.send_message("⏭️ Skipped.")
        else:
            await interaction.response.send_message("Nothing is playing.", ephemeral=True)

    @app_commands.command(name="pause", description="Pause the music")
    async def pause(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client and voice_client.is_playing():
            voice_client.pause()
            await interaction.response.send_message("⏸️ Paused. Use /resume to continue.")
        else:
            await interaction.response.send_message("Nothing is playing.", ephemeral=True)

    @app_commands.command(name="resume", description="Resume the music")
    async def resume(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client and voice_client.is_paused():
            voice_client.resume()
            await interaction.response.send_message("▶️ Resumed.")
        else:
            await interaction.response.send_message("Nothing is paused.", ephemeral=True)

    @app_commands.command(name="queue", description="Show the current song and what's next")
    async def show_queue(self, interaction: discord.Interaction):
        state = self.state(interaction.guild)
        lines = []
        if state.current:
            lines.append(f"🎶 Now playing: **{state.current.title}**")
        upcoming = list(state.queue)
        lines += [f"{number}. {song.title}" for number, song in enumerate(upcoming[:10], start=1)]
        if len(upcoming) > 10:
            lines.append(f"...and {len(upcoming) - 10} more")
        if not lines:
            await interaction.response.send_message("The queue is empty.", ephemeral=True)
            return
        await interaction.response.send_message("\n".join(lines))

    @app_commands.command(name="stop", description="Stop the music, clear the queue and leave")
    async def stop(self, interaction: discord.Interaction):
        voice_client = interaction.guild.voice_client
        if voice_client:
            state = self.state(interaction.guild)
            state.queue.clear()
            state.current = None
            await interaction.response.send_message("Disconnected.")
            await voice_client.disconnect(force=True)
        else:
            await interaction.response.send_message("I'm not in a voice channel.", ephemeral=True)


def main():
    if not DISCORD_TOKEN:
        raise SystemExit('DISCORD_TOKEN is missing. Copy .env.example to .env and fill it in.')
    if not GEMINI_API_KEY:
        print('Warning: GEMINI_API_KEY is missing, so /ask will not work.')
    ERPBot().run(DISCORD_TOKEN, root_logger=True)


if __name__ == '__main__':
    main()
