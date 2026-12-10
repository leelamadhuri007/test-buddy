"""Stand-in for GitHub's `copilot` command in tests. Records how it was called; answers like a chat would."""
import json
import os
import sys

prompt = sys.stdin.read()
with open(os.environ["FAKE_COPILOT_LOG"], "w", encoding="utf-8") as f:
    json.dump({"argv": sys.argv[1:], "cwd": os.getcwd(), "files": os.listdir("."), "stdin": prompt,
               "allow_all": os.environ.get("COPILOT_ALLOW_ALL")}, f)
mode = os.environ.get("FAKE_COPILOT_MODE", "ok")
if mode == "fail":
    print("Error: you are not logged in. Run copilot login.", file=sys.stderr)
    sys.exit(1)
plan = {"name": "Lamp listed", "instruction": "The shop lists the Desk Lamp.", "assumptions": ["text guessed"],
        "questions": [], "steps": [{"action": "check", "target": "text=Desk Lamp", "value": "", "body_json": "",
                                     "headers": [], "description": "The Desk Lamp is shown"}]}
print("Here is the plan:\n```json\n" + json.dumps(plan) + "\n```")
