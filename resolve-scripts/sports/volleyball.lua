-- Default volleyball sport config for build-scoreboard.lua and apply-match.lua.
-- Matches the original hardcoded behavior of the Resolve scripts.
return {
  name             = "Volleyball",
  period_label     = "SET",
  sets_label       = "SETS",
  show_sets        = true,
  -- Set to nil/false to hide the serve/possession indicator entirely, or point
  -- to another PNG icon. Leave as nil here to keep build-scoreboard.lua's default
  -- SERVE_ICON_PATH.
  serve_icon       = nil,
  show_serve       = true,
  team1_rgb        = { 0.439, 0.835, 0.286 },   -- #70D549 green
  team2_rgb        = { 0.42,  0.74,  1.00  },   -- #6BBDFF sky blue
  show_point_tags  = true,
  point_tag_set    = "SET POINT",
  point_tag_match  = "MATCH POINT",
  sets_to_win      = 2,
  set_target       = 25,
  decider_target   = 15,
  decider_from_set = 3,
  win_by           = 2,
  point_cap        = 0,         -- 0 = no cap
  use_match_format = true,      -- use the set targets written by the phone scorekeeper
  pop_mode         = "plus1",   -- "plus1" | "increase" | "none"
  auto_align_sets  = true,
  names_uppercase  = true,
  pill_style       = "tab",     -- "tab" | "clean" | "float"
  bar_width        = 0.85,
}
