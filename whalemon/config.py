import json, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.json"
ADDR = re.compile(r"0x[0-9a-f]{40}")


def load(path=CONFIG):
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    seen = set()
    for w in cfg["wallets"]:
        w["address"] = w["address"].lower()
        if not ADDR.fullmatch(w["address"]):
            raise ValueError(f"bad address for {w['name']}: {w['address']}")
        if w["address"] in seen:
            raise ValueError(f"duplicate address: {w['address']}")
        seen.add(w["address"])
    return cfg


def save(cfg, path=CONFIG):
    Path(path).write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
