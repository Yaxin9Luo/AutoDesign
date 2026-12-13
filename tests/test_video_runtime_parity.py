"""Check all three HyperFrames installs, including the standalone distribution."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = ("runtime/video", "web", "agent_skills/autodesign-video/assets/video-runtime")


def test_lockfiles_pin_the_same_browser_stack():
    for name in ("hyperframes", "puppeteer-core", "@puppeteer/browsers", "chromium-bidi", "devtools-protocol"):
        pinned = set()
        for folder in RUNTIMES:
            packages = json.loads((ROOT / folder / "package-lock.json").read_text())["packages"]
            package = packages[f"node_modules/{name}"]
            pinned.add((package["version"], package["integrity"]))
        assert len(pinned) == 1, (name, pinned)


@pytest.mark.skipif(os.getenv("AUTODESIGN_VIDEO_RUNTIME_PARITY") != "1", reason="requires three clean npm installs")
def test_clean_video_runtimes_render_identical_frames(tmp_path):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        chromium = pw.chromium.executable_path
    frames = []
    for folder in RUNTIMES:
        target = tmp_path / folder
        target.mkdir(parents=True)
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(ROOT / folder / name, target / name)
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=target, check=True, timeout=300)
        # Resolve from the same package as the renderer, including nested installs.
        subprocess.run(["node", "--input-type=module", "-e", """
            import { createRequire } from 'node:module';
            const require = createRequire(import.meta.url);
            const fromRenderer = createRequire(require.resolve('hyperframes/package.json'));
            const puppeteer = fromRenderer('puppeteer-core');
            const browser = await puppeteer.launch({executablePath: process.argv[1], headless: true});
            try {
              const page = await browser.newPage();
              await page.setViewport({width: 640, height: 360});
              await page.setContent(`<main data-composition-id="parity" style="font:22px sans-serif">
                Results <svg width="300" height="100"><rect width="210" height="48" fill="#529"/></svg>
              </main>`);
              const width = await page.evaluate(() => {
                const bar = document.querySelector('rect');
                const animation = bar.animate([{transform:"scaleX(0)"},{transform:"scaleX(1)"}], 1000);
                animation.pause();
                animation.currentTime = 500;
                return bar.getBoundingClientRect().width;
              });
              if (width !== 105) throw Error("unexpected midpoint geometry");
              await page.screenshot({path:'frame.png'});
            } finally {
              await browser.close();
            }
        """, chromium], cwd=target, check=True, timeout=60)
        frames.append((target / "frame.png").read_bytes())
    assert len(set(frames)) == 1
