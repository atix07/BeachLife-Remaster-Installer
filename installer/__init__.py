"""The Beach Life Remaster installer.

This package is the orchestrator. It owns sequence, preflight, backup,
rollback and restore; the actual work is done by the tools in `scripts/`,
driven unmodified. Their md5 gates, original-byte checks and `--check`
regression tests are the whole point of the approach -- reimplementing any of
that here would throw away the part that makes patching a 2002 binary safe.

Nothing in this package distributes game code or game assets. Derived assets
are regenerated on the player's machine by the tool that already knows how,
and script changes ship as diffs carrying only our own lines.
"""
