-- /mcp_research and /mcp_tech: research state and technology details.
local protocol = require("src.protocol")
local validate = require("src.validate")

local FILTERS = { all = true, available = true, researched = true }

local function force()
  return game.forces.player
end

local function is_available(tech)
  if not tech.enabled or tech.researched then
    return false
  end
  for _, prerequisite in pairs(tech.prerequisites) do
    if not prerequisite.researched then
      return false
    end
  end
  return true
end

local function order_key(tech)
  return tech.prototype.order or ""
end

local function sort_techs(list)
  table.sort(list, function(a, b)
    local oa, ob = order_key(a), order_key(b)
    if oa ~= ob then
      return oa < ob
    end
    return a.name < b.name
  end)
end

local function names_of(list)
  local out = {}
  for i, tech in ipairs(list) do
    out[i] = tech.name
  end
  return out
end

local function keys_sorted(map)
  local out = {}
  for name in pairs(map) do
    out[#out + 1] = name
  end
  table.sort(out)
  return out
end

-- Only plain scalars, string arrays and (for filter objects) a name; never LuaObjects.
local function plain_trigger_value(value)
  local kind = type(value)
  if kind == "string" or kind == "number" or kind == "boolean" then
    return value
  end
  if kind == "table" then
    local out, is_strings = {}, true
    for i, item in ipairs(value) do
      if type(item) == "string" then
        out[i] = item
      else
        is_strings = false
      end
    end
    if is_strings and #out > 0 then
      return out
    end
  end
  if kind == "table" or kind == "userdata" then
    local ok, name = pcall(function()
      return value.name
    end)
    if ok and type(name) == "string" then
      return name
    end
  end
  return nil
end

local function trigger_of(prototype)
  local trigger = prototype.research_trigger
  if trigger == nil then
    return nil
  end
  local out = {}
  for key, value in pairs(trigger) do
    if type(key) == "string" then
      local plain = plain_trigger_value(value)
      if plain ~= nil then
        out[key] = plain
      end
    end
  end
  return out
end

local function describe(tech)
  local prototype = tech.prototype
  local trigger = trigger_of(prototype)

  local unit = nil
  if prototype.research_trigger == nil then
    local ingredients = {}
    for i, ingredient in ipairs(tech.research_unit_ingredients) do
      ingredients[i] = { name = ingredient.name, amount = ingredient.amount }
    end
    unit = {
      ingredients = ingredients,
      count = tech.research_unit_count,
      seconds = tech.research_unit_energy / 60,
    }
  end

  local unlocks = {}
  for _, effect in ipairs(prototype.effects or {}) do
    if effect.type == "unlock-recipe" then
      unlocks[#unlocks + 1] = effect.recipe
    end
  end

  return {
    name = tech.name,
    researched = tech.researched,
    enabled = tech.enabled,
    level = tech.level,
    max_level = prototype.max_level,
    prerequisites = keys_sorted(tech.prerequisites),
    unit = unit,
    trigger = trigger,
    unlocks_recipes = unlocks,
  }
end

protocol.register("mcp_research", "MCP advisor: research state (RCON only)", function(_params)
  local player = force()
  local current = nil
  if player.current_research ~= nil then
    current = { name = player.current_research.name, progress = player.research_progress }
  end

  local researched, available = {}, {}
  for _, tech in pairs(player.technologies) do
    if tech.researched then
      researched[#researched + 1] = tech
    elseif is_available(tech) then
      available[#available + 1] = tech
    end
  end
  sort_techs(researched)
  sort_techs(available)

  return {
    current = current,
    queue = names_of(player.research_queue or {}),
    researched = names_of(researched),
    available = names_of(available),
  }
end)

protocol.register("mcp_tech", "MCP advisor: technology details (RCON only)", function(params)
  local player = force()
  local selected = {}

  if params.names ~= nil then
    local names = validate.string_list(params.names, "names", 50, 200)
    for i, name in ipairs(names) do
      local ok, tech = pcall(function()
        return player.technologies[name]
      end)
      if not ok or tech == nil then
        error(protocol.fail("not_found", "names: unknown technology"))
      end
      selected[i] = tech
    end
    local items = {}
    for i, tech in ipairs(selected) do
      items[i] = describe(tech)
    end
    return { items = items, page = 1, page_size = #items, total = #items }
  end

  local page = validate.int(params.page, "page", 1, 1000000, 1)
  local page_size = validate.int(params.page_size, "page_size", 1, 100, 50)
  local filter = validate.enum(params.filter, "filter", FILTERS, "available")

  for _, tech in pairs(player.technologies) do
    if
      filter == "all"
      or (filter == "researched" and tech.researched)
      or (filter == "available" and is_available(tech))
    then
      selected[#selected + 1] = tech
    end
  end
  sort_techs(selected)

  local items = {}
  local first = (page - 1) * page_size + 1
  for i = first, math.min(first + page_size - 1, #selected) do
    items[#items + 1] = describe(selected[i])
  end
  return { items = items, page = page, page_size = page_size, total = #selected }
end)
