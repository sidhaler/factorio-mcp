-- Player-force entity counters per surface, plus /mcp_entities and /mcp_recount.
--
-- Increments come from the build events. Every counted entity is registered with
-- script.register_on_object_destroyed, so it is subtracted exactly once whichever way it goes
-- away: the raised removal events subtract it at once, and on_object_destroyed catches the paths
-- that raise nothing (fast replace, robot upgrades, destroy() without raise_destroy, ...).
--
-- storage.counts[surface_index][entity_name] = n          (n > 0; entries removed at 0)
-- storage.tracked[registration_number]     = surface_index * NAME_SLOTS + name_id
-- storage.name_ids[entity_name] = name_id; storage.id_names[name_id] = entity_name
--
-- Everything here runs inside events or commands, identically on every peer. on_load is not
-- used: handlers are registered unconditionally at load time and storage is never touched there.
local protocol = require("src.protocol")
local validate = require("src.validate")

local M = {}

local FORCE = "player"
local NAME_SLOTS = 1048576 -- 2^20 entity prototypes; packed values stay far below 2^53

-- Types never counted even when an item can place them: robots in flight come and go without
-- build events.
local EXCLUDED_TYPES = {
  ["entity-ghost"] = true,
  ["tile-ghost"] = true,
  ["construction-robot"] = true,
  ["logistic-robot"] = true,
  ["combat-robot"] = true,
}

-- name -> boolean. A pure function of the prototypes (identical on every peer), so caching it in
-- a plain local instead of storage cannot desync; it is rebuilt lazily after every load.
local countable_cache = {}

-- A "built thing": an item places it and its type is not excluded. Leaves out characters,
-- spider legs, item-request proxies, projectiles, crash-site wrecks, ghosts, ...
local function countable_name(name)
  local cached = countable_cache[name]
  if cached == nil then
    local proto = prototypes.entity[name]
    local items = proto and proto.items_to_place_this
    cached = proto ~= nil and not EXCLUDED_TYPES[proto.type] and items ~= nil and #items > 0
    countable_cache[name] = cached
  end
  return cached
end

local function counted(entity)
  return entity.force.name == FORCE and countable_name(entity.name)
end

local function name_id(name)
  local id = storage.name_ids[name]
  if id == nil then
    id = #storage.id_names + 1
    storage.id_names[id] = name
    storage.name_ids[name] = id
  end
  return id
end

local function add(surface_index, name, delta)
  local per = storage.counts[surface_index]
  if per == nil then
    if delta < 0 then
      return
    end
    per = {}
    storage.counts[surface_index] = per
  end
  local n = (per[name] or 0) + delta
  if n > 0 then
    per[name] = n
  else
    per[name] = nil
    if next(per) == nil then
      storage.counts[surface_index] = nil
    end
  end
end

-- Drop every registration of a surface, so late on_object_destroyed events for it are no-ops.
local function forget_surface(surface_index)
  local tracked = storage.tracked
  for reg, packed in pairs(tracked) do
    if math.floor(packed / NAME_SLOTS) == surface_index then
      tracked[reg] = nil
    end
  end
  storage.counts[surface_index] = nil
end

-- Full recount of one surface. Returns the new total.
local function recount(surface)
  local index = surface.index
  forget_surface(index)
  local tracked = storage.tracked
  local per = {}
  local total = 0
  for _, entity in pairs(surface.find_entities_filtered({ force = FORCE })) do
    local name = entity.name
    if countable_name(name) then
      tracked[script.register_on_object_destroyed(entity)] = index * NAME_SLOTS + name_id(name)
      per[name] = (per[name] or 0) + 1
      total = total + 1
    end
  end
  if next(per) ~= nil then
    storage.counts[index] = per
  end
  return total
end

local function reset_all()
  storage.counts = {}
  storage.tracked = {}
  storage.name_ids = {}
  storage.id_names = {}
  for _, surface in pairs(game.surfaces) do
    recount(surface)
  end
end

-- A save that already had this mod at the same version gets no on_init/on_configuration_changed;
-- build the state on first use instead of crashing on a nil table.
local function ensure()
  if storage.tracked == nil then
    reset_all()
  end
end

local function total_of(surface_index)
  local total = 0
  for _, n in pairs(storage.counts[surface_index] or {}) do
    total = total + n
  end
  return total
end

local function on_built(entity)
  if entity == nil or not entity.valid or not counted(entity) then
    return
  end
  ensure()
  local reg = script.register_on_object_destroyed(entity)
  if storage.tracked[reg] ~= nil then
    return -- already counted (a duplicate build event for the same entity)
  end
  local index = entity.surface_index
  storage.tracked[reg] = index * NAME_SLOTS + name_id(entity.name)
  add(index, entity.name, 1)
end

local function forget(reg)
  local packed = storage.tracked[reg]
  if packed == nil then
    return
  end
  storage.tracked[reg] = nil
  local index = math.floor(packed / NAME_SLOTS)
  add(index, storage.id_names[packed % NAME_SLOTS], -1)
end

local function on_removed(entity)
  if entity == nil or not entity.valid or not counted(entity) then
    return
  end
  ensure()
  -- Same object -> same registration number; on_object_destroyed then finds nothing to do.
  forget(script.register_on_object_destroyed(entity))
end

M.recount = recount
M.reset_all = reset_all

local ev = defines.events
for _, id in ipairs({
  ev.on_built_entity,
  ev.on_robot_built_entity,
  ev.on_space_platform_built_entity,
  ev.script_raised_built,
  ev.script_raised_revive,
}) do
  script.on_event(id, function(event)
    on_built(event.entity)
  end)
end
script.on_event(ev.on_entity_cloned, function(event)
  on_built(event.destination)
end)
for _, id in ipairs({
  ev.on_player_mined_entity,
  ev.on_robot_mined_entity,
  ev.on_space_platform_mined_entity,
  ev.on_entity_died,
  ev.script_raised_destroy,
}) do
  script.on_event(id, function(event)
    on_removed(event.entity)
  end)
end
script.on_event(ev.on_object_destroyed, function(event)
  ensure()
  forget(event.registration_number)
end)
for _, id in ipairs({ ev.on_surface_deleted, ev.on_surface_cleared }) do
  script.on_event(id, function(event)
    ensure()
    forget_surface(event.surface_index)
  end)
end

script.on_init(reset_all)
script.on_configuration_changed(reset_all)

local function surface_counts(surface)
  local out = {}
  for name, n in pairs(storage.counts[surface.index] or {}) do
    out[name] = n
  end
  return out
end

protocol.register(
  "mcp_entities",
  "MCP advisor: player entity counts per surface (RCON only)",
  function(params)
    ensure()
    local counts = {}
    if params.surface ~= nil then
      local surface = validate.surface(params.surface)
      counts[surface.name] = surface_counts(surface)
    else
      for name, surface in pairs(game.surfaces) do
        counts[name] = surface_counts(surface)
      end
    end
    return { counts = counts }
  end
)

protocol.register(
  "mcp_recount",
  "MCP advisor: recount player entities on a surface (RCON only)",
  function(params)
    local surface = validate.surface(params.surface)
    ensure()
    local before = total_of(surface.index)
    local after = recount(surface)
    return {
      surface = surface.name,
      before_total = before,
      after_total = after,
      drift = after - before,
    }
  end
)

return M
