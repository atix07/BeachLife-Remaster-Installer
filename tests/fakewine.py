"""A fake Wine for tests/test_wine.py: logs its argv, answers --version,
and makes the prefix's system.reg for wineboot."""
import json
import os
import sys

argv = sys.argv[1:]
log = os.environ.get("FAKEWINE_LOG")
if log:
    keys = ("WINEPREFIX", "WINEDLLOVERRIDES", "WINEDEBUG", "WINDIR")
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"argv": argv,
                             "env": {k: os.environ.get(k) for k in keys}}) + "\n")
if argv[:1] == ["--version"]:
    print(os.environ.get("FAKEWINE_VERSION", "wine-11.0"))
elif argv[:1] == ["wineboot"]:
    prefix = os.environ["WINEPREFIX"]
    os.makedirs(prefix, exist_ok=True)
    with open(os.path.join(prefix, "system.reg"), "w") as fh:
        fh.write("WINE REGISTRY Version 2\n")
elif os.environ.get("FAKEWINE_FAIL") and argv[:1] == ["reg"]:
    print("boom from reg")
    sys.exit(3)
