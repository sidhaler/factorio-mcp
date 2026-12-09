local stubs = require("stubs")

local EVENT_NAMES = {
  "on_built_entity",
  "on_robot_built_entity",
  "on_space_platform_built_entity",
  "script_raised_built",
  "script_raised_revive",
  "on_entity_cloned",
  "on_player_mined_entity",
  "on_robot_mined_entity",
  "on_space_platform_mined_entity",
  "on_entity_died",
  "script_raised_destroy",
  "on_object_destroyed",
  "on_surface_deleted",
  "on_surface_cleared",
}

local PROTOTYPES = {
  ["wooden-chest"] = { type = "container", items_to_place_this = { { name = "wooden-chest" } } },
  ["transport-belt"] = {
    type = "transport-belt",
    items_to_place_this = { { name = "transport-belt" } },
  },
  ["entity-ghost"] = { type = "entity-ghost" },
  ["tile-ghost"] = { type = "tile-ghost" },
  character = { type = "character" },
  ["construction-robot"] = {
    type = "construction-robot",
    items_to_place_this = { { name = "construction-robot" } },
  },
}

-- Fake world: surfaces with entity lists, and an object-destroyed registry like the engine's
-- (registering the same object twice returns the same number).
local function setup()
  local surfaces = {}
  local ctx = stubs.install({ surfaces = surfaces })
  local world = { handlers = {}, next_reg = 0, regs = {}, ctx = ctx }

  local function add_surface(index, name)
    local s = { index = index, name = name, valid = true, entities = {} }
    function s.find_entities_filtered(filter)
      assert(filter.force == "player")
      local out = {}
      for _, e in ipairs(s.entities) do
        if e.valid and e.force.name == "player" then
          out[#out + 1] = e
        end
      end
      return out
    end
    surfaces[name] = s
    return s
  end
  world.nauvis = add_surface(1, "nauvis")
  world.add_surface = add_surface
  _G.game.get_surface = function(index)
    for _, s in pairs(surfaces) do
      if s.index == index then
        return s
      end
    end
    return nil
  end

  _G.defines = { events = {} }
  for i, name in ipairs(EVENT_NAMES) do
    _G.defines.events[name] = i
  end
  _G.prototypes = { entity = PROTOTYPES }
  _G.storage = {}
  _G.script.on_event = function(id, fn)
    world.handlers[id] = fn
  end
  _G.script.on_init = function(fn)
    world.on_init = fn
  end
  _G.script.on_configuration_changed = function(fn)
    world.on_configuration_changed = fn
  end
  _G.script.register_on_object_destroyed = function(obj)
    if world.regs[obj] == nil then
      world.next_reg = world.next_reg + 1
      world.regs[obj] = world.next_reg
    end
    return world.regs[obj]
  end

  -- Create an entity on a surface (not raising anything by itself).
  function world.spawn(name, opts)
    opts = opts or {}
    local s = opts.surface or world.nauvis
    local e = {
      valid = true,
      name = name,
      type = PROTOTYPES[name].type,
      force = { name = opts.force or "player" },
      surface = s,
      surface_index = s.index,
    }
    s.entities[#s.entities + 1] = e
    return e
  end

  function world.fire(event_name, data)
    world.handlers[defines.events[event_name]](data)
  end

  -- Destroy without a script event: the engine later raises on_object_destroyed if registered.
  function world.vanish(e)
    e.valid = false
    local reg = world.regs[e]
    if reg ~= nil then
      world.fire("on_object_destroyed", { registration_number = reg, useful_id = 0, type = 1 })
    end
  end

  world.counter = require("src.entity_counter")
  world.on_init()
  return world
end

local function count(name, surface_index)
  local per = storage.counts[surface_index or 1]
  return per and per[name] or 0
end

return {
  counter_never_goes_negative = function()
    local w = setup()
    -- removal events for entities that were never counted: nothing to subtract
    local stray = w.spawn("wooden-chest")
    w.fire("on_player_mined_entity", { entity = stray })
    w.fire("on_entity_died", { entity = stray })
    w.vanish(stray)
    w.fire("on_object_destroyed", { registration_number = 999, useful_id = 0, type = 1 })
    assert(count("wooden-chest") == 0)
    assert(storage.counts[1] == nil or storage.counts[1]["wooden-chest"] == nil)

    -- one build, then every removal path for the same entity: subtracted exactly once
    local e = w.spawn("wooden-chest")
    w.fire("on_built_entity", { entity = e })
    assert(count("wooden-chest") == 1)
    w.fire("script_raised_destroy", { entity = e })
    w.fire("on_entity_died", { entity = e })
    w.vanish(e)
    assert(count("wooden-chest") == 0)
    -- the entry is removed at zero, not kept as 0
    assert(storage.counts[1] == nil or storage.counts[1]["wooden-chest"] == nil)
  end,

  duplicate_build_events_count_once = function()
    local w = setup()
    local e = w.spawn("wooden-chest")
    w.fire("on_built_entity", { entity = e })
    w.fire("script_raised_built", { entity = e })
    assert(count("wooden-chest") == 1)
  end,

  ghosts_robots_characters_and_other_forces_ignored = function()
    local w = setup()
    for _, name in ipairs({ "entity-ghost", "tile-ghost", "character", "construction-robot" }) do
      w.fire("script_raised_built", { entity = w.spawn(name) })
    end
    w.fire("on_built_entity", { entity = w.spawn("wooden-chest", { force = "enemy" }) })
    assert(next(storage.counts[1] or {}) == nil)
  end,

  clone_counts_destination = function()
    local w = setup()
    local src = w.spawn("wooden-chest")
    w.fire("on_built_entity", { entity = src })
    local dst = w.spawn("wooden-chest")
    w.fire("on_entity_cloned", { source = src, destination = dst })
    assert(count("wooden-chest") == 2)
  end,

  unraised_destroy_subtracted_via_object_destroyed = function()
    local w = setup()
    local old = w.spawn("transport-belt")
    w.fire("on_built_entity", { entity = old })
    -- fast replace: the new entity is built, the old one silently disappears
    local new = w.spawn("wooden-chest")
    w.fire("script_raised_built", { entity = new })
    w.vanish(old)
    assert(count("transport-belt") == 0)
    assert(count("wooden-chest") == 1)
  end,

  recount_reports_drift_and_ignores_stale_destroy_events = function()
    local w = setup()
    local seen = w.spawn("wooden-chest")
    w.fire("on_built_entity", { entity = seen })
    w.spawn("wooden-chest") -- created without an event
    w.spawn("entity-ghost")
    w.spawn("wooden-chest", { force = "enemy" })
    w.ctx.json.r = { surface = "nauvis" }
    local env = w.ctx.invoke("mcp_recount", { parameter = "r" })
    assert(env.ok == true)
    assert(env.data.surface == "nauvis")
    assert(env.data.before_total == 1 and env.data.after_total == 2 and env.data.drift == 1)
    assert(count("wooden-chest") == 2)
    w.vanish(seen)
    assert(count("wooden-chest") == 1)
  end,

  recount_requires_known_surface = function()
    local w = setup()
    w.ctx.json.none = {}
    w.ctx.json.bad = { surface = "nowhere" }
    assert(w.ctx.invoke("mcp_recount", { parameter = "none" }).error.code == "bad_request")
    assert(w.ctx.invoke("mcp_recount", { parameter = "bad" }).error.code == "not_found")
  end,

  on_init_counts_existing_entities = function()
    local w = setup()
    w.spawn("wooden-chest")
    w.spawn("wooden-chest")
    w.spawn("transport-belt")
    w.spawn("entity-ghost")
    w.on_init()
    assert(count("wooden-chest") == 2 and count("transport-belt") == 1)
    assert(count("entity-ghost") == 0)
  end,

  entities_command_lists_surfaces_by_name = function()
    local w = setup()
    local other = w.add_surface(2, "vulcanus")
    w.fire("on_built_entity", { entity = w.spawn("wooden-chest") })
    w.fire("on_built_entity", { entity = w.spawn("transport-belt", { surface = other }) })
    w.ctx.json.all = {}
    local all = w.ctx.invoke("mcp_entities", { parameter = "all" }).data.counts
    assert(all.nauvis["wooden-chest"] == 1 and all.vulcanus["transport-belt"] == 1)
    w.ctx.json.one = { surface = "vulcanus" }
    local one = w.ctx.invoke("mcp_entities", { parameter = "one" }).data.counts
    assert(one.nauvis == nil and one.vulcanus["transport-belt"] == 1)
  end,

  surface_cleared_drops_counts_and_pending_registrations = function()
    local w = setup()
    local e = w.spawn("wooden-chest")
    w.fire("on_built_entity", { entity = e })
    w.fire("on_surface_cleared", { surface_index = 1 })
    assert(count("wooden-chest") == 0)
    -- a new chest, then the late destroy event of the old one must not subtract it
    w.fire("on_built_entity", { entity = w.spawn("wooden-chest") })
    w.vanish(e)
    assert(count("wooden-chest") == 1)
  end,

  missing_storage_is_rebuilt_lazily = function()
    local w = setup()
    w.spawn("wooden-chest")
    _G.storage = {} -- mod updated in a save without a version change: no on_init/config event
    w.fire("on_built_entity", { entity = w.spawn("wooden-chest") })
    assert(count("wooden-chest") == 2)
  end,
}
