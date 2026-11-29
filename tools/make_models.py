"""Regenerate the model table in ipod_models.py from libgpod's own table.

    gcc tools/dump_models.c -o dump_models $(pkg-config --cflags --libs libgpod-1.0)
    ./dump_models | python3 tools/make_models.py > ipod_models_table.py

then paste the result over the _TABLE block in ipod_models.py (only needed when libgpod
learns about new iPods - which, for a discontinued product line, is basically never).
"""
import sys

rows = []
for line in sys.stdin:
    num, cap, model, gen, _dirs = line.rstrip("\n").split("\t")
    rows.append((num, float(cap), model, gen))
print("_TABLE = (")
for num, cap, model, gen in rows:
    print(f"    ({num!r}, {cap:g}, {model!r}, {gen!r}),")
print(")")
