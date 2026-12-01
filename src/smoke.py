import os
import string
import discord
import asyncio
import urllib.parse
import random
import constants
import traceback
import json
import re
from copy import deepcopy
from datetime import datetime
from config import *
from mediusapi import get_active_games, get_players_online, DEADLOCKED_API_NAME, UYA_API_NAME, UYA_TEST_API_NAME
from uya_parsers import mapParser, timeParser, gamerulesParser, weaponParserNew


def parse_icon(icon, game):
  emoji = icon.get("Emoji")
  if not emoji:
    return None
  # Skip placeholders such as <:uyawepn60:> until real Discord IDs are configured.
  if emoji.startswith(("<:", "<a:")) and not re.fullmatch(r"<a?:[A-Za-z0-9_]+:[0-9]+>", emoji):
    return None
  field = icon.get("Field")
  if field is not None:
    value = game.get(field)
    if value is None:
      return None
    if "Mask" in icon:
      try:
        mask = int(icon["Mask"])
        matched = (int(value) & mask) == 0 if icon.get("Inverted", False) else (int(value) & mask) != 0
        if not matched:
          return None
      except (TypeError, ValueError):
        return None
    if "Value" in icon and str(value) != str(icon["Value"]):
      return None
  return f'{emoji} \u200B '

def get_player_region_dl(smoke_config, player):
  app_id = player['AppId']

  # if logged into the NTSC server (dbuser SYSTEM)
  # and player has metadata
  # check if client is logged in from DZO client
  if 'Metadata' in player and player['DatabaseUser'] == 'SYSTEM':
    metadata = parse_metadata(player.get('Metadata'))
    if 'LastLoginClientType' in metadata and metadata['LastLoginClientType'] == 1:
      return '[DZO] '
    if 'LastLoginClientType' in metadata and metadata['LastLoginClientType'] == 2:
      return '[EMU] '
    
    return '[PS2] '

  # map app id to respective name
  app_id_key = str(app_id)
  if app_id_key in smoke_config["AppIds"]:
    return f'[{smoke_config["AppIds"][app_id_key]}]'.ljust(6, ' ')

  return None

def get_player_region(smoke_config, app_id):
  app_id_key = str(app_id)
  if app_id_key in smoke_config["AppIds"]:
    return f'[{smoke_config["AppIds"][app_id_key]}]'.ljust(6, ' ')

  return None

def get_player_region_uya(smoke_config, player):
  region = get_player_region(smoke_config, player["AppId"])

  # client type is saved to the account metadata by the uya plugin when the patch sends it
  # same values as deadlocked (0 = PS2, 2 = PCSX2)
  try:
    client_type = parse_metadata(player.get("Metadata")).get("LastLoginClientType")
  except (TypeError, ValueError, KeyError):
    client_type = None

  # players on an older patch only show their region
  platform = '[PS2]'
  if client_type == 2:
    platform = '[EMU]'
  elif client_type == 1:
    platform = '[HZN]'

  return f"{region or ''}{platform}"

def get_game_location(smoke_config, location_id):
  if "Locations" in smoke_config and smoke_config["Locations"] is not None and 0 <= location_id < len(smoke_config["Locations"]):
    return smoke_config["Locations"][location_id]

  return None

def filter_by_config(smoke_config, game_or_player):
  return str(game_or_player.get("AppId")) in smoke_config.get("AppIds", {}) and game_or_player.get("DatabaseUser") in smoke_config.get("Servers", [])

# creates a discord embed from a twitch stream
def parse_metadata(value):
  if isinstance(value, dict):
    return value
  if not value:
    return {}
  try:
    parsed = json.loads(value)
    return parsed if isinstance(parsed, dict) else {}
  except (TypeError, ValueError):
    return {}


def get_uya_mode(game):
  # Mirrors Horizon.Plugin.UYA.Game.GetGenericField3GameMode.
  field = int(game.get("GenericField3") or 0) & 0xffffffff
  rules = (((field >> 8) & 0xff) << 16) | (((field >> 16) & 0xff) << 8) | ((field >> 24) & 0xff)
  return {0: "Siege", 1: "Capture the Flag", 2: "Deathmatch"}.get((rules >> 19) & 3, "Unknown Mode")


