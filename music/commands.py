import asyncio
import random

import discord
from discord import app_commands
from discord.ext import commands

from config import extract_playlist_info, is_youtube_url, logger
from music.player import Track, get_player, players


async def connect_player(
    interaction: discord.Interaction,
) -> "GuildPlayer | None":
    if interaction.guild is None:
        await interaction.followup.send(
            "Not in a server",
            ephemeral=True,
        )
        return None

    if not isinstance(interaction.user, discord.Member):
        await interaction.followup.send(
            "Could not get discord user",
            ephemeral=True,
        )
        return None

    voice_state = interaction.user.voice
    channel = voice_state.channel if voice_state else None

    if channel is None:
        await interaction.followup.send(
            "Get in a voice channel",
            ephemeral=True,
        )
        return None

    player = get_player(interaction.guild)

    try:
        if player.voice and player.voice.is_connected():
            if player.voice.channel != channel:
                await interaction.followup.send(
                    "The bot is already in use",
                    ephemeral=True,
                )
                return None
        else:
            player.voice = await channel.connect()

        return player

    except (discord.ClientException, asyncio.TimeoutError):
        logger.exception("Could not join")

        await interaction.followup.send(
            "Could not join",
            ephemeral=True,
        )
        return None


def get_playlist_tracks(info: dict, requester: str) -> list[Track]:
    tracks = []

    for entry in info.get("entries") or []:
        if not entry:
            continue

        video_url = entry.get("webpage_url")

        if not video_url:
            video_id = entry.get("id")

            if video_id:
                video_url = f"https://www.youtube.com/watch?v={video_id}"

        if not video_url:
            entry_url = entry.get("url")

            if isinstance(entry_url, str) and entry_url.startswith(
                ("http://", "https://")
            ):
                video_url = entry_url

        if not video_url:
            continue

        tracks.append(
            Track(
                url=video_url,
                title=entry.get("title") or "Unrecognized",
                requester=requester,
            )
        )

    return tracks

class QueuePagination(discord.ui.View):
    TRACKS_PER_PAGE = 10

    def __init__(
        self,
        interaction: discord.Interaction,
        player,
    ):
        super().__init__(timeout=300)

        self.owner_id = interaction.user.id
        self.player = player
        self.page = 0

        self.update_buttons()

    def get_pages(self):
        return max(
            1,
            (len(self.player.queue) + self.TRACKS_PER_PAGE - 1)
            // self.TRACKS_PER_PAGE,
        )

    def update_buttons(self):
        total_pages = self.get_pages()

        self.previous_button.disabled = self.page <= 0
        self.next_button.disabled = self.page >= total_pages - 1

    def build_embed(self):
        embed = discord.Embed(
            title="🎵 Music Queue",
            color=discord.Color.blurple(),
        )

        if self.player.current:
            embed.add_field(
                name="Now playing",
                value=f"🎶 {self.player.current.title}",
                inline=False,
            )

        tracks = list(self.player.queue)
        total_tracks = len(tracks)
        total_pages = self.get_pages()

        start = self.page * self.TRACKS_PER_PAGE
        end = start + self.TRACKS_PER_PAGE
        page_tracks = tracks[start:end]

        if page_tracks:
            queue_lines = [
                f"`{start + index + 1}.` {track.title}"
                for index, track in enumerate(page_tracks)
            ]

            embed.add_field(
                name=f"Up next · {total_tracks} tracks",
                value="\n".join(queue_lines),
                inline=False,
            )
        elif not self.player.current:
            embed.description = "The queue is empty."

        embed.set_footer(
            text=f"Page {self.page + 1}/{total_pages} · {total_tracks} tracks queued"
        )

        return embed

    async def interaction_check(
        self,
        interaction: discord.Interaction,
    ) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Only the user who opened this queue can navigate it.",
                ephemeral=True,
            )
            return False

        return True

    @discord.ui.button(
        label="Previous",
        emoji="◀️",
        style=discord.ButtonStyle.secondary,
    )
    async def previous_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        self.page = max(0, self.page - 1)
        self.update_buttons()

        await interaction.response.edit_message(
            embed=self.build_embed(),
            view=self,
        )

    @discord.ui.button(
        label="Next",
        emoji="▶️",
        style=discord.ButtonStyle.secondary,
    )
    async def next_button(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ):
        self.page = min(
            self.get_pages() - 1,
            self.page + 1,
        )
        self.update_buttons()

        await interaction.response.edit_message(
            embed=self.build_embed(),
            view=self,
        )

    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True

