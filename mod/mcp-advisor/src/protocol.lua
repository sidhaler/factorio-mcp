-- JSON-over-RCON envelope, guard wrapper and tagged errors.
local M = {}

M.VERSION = 1

local ERROR_MARK = "__mcp_error"

-- Build a tagged error. Raise it with error(M.fail(...)); the wrapper turns it into an
-- error envelope. Only these codes are produced by the mod.
function M.fail(code, message)
  return { [ERROR_MARK] = true, code = code, message = message }
end

local function is_tagged(err)
  return type(err) == "table" and err[ERROR_MARK] == true
end

local function reply(envelope)
  rcon.print(helpers.table_to_json(envelope))
end

local function reply_error(code, message)
  reply({ v = M.VERSION, ok = false, error = { code = code, message = message } })
end

-- A JSON array decodes to a table with integer keys. Empty {} / [] both decode to an empty
-- table and mean "no params".
local function has_integer_key(t)
  if #t > 0 then
    return true
  end
  for k in pairs(t) do
    if type(k) == "number" then
      return true
    end
  end
  return false
end

local function parse_params(raw)
  if raw == nil or raw == "" then
    return {}
  end
  local params = helpers.json_to_table(raw)
  if type(params) ~= "table" or has_integer_key(params) then
    error(M.fail("bad_request", "parameter must be a JSON object"))
  end
  return params
end

-- Register /<name>. handler(params) returns the data table, or raises M.fail(...).
function M.register(name, help, handler)
  commands.add_command(name, help, function(cmd)
    -- Server console / RCON only; stay silent for players.
    if cmd.player_index ~= nil then
      return
    end
    local ok, result = pcall(function()
      return handler(parse_params(cmd.parameter))
    end)
    if ok then
      reply({ v = M.VERSION, ok = true, data = result })
    elseif is_tagged(result) then
      reply_error(result.code, result.message)
    else
      log("mcp-advisor: " .. name .. " failed: " .. tostring(result))
      reply_error("internal", "internal error")
    end
  end)
end

return M