def get_uya_game_info(game):
  # Fallback when plugin-generated Metadata.GameInfo is unavailable.
  limit_code = (int(game.get("GenericField7") or 0) >> 27) & 7
  lines = [f"Timelimit: {limit_code * 5} minutes" if limit_code else "Timelimit: None"]
  mode = get_uya_mode(game)
  if mode in ("Capture the Flag", "Deathmatch"):
    label = "Flags" if mode == "Capture the Flag" else "Kills"
    limit = int(game.get("GenericField1") or 0)
    lines.append(f"{label} to win: {limit if limit else 'None'}")
  return "\n".join(lines)


def get_uya_game_title(game, metadata, smoke_config):
  custom_mode = metadata.get("CustomGameMode")
  custom_map = metadata.get("CustomMap")
  mode = custom_mode or get_uya_mode(game)
  if custom_map:
    location = custom_map
  else:
    try:
      location = mapParser(game["GenericField3"])
    except (KeyError, TypeError, ValueError, IndexError):
      location = smoke_config.get("Levels", {}).get(str(game.get("GameLevel")), "Unknown Map")
  return f"{mode} at {location}"


def update_embed(smoke_config, players, games, embed: discord.Embed, is_uya=False):
  # Identical Discord layout for UYA and Deadlocked; only game decoding differs.
  embed.color = int(smoke_config["Color"], 0)
  embed.title = f'{smoke_config["Name"]} Server'
  embed.timestamp = datetime.now()
  embed.description = ''
  embed.set_thumbnail(url=smoke_config['Thumbnail'])
  embed.clear_fields()
  embed.set_footer(text='Last Updated')

  players = [p for p in players if filter_by_config(smoke_config, p)]
  games = [g for g in games if filter_by_config(smoke_config, g)]
  visible_players = [p for p in players if not (is_uya and (p.get("AccountName") or "").lower().startswith("cpu-"))]
  visible_players.sort(key=lambda p: p.get("AccountName") or "")
  if visible_players:
    tags = [(get_player_region_uya(smoke_config, p) if is_uya else get_player_region_dl(smoke_config, p)) or '' for p in visible_players]
    width = max(map(len, tags), default=0)
    names = [f'{tag.ljust(width)} {p["AccountName"]}' for tag, p in zip(tags, visible_players)]
    embed.add_field(name=f'Players Online - {len(visible_players)}', value='```\n' + '\n'.join(names) + '\n```', inline=False)

  embed.add_field(name='\u200B', value='Active Games:', inline=False)
  games.sort(key=lambda g: g.get("GameName") or '')
  shown_games = 0
  for game in games:
    game_players = [p for p in visible_players if p.get("GameId") is not None and p.get("GameId") == game.get("GameId")]
    status = game.get("WorldStatus")
    in_game = status == 'WorldActive'
    end_game = status == 'WorldClosed' and bool(game_players)
    if status not in ('WorldActive', 'WorldStaging') and not end_game:
      continue
    shown_games += 1
    metadata = parse_metadata(game.get("Metadata"))
    has_stats = in_game or end_game
    seconds = None
    if has_stats and game.get("GameStartDt"):
      try:
        started = datetime.fromisoformat(game["GameStartDt"].replace('Z', '+00:00'))
        now = datetime.now(started.tzinfo) if started.tzinfo else datetime.utcnow()
        seconds = max(0, int((now - started).total_seconds()))
      except (ValueError, TypeError):
        pass

    # UYA plugin already prefixes game names with [IG]; only DL needs Helga status tags.
    title = ('[IG] \u200B ' if in_game else '[END] \u200B ' if end_game else '') if not is_uya else ''
    for icon in smoke_config.get("Icons", []):
      title += parse_icon(icon, game) or ''
    game_name = (game.get("GameName") or '').strip()
    # UYA game names can carry the protocol's numeric prefix.
    if is_uya:
      game_name = re.sub(r'^(?:00000028\d{4}\s*)+|(?:\s+00000028\d{4})+\s*$', '', game_name).strip()
    title += f'{game_name} - ({len(game_players)}/{8 if is_uya else 10})'
    if not is_uya:
      location = metadata.get("Location")
      if isinstance(location, int):
        location_name = get_game_location(smoke_config, location)
        if location_name:
          title += f' [{location_name}]'
    if seconds is not None:
      title += f' @{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}'

    detail = '\u200B'
    for icon in smoke_config.get("SubIcons", []):
      detail += parse_icon(icon, game) or ''

    if is_uya:
      game_title = metadata.get("GameTitle") or get_uya_game_title(game, metadata, smoke_config)
      game_info = metadata.get("GameInfo") or get_uya_game_info(game)
    else:
      game_title = metadata.get("GameTitle")
      if not game_title:
        mode = metadata.get("CustomGameMode") or smoke_config.get("Rulesets", {}).get(str(game.get("RuleSet")))
        location = metadata.get("CustomMap") or smoke_config.get("Levels", {}).get(str(game.get("GameLevel")))
        game_title = f'{mode} at {location}' if mode and location else (mode or location or '')
      game_info = metadata.get("GameInfo")

    detail += '```\n' + (game_title or '')
    if game_info:
      detail += '\n' + str(game_info)
    detail += '\n```\n```\n'

    if metadata.get("PlayerInfo"):
      detail += str(metadata["PlayerInfo"]) + '\n'
    else:
      state = metadata.get("GameState") or {}
      teams = state.get("Teams") if isinstance(state, dict) else None
      if isinstance(teams, list) and teams:
        teams = sorted((t for t in teams if isinstance(t, dict)), key=lambda t: t.get("Score") or 0, reverse=True)
        teams_enabled = state.get("TeamsEnabled", False)
        for team in teams:
          team_players = sorted(team.get("Players") or [])
          score = team.get("Score", 0)
          if not teams_enabled and team_players:
            detail += f'\n{team_players[0]}' + (f' - {score}' if has_stats else '')
            for player_name in team_players[1:]:
              detail += f'\n  {player_name}'
          else:
            detail += f'\n{team.get("Name", "Team")}' + (f' - {score}' if has_stats else '')
            for player_name in team_players:
              detail += f'\n  {player_name}  '
      else:
        for player_name in sorted(p["AccountName"] for p in game_players):
          detail += f'\n  {player_name}  '
    detail += '```'
    embed.add_field(name=title, value=detail, inline=False)

  if shown_games == 0:
    embed.add_field(name='No Games', value='\u200B', inline=False)
  return embed


