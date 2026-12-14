return function(skills, mod)
  skills["TestSkill"] = {
    name = "Test Skill",
    mods = { mod("Test", "BASE", 1) },
  }
end
