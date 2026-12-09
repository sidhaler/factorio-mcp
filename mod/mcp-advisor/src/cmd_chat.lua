-- /mcp_chat: print a sanitized message from Claude to the in-game chat (RCON only).
local protocol = require("src.protocol")
local validate = require("src.validate")

local COLOR = { 0.55, 0.8, 1 }

protocol.register("mcp_chat", "MCP advisor: print a chat message (RCON only)", function(params)
  -- Byte limit; the 300-character limit is enforced by the bridge.
  local text = validate.string(params.text, "text", 1200)
  if text == "" then
    error(protocol.fail("bad_request", "text: must not be empty"))
  end
  -- Defense in depth: game.print parses rich text, so neutralize brackets and control chars.
  text = text:gsub("%c", " ")
  text = text:gsub("%[", "("):gsub("%]", ")")
  game.print("Claude: " .. text, { color = COLOR })
  return { sent = true }
end)