def update_embed_DL(smoke_config, players, games, embed: discord.Embed):
  return update_embed(smoke_config, players, games, embed, is_uya=False)


def update_embed_UYA(smoke_config, players, games, embed: discord.Embed):
  return update_embed(smoke_config, players, games, embed, is_uya=True)


# background task that polls api and creates/updates respective smoke messages in discord
async def smoke_task(client: discord.Client, smoke_config, index):
  await client.wait_until_ready()

  smoke_channels = deepcopy(smoke_config["Channels"])
  for smoke in smoke_channels:
    smoke["Channel"] = client.get_channel(smoke["ChannelId"])
    smoke["Message"] = None
    # A deleted/inaccessible message must not kill the whole polling task.
    try:
      if smoke["Channel"] is None:
        smoke["Channel"] = await client.fetch_channel(smoke["ChannelId"])
      if smoke.get("MessageId", 0) > 0:
        smoke["Message"] = await smoke["Channel"].fetch_message(smoke["MessageId"])
    except discord.NotFound:
      print(f'Smoke message {smoke.get("MessageId")} not found in channel {smoke["ChannelId"]}; will create a new one.')
    except (discord.Forbidden, discord.HTTPException):
      print(f'Unable to retrieve smoke message for channel {smoke["ChannelId"]}:')
      print(traceback.format_exc())

  embed: discord.Embed = discord.Embed()
  api = smoke_config["API"]

  # stagger smokes
  await asyncio.sleep(5 * index)

  while not client.is_closed():
    if not client.is_ws_ratelimited():
      try:
        # Use run_in_executor for compatibility with Python 3.8 and newer.
        # Keep blocking API requests off the Discord event loop.
        loop = asyncio.get_running_loop()
        games = await loop.run_in_executor(None, get_active_games, api)
        players = await loop.run_in_executor(None, get_players_online, api)

        # update embed by game
        if api == DEADLOCKED_API_NAME: embed = update_embed_DL(smoke_config, players, games, embed)
        elif api == UYA_API_NAME or api == UYA_TEST_API_NAME: embed = update_embed_UYA(smoke_config, players, games, embed)

        for smoke in smoke_channels:
          if smoke["Message"] is None:
            smoke["Message"] = await smoke["Channel"].send(content= None, embed= embed)
          else:
            await smoke["Message"].edit(content= None, embed= embed)

      except Exception as e:
        print(traceback.format_exc())
    await asyncio.sleep(smoke_config["Interval"])

#
def smoke(client):
  i = 0
  smokes = config_get(['Smoke'])
  for smoke in smokes:
    if smoke["Enabled"]:
      client.loop.create_task(smoke_task(client, smoke, i))
      i += 1
