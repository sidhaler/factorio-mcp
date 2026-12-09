local stubs = require("stubs")

return {
  ping_returns_state = function()
    local ctx = stubs.install({
      players = { { name = "alice" }, { name = "bob" } },
      surfaces = { nauvis = { name = "nauvis" } },
    })
    require("src.cmd_ping")
    local env = ctx.invoke("mcp_ping", {})
    assert(env.ok == true and env.v == 1)
    local d = env.data
    assert(d.protocol == 1)
    assert(d.mod_version == "0.1.0")
    assert(d.game_version == "2.1.25")
    assert(d.tick == 1234 and d.ticks_played == 5678)
    assert(#d.players_online == 2 and d.players_online[1] == "alice")
    assert(#d.surfaces == 1 and d.surfaces[1] == "nauvis")
  end,

  ping_from_player_is_silent = function()
    local ctx = stubs.install()
    require("src.cmd_ping")
    ctx.handlers.mcp_ping({ player_index = 2 })
    assert(#ctx.printed == 0)
  end,
}
