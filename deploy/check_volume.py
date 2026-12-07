"""Recreate the app container against one disposable volume and check a real warehouse receipt."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import uuid


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="folio-retail:verified")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    name = "folio-qa-" + uuid.uuid4().hex
    volume = name + "-records"
    mounted = False
    try:
        docker("volume", "create", volume)

        def start():
            nonlocal mounted
            docker("run", "--rm", "-d", "--name", name, "--mount", "type=volume,source=" + volume + ",target=/data", args.image)
            mounted = True
            for _ in range(30):
                try:
                    answer = docker("exec", name, "python", "-c", "from urllib.request import urlopen; print(urlopen('http://127.0.0.1:8501/_stcore/health',timeout=2).read().decode())")
                    if answer == "ok":
                        return
                except subprocess.CalledProcessError:
                    pass
                time.sleep(1)
            raise RuntimeError("Container health timeout")

        def facts():
            r = json.loads(docker("exec", name, "python", "-m", "demo_operator", "inspect-order", "C002", "O1009"))
            return {k: r["order"][k] for k in ("id", "opened", "arrived", "version")}

        start()
        docker("exec", name, "python", "-m", "retail", "init")
        before = facts()
        assert before["opened"] and before["arrived"] is None
        docker("exec", name, "python", "-m", "retail", "receive", "O1009")
        committed = facts()
        assert committed["arrived"] and committed["version"] == before["version"] + 1
        docker("stop", name)
        mounted = False
        start()
        persisted = facts()
        assert persisted == committed
        result = {"result": "PASS", "scope": "Local Docker; warehouse database write; no model inference", "image_id": docker("image", "inspect", "--format", "{{.Id}}", args.image), "database": "/data/desk.sqlite", "health": "ok before and after recreation", "before": before, "after": committed, "fresh_container_same_volume": persisted}
        print(json.dumps(result, indent=2))
        if args.out:
            args.out.write_text(json.dumps(result, indent=2) + "\n")
    finally:
        if mounted:
            docker("stop", name)
        docker("volume", "rm", volume)


if __name__ == "__main__":
    main()
