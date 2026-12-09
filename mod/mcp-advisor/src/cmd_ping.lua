-- /mcp_ping: protocol/mod/game versions, tick, players and surfaces.
local protocol = require("src.protocol")

protocol.register("mcp_ping", "MCP advisor: status ping (RCON only)", function()
  local players = {}
  for _, player in pairs(game.connected_players) do
    players[#players + 1] = player.name
  end
  local surfaces = {}
  for name in pairs(game.surfaces) do
    surfaces[#surfaces + 1] = name
  end
  table.sort(surfaces)
  return {
    protocol = protocol.VERSION,
    mod_version = script.active_mods["mcp-advisor"],
    game_version = script.active_mods["base"],
    tick = game.tick,
    ticks_played = game.ticks_played,
    players_online = players,
    surfaces = surfaces,
  }
end)
