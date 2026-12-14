-- Native item rendering adapter, shared by the daemon and one-shot roundtrip.
-- This is a representation boundary, not an affix legality policy. Our checker
-- retains the season's independent per-side/total budgets. Never add mod text or
-- numbers here: PoB's own Craft/applyRange/stat merging renders every effect.
local function declaredAffixes(raw, kind)
  local out = {}
  for line in tostring(raw or ""):gmatch("[^\r\n]+") do
    local spec = line:match("^" .. kind .. ":%s*(.+)$")
    if spec then
      local fractured = spec:match("^{fractured}") and true or nil
      spec = spec:gsub("^{fractured}", "")
      local range, modId = spec:match("^{range:([^}]+)}(.+)$")
      if range and range:find(",", 1, true) then
        local ranges = {}
        for value in range:gmatch("[^,]+") do ranges[#ranges + 1] = tonumber(value) end
        range = ranges
      else
        range = tonumber(range)
      end
      if not range and (modId or spec) ~= "None" then range = main.defaultItemAffixQuality end
      out[#out + 1] = { modId = modId or spec, range = range, fractured = fractured }
    end
  end
  return out
end

return function(item, raw)
  if item.type == "Jewel" and item.rarity == "RARE" and item.crafted then
    -- The pinned Item.lua defaults rare jewels to two entries per side. It keeps
    -- a third declaration in rawLines but trims it from prefixes/suffixes before
    -- Craft can see it. Restore only those native IDs and ranges from the serialized
    -- declaration; PoB still owns every rendered effect and numeric value.
    for _, pair in ipairs({{item.prefixes, "Prefix"}, {item.suffixes, "Suffix"}}) do
      local list, declared = pair[1], declaredAffixes(raw, pair[2])
      -- ParseRaw can retain the third slot as a padded `None`, so length alone
      -- cannot tell whether the declaration survived. Replace from raw whenever
      -- this serialized form is present.
      if #declared > 0 then
        for key in pairs(list) do list[key] = nil end
        for index, affix in ipairs(declared) do list[index] = affix end
      end
      for _, affix in ipairs(list) do
        if affix.modId ~= "None" and not item.affixes[affix.modId] then
          error("PoB cannot render declared jewel affix: " .. tostring(affix.modId))
        end
      end
      list.limit = #list
    end
  end
  item:Craft()
end
