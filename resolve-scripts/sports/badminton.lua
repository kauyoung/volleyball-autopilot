-- Badminton sport config for build-scoreboard.lua and apply-match.lua.
-- Best of 3 games to 21, win by 2, first to 30 at 29-29.
return {
  name             = "Badminton",
  period_label     = "GAME",
  sets_label       = "GAMES",
  show_sets        = true,
  serve_icon       = nil,       -- set to a shuttlecock PNG path, or set show_serve = false
  show_serve       = true,
  team1_rgb        = { 0.439, 0.835, 0.286 },
  team2_rgb        = { 0.42,  0.74,  1.00  },
  show_point_tags  = true,
  point_tag_set    = "GAME POINT",
  point_tag_match  = "MATCH POINT",
  sets_to_win      = 2,
  set_target       = 21,
  decider_target   = 21,
  decider_from_set = 3,
  win_by           = 2,
  point_cap        = 30,
  use_match_format = false,     -- ignore the volleyball targets the phone scorekeeper writes
  pop_mode         = "plus1",
  auto_align_sets  = false,
  names_uppercase  = true,
  pill_style       = "tab",
  bar_width        = 0.85,
}
