-- /mcp_production: item/fluid production statistics (per-minute rates or running totals).
local protocol = require("src.protocol")
local validate = require("src.validate")

local PRECISIONS = {
  five_seconds = true,
  one_minute = true,
  ten_minutes = true,
  one_hour = true,
  ten_hours = true,
  fifty_hours = true,
  two_hundred_fifty_hours = true,
  one_thousand_hours = true,
}
local KINDS = { item = true, fluid = true }
local MODES = { rate = true, totals = true }

local function known_prototype(kind, name)
  local ok, found = pcall(function()
    return prototypes[kind][name]
  end)
  return ok and found ~= nil
end

local function stats_for(kind, surface)
  local force = game.forces.player
  if kind == "fluid" then
    return force.get_fluid_production_statistics(surface)
  end
  return force.get_item_production_statistics(surface)
end

local function copy_counts(counts, wanted)
  local out = {}
  for name, total in pairs(counts) do
    if wanted == nil or wanted[name] then
      out[name] = total
    end
  end
  return out
end

protocol.register(
  "mcp_production",
  "MCP advisor: production statistics (RCON only)",
  function(params)
    local surface = validate.surface(params.surface, "nauvis")
    local kind = validate.enum(params.kind, "kind", KINDS, "item")
    local precision = validate.enum(params.precision, "precision", PRECISIONS, "ten_minutes")
    local mode = validate.enum(params.mode, "mode", MODES, "rate")
    local top = validate.int(params.top, "top", 1, 200, 25)

    local wanted = nil
    if params.names ~= nil then
      local names = validate.string_list(params.names, "names", 50, 200)
      wanted = {}
      for _, name in ipairs(names) do
        if not known_prototype(kind, name) then
          error(protocol.fail("not_found", "names: unknown " .. kind))
        end
        wanted[name] = true
      end
    end

    local stats = stats_for(kind, surface)

    if mode == "totals" then
      return {
        surface = surface.name,
        kind = kind,
        produced = copy_counts(stats.input_counts, wanted),
        consumed = copy_counts(stats.output_counts, wanted),
      }
    end

    local candidates = {}
    for name in pairs(stats.input_counts) do
      candidates[name] = true
    end
    for name in pairs(stats.output_counts) do
      candidates[name] = true
    end

    local index = defines.flow_precision_index[precision]
    local entries = {}
    for name in pairs(candidates) do
      if wanted == nil or wanted[name] then
        local produced =
          stats.get_flow_count({ name = name, category = "input", precision_index = index })
        local consumed =
          stats.get_flow_count({ name = name, category = "output", precision_index = index })
        if produced ~= 0 or consumed ~= 0 then
          entries[#entries + 1] =
            { name = name, produced_per_min = produced, consumed_per_min = consumed }
        end
      end
    end
    table.sort(entries, function(a, b)
      if a.produced_per_min ~= b.produced_per_min then
        return a.produced_per_min > b.produced_per_min
      end
      return a.name < b.name
    end)
    for i = #entries, top + 1, -1 do
      entries[i] = nil
    end

    return { surface = surface.name, kind = kind, precision = precision, entries = entries }
  end
)
