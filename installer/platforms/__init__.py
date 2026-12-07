"""The platform layer: what differs between Windows and Linux (Wine).

`current()` returns the module for this system. Both modules offer the same
names: NAME, DEFAULT_TARGET, default_game_dir, find_game, tool_fonts_dir,
data_dir and screen_size. The package is called `platforms`, plural, so it
never shadows the standard library's `platform`.
"""
import sys


def current():
    if sys.platform == "win32":
        from installer.platforms import windows
        return windows
    from installer.platforms import linux
    return linux
