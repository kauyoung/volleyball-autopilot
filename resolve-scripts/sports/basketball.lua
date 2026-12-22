-- Basketball sport config for build-scoreboard.lua and apply-match.lua.
-- Hides sets counter, serve icon, and set/match point tags; pops on +1/+2/+3.
return {
  name             = "Basketball",
  period_label     = "Q",
  sets_label       = "",
  show_sets        = false,
  serve_icon       = false,
  show_serve       = false,
  team1_rgb        = { 0.96,  0.55,  0.18  },   -- orange
  team2_rgb        = { 0.42,  0.74,  1.00  },   -- sky blue
  show_point_tags  = false,
  use_match_format = false,
  pop_mode         = "increase",   -- pops on +1, +2, +3
  auto_align_sets  = false,
  names_uppercase  = true,
  pill_style       = "tab",
  bar_width        = 0.85,
}
