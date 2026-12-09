-- Input validators. Each raises protocol.fail("bad_request", "<field>: <reason>").
local protocol = require("src.protocol")

local M = {}

local function bad(field, reason)
  error(protocol.fail("bad_request", field .. ": " .. reason))
end

function M.string(v, field, max_len)
  if type(v) ~= "string" then
    bad(field, "must be a string")
  end
  if #v > max_len then
    bad(field, "too long (max " .. max_len .. ")")
  end
  return v
end

-- allowed_set is a set: { name = true }. nil falls back to default (nil default = required).
function M.enum(v, field, allowed_set, default)
  if v == nil then
    if default == nil then
      bad(field, "is required")
    end
    return default
  end
  if type(v) ~= "string" or allowed_set[v] ~= true then
    bad(field, "not an allowed value")
  end
  return v
end

function M.int(v, field, min, max, default)
  if v == nil then
    if default == nil then
      bad(field, "is required")
    end
    return default
  end
  if type(v) ~= "number" or v ~= v or math.floor(v) ~= v then
    bad(field, "must be an integer")
  end
  if v < min or v > max then
    bad(field, "must be between " .. min .. " and " .. max)
  end
  return v
end

function M.string_list(v, field, max_items, max_len)
  if type(v) ~= "table" then
    bad(field, "must be an array of strings")
  end
  local count = 0
  for _ in pairs(v) do
    count = count + 1
  end
  -- Proper array: exactly the keys 1..count.
  for i = 1, count do
    if v[i] == nil then
      bad(field, "must be an array of strings")
    end
  end
  if count > max_items then
    bad(field, "too many items (max " .. max_items .. ")")
  end
  local out = {}
  for i = 1, count do
    out[i] = M.string(v[i], field .. "[" .. i .. "]", max_len)
  end
  return out
end

function M.surface(v, default)
  if v == nil then
    v = default
  end
  if v == nil then
    bad("surface", "is required")
  end
  if type(v) ~= "string" then
    bad("surface", "must be a string")
  end
  for name, surface in pairs(game.surfaces) do
    if name == v then
      return surface
    end
  end
  error(protocol.fail("not_found", "surface: no such surface"))
end

return M
