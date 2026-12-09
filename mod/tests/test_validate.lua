local stubs = require("stubs")

local function setup()
  local ctx = stubs.install()
  local protocol = require("src.protocol")
  local validate = require("src.validate")
  return ctx, protocol, validate
end

local function code_of(fn, ...)
  local ok, err = pcall(fn, ...)
  assert(not ok, "expected an error")
  assert(type(err) == "table", "expected tagged error, got: " .. tostring(err))
  return err.code or (err.error and err.error.code)
end

return {
  validate_rejects_wrong_types_and_lengths = function()
    local _, protocol, validate = setup()
    local function is_bad(fn, ...)
      local ok, err = pcall(fn, ...)
      assert(not ok)
      local expected = protocol.fail("bad_request", "x")
      assert(getmetatable(err) == getmetatable(expected) and err.code == "bad_request")
    end
    is_bad(validate.string, 5, "x", 100)
    is_bad(validate.string, ("a"):rep(10001), "x", 100)
    is_bad(validate.string, nil, "x", 100)
    is_bad(validate.int, "3", "x", 1, 200)
    is_bad(validate.int, 1e9, "x", 1, 200)
    is_bad(validate.int, 1.5, "x", 1, 200)
    is_bad(validate.int, 0, "x", 1, 200)
    local many = {}
    for i = 1, 51 do
      many[i] = "s"
    end
    is_bad(validate.string_list, many, "x", 50, 10)
    is_bad(validate.string_list, { "a", 5 }, "x", 50, 10)
    is_bad(validate.string_list, { "a", nil, "c" }, "x", 50, 10)
    is_bad(validate.string_list, { a = "b" }, "x", 50, 10)
    is_bad(validate.string_list, "a", "x", 50, 10)
    is_bad(validate.string_list, { ("a"):rep(11) }, "x", 50, 10)
    is_bad(validate.enum, "zzz", "x", { a = true }, "a")
    is_bad(validate.enum, 3, "x", { a = true }, "a")
    is_bad(validate.enum, nil, "x", { a = true }, nil)
  end,

  validate_accepts_good_values = function()
    local _, _, validate = setup()
    assert(validate.string("abc", "x", 3) == "abc")
    assert(validate.int(5, "x", 1, 10) == 5)
    assert(validate.int(nil, "x", 1, 10, 7) == 7)
    assert(validate.enum(nil, "x", { a = true, b = true }, "b") == "b")
    assert(validate.enum("a", "x", { a = true, b = true }, "b") == "a")
    local list = validate.string_list({ "a", "b" }, "x", 5, 5)
    assert(#list == 2 and list[2] == "b")
    assert(#validate.string_list({}, "x", 5, 5) == 0)
  end,

  validate_error_message_names_field = function()
    local _, protocol, validate = setup()
    local ok, err = pcall(validate.int, "3", "top", 1, 200)
    assert(not ok)
    assert(err.message:find("^top: "))
    assert(protocol.fail("bad_request", "m").message == "m")
  end,

  validate_surface_unknown_is_not_found = function()
    local _, _, validate = setup()
    local ok, err = pcall(validate.surface, "nope", nil)
    assert(not ok)
    assert(err.code == "not_found")
    assert(code_of(validate.surface, 5, nil) == "bad_request")
  end,

  validate_surface_known_and_default = function()
    local _, _, validate = setup()
    assert(validate.surface("nauvis", nil).name == "nauvis")
    assert(validate.surface(nil, "nauvis").name == "nauvis")
    assert(code_of(validate.surface, nil, nil) == "bad_request")
  end,
}
