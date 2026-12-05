from hud_tier import TIERS, sc, scaled_sprite_name, scaled_font_name, tier_script_name, tier_for

def test_round_half_up():
    assert [sc(v, 1.5) for v in (0, 1, 3, 15, 505, -5)] == [0, 2, 5, 23, 758, -7]
    assert all(sc(v, 2.0) == v * 2 for v in range(-50, 2000))
    assert [sc(v, 1.25) for v in (1, 2, 6, 94, 190, -2)] == [1, 3, 8, 118, 238, -2]
    assert [sc(v, 1.75) for v in (1, 2, 6, 94, 190, -2)] == [2, 4, 11, 165, 333, -3]

def test_tier_factors():
    """The user's choice after the first in-game test (Task 10)."""
    assert TIERS == {"15": 1.25, "20": 1.75}

def test_sprite_names_keep_length_for_ui3():
    assert scaled_sprite_name("UI3_scroll_left", "15") == "u15_scroll_left"
    assert scaled_sprite_name("ui3_x", "20") == "u20_x"
    assert scaled_sprite_name("thumb_bar1", "15") == "u15_thumb_bar1"

def test_font_and_script_names():
    assert scaled_font_name("GuiFontPol14b", "20") == "GuiFontPol14bx20"
    assert tier_script_name("GUI_Polish.ble", "15") == "GUI_Polish15.ble"

def test_tier_for():
    assert tier_for(1280, 720, None) is None
    assert tier_for(1920, 1080, None) == "15"
    assert tier_for(2560, 1440, None) == "20"
    assert tier_for(2560, 1080, None) == "15"         # height caps it
    assert tier_for(2560, 1440, "1.25") == "15"
    assert tier_for(1920, 1080, "1.75") == "15"       # capped by fit
    assert tier_for(1280, 720, "1.75") is None
    assert tier_for(2560, 1440, "1.75") == "20"
    assert tier_for(2560, 1440, "1") is None
    for junk in ("", "3", "abc", "0.5", "auto", "1.250", "1.25x", "1.7", "1.2"):
        assert tier_for(2560, 1440, junk) == "20", junk

def test_tier_for_keeps_the_first_builds_values():
    """An INI written by the 1.5x / 2x build still works: the same tiers."""
    assert tier_for(2560, 1440, "1.5") == "15"
    assert tier_for(1920, 1080, "2") == "15"          # capped by fit
    assert tier_for(2560, 1440, "2") == "20"