def register_commands(bot: commands.Bot):

    @bot.tree.command(
        name="play",
        description="Adds a youtube link to the queue.",
    )
    @app_commands.describe(url="Direct youtube link")
    @app_commands.guild_only()
    async def play(interaction: discord.Interaction, url: str):
        await interaction.response.defer(thinking=True)

        if not is_youtube_url(url):
            await interaction.followup.send(
                "Provide a valid youtube link",
                ephemeral=True,
            )
            return

        player = await connect_player(interaction)

        if player is None:
            return

        # Prevent a pending idle disconnect during /play.
        player.cancel_idle_disconnect()

        try:
            info = await asyncio.to_thread(extract_playlist_info, url)

            if info.get("_type") in {"playlist", "multi_video"}:
                tracks = get_playlist_tracks(
                    info,
                    interaction.user.display_name,
                )

                if not tracks:
                    await interaction.followup.send(
                        "No playable videos found in this playlist.",
                        ephemeral=True,
                    )
                    return

                player.queue.extend(tracks)

                was_idle = (
                    player.current is None
                    and not player.voice.is_playing()
                    and not player.voice.is_paused()
                )

                if was_idle:
                    await player.play_next()

                await interaction.followup.send(
                    f"➕ **Playlist added:** {info.get('title') or 'YouTube playlist'}\n"
                    f"{len(tracks)} tracks added to the queue."
                )

            else:
                track = Track(
                    url=info.get("webpage_url") or url,
                    title=info.get("title") or "Unrecognized",
                    requester=interaction.user.display_name,
                )

                player.queue.append(track)

                was_idle = (
                    player.current is None
                    and not player.voice.is_playing()
                    and not player.voice.is_paused()
                )

                if was_idle:
                    await player.play_next()

                if player.current is track:
                    message = f"🎵 **Playing :** {track.title}"
                else:
                    position = len(player.queue)
                    message = (
                        f"➕ **Queued :** {track.title}\n"
                        f"in queue : {position}"
                    )

                await interaction.followup.send(message)

        except Exception:
            await player.play_next()

            logger.exception("Could not add link")

            await interaction.followup.send(
                "Could not get link "
                "Might not be supported",
                ephemeral=True,
            )

    @bot.tree.command(
        name="pause",
        description="Pause",
    )
    @app_commands.guild_only()
    async def pause(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)

        if player and player.voice and player.voice.is_playing():
            player.voice.pause()
            await interaction.response.send_message("⏸️ Paused")
        else:
            await interaction.response.send_message(
                "Not playing",
                ephemeral=True,
            )

    @bot.tree.command(
        name="resume",
        description="Resume",
    )
    @app_commands.guild_only()
    async def resume(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)

        if player and player.voice and player.voice.is_paused():
            player.voice.resume()
            await interaction.response.send_message("▶️ Resumed")
        else:
            await interaction.response.send_message(
                "Not paused",
                ephemeral=True,
            )

    @bot.tree.command(
        name="queue",
        description="Show queue",
    )
    @app_commands.guild_only()
    async def queue_command(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)

        if player is None:
            await interaction.response.send_message(
                "Empty queue",
                ephemeral=True,
            )
            return

        view = QueuePagination(interaction, player)

        await interaction.response.send_message(
            embed=view.build_embed(),
            view=view,
        )

    @bot.tree.command(
        name="shuffle",
        description="Shuffle the queue",
    )
    @app_commands.guild_only()
    async def shuffle(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)

        if player is None or not player.queue:
            await interaction.response.send_message(
                "Nothing to shuffle",
                ephemeral=True,
            )
            return

        tracks = list(player.queue)
        random.shuffle(tracks)

        player.queue.clear()
        player.queue.extend(tracks)

        await interaction.response.send_message(
            f"🔀 Shuffled {len(tracks)} tracks"
        )

    @bot.tree.command(
        name="skip",
        description="Skip",
    )
    @app_commands.guild_only()
    async def skip(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)

        if (
            player
            and player.voice
            and (
                player.voice.is_playing()
                or player.voice.is_paused()
            )
        ):
            player.voice.stop()
            await interaction.response.send_message("⏭️ Skipped")
        else:
            await interaction.response.send_message(
                "Not playing",
                ephemeral=True,
            )

    @bot.tree.command(
        name="stop",
        description="Stop and clear queue",
    )
    @app_commands.guild_only()
    async def stop(interaction: discord.Interaction):
        player = players.get(interaction.guild_id)

        if player is None:
            await interaction.response.send_message(
                "Not playing",
                ephemeral=True,
            )
            return

        await player.stop()

        await interaction.response.send_message(
            "⏹️ Stopped and cleared queue"
        )
