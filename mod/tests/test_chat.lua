local stubs = require("stubs")

local function setup()
  local ctx = stubs.install()
  ctx.chat = {}
  _G.game.print = function(msg, opts)
    ctx.chat[#ctx.chat + 1] = { msg = msg, opts = opts }
  end
  require("src.cmd_chat")
  return ctx
end

local function call(ctx, params)
  ctx.json["p"] = params
  return ctx.invoke("mcp_chat", { parameter = "p" })
end

return {
  chat_rejects_1201_bytes = function()
    local ctx = setup()
    local env = call(ctx, { text = ("a"):rep(1201) })
    assert(env.ok == false and env.error.code == "bad_request")
    assert(#ctx.chat == 0)
  end,

  chat_accepts_300_polish_chars = function()
    local ctx = setup()
    local env = call(ctx, { text = ("ż"):rep(300) })
    assert(env.ok == true and env.data.sent == true)
    assert(#ctx.chat == 1)
    assert(ctx.chat[1].msg == "Claude: " .. ("ż"):rep(300))
    assert(ctx.chat[1].opts.color[1] == 0.55)
  end,

  chat_brackets_replaced = function()
    local ctx = setup()
    local env = call(ctx, { text = "[gps=1,1] [img=item/x]" })
    assert(env.ok == true)
    assert(ctx.chat[1].msg == "Claude: (gps=1,1) (img=item/x)")
  end,

  chat_rejects_empty_and_missing = function()
    local ctx = setup()
    local env = call(ctx, { text = "" })
    assert(env.ok == false and env.error.code == "bad_request")
    env = call(ctx, {})
    assert(env.ok == false and env.error.code == "bad_request")
    assert(#ctx.chat == 0)
  end,

  chat_control_chars_become_spaces = function()
    local ctx = setup()
    call(ctx, { text = "a\nb\tc" })
    assert(ctx.chat[1].msg == "Claude: a b c")
  end,
}
