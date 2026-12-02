"""Record live stdout of the minikube rollout demo as a terminal screencast."""

import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright


WIDTH, HEIGHT = 1280, 720
PAGE = """<!doctype html>
<meta charset="utf-8">
<title>Taskboard · Домашняя работа 08</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; height: 100vh; display: grid; grid-template-rows: auto minmax(0, 1fr);
         background: #101721; color: #e4ecf7; font: 16px/1.48 monospace; }
  header { padding: 21px 30px 19px; border-bottom: 1px solid #304159; background: #172332; }
  h1 { margin: 0; font: bold 25px/1.25 system-ui, sans-serif; }
  #phase { margin-top: 7px; color: #8cebc6; min-height: 25px; }
  #terminal { padding: 22px 30px 108px; overflow: auto; scrollbar-width: none; }
  .line { white-space: pre-wrap; overflow-wrap: anywhere; min-height: 1.48em; }
  .command { color: #acd0ff; }
  .section { margin-top: 10px; font-weight: bold; color: #8cebc6; }
</style>
<header><h1>Taskboard · Домашняя работа 08</h1><div id="phase">minikube / Envoy Gateway API</div></header>
<main id="terminal" aria-label="Вывод команд"></main>
<script>
  window.appendLine = (text) => {
    const terminal = document.getElementById('terminal');
    const line = document.createElement('div');
    line.className = 'line';
    line.textContent = text;
    if (text.startsWith('$ ')) line.classList.add('command');
    if (text.startsWith('=== ') || text.startsWith('PASS:')) {
      line.classList.add('section');
      document.getElementById('phase').textContent = text.replace(/^=== | ===$/g, '');
    }
    terminal.appendChild(line);
    terminal.scrollTop = terminal.scrollHeight;
  };
</script>
"""


def main():
    artifacts = Path("artifacts")
    evidence = artifacts / "hw08"
    evidence.mkdir(parents=True, exist_ok=True)
    output = artifacts / "homework-08-demo.mp4"
    command = [sys.executable, "-u", "scripts/check_rollouts.py", "--pause", "3"]
    browser_options = {"executable_path": os.environ["CHROME_BIN"]} if os.getenv("CHROME_BIN") else {}

    with TemporaryDirectory() as directory, sync_playwright() as playwright:
        browser = playwright.chromium.launch(**browser_options)
        size = {"width": WIDTH, "height": HEIGHT}
        context = browser.new_context(viewport=size, record_video_dir=directory, record_video_size=size)
        page = context.new_page()
        page.set_content(PAGE)
        page.evaluate("appendLine", "$ " + shlex.join(command))
        page.wait_for_timeout(1200)
        with (evidence / "session.log").open("w") as log:
            print("$ " + shlex.join(command), file=log)
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, bufsize=1) as demo:
                for line in demo.stdout:
                    print(line, end="", flush=True)
                    log.write(line)
                    log.flush()
                    page.evaluate("appendLine", line.rstrip("\n"))
                status = demo.wait()
        page.wait_for_timeout(3500)
        video = page.video
        context.close()
        browser.close()
        if status:
            raise SystemExit(status)
        partial = artifacts / "homework-08-demo.partial.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(video.path()), "-c:v", "libx264",
                        "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(partial)], check=True)
        partial.replace(output)
    print(f"Recorded {output}")


if __name__ == "__main__":
    main()
