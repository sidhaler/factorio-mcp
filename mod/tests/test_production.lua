local stubs = require("stubs")

local PRECISIONS = {
  "five_seconds",
  "one_minute",
  "ten_minutes",
  "one_hour",
  "ten_hours",
  "fifty_hours",
  "two_hundred_fifty_hours",
  "one_thousand_hours",
}

-- Install fakes for the production-statistics API; returns the stats stub and the ctx.
local function setup(input, output)
  local ctx = stubs.install()
  _G.defines = { flow_precision_index = {} }
  for i, name in ipairs(PRECISIONS) do
    _G.defines.flow_precision_index[name] = i
  end
  local stats = {
    input_counts = input or {},
    output_counts = output or {},
    get_flow_count = function(args)
      local src = args.category == "input" and (input or {}) or (output or {})
      return (src[args.name] or 0) / 10
    end,
  }
  _G.game.forces = {
    player = {
      get_item_production_statistics = function()
        return stats
      end,
      get_fluid_production_statistics = function()
        return stats
      end,
    },
  }
  _G.prototypes = {
    item = { ["iron-plate"] = {}, ["copper-plate"] = {}, coal = {} },
    fluid = { water = {} },
  }
  require("src.cmd_production")
  return ctx, stats
end

return {
  precision_must_be_known = function()
    local ctx = setup()
    ctx.json.bad = { precision = "one_second" }
    local env = ctx.invoke("mcp_production", { parameter = "bad" })
    assert(env.ok == false and env.error.code == "bad_request")
  end,

  top_out_of_range_is_bad_request = function()
    local ctx = setup()
    ctx.json.low = { top = 0 }
    ctx.json.high = { top = 201 }
    assert(ctx.invoke("mcp_production", { parameter = "low" }).error.code == "bad_request")
    assert(ctx.invoke("mcp_production", { parameter = "high" }).error.code == "bad_request")
  end,

  rate_sorted_desc_and_cut_to_top = function()
    local ctx = setup(
      { ["iron-plate"] = 600, ["copper-plate"] = 300, coal = 900 },
      { ["iron-plate"] = 100 }
    )
    ctx.json.r = { top = 2 }
    local env = ctx.invoke("mcp_production", { parameter = "r" })
    assert(env.ok == true)
    local d = env.data
    assert(d.surface == "nauvis" and d.kind == "item" and d.precision == "ten_minutes")
    assert(#d.entries == 2)
    assert(d.entries[1].name == "coal" and d.entries[1].produced_per_min == 90)
    assert(d.entries[2].name == "iron-plate" and d.entries[2].consumed_per_min == 10)
  end,

  rate_skips_zero_entries = function()
    local ctx = setup({ coal = 0, ["iron-plate"] = 5 }, {})
    ctx.json.r = {}
    -- coal total 0 -> both rates 0 -> skipped
    local d = ctx.invoke("mcp_production", { parameter = "r" }).data
    assert(#d.entries == 1 and d.entries[1].name == "iron-plate")
  end,

  rate_filters_by_names = function()
    local ctx = setup({ ["iron-plate"] = 600, coal = 900 }, {})
    ctx.json.r = { names = { "iron-plate" } }
    local d = ctx.invoke("mcp_production", { parameter = "r" }).data
    assert(#d.entries == 1 and d.entries[1].name == "iron-plate")
  end,

  unknown_name_is_not_found = function()
    local ctx = setup()
    ctx.json.r = { names = { "no-such-item" } }
    assert(ctx.invoke("mcp_production", { parameter = "r" }).error.code == "not_found")
  end,

  totals_mode = function()
    local ctx = setup({ ["iron-plate"] = 600, coal = 900 }, { coal = 4 })
    ctx.json.t = { mode = "totals", names = { "coal" } }
    local d = ctx.invoke("mcp_production", { parameter = "t" }).data
    assert(d.produced.coal == 900 and d.produced["iron-plate"] == nil)
    assert(d.consumed.coal == 4)
  end,
}
