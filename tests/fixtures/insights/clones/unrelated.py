# fixture: unrelated function
import json


def load_config(path, defaults):
    with open(path) as fh:
        data = json.load(fh)
    merged = dict(defaults)
    for key, value in data.items():
        if isinstance(value, dict) and key in merged:
            merged[key].update(value)
        else:
            merged[key] = value
    if "debug" not in merged:
        merged["debug"] = False
    return merged
