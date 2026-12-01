import asyncio
import logging
from pathlib import Path

import discord

from config import config_get, config_get_full, config_save


logger = logging.getLogger(__name__)


class ReactionRoles:
    def __init__(self, client):
        self.client = client
        self.lock = asyncio.Lock()

    def get_config(self):
        return config_get(["ReactionRoles"]) or {}

    @staticmethod
    def decode_emoji(emoji):
        if "\\u" in emoji:
            return emoji.encode("utf-8").decode("unicode_escape")

        return emoji

    def get_role_id(self, emoji):
        mappings = self.get_config().get("EmojisToRoles", {})

        for emoji_id, role_id in mappings.items():
            if self.decode_emoji(emoji_id) == str(emoji):
                return int(role_id)

        return None

    def is_role_message(self, payload):
        config = self.get_config()

        return (
            config.get("Enabled", True)
            and payload.message_id == config.get("MessageId")
            and payload.channel_id == config.get("ChannelId")
        )

    async def refresh(self):
        async with self.lock:
            config = self.get_config()

            if not config.get("Enabled", True):
                return None

            channel_id = config.get("ChannelId", 0)
            message_id = config.get("MessageId", 0)
            path = config.get("Path", "/code/reactionroles.md")

            if not channel_id:
                return None

            content = Path(path).read_text(
                encoding="utf-8"
            ).strip()

            if not content or len(content) > 2000:
                raise ValueError(
                    "Reaction role message must contain "
                    "between 1 and 2000 characters."
                )

            channel = self.client.get_channel(channel_id)

            if channel is None:
                channel = await self.client.fetch_channel(
                    channel_id
                )

            message = None

            if message_id:
                try:
                    message = await channel.fetch_message(
                        message_id
                    )
                except discord.NotFound:
                    pass

            # Only manage messages created by Helga.
            if (
                message is not None
                and message.author.id != self.client.user.id
            ):
                message = None

            # Create the message if it does not exist.
            if message is None:
                message = await channel.send(
                    content,
                    allowed_mentions=discord.AllowedMentions.none()
                )

                config_get_full()["ReactionRoles"][
                    "MessageId"
                ] = message.id

                config_save()

                logger.info(
                    "Created reaction role message: %s",
                    message.id
                )

            # Edit instead of replacing existing messages.
            elif message.content != content:
                await message.edit(
                    content=content,
                    allowed_mentions=discord.AllowedMentions.none()
                )

            # Remove reactions that are not configured.
            allowed_emojis = {
                self.decode_emoji(emoji)
                for emoji in config.get("EmojisToRoles", {})
            }

            for reaction in message.reactions:
                if str(reaction.emoji) not in allowed_emojis:
                    try:
                        await message.clear_reaction(reaction.emoji)
                    except discord.HTTPException:
                        logger.exception(
                            "Failed to clear unauthorized reaction %s",
                            reaction.emoji
                        )

            # Add configured reactions shown in the Markdown.
            existing = {
                str(reaction.emoji)
                for reaction in message.reactions
                if reaction.me
            }

            for emoji_id in config.get("EmojisToRoles", {}):
                emoji = self.decode_emoji(emoji_id)

                if emoji not in content:
                    continue

                if emoji not in existing:
                    try:
                        await message.add_reaction(emoji)
                    except discord.HTTPException:
                        logger.exception(
                            "Failed to add reaction %s", emoji
                        )

            return message

    async def handle_reaction(self, payload, add=True):
        if not self.is_role_message(payload):
            return

        # Ignore Helga's own reactions.
        if payload.user_id == self.client.user.id:
            return


        role_id = self.get_role_id(payload.emoji)
        if role_id is None:
            if add:
                try:
                    channel = self.client.get_channel(payload.channel_id)

                    if channel is None:
                        channel = await self.client.fetch_channel(
                            payload.channel_id
                        )

                    message = await channel.fetch_message(
                        payload.message_id
                    )

                    await message.clear_reaction(payload.emoji)

                except discord.HTTPException:
                    logger.exception(
                        "Failed to remove unauthorized reaction %s",
                        payload.emoji
                    )

            return

        guild = self.client.get_guild(payload.guild_id)

        if guild is None:
            return

        role = guild.get_role(role_id)

        if role is None:
            return

        member = getattr(payload, "member", None)

        if member is None:
            member = guild.get_member(payload.user_id)

        if member is None:
            try:
                member = await guild.fetch_member(
                    payload.user_id
                )
            except discord.NotFound:
                return

        if member.bot:
            return

        try:
            if add:
                await member.add_roles(
                    role,
                    reason="Reaction role added"
                )
            else:
                await member.remove_roles(
                    role,
                    reason="Reaction role removed"
                )

        except discord.HTTPException:
            logger.exception(
                "Failed to update reaction role %s for %s",
                role_id,
                member.id
            )

    async def handle_message_delete(self, payload):
        if self.is_role_message(payload):
            await self.refresh()