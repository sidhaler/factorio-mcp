-- Fresh fakes for the Factorio runtime globals. Call install() before each test.
local M = {}

-- Returns a context table the test can inspect:
--   ctx.printed   strings passed to rcon.print
--   ctx.logs      strings passed to log
--   ctx.json      lookup table: raw JSON string -> decoded value (json_to_table)
--   ctx.encoded   encoded token -> original table (table_to_json)
--   ctx.handlers  command name -> handler registered via commands.add_command
--   ctx.invoke(name, data) calls a registered handler with CustomCommandData
function M.install(opts)
  opts = opts or {}
  local ctx = { printed = {}, logs = {}, json = {}, encoded = {}, handlers = {} }
  local encode_count = 0

  for name in pairs(package.loaded) do
    if name:match("^src%.") then
      package.loaded[name] = nil
    end
  end

  _G.helpers = {
    json_to_table = function(str)
      return ctx.json[str]
    end,
    table_to_json = function(tbl)
      encode_count = encode_count + 1
      local token = "encoded#" .. encode_count
      ctx.encoded[token] = tbl
      return token
    end,
  }
  _G.rcon = {
    print = function(str)
      ctx.printed[#ctx.printed + 1] = str
    end,
  }
  _G.log = function(str)
    ctx.logs[#ctx.logs + 1] = str
  end
  _G.game = {
    tick = opts.tick or 1234,
    ticks_played = opts.ticks_played or 5678,
    surfaces = opts.surfaces or { nauvis = { name = "nauvis" } },
    connected_players = opts.players or { { name = "alice" } },
  }
  _G.script = {
    active_mods = opts.mods or { ["mcp-advisor"] = "0.1.0", base = "2.1.25" },
  }
  _G.commands = {
    add_command = function(name, _help, fn)
      ctx.handlers[name] = fn
    end,
  }

  -- Invoke a registered command and return the decoded envelope (nil if nothing printed).
  function ctx.invoke(name, data)
    ctx.handlers[name](data)
    local last = ctx.printed[#ctx.printed]
    return last and ctx.encoded[last] or nil
  end

  return ctx
end

return M
