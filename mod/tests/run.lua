-- Unit test runner for pure Lua modules. Run from the repo root:
--   luajit mod/tests/run.lua
-- Each mod/tests/test_*.lua returns { [test_name] = function() ... end }.

package.path = "mod/mcp-advisor/?.lua;mod/tests/?.lua;" .. package.path

local failures = 0
local total = 0

local listing = io.popen("ls mod/tests/test_*.lua")
if listing == nil then
  io.stderr:write("could not list mod/tests/test_*.lua\n")
  os.exit(1)
end

for path in listing:lines() do
  local module_name = path:match("([^/]+)%.lua$")
  local tests = dofile(path)
  local names = {}
  for name in pairs(tests) do
    names[#names + 1] = name
  end
  table.sort(names)
  for _, name in ipairs(names) do
    total = total + 1
    local ok, err = pcall(tests[name])
    if ok then
      print("ok   " .. module_name .. " " .. name)
    else
      failures = failures + 1
      print("FAIL " .. module_name .. " " .. name .. ": " .. tostring(err))
    end
  end
end
listing:close()

print(string.format("%d/%d passed", total - failures, total))
if failures > 0 then
  os.exit(1)
end
