local stubs = require("stubs")

local function setup()
  local ctx = stubs.install()
  local protocol = require("src.protocol")
  return ctx, protocol
end

return {
  player_invocation_is_ignored = function()
    local ctx, protocol = setup()
    local called = false
    protocol.register("mcp_x", "help", function()
      called = true
      return {}
    end)
    ctx.json["{}"] = {}
    ctx.handlers.mcp_x({ player_index = 1, parameter = "{}" })
    assert(not called, "handler must not run for player invocation")
    assert(#ctx.printed == 0, "nothing may be printed to a player invocation")
  end,

  success_envelope = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function(params)
      return { got = params.a }
    end)
    ctx.json['{"a":1}'] = { a = 1 }
    local env = ctx.invoke("mcp_x", { parameter = '{"a":1}' })
    assert(env.v == 1 and env.ok == true)
    assert(env.data.got == 1)
    assert(env.error == nil)
  end,

  empty_parameter_gives_empty_params = function()
    local ctx, protocol = setup()
    local seen
    protocol.register("mcp_x", "help", function(params)
      seen = params
      return {}
    end)
    ctx.invoke("mcp_x", {})
    assert(type(seen) == "table" and next(seen) == nil)
    ctx.invoke("mcp_x", { parameter = "" })
    assert(next(seen) == nil)
  end,

  invalid_json_is_bad_request = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function()
      error("must not run")
    end)
    local env = ctx.invoke("mcp_x", { parameter = "{not json" })
    assert(env.ok == false and env.v == 1)
    assert(env.error.code == "bad_request")
  end,

  non_table_json_is_bad_request = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function()
      error("must not run")
    end)
    ctx.json["42"] = 42
    local env = ctx.invoke("mcp_x", { parameter = "42" })
    assert(env.ok == false)
    assert(env.error.code == "bad_request")
  end,

  handler_crash_is_internal_without_detail = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function()
      error("boom secret")
    end)
    local env = ctx.invoke("mcp_x", {})
    assert(env.ok == false)
    assert(env.error.code == "internal")
    assert(env.error.message == "internal error")
    assert(not env.error.message:find("boom"))
    assert(#ctx.logs == 1 and ctx.logs[1]:find("boom secret"), "detail goes to log")
  end,

  tagged_error_passes_through = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function()
      error(protocol.fail("not_found", "no such thing"))
    end)
    local env = ctx.invoke("mcp_x", {})
    assert(env.ok == false)
    assert(env.error.code == "not_found")
    assert(env.error.message == "no such thing")
    assert(#ctx.logs == 0)
  end,

  fake_error_table_is_not_trusted = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function()
      error({ code = "not_found", message = "spoof" })
    end)
    local env = ctx.invoke("mcp_x", {})
    assert(env.error.code == "internal")
  end,

  json_array_is_bad_request = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function()
      error("must not run")
    end)
    ctx.json["[1,2]"] = { 1, 2 }
    local env = ctx.invoke("mcp_x", { parameter = "[1,2]" })
    assert(env.ok == false)
    assert(env.error.code == "bad_request")
  end,

  table_with_integer_key_is_bad_request = function()
    local ctx, protocol = setup()
    protocol.register("mcp_x", "help", function()
      error("must not run")
    end)
    -- A sparse array has #t == 0 in some cases but still carries integer keys.
    ctx.json["sparse"] = { [5] = "x", a = 1 }
    local env = ctx.invoke("mcp_x", { parameter = "sparse" })
    assert(env.ok == false)
    assert(env.error.code == "bad_request")
  end,

  empty_object_or_array_is_no_params = function()
    local ctx, protocol = setup()
    local seen
    protocol.register("mcp_x", "help", function(params)
      seen = params
      return {}
    end)
    ctx.json["{}"] = {}
    ctx.json["[]"] = {}
    local env = ctx.invoke("mcp_x", { parameter = "{}" })
    assert(env.ok == true and next(seen) == nil)
    env = ctx.invoke("mcp_x", { parameter = "[]" })
    assert(env.ok == true and next(seen) == nil)
  end,
}
