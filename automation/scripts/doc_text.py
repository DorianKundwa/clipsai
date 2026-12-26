"""Print the plain text (with link targets) of a Google Docs JSON export, e.g. a saved read_doc result.

Usage: python automation/scripts/doc_text.py <doc.json> [max_chars]
"""
import json
import sys

out = []


def walk(node):
    if isinstance(node, dict):
        if "textRun" in node:
            run = node["textRun"]
            link = run.get("textStyle", {}).get("link", {}).get("url")
            out.append(run.get("content", "") + (f" <{link}>" if link else ""))
        for value in node.values():
            walk(value)
    elif isinstance(node, list):
        for value in node:
            walk(value)


walk(json.load(open(sys.argv[1], encoding="utf-8"))["content"]["tabs"])
text = "".join(out)
sys.stdout.reconfigure(encoding="utf-8")
print(text[: int(sys.argv[2])] if len(sys.argv) > 2 else text)
